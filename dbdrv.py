"""Сеанс работы с базой: подключение + принудительное «только чтение». Без Qt.

Правило: сеанс отдаётся наружу, ТОЛЬКО если база сама подтвердила режим «только чтение».
Не смогли включить или не смогли проверить — закрываем соединение и бросаем ошибку
(fail closed). Тайм-аут на запрос ставится там, где база это умеет.

Режим держит сама база:
  MySQL/MariaDB — SET SESSION TRANSACTION READ ONLY; проверка @@transaction_read_only
  PostgreSQL    — default_transaction_read_only=on в параметрах подключения; проверка SHOW transaction_read_only

Важно на будущее (шаги 3–4): пользователь в консоли SQL может попытаться сам снять режим
(SET SESSION TRANSACTION READ WRITE, SET default_transaction_read_only = off…). Консоль
обязана такие команды отвергать. Самая надёжная защита — отдельный пользователь БД
только с правом SELECT; can_write в отчёте подсказывает, есть ли у пользователя права на запись.
"""
import re
import threading

from dbconf import DbConn

STATEMENT_TIMEOUT_MS = 60_000
CONNECT_TIMEOUT = 10


class DbError(Exception):
    pass


class DriverMissing(DbError):
    pass


class ReadOnlyNotConfirmed(DbError):
    pass


class DdlFailed(DbError):
    """Изменение структуры не удалось; done — что успело выполниться до ошибки."""

    def __init__(self, msg, done):
        super().__init__(msg)
        self.done = done


class ReadOnlyLost(DbError):
    """После запроса сеанс перестал быть «только чтение» — сеанс уже закрыт."""


class Session:
    def __init__(self, conf: DbConn, raw, version: str, can_write, ro_check=None, canceller=None,
                 rw_connect=None):
        self.conf, self.raw, self.version, self.can_write = conf, raw, version, can_write
        self.lock = threading.Lock()          # один сеанс — один запрос за раз
        self.writable: set[str] = set()       # «база.таблица», где запись разрешена вручную (шаг 4), только в памяти
        self.ro_check = ro_check              # (sql, ожидаемое значение) — проверка режима после запроса
        self.canceller = canceller            # как прервать идущий запрос на сервере
        self.rw_connect = rw_connect          # короткое соединение БЕЗ «только чтение» — только для DDL
        self.closed = False

    def run_user(self, sql: str, use_db: str | None = None, max_rows: int = 100_000):
        """Запрос из консоли. Перед ним (MySQL) — USE базы панели; после — проверка, что сеанс
        по-прежнему «только чтение». Режим снят — закрываем сеанс и бросаем ReadOnlyLost."""
        with self.lock:
            if self.closed:
                raise DbError("сеанс закрыт")
            cur = self.raw.cursor()
            try:
                if use_db and self.conf.kind == "mysql":
                    cur.execute("USE `" + use_db.replace("`", "``") + "`")
                cur.execute(sql)
                cols = [d[0] for d in cur.description] if cur.description else []
                rows = cur.fetchmany(max_rows) if cur.description else []
                affected = getattr(cur, "rowcount", -1)
            finally:
                try:
                    cur.close()
                except Exception:
                    pass
            self._verify_read_only()
            return cols, rows, affected

    def run_write(self, sql: str, use_db: str | None, decide, args=None):
        """Запись в явной транзакции: начать READ WRITE, выполнить, спросить decide(изменено строк),
        COMMIT или ROLLBACK. Любая ошибка или отмена — ROLLBACK. Транзакция не переживает этот вызов.
        Режим сеанса по умолчанию остаётся «только чтение» — после всего это проверяется."""
        with self.lock:
            if self.closed:
                raise DbError("сеанс закрыт")
            cur = self.raw.cursor()
            committed, affected = False, -1
            try:
                if self.conf.kind == "mysql":
                    if use_db:
                        cur.execute("USE `" + use_db.replace("`", "``") + "`")
                    cur.execute("START TRANSACTION READ WRITE")   # только эта транзакция пишущая
                else:
                    cur.execute("BEGIN READ WRITE")
                cur.execute(sql, args)
                affected = cur.rowcount
                if affected and affected > 0 and decide(affected):
                    cur.execute("COMMIT")
                    committed = True
                else:
                    cur.execute("ROLLBACK")
            except BaseException:
                try:
                    cur.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                try:
                    cur.close()
                except Exception:
                    pass
            self._verify_read_only()
            return affected, committed

    def run_ddl(self, statements):
        """Изменение структуры: [(sql, в_транзакции)] — через ОТДЕЛЬНОЕ короткое соединение,
        закрываемое сразу после. Основной сеанс так и остаётся «только чтение»."""
        return self.with_rw(lambda c: exec_ddl(c.cursor(), self.conf.kind, statements))

    def with_rw(self, fn, use_db=None):
        """fn(rw_соединение) на коротком соединении БЕЗ «только чтение» (DDL, журнал, migrations).
        Ожидание блокировки ограничено: если таблицу кто-то держит — ошибка через секунды,
        а не очередь запросов сайта за нашим ALTER. Соединение закрывается в любом случае."""
        if not self.rw_connect:
            raise DbError("изменение структуры для этого подключения недоступно")
        with self.lock:                       # не пересечься со своей же открытой транзакцией записи
            c = self.rw_connect()
            try:
                cur = c.cursor()
                if self.conf.kind == "mysql":
                    cur.execute("SET SESSION lock_wait_timeout = 10")
                    if use_db:
                        cur.execute("USE `" + use_db.replace("`", "``") + "`")
                else:
                    cur.execute("SET lock_timeout = '5s'")
                return fn(c)
            finally:
                try:
                    c.close()
                except Exception:
                    pass

    def _verify_read_only(self):
        if not self.ro_check:
            return
        sql, expected = self.ro_check
        try:
            cur = self.raw.cursor()
            cur.execute(sql)
            got = cur.fetchone()[0]
            cur.close()
        except Exception as e:
            got = f"ошибка проверки: {e}"
        if str(got).lower() != expected:
            self.closed = True
            self.close()
            raise ReadOnlyLost(f"после запроса сеанс перестал быть «только чтение» (ответ: {got!r}). "
                               "Сеанс закрыт, переподключение — заново в режиме чтения.")

    def cancel(self):
        """Прервать идущий запрос (зовётся из GUI-потока, пока рабочий поток держит lock)."""
        if self.canceller:
            try:
                self.canceller()
            except Exception:
                pass

    def query(self, sql: str, args=None):
        """Служебный запрос программы (метаданные, выгрузка). Пользовательские — только run_user/run_write."""
        with self.lock:
            cur = self.raw.cursor()
            try:
                cur.execute(sql, args)
                cols = [d[0] for d in cur.description] if cur.description else []
                rows = cur.fetchall() if cur.description else []
                return cols, rows
            finally:
                try:
                    cur.close()
                except Exception:
                    pass

    def close(self):
        self.closed = True
        try:
            self.raw.close()
        except Exception:
            pass


