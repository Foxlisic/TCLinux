"""База данных как «файловая система» для панели: db://<подключение>/<база>/<таблица>. Без Qt.

  /             — список баз
  /<база>       — таблицы и представления: ≈строк, размер, тип, комментарий
  /<база>/<таб> — таблица (F3 откроет её на шаге 3)

Только чтение. Методов записи у DbFS нет вовсе: базовый FS бросает NotImplementedError,
поэтому даже по ошибке fileops (F5/F6/F7/F8) не сможет ничего изменить — упадёт, а не запишет.

Цифры берутся из метаданных, а не COUNT(*): на больших таблицах COUNT считается минутами.
InnoDB и PostgreSQL дают оценку числа строк — в панели она показывается как «≈».
"""
import posixpath
import stat as st
from dataclasses import dataclass

from vfs import FS

MYSQL_SYSTEM = {"information_schema", "performance_schema", "mysql", "sys"}
EXACT_ENGINES = {"MyISAM", "Aria", "MEMORY", "ARCHIVE"}      # у них TABLE_ROWS точный


@dataclass
class DbEntry:
    name: str
    path: str
    is_dir: bool                 # база — «каталог», таблица — «файл»
    kind: str = ""               # InnoDB / view / кодировка базы …
    rows: int | None = None      # для базы — число таблиц
    size: int | None = None
    comment: str = ""
    exact: bool = False          # число строк точное, а не оценка
    system: bool = False         # служебная база — прячется, как .файлы (Ctrl+H)
    writable: bool = False       # запись разрешена вручную на этот сеанс (шаг 4)
    mtime: float = 0.0

    @property
    def mode(self):
        return (st.S_IFDIR | 0o555) if self.is_dir else (st.S_IFREG | 0o444)


def _parts(path):
    return [p for p in posixpath.normpath(path).strip("/").split("/") if p and p != "."]


