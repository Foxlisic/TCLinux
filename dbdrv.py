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


class Session:
    def __init__(self, conf: DbConn, raw, version: str, can_write):
        self.conf, self.raw, self.version, self.can_write = conf, raw, version, can_write
        self.lock = threading.Lock()          # один сеанс — один запрос за раз
        self.writable: set[str] = set()       # «база.таблица», где запись разрешена вручную (шаг 4), только в памяти

    def query(self, sql: str, args=None):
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
        try:
            self.raw.close()
        except Exception:
            pass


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
        ro = None
        # MySQL 8 / MariaDB 11.1+ — transaction_read_only; старые — tx_read_only
        for var in ("@@SESSION.transaction_read_only", "@@SESSION.tx_read_only"):
            try:
                cur.execute(f"SELECT {var}")
                ro = cur.fetchone()[0]
                break
            except Exception:
                continue
        if str(ro) != "1":
            raise ReadOnlyNotConfirmed(f"MySQL не подтвердил режим «только чтение» (ответ: {ro!r}) — подключение отменено")
        cur.execute("SELECT VERSION()")
        version = str(cur.fetchone()[0])
        can_write = _mysql_can_write(cur)
        cur.close()
    except BaseException:
        try:
            raw.close()
        except Exception:
            pass
        raise
    return Session(conf, raw, f"MySQL {version}", can_write)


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
    return Session(conf, raw, f"PostgreSQL {version}", can_write)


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
