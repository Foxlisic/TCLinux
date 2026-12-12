"""SQLite-файл как база данных для панели TCLinux. Без Qt, только стандартная библиотека.

Объект Database — «соединение» по контракту api.database (PLUGIN.md, раздел api.database):
cursor() / is_read_only() / begin_write() / commit() / rollback() / interrupt() / tables() /
describe() / summary() / close().

Защита «только чтение» — в три слоя, каждый сам по себе:
  1) PRAGMA query_only = ON — SQLite отказывает в любой записи в файл;
  2) authorizer — SQLite спрашивает разрешение на каждое действие ещё при разборе запроса:
     ATTACH/DETACH, DDL, смена PRAGMA, BEGIN/SAVEPOINT от пользователя, load_extension() —
     никогда; INSERT/UPDATE/DELETE — только внутри begin_write() … commit()/rollback();
  3) файл не с локального диска (копия с сервера, из архива) открывается mode=ro — запись
     невозможна на уровне файла, begin_write() отказывает.
Программа сверху ещё проверяет SQL (sqlguard) и после каждого запроса — is_read_only().
"""
import os
import sqlite3
import time
import urllib.parse

MAGIC = b"SQLite format 3\x00"
BUSY_TIMEOUT = 5.0           # чужая запись держит файл — ждём столько секунд, потом ошибка
COUNT_BUDGET = 2.0           # секунд на COUNT(*) по всем таблицам при открытии списка
DBSTAT_MAX = 256 << 20       # размеры таблиц (dbstat читает весь файл) — только для файлов меньше

# PRAGMA со сведениями: аргумент — имя таблицы/индекса, а не новое значение. Ничего не меняют.
INFO_PRAGMAS = {"table_info", "table_xinfo", "index_list", "index_info", "index_xinfo",
                "foreign_key_list", "foreign_key_check", "integrity_check", "quick_check",
                "table_list", "database_list", "collation_list", "function_list", "module_list",
                "pragma_list", "compile_options"}
# PRAGMA-настройки: только прочитать (без аргумента). С аргументом — это уже изменение.
READ_PRAGMAS = {"page_count", "page_size", "freelist_count", "encoding", "user_version",
                "application_id", "schema_version", "data_version", "journal_mode", "auto_vacuum",
                "foreign_keys", "query_only", "max_page_count", "cache_size", "busy_timeout"}

_A = sqlite3
_DDL = {getattr(_A, n) for n in dir(_A) if n.startswith(("SQLITE_CREATE_", "SQLITE_DROP_"))} | {
    _A.SQLITE_ALTER_TABLE, _A.SQLITE_REINDEX, _A.SQLITE_ANALYZE}
_DML = {_A.SQLITE_INSERT, _A.SQLITE_UPDATE, _A.SQLITE_DELETE}
_NEVER = {_A.SQLITE_ATTACH, _A.SQLITE_DETACH, getattr(_A, "SQLITE_COPY", 0)} - {0}
_TX = {_A.SQLITE_TRANSACTION, getattr(_A, "SQLITE_SAVEPOINT", 32)}


def probe(head: bytes) -> bool:
    """Это SQLite? По первым байтам файла: .db бывает чем угодно (Thumbs.db, Berkeley DB…)."""
    return head[:16] == MAGIC


class NotWritable(Exception):
    pass


# ---------- текст не в UTF-8 ----------
# SQLite не проверяет кодировку: PHP/Delphi-программы нередко кладут в TEXT строки в cp1251 и т.п.
# Модуль sqlite3 на таком падает всем запросом («Could not decode to UTF-8 column …»). Мы такие значения
# декодируем по догадке и помечаем: LegacyText помнит исходные байты, и если значение уходит обратно
# в запрос (WHERE при правке строки), в базу идут ровно они — CAST(? AS TEXT), а не перекодированный текст.
LEGACY_ENCODINGS = ("cp1251", "koi8_r", "cp866")


class LegacyText(str):
    """Строка, прочитанная из TEXT не в UTF-8. raw — исходные байты, encoding — по какой кодировке показана."""
    raw: bytes = b""
    encoding: str = ""


def _score(text: str) -> int:
    """Насколько похоже на русский/обычный текст: строчные буквы — хорошо, мусор — плохо."""
    sc = 0
    for ch in text:
        if "а" <= ch <= "я" or ch == "ё" or ("a" <= ch <= "z"):
            sc += 2
        elif ch.isalpha() or ch.isdigit() or ch in " .,:;!?-–—()\"'«»\n\t/":
            sc += 1
        else:
            sc -= 3
    return sc