class DbFS(FS):
    scheme = "db"
    local = False

    def __init__(self, conf, opener):
        """opener(dbname | None) -> dbdrv.Session; зовётся ТОЛЬКО в GUI-потоке (может спросить пароль)."""
        self.conf, self.opener = conf, opener
        self.alias = conf.name
        self.prefix = f"db://{conf.name}"
        self.sessions: dict = {}         # MySQL: {None: s}; PostgreSQL: {имя базы: s} — у PG сеанс привязан к базе
        self.writable: set[str] = set()  # «база.таблица», только в памяти — сохраняться не должно

    def uri(self, path):
        return self.prefix + posixpath.normpath(path or "/")

    # ---------- сеансы ----------
    def _key(self, db):
        if self.conf.kind == "postgres":
            return db or self.conf.database or "postgres"
        return None

    def ensure(self, path) -> bool:
        """Открыть нужный сеанс заранее, в GUI-потоке. False — пользователь отменил."""
        p = _parts(path)
        key = self._key(p[0] if p else None)
        if key not in self.sessions:
            s = self.opener(key)
            if s is None:
                return False
            self.sessions[key] = s
        return True

    def session(self, db=None):
        key = self._key(db)
        s = self.sessions.get(key)
        if s is None:
            raise ConnectionError(f"нет сеанса к {self.uri('/' + (db or ''))}")
        return s

    def drop_session(self, db=None):
        """Убрать сеанс (например, после ReadOnlyLost) — следующий ensure() откроет новый, снова «только чтение»."""
        s = self.sessions.pop(self._key(db), None)
        if s:
            s.close()

    def close(self):
        for s in self.sessions.values():
            s.close()
        self.sessions.clear()

    # ---------- навигация (то, что нужно панели и адресам) ----------
    def isdir(self, path):
        return len(_parts(path)) <= 1

    def lexists(self, path):
        return len(_parts(path)) <= 2

    def existing_dir(self, path):
        p = _parts(path)
        return "/" + p[0] if p else "/"

    def listdir(self, path):
        """Зовётся в рабочем потоке (run_bg); сеанс уже открыт через ensure()."""
        p = _parts(path)
        if not p:
            return self._list_dbs()
        if len(p) == 1:
            return self._list_tables(p[0])
        raise NotADirectoryError(20, "это таблица, а не база", self.uri(path))

    # ---------- MySQL / MariaDB ----------
    def _list_dbs(self):
        s = self.session()
        if self.conf.kind == "postgres":
            _, rows = s.query(
                "SELECT d.datname, pg_encoding_to_char(d.encoding), "
                "CASE WHEN has_database_privilege(d.datname, 'CONNECT') THEN pg_database_size(d.datname) END, "
                "COALESCE(shobj_description(d.oid, 'pg_database'), '') "
                "FROM pg_database d WHERE d.datallowconn AND NOT d.datistemplate ORDER BY 1")
            res = [DbEntry(name, "/" + name, True, kind=enc, size=size, comment=cm or "")
                   for name, enc, size, cm in rows]
        else:
            sql = ("SELECT s.SCHEMA_NAME, s.DEFAULT_CHARACTER_SET_NAME, COUNT(t.TABLE_NAME), "
                   "SUM(t.DATA_LENGTH + t.INDEX_LENGTH) "
                   "FROM information_schema.SCHEMATA s "
                   "LEFT JOIN information_schema.TABLES t ON t.TABLE_SCHEMA = s.SCHEMA_NAME ")
            args = None
            if self.conf.database:
                sql += "WHERE s.SCHEMA_NAME = %s "
                args = (self.conf.database,)
            sql += "GROUP BY s.SCHEMA_NAME, s.DEFAULT_CHARACTER_SET_NAME ORDER BY 1"
            _, rows = s.query(sql, args)
            res = [DbEntry(name, "/" + name, True, kind=cs or "", rows=_int(n), size=_int(sz),
                           system=name in MYSQL_SYSTEM)
                   for name, cs, n, sz in rows]
        if self.conf.database:
            res = [e for e in res if e.name == self.conf.database]
        return res

    def _list_tables(self, db):
        s = self.session(db)
        if self.conf.kind == "postgres":
            _, rows = s.query(
                "SELECT n.nspname, c.relname, c.relkind, c.reltuples::bigint, "
                "pg_total_relation_size(c.oid), COALESCE(obj_description(c.oid, 'pg_class'), '') "
                "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE c.relkind IN ('r','p','v','m','f') "
                "AND n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname NOT LIKE 'pg_toast%' "
                "ORDER BY 1, 2")
            kinds = {"r": "table", "p": "partitioned", "v": "view", "m": "matview", "f": "foreign"}
            res = []
            for schema, rel, kind, rows_est, size, cm in rows:
                kind = kind.decode() if isinstance(kind, bytes) else kind
                name = rel if schema == "public" else f"{schema}.{rel}"
                est = _int(rows_est)
                res.append(DbEntry(name, f"/{db}/{name}", False, kind=kinds.get(kind, kind),
                                   rows=est if est is not None and est >= 0 else None,   # -1: ещё не анализировалась
                                   size=_int(size), comment=cm))
        else:
            _, rows = s.query(
                "SELECT TABLE_NAME, TABLE_TYPE, ENGINE, TABLE_ROWS, DATA_LENGTH + INDEX_LENGTH, "
                "TABLE_COMMENT, UNIX_TIMESTAMP(COALESCE(UPDATE_TIME, CREATE_TIME)) "
                "FROM information_schema.TABLES WHERE TABLE_SCHEMA = %s ORDER BY 1", (db,))
            res = []
            for name, ttype, engine, nrows, size, cm, ts in rows:
                view = "VIEW" in str(ttype)
                res.append(DbEntry(name, f"/{db}/{name}", False,
                                   kind="view" if view else (engine or "table"),
                                   rows=None if view else _int(nrows), size=None if view else _int(size),
                                   comment=cm or "", exact=engine in EXACT_ENGINES,
                                   mtime=float(ts or 0)))
        for e in res:
            e.writable = f"{db}.{e.name}" in self.writable
        return res


def _int(v):
    try:
        return None if v is None else int(v)
    except (TypeError, ValueError):
        return None