class FileSession(Session):
    """[API 8] Сеанс к файлу базы через драйвер плагина (api.database). Режим «только чтение»
    держит драйвер (у SQLite — query_only + authorizer); программа проверяет его так же, как у
    серверов: при открытии (иначе — отказ) и после каждого запроса (иначе — сеанс закрыт).
    Запись — только run_write: begin_write() … commit()/rollback() драйвера.
    Изменения структуры нет: rw_connect не задан, run_ddl/with_rw отказывают."""

    def __init__(self, conf: DbConn, db):
        try:
            ok = db.is_read_only()
        except Exception as e:
            ok = f"ошибка проверки: {e}"
        if ok is not True:
            try:
                db.close()
            except Exception:
                pass
            raise ReadOnlyNotConfirmed(f"драйвер не подтвердил режим «только чтение» (ответ: {ok!r}) — файл не открыт")
        super().__init__(conf, db, str(getattr(db, "title", "") or conf.kind), None, canceller=db.interrupt)
        self.writable_file = bool(getattr(db, "writable", True))

    def run_write(self, sql: str, use_db: str | None, decide, args=None):
        with self.lock:
            if self.closed:
                raise DbError("сеанс закрыт")
            if not self.writable_file:
                raise DbError("файл открыт только для чтения (копия с сервера или из архива, "
                              "или нет прав на запись) — изменения сохранить некуда")
            db, committed, affected = self.raw, False, -1
            db.begin_write()
            cur = None
            try:
                cur = db.cursor()
                cur.execute(sql, args)
                affected = cur.rowcount
                if affected and affected > 0 and decide(affected):
                    db.commit()
                    committed = True
                else:
                    db.rollback()
            except BaseException:
                try:
                    db.rollback()
                except Exception:
                    pass
                raise
            finally:
                if cur is not None:
                    try:
                        cur.close()
                    except Exception:
                        pass
            self._verify_read_only()
            return affected, committed

    def _verify_read_only(self):
        try:
            ok = self.raw.is_read_only()
        except Exception as e:
            ok = f"ошибка проверки: {e}"
        if ok is not True:
            self.closed = True
            self.close()
            raise ReadOnlyLost(f"после запроса сеанс перестал быть «только чтение» (ответ: {ok!r}). "
                               "Сеанс закрыт, переподключение — заново в режиме чтения.")

    def call(self, fn):
        """fn(драйвер) под замком сеанса — сведения для панели (таблицы, схема)."""
        with self.lock:
            if self.closed:
                raise DbError("сеанс закрыт")
            return fn(self.raw)