def decode_text(raw: bytes) -> str:
    """text_factory для sqlite3: UTF-8, а если не он — лучшая из LEGACY_ENCODINGS (LegacyText)."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    best, best_sc = None, None
    for enc in LEGACY_ENCODINGS:
        t = raw.decode(enc, errors="replace")
        sc = _score(t)
        if best_sc is None or sc > best_sc:
            best, best_sc = (t, enc), sc
    out = LegacyText(best[0])
    out.raw, out.encoding = raw, best[1]
    return out


def format_to_qmark(sql: str, args=None) -> str:
    """Плейсхолдеры программы (%s, paramstyle «format») -> «?» SQLite; «%%» -> «%».
    Вне строк, имён в кавычках и комментариев — внутри них ничего не трогаем.
    Для значения LegacyText — «CAST(? AS TEXT)»: туда пойдут исходные байты (см. bind_args)."""
    out, i, n, k = [], 0, len(sql), 0
    while i < n:
        c = sql[i]
        if c in "'\"`[":
            end = "]" if c == "[" else c
            j = i + 1
            while j < n:
                if sql[j] == end:
                    if end != "]" and j + 1 < n and sql[j + 1] == end:   # удвоенная кавычка
                        j += 2
                        continue
                    break
                j += 1
            out.append(sql[i:j + 1])
            i = j + 1
        elif sql.startswith("--", i):
            j = sql.find("\n", i)
            j = n if j < 0 else j
            out.append(sql[i:j])
            i = j
        elif sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append(sql[i:j])
            i = j
        elif sql.startswith("%s", i):
            legacy = args is not None and k < len(args) and isinstance(args[k], LegacyText)
            out.append("CAST(? AS TEXT)" if legacy else "?")
            k += 1
            i += 2
        elif sql.startswith("%%", i):
            out.append("%")
            i += 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


def bind_args(args):
    """LegacyText -> его исходные байты (в паре с CAST(? AS TEXT) это тот же TEXT, что в базе)."""
    return tuple(a.raw if isinstance(a, LegacyText) else a for a in args)


class Cursor:
    """Курсор DB-API с плейсхолдерами %s, как у pymysql/psycopg: SQL программы — один на все базы."""

    def __init__(self, cur):
        self._c = cur

    def execute(self, sql, args=None):
        if args is None:
            self._c.execute(sql)              # запрос пользователя: «%» в нём — просто символ
        else:
            args = tuple(args)
            self._c.execute(format_to_qmark(sql, args), bind_args(args))
        return self

    @property
    def description(self):
        return self._c.description

    @property
    def rowcount(self):
        return self._c.rowcount

    def fetchone(self):
        return self._c.fetchone()

    def fetchmany(self, n):
        return self._c.fetchmany(n)

    def fetchall(self):
        return self._c.fetchall()

    def close(self):
        self._c.close()


class Database:
    def __init__(self, path: str, writable: bool):
        """writable=False — файл открывается mode=ro (копия с сервера/из архива, нет прав на запись)."""
        self.path, self.writable = path, bool(writable)
        self._internal = False        # свои служебные команды (query_only, BEGIN/COMMIT)
        self._writing = False         # идёт разрешённая транзакция записи
        self.conn = self._connect()
        self.conn.text_factory = decode_text      # TEXT не в UTF-8 — не ошибка всего запроса
        try:
            self.conn.set_authorizer(self._authorize)
            with self._own():
                self.conn.execute("PRAGMA query_only = ON")
            # файл на самом деле читается только здесь: «не база» — ошибка сразу, а не в панели
            self.conn.execute("SELECT count(*) FROM sqlite_schema").fetchone()
            if not self.is_read_only():
                raise sqlite3.DatabaseError("SQLite не подтвердил режим «только чтение»")
        except sqlite3.DatabaseError as e:
            self.conn.close()
            raise ValueError(f"не открыть как SQLite: {e}") from None
        except BaseException:
            self.conn.close()
            raise
        self.title = f"SQLite {sqlite3.sqlite_version}"
        self.dialect = "sqlite"

    def _connect(self):
        uri = "file:" + urllib.parse.quote(os.path.abspath(self.path))
        kw = dict(uri=True, timeout=BUSY_TIMEOUT, isolation_level=None, check_same_thread=False)
        if self.writable:
            return sqlite3.connect(uri + "?mode=rw", **kw)
        try:
            c = sqlite3.connect(uri + "?mode=ro", **kw)
            c.execute("SELECT count(*) FROM sqlite_schema").fetchone()
            return c
        except sqlite3.OperationalError:
            # WAL-база без права создать -shm рядом (каталог только для чтения): читаем как неизменяемую
            return sqlite3.connect(uri + "?mode=ro&immutable=1", **kw)

    # ---------- защита ----------
    class _Own:
        def __init__(self, db):
            self.db = db

        def __enter__(self):
            self.db._internal = True

        def __exit__(self, *exc):
            self.db._internal = False

    def _own(self):
        return Database._Own(self)

    def _authorize(self, action, arg1, arg2, dbname, _source):
        deny = sqlite3.SQLITE_DENY
        if action in _NEVER or action in _DDL:
            return deny
        if action == sqlite3.SQLITE_PRAGMA:
            name = (arg1 or "").lower()
            if name == "query_only" and arg2 is not None:
                return sqlite3.SQLITE_OK if self._internal else deny
            if name in INFO_PRAGMAS or (name in READ_PRAGMAS and arg2 is None):
                return sqlite3.SQLITE_OK
            return deny
        if action in _TX:
            return sqlite3.SQLITE_OK if self._internal else deny
        if action in _DML:
            if not self._writing or (arg1 or "").lower().startswith("sqlite_"):
                return deny
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_FUNCTION and (arg2 or "").lower() == "load_extension":
            return deny
        return sqlite3.SQLITE_OK

    def is_read_only(self) -> bool:
        if self._writing:
            return False
        with self._own():
            return self.conn.execute("PRAGMA query_only").fetchone()[0] == 1

    # ---------- запросы ----------
    def cursor(self):
        return Cursor(self.conn.cursor())

    def interrupt(self):
        """Прервать идущий запрос (зовётся из другого потока)."""
        self.conn.interrupt()

    # ---------- запись: одна транзакция ----------
    def begin_write(self):
        if not self.writable:
            raise NotWritable("файл открыт только для чтения (это копия или нет прав на запись)")
        with self._own():
            self.conn.execute("PRAGMA query_only = OFF")
            try:
                self.conn.execute("BEGIN IMMEDIATE")      # сразу взять право записи: чужая запись — ждём/ошибка
            except BaseException:
                self.conn.execute("PRAGMA query_only = ON")
                raise
        self._writing = True

    def commit(self):
        self._end("COMMIT")

    def rollback(self):
        self._end("ROLLBACK")

    def _end(self, sql):
        try:
            with self._own():
                self.conn.execute(sql)
        finally:
            self._writing = False
            with self._own():
                if self.conn.in_transaction:              # COMMIT не прошёл — откатить
                    try:
                        self.conn.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                self.conn.execute("PRAGMA query_only = ON")

    # ---------- сведения для панели ----------
    def _q(self, sql, args=()):
        return self.conn.execute(sql, args).fetchall()

    def summary(self) -> dict:
        """Для строки «main» в корне: кодировка, таблиц, размер файла."""
        with self._own():
            enc = self._q("PRAGMA encoding")[0][0]
            size = self._q("PRAGMA page_count")[0][0] * self._q("PRAGMA page_size")[0][0]
        n = self._q("SELECT count(*) FROM sqlite_schema WHERE type IN ('table', 'view') "
                    "AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\'")[0][0]
        return dict(encoding=enc, tables=n, size=size)

    def _with_deadline(self, seconds, fn):
        """fn() с ограничением по времени: SQLite сам прервёт запрос, если не успели (тогда None)."""
        end = time.monotonic() + seconds
        self.conn.set_progress_handler(lambda: 1 if time.monotonic() > end else 0, 20000)
        try:
            return fn()
        except sqlite3.OperationalError:
            return None
        finally:
            self.conn.set_progress_handler(None, 0)

    def _sizes(self):
        """{таблица: байт вместе с её индексами} из dbstat — если он есть и файл не огромный."""
        try:
            if os.path.getsize(self.path) > DBSTAT_MAX:
                return {}
        except OSError:
            return {}
        rows = self._with_deadline(COUNT_BUDGET, lambda: self._q(
            "SELECT COALESCE(s.tbl_name, d.name), SUM(d.pgsize) FROM dbstat d "
            "LEFT JOIN sqlite_schema s ON s.name = d.name GROUP BY 1"))
        return dict(rows or [])

    def tables(self) -> list:
        """Таблицы и представления: [{name, kind, rows, exact, size, comment, system}].
        Строки — COUNT(*) в пределах COUNT_BUDGET на все таблицы; не успели — None («—» в панели)."""
        items = self._q("SELECT name, type, COALESCE(sql, '') FROM sqlite_schema "
                        "WHERE type IN ('table', 'view') ORDER BY name")
        sizes = self._sizes()
        end = time.monotonic() + COUNT_BUDGET
        res = []
        for name, typ, sql in items:
            head = sql.lstrip()[:40].upper()
            if typ == "view":
                kind = "view"
            elif head.startswith("CREATE VIRTUAL"):
                kind = "virtual"
            elif "WITHOUT ROWID" in sql.upper()[-40:]:
                kind = "table (без rowid)"
            else:
                kind = "table"
            rows = None
            left = end - time.monotonic()
            if typ == "table" and kind != "virtual" and left > 0:
                got = self._with_deadline(left, lambda: self._q(f"SELECT count(*) FROM {_qi(name)}"))
                rows = got[0][0] if got else None
            res.append(dict(name=name, kind=kind, rows=rows, exact=rows is not None, size=sizes.get(name),
                            comment="", system=name.startswith("sqlite_")))
        return res

    def describe(self, table: str) -> dict:
        """Как DbFS.describe: {columns, indexes, pk, ddl, rows, size}."""
        cols = self._q('SELECT cid, name, type, "notnull", dflt_value, pk, hidden FROM pragma_table_xinfo(?)',
                       (table,))
        if not cols:
            raise ValueError(f"нет таблицы «{table}»")
        own = self._q("SELECT sql FROM sqlite_schema WHERE name = ? AND type IN ('table', 'view')", (table,))
        create = (own[0][0] or "") if own else ""
        autoinc = "AUTOINCREMENT" in create.upper()
        pk = [n for _cid, n, _t, _nn, _d, p, _h in sorted(cols, key=lambda r: r[5]) if p]
        columns = []
        for _cid, name, typ, notnull, default, p, hidden in cols:
            extra = []
            if hidden in (2, 3):
                extra.append("GENERATED " + ("STORED" if hidden == 3 else "VIRTUAL"))
            elif hidden == 1:
                extra.append("HIDDEN")
            if p and autoinc and len(pk) == 1:
                extra.append("AUTOINCREMENT")
            columns.append(dict(name=name, type=typ or "", null=not notnull, default=default,
                                key="PRI" if p else "", extra=" ".join(extra), comment=""))
        indexes, has_pk_index = [], False
        for _seq, iname, unique, origin, _partial in self._q(
                'SELECT seq, name, "unique", origin, partial FROM pragma_index_list(?)', (table,)):
            icols = [n if n is not None else "<выражение>" for _s, _cid, n in
                     self._q("SELECT seqno, cid, name FROM pragma_index_info(?) ORDER BY seqno", (iname,))]
            primary = origin == "pk"
            has_pk_index = has_pk_index or primary
            indexes.append(dict(name=iname, columns=icols, unique=bool(unique), primary=primary,
                                type={"pk": "PRIMARY KEY", "u": "UNIQUE", "c": "INDEX"}.get(origin, origin)))
        if pk and not has_pk_index:                   # INTEGER PRIMARY KEY — это сам rowid, индекса нет
            indexes.insert(0, dict(name="PRIMARY", columns=list(pk), unique=True, primary=True, type="rowid"))
        indexes.sort(key=lambda ix: not ix["primary"])
        ddl = ";\n\n".join(r[0] for r in self._q(
            "SELECT sql FROM sqlite_schema WHERE tbl_name = ? AND sql IS NOT NULL "
            "ORDER BY type NOT IN ('table', 'view'), type, name", (table,)))
        rows = None
        if own and not create.lstrip().upper().startswith("CREATE VIRTUAL"):
            got = self._with_deadline(COUNT_BUDGET, lambda: self._q(f"SELECT count(*) FROM {_qi(table)}"))
            rows = got[0][0] if got else None
        return dict(columns=columns, indexes=indexes, pk=pk, ddl=(ddl + ";") if ddl else None,
                    rows=rows, size=self._sizes().get(table))

    def close(self):
        try:
            if self._writing:
                self.rollback()
        except sqlite3.Error:
            pass
        self.conn.close()


def _qi(name):
    return '"' + name.replace('"', '""') + '"'


def open_database(path: str, writable: bool) -> Database:
    return Database(path, writable)
