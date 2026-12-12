"""База данных как «файловая система» для панели: db://<подключение>/<база>/<таблица>. Без Qt.

  /                   — список баз
  /<база>             — таблицы и представления: ≈строк, размер, тип, комментарий
  /<база>/<таб>       — структура таблицы: поля (тип, размер, NULL, комментарий, ключ)
  /<база>/<таб>/<поле>— поле (Enter — правка; данные таблицы — F3)

Только чтение. Методов записи у DbFS нет вовсе: базовый FS бросает NotImplementedError,
поэтому даже по ошибке fileops (F5/F6/F7/F8) не сможет ничего изменить — упадёт, а не запишет.

Цифры берутся из метаданных, а не COUNT(*): на больших таблицах COUNT считается минутами.
InnoDB и PostgreSQL дают оценку числа строк — в панели она показывается как «≈».
"""
import csv
import datetime
import io
import posixpath
import stat as st
from dataclasses import dataclass

from sqlguard import quote_ident, table_ref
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
    length: str = ""             # поле: размер из типа (64, 10,2)
    nullable: bool = True        # поле: допускает NULL
    keys: str = ""               # поле: PRI — первичный ключ, IDX — входит в другой индекс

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
        return len(_parts(path)) <= 2            # база и таблица — «каталоги», поле — «файл»

    def lexists(self, path):
        return len(_parts(path)) <= 3

    def existing_dir(self, path):
        return "/" + "/".join(_parts(path)[:2])

    def listdir(self, path):
        """Зовётся в рабочем потоке (run_bg); сеанс уже открыт через ensure()."""
        p = _parts(path)
        if not p:
            return self._list_dbs()
        if len(p) == 1:
            return self._list_tables(p[0])
        if len(p) == 2:
            return self._list_columns(p[0], p[1])
        raise NotADirectoryError(20, "это поле таблицы", self.uri(path))

    def _list_columns(self, db, table):
        from dbddl import split_type
        info = self.describe(db, table)
        pk = set(info["pk"])
        # MySQL пишет индекс по префиксу как «name(10)» — для значка ключа это всё равно поле name
        in_index = {c.split("(")[0] for ix in info["indexes"] if not ix["primary"] for c in ix["columns"]}
        res = []
        for c in info["columns"]:
            base, length, suffix = split_type(c["type"])
            res.append(DbEntry(c["name"], f"/{db}/{table}/{c['name']}", False,
                               kind=(base + (" " + suffix if suffix else "")), comment=c["comment"],
                               length=length, nullable=c["null"],
                               keys="PRI" if c["name"] in pk else ("IDX" if c["name"] in in_index else "")))
        return res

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
                res.append(DbEntry(name, f"/{db}/{name}", True, kind=kinds.get(kind, kind),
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
                res.append(DbEntry(name, f"/{db}/{name}", True,
                                   kind="view" if view else (engine or "table"),
                                   rows=None if view else _int(nrows), size=None if view else _int(size),
                                   comment=cm or "", exact=engine in EXACT_ENGINES,
                                   mtime=float(ts or 0)))
        for e in res:
            e.writable = f"{db}.{e.name}" in self.writable
        return res

    # ---------- схема таблицы (F1) ----------
    def ref(self, db, table):
        """Ссылка на таблицу для SQL: MySQL — `база`.`таблица` (сеанс общий), PG — "схема"."таблица"."""
        r = table_ref(self.conf.kind, table)
        return f"{quote_ident('mysql', db)}.{r}" if self.conf.kind == "mysql" else r

    def describe(self, db, table):
        """{'columns': [{name,type,null,default,key,extra,comment}], 'indexes': [{name,columns,unique,
        primary,type}], 'pk': [колонки первичного ключа], 'ddl': текст CREATE или None}. Только чтение."""
        s = self.session(db)
        if self.conf.kind == "mysql":
            _, cols = s.query(
                "SELECT COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, COLUMN_DEFAULT, COLUMN_KEY, EXTRA, COLUMN_COMMENT "
                "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s "
                "ORDER BY ORDINAL_POSITION", (db, table))
            _, stat = s.query(
                "SELECT INDEX_NAME, NON_UNIQUE, COLUMN_NAME, INDEX_TYPE, SUB_PART "
                "FROM information_schema.STATISTICS WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s "
                "ORDER BY INDEX_NAME = 'PRIMARY' DESC, INDEX_NAME, SEQ_IN_INDEX", (db, table))
            indexes = {}
            for name, non_unique, col, itype, sub in stat:
                ix = indexes.setdefault(name, dict(name=name, columns=[], unique=not int(non_unique),
                                                   primary=name == "PRIMARY", type=itype or ""))
                ix["columns"].append(f"{col}({sub})" if sub else col)
            pk = [c for c in indexes.get("PRIMARY", {}).get("columns", []) if "(" not in c]
            try:
                _, r = s.query(f"SHOW CREATE TABLE {self.ref(db, table)}")
                ddl = r[0][1] if r else None
            except Exception:
                ddl = None
            columns = [dict(name=n, type=t, null=nl == "YES", default=df, key=k or "", extra=ex or "",
                            comment=cm or "") for n, t, nl, df, k, ex, cm in cols]
            rows = size = None
            try:
                _, r = s.query("SELECT TABLE_ROWS, DATA_LENGTH + INDEX_LENGTH FROM information_schema.TABLES "
                               "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s", (db, table))
                rows, size = (_int(r[0][0]), _int(r[0][1])) if r else (None, None)
            except Exception:
                pass
            return dict(columns=columns, indexes=list(indexes.values()), pk=pk, ddl=ddl, rows=rows, size=size)

        ref = table_ref("postgres", table)
        _, cols = s.query(
            "SELECT a.attname, format_type(a.atttypid, a.atttypmod), NOT a.attnotnull, "
            "pg_get_expr(d.adbin, d.adrelid), COALESCE(col_description(a.attrelid, a.attnum), '') "
            "FROM pg_attribute a LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum "
            "WHERE a.attrelid = %s::regclass AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum", (ref,))
        _, idx = s.query(
            "SELECT i.relname, ix.indisunique, ix.indisprimary, am.amname, pg_get_indexdef(ix.indexrelid), "
            "ARRAY(SELECT a.attname FROM unnest(ix.indkey) WITH ORDINALITY k(attnum, ord) "
            "      JOIN pg_attribute a ON a.attrelid = ix.indrelid AND a.attnum = k.attnum ORDER BY k.ord), "
            "con.conname "
            "FROM pg_index ix JOIN pg_class i ON i.oid = ix.indexrelid JOIN pg_am am ON am.oid = i.relam "
            "LEFT JOIN pg_constraint con ON con.conindid = ix.indexrelid "
            "WHERE ix.indrelid = %s::regclass ORDER BY NOT ix.indisprimary, i.relname", (ref,))
        # constraint — если индекс держит ограничение (PRIMARY KEY/UNIQUE): удалять его надо через DROP CONSTRAINT
        indexes = [dict(name=n, columns=list(c or []), unique=bool(u), primary=bool(p), type=am or "", ddl=dd,
                        constraint=con) for n, u, p, am, dd, c, con in idx]
        pk = next((ix["columns"] for ix in indexes if ix["primary"]), [])
        columns = [dict(name=n, type=t, null=bool(nl), default=df, key="PRI" if n in pk else "", extra="",
                        comment=cm or "") for n, t, nl, df, cm in cols]
        ddl = "\n".join(ix["ddl"] + ";" for ix in indexes) or None   # у PostgreSQL нет SHOW CREATE TABLE
        rows = size = None
        try:
            _, r = s.query("SELECT reltuples::bigint, pg_total_relation_size(%s::regclass) FROM pg_class "
                           "WHERE oid = %s::regclass", (ref, ref))
            rows, size = (_int(r[0][0]), _int(r[0][1])) if r else (None, None)
        except Exception:
            pass
        return dict(columns=columns, indexes=indexes, pk=pk, ddl=ddl, rows=rows, size=size)

    # ---------- F5: таблица -> CSV ----------
    def export_csv(self, ui, db, table, dst_fs, dst, page=5000, total=None):
        """Выгрузить таблицу в CSV на любую файловую FS (локально или по SFTP).
        Порциями: если первичный ключ из одной колонки — по ключу (WHERE id > последний), это
        быстро на любой глубине; иначе — OFFSET. Пишем в *.tclinux-part и только в конце
        переименовываем: отмена/ошибка не оставляют полуфайл под настоящим именем."""
        s = self.session(db)
        pk = self.describe(db, table)["pk"]
        q = lambda c: quote_ident(self.conf.kind, c)
        ref = self.ref(db, table)
        key = pk[0] if len(pk) == 1 else None
        part = dst + ".tclinux-part"
        if dst_fs.lexists(part):
            dst_fs.remove(part)
        done, header = 0, False
        ui.begin(f"Выгрузка {table} в CSV", total or 0)
        fo = dst_fs.open_write(part)
        try:
            with fo:
                last, offset = None, 0
                while True:
                    if key:
                        where = f" WHERE {q(key)} > %s" if last is not None else ""
                        cols, rows = s.query(f"SELECT * FROM {ref}{where} ORDER BY {q(key)} LIMIT {int(page)}",
                                             (last,) if last is not None else None)
                    else:
                        order = (" ORDER BY " + ", ".join(q(c) for c in pk)) if pk else ""
                        cols, rows = s.query(f"SELECT * FROM {ref}{order} LIMIT {int(page)} OFFSET {int(offset)}")
                    buf = io.StringIO()
                    w = csv.writer(buf)
                    if not header:
                        w.writerow(cols)
                        header = True
                    for r in rows:
                        w.writerow([csv_value(v) for v in r])
                    fo.write(buf.getvalue().encode("utf-8"))
                    done += len(rows)
                    ui.progress(f"{table}: {done:,} строк".replace(",", " "), done, max(total or 0, done))
                    if len(rows) < page:
                        break
                    if key:
                        last = rows[-1][cols.index(key)]
                    else:
                        offset += page
            dst_fs.replace(part, dst)
        except BaseException:
            try:
                dst_fs.remove(part)
            except Exception:
                pass
            raise
        finally:
            ui.end()
        return done


class FileDbFS(DbFS):
    """[API 8] Файл базы (SQLite…) как панель базы: dbf:<адрес файла>#/main/<таблица>/<поле>.

    Драйвер — от плагина (api.database), сеанс — dbdrv.FileSession. База в файле одна — «main»;
    панель открывается сразу в ней, «..» оттуда — назад к файлу (как из корня архива).
    copy_only — открыта временная копия (с сервера, из архива) или файл без прав на запись:
    разрешить запись в таблицу нельзя."""
    file_db = True
    MAIN = "main"

    def __init__(self, fmt, local, outer_fs, outer_path, writable):
        from dbconf import DbConn
        self.fmt, self.local_path = fmt, local
        self.writable_file = bool(writable)
        name = posixpath.basename(outer_path) or "db"
        conf = DbConn(name=name, kind="sqlite", database=self.MAIN)
        super().__init__(conf, self._open)
        self.outer_fs, self.outer_path = outer_fs, outer_path
        self.prefix = "dbf:" + outer_fs.uri(outer_path) + "#"
        self.alias = name
        self.title = fmt.title
        self.home = "/" + self.MAIN
        self.local_copy = None              # временная копия (с сервера / из архива) — удалить при закрытии
        self.closed = False

    @property
    def copy_only(self):
        return not self.writable_file

    def _open(self, _key):
        """opener DbFS: открыть сеанс заново (например, после ReadOnlyLost). Файл локальный — быстро."""
        from dbdrv import FileSession
        db = self.fmt.open(self.local_path, self.writable_file)
        dialect = getattr(db, "dialect", "")
        if dialect != self.conf.kind:
            try:
                db.close()
            except Exception:
                pass
            raise ValueError(f"драйвер вернул диалект SQL «{dialect}», программа знает только «{self.conf.kind}»")
        return FileSession(self.conf, db)

    def attach(self, session):
        """Сеанс, открытый заранее (в рабочем потоке при монтировании)."""
        self.sessions[None] = session

    def _key(self, db):
        return None

    def isdir(self, path):
        p = _parts(path)
        return len(p) <= 2 and (not p or p[0] == self.MAIN)

    def lexists(self, path):
        p = _parts(path)
        return len(p) <= 3 and (not p or p[0] == self.MAIN)

    def _list_dbs(self):
        s = self.session()
        info = s.call(lambda d: d.summary())
        return [DbEntry(self.MAIN, "/" + self.MAIN, True, kind=str(info.get("encoding") or ""),
                        rows=_int(info.get("tables")), size=_int(info.get("size")), comment=self.title)]

    def _list_tables(self, db):
        if db != self.MAIN:
            raise FileNotFoundError(2, "в файле одна база — main", self.uri("/" + db))
        s = self.session()
        res = []
        for t in s.call(lambda d: d.tables()):
            name = str(t["name"])
            if not name or "/" in name:            # имя со «/» не уложить в путь панели
                continue
            e = DbEntry(name, f"/{db}/{name}", True, kind=str(t.get("kind") or "table"),
                        rows=_int(t.get("rows")), size=_int(t.get("size")), comment=str(t.get("comment") or ""),
                        exact=bool(t.get("exact")), system=bool(t.get("system")))
            e.writable = f"{db}.{name}" in self.writable
            res.append(e)
        return res

    def describe(self, db, table):
        if db != self.MAIN:
            raise FileNotFoundError(2, "в файле одна база — main", self.uri("/" + db))
        info = self.session().call(lambda d: d.describe(table))
        info.setdefault("rows", None)
        info.setdefault("size", None)
        info.setdefault("ddl", None)
        return info

    def ref(self, db, table):
        return table_ref(self.conf.kind, table)

    def close(self):
        super().close()
        self.closed = True


def csv_value(v):
    if v is None:
        return ""
    if isinstance(v, (bytes, bytearray, memoryview)):
        return "0x" + bytes(v).hex()
    if isinstance(v, (datetime.datetime, datetime.date, datetime.time)):
        return v.isoformat(" ") if isinstance(v, datetime.datetime) else v.isoformat()
    if isinstance(v, bool):
        return "1" if v else "0"
    return str(v)


def _int(v):
    try:
        return None if v is None else int(v)
    except (TypeError, ValueError):
        return None


def build_row_update(dialect, ref, types, pk, cols, row, changes):
    """UPDATE одной строки для окна правки -> (sql, args).
    WHERE: первичный ключ И старые значения изменённых полей (NULL-безопасное сравнение) —
    если строку уже изменил кто-то другой, обновится 0 строк. Значения — только параметрами;
    имена — через quote_ident; типы для CAST (PostgreSQL) — из каталога базы."""
    if not pk:
        raise ValueError("нет первичного ключа")
    if not changes:
        raise ValueError("нет изменений")
    q = lambda c: quote_ident(dialect, c)
    pg = dialect == "postgres"
    unknown = [c for c in list(changes) + list(pk) if c not in cols]
    if unknown:
        raise ValueError(f"нет колонок в результате: {', '.join(unknown)}")
    sets, args = [], []
    for col, new in changes.items():
        if new is None:
            sets.append(f"{q(col)} = NULL")
        else:
            sets.append(f"{q(col)} = CAST(%s AS {types[col]})" if pg and col in types else f"{q(col)} = %s")
            args.append(new)
    where, wargs = [], []
    for c in pk:
        where.append(f"{q(c)} = %s")
        wargs.append(row[cols.index(c)])
    for col in changes:
        ov = row[cols.index(col)]
        if pg and (isinstance(ov, (dict, list)) or "json" in types.get(col, "")):
            continue                                  # json в PostgreSQL на равенство не сравнить
        where.append(f"{q(col)} IS NOT DISTINCT FROM %s" if pg else
                     f"{q(col)} IS %s" if dialect == "sqlite" else f"{q(col)} <=> %s")
        wargs.append(ov)
    return f"UPDATE {ref} SET {', '.join(sets)} WHERE {' AND '.join(where)}", tuple(args + wargs)