def exec_ddl(cur, kind, statements):
    """Выполнить [(sql, в_транзакции)]. PostgreSQL: подряд идущие транзакционные — одной транзакцией
    (ошибка — откат всей группы); CREATE/DROP INDEX CONCURRENTLY — отдельно, вне транзакции.
    Ошибка -> DdlFailed с перечнем уже выполненного."""
    done = []
    try:
        if kind == "mysql":
            for sql, _tx in statements:
                cur.execute(sql)
                done.append(sql)
            return done
        i = 0
        while i < len(statements):
            if statements[i][1]:
                group = []
                while i < len(statements) and statements[i][1]:
                    group.append(statements[i][0])
                    i += 1
                cur.execute("BEGIN")
                try:
                    for sql in group:
                        cur.execute(sql)
                    cur.execute("COMMIT")
                except BaseException:
                    try:
                        cur.execute("ROLLBACK")
                    except Exception:
                        pass
                    raise
                done += group
            else:
                cur.execute(statements[i][0])
                done.append(statements[i][0])
                i += 1
        return done
    except DdlFailed:
        raise
    except Exception as e:
        raise DdlFailed(str(e), done) from e


def _import(name, pip):
    try:
        return __import__(name)
    except ImportError:
        raise DriverMissing(f"Нужен драйвер: pip install {pip}") from None


def open_session(conf: DbConn, password: str, host: str, port: int, drivers: dict | None = None) -> Session:
    """host/port — куда реально стучаться (127.0.0.1:<порт туннеля> или conf.host:conf.port).
    drivers — подмена модулей драйверов (для тестов)."""
    drivers = drivers or {}
    if conf.kind == "mysql":
        return _open_mysql(conf, password, host, port, drivers.get("mysql") or _import("pymysql", "pymysql"))
    if conf.kind == "postgres":
        return _open_pg(conf, password, host, port, drivers.get("postgres") or _import("psycopg", "'psycopg[binary]'"))
    raise DbError(f"Неизвестный тип базы: {conf.kind}")


# ---------- MySQL / MariaDB ----------
def _open_mysql(conf, password, host, port, pymysql) -> Session:
    raw = pymysql.connect(host=host, port=int(port), user=conf.user, password=password,
                          database=conf.database or None, charset="utf8mb4",
                          connect_timeout=CONNECT_TIMEOUT, autocommit=True,
                          client_flag=0)           # без MULTI_STATEMENTS: «SELECT 1; DROP …» не пройдёт
    try:
        cur = raw.cursor()
        cur.execute("SET SESSION TRANSACTION READ ONLY")
        # тайм-аут: MySQL — MAX_EXECUTION_TIME (мс, только SELECT), MariaDB — max_statement_time (с)
        for sql in (f"SET SESSION MAX_EXECUTION_TIME = {STATEMENT_TIMEOUT_MS}",
                    f"SET SESSION max_statement_time = {STATEMENT_TIMEOUT_MS / 1000:g}"):
            try:
                cur.execute(sql)
                break
            except Exception:
                continue
        ro, ro_sql = None, None
        # MySQL 8 / MariaDB 11.1+ — transaction_read_only; старые — tx_read_only
        for var in ("@@SESSION.transaction_read_only", "@@SESSION.tx_read_only"):
            try:
                cur.execute(f"SELECT {var}")
                ro = cur.fetchone()[0]
                ro_sql = f"SELECT {var}"
                break
            except Exception:
                continue
        if str(ro) != "1":
            raise ReadOnlyNotConfirmed(f"MySQL не подтвердил режим «только чтение» (ответ: {ro!r}) — подключение отменено")
        cur.execute("SELECT VERSION()")
        version = str(cur.fetchone()[0])
        cur.execute("SELECT CONNECTION_ID()")
        conn_id = int(cur.fetchone()[0])
        can_write = _mysql_can_write(cur)
        cur.close()
    except BaseException:
        try:
            raw.close()
        except Exception:
            pass
        raise
    def kill():
        # «KILL QUERY <id>» с отдельного короткого соединения: своё занято идущим запросом.
        # Оно тоже переводится в «только чтение» — KILL QUERY данных не меняет.
        k = pymysql.connect(host=host, port=int(port), user=conf.user, password=password,
                            connect_timeout=CONNECT_TIMEOUT, autocommit=True, client_flag=0)
        try:
            c = k.cursor()
            c.execute("SET SESSION TRANSACTION READ ONLY")
            c.execute(f"KILL QUERY {conn_id:d}")
        finally:
            k.close()
    def rw():
        return pymysql.connect(host=host, port=int(port), user=conf.user, password=password,
                               database=conf.database or None, charset="utf8mb4",
                               connect_timeout=CONNECT_TIMEOUT, autocommit=True, client_flag=0)
    return Session(conf, raw, f"MySQL {version}", can_write, ro_check=(ro_sql, "1"), canceller=kill,
                   rw_connect=rw)


_WRITE_PRIVS = {"ALL", "ALL PRIVILEGES", "INSERT", "UPDATE", "DELETE", "DROP", "ALTER",
                "CREATE", "INDEX", "TRUNCATE", "SUPER", "CREATE ROUTINE", "ALTER ROUTINE", "EVENT", "TRIGGER"}


def _mysql_can_write(cur):
    """По SHOW GRANTS: есть ли у пользователя права на изменения. None — не удалось понять."""
    try:
        cur.execute("SHOW GRANTS")
        rows = cur.fetchall()
    except Exception:
        return None
    for (line,) in rows:
        m = re.match(r"\s*GRANT\s+(.+?)\s+ON\s+", str(line), re.I)
        if not m:
            continue
        privs = {re.sub(r"\s*\(.*\)$", "", p.strip()).upper() for p in m.group(1).split(",")}
        if privs & _WRITE_PRIVS:
            return True
    return False


# ---------- PostgreSQL ----------
def _open_pg(conf, password, host, port, psycopg) -> Session:
    raw = psycopg.connect(host=host, port=int(port), user=conf.user, password=password,
                          dbname=conf.database or "postgres", connect_timeout=CONNECT_TIMEOUT,
                          autocommit=True,
                          options=f"-c default_transaction_read_only=on -c statement_timeout={STATEMENT_TIMEOUT_MS}")
    try:
        cur = raw.cursor()
        cur.execute("SHOW transaction_read_only")
        ro = cur.fetchone()[0]
        if str(ro).lower() != "on":
            raise ReadOnlyNotConfirmed(f"PostgreSQL не подтвердил режим «только чтение» (ответ: {ro!r}) — подключение отменено")
        cur.execute("SHOW server_version")
        version = str(cur.fetchone()[0])
        can_write = _pg_can_write(cur)
        cur.close()
    except BaseException:
        try:
            raw.close()
        except Exception:
            pass
        raise
    cancel = getattr(raw, "cancel_safe", None) or getattr(raw, "cancel", None)
    # после запроса проверяем режим ПО УМОЛЧАНИЮ для сеанса: именно его снял бы set_config(…, false)
    def rw():
        return psycopg.connect(host=host, port=int(port), user=conf.user, password=password,
                               dbname=conf.database or "postgres", connect_timeout=CONNECT_TIMEOUT,
                               autocommit=True)
    return Session(conf, raw, f"PostgreSQL {version}", can_write,
                   ro_check=("SHOW default_transaction_read_only", "on"), canceller=cancel, rw_connect=rw)


def _pg_can_write(cur):
    try:
        cur.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
        row = cur.fetchone()
        if row and row[0]:
            return True
        cur.execute("SELECT EXISTS (SELECT 1 FROM information_schema.role_table_grants "
                    "WHERE grantee = current_user AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE'))")
        return bool(cur.fetchone()[0])
    except Exception:
        return None
