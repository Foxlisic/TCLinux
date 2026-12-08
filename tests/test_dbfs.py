"""DbFS: что панель покажет по метаданным MySQL/PostgreSQL; записи нет вообще."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from dbconf import DbConn
from dbfs import DbFS
import fileops as fo

class FakeSession:
    def __init__(s, kind, db=None): s.kind, s.db, s.log, s.closed = kind, db, [], False
    def query(s, sql, args=None):
        s.log.append((sql, args))
        if "SCHEMATA" in sql:
            rows = [("app", "utf8mb4", 2, 5_000_000), ("empty", "utf8mb4", 0, None), ("mysql", "utf8mb4", 30, 1000)]
            if args: rows = [r for r in rows if r[0] == args[0]]
            return [], rows
        if "information_schema.TABLES" in sql:
            assert args == ("app",)                       # имя базы — параметром, а не в строку SQL
            return [], [("users", "BASE TABLE", "InnoDB", 12_400_000, 3_000_000_000, "пользователи", 1700000000),
                        ("cfg", "BASE TABLE", "MyISAM", 42, 16384, "", None),
                        ("v_active", "VIEW", None, None, None, "", None)]
        if "pg_database" in sql:
            return [], [("shop", "UTF8", 10_000_000, "магазин"), ("secret", "UTF8", None, "")]
        if "pg_class" in sql:
            return [], [("public", "orders", "r", 5_000_000, 900_000_000, "заказы"),
                        ("audit", "log", "r", -1, 8192, ""), ("public", "v1", "v", 0, 0, "")]
        raise AssertionError(sql)
    def close(s): s.closed = True

# ---------- MySQL ----------
opened = []
def opener(db): opened.append(db); return FakeSession("mysql", db)
fs = DbFS(DbConn(name="prod", user="ro"), opener)
assert fs.uri("/app") == "db://prod/app" and fs.uri("/") == "db://prod/"
assert fs.isdir("/") and fs.isdir("/app") and fs.isdir("/app/users") and not fs.isdir("/app/users/id")
assert fs.existing_dir("/app/users") == "/app/users" and fs.existing_dir("/") == "/"
assert fs.ensure("/") and fs.ensure("/app") and opened == [None]   # у MySQL один сеанс на всё
dbs = {e.name: e for e in fs.listdir("/")}
assert dbs["app"].is_dir and dbs["app"].rows == 2 and dbs["app"].size == 5_000_000 and not dbs["app"].system
assert dbs["mysql"].system and dbs["empty"].size is None
t = {e.name: e for e in fs.listdir("/app")}
assert t["users"].rows == 12_400_000 and not t["users"].exact and t["users"].kind == "InnoDB" and t["users"].comment == "пользователи"
assert t["cfg"].exact and t["v_active"].kind == "view" and t["v_active"].rows is None
assert t["users"].path == "/app/users" and t["users"].is_dir and t["users"].mtime == 1700000000   # в таблицу «заходим»
assert not any(e.writable for e in t.values())                     # по умолчанию писать нельзя никуда
fs.writable.add("app.cfg")
assert {e.name for e in fs.listdir("/app") if e.writable} == {"cfg"}
try: fs.listdir("/app/users/id"); assert 0
except NotADirectoryError: pass
# подключение к одной базе: в списке только она
fs1 = DbFS(DbConn(name="one", user="ro", database="app"), opener); fs1.ensure("/")
assert [e.name for e in fs1.listdir("/")] == ["app"]
# записи нет вообще: fileops упадёт, а не изменит данные
for op in (lambda: fs.remove("/app/users"), lambda: fs.mkdir("/x"), lambda: fs.open_write("/app/t"),
           lambda: fs.rename("/a", "/b")):
    try: op(); assert 0
    except NotImplementedError: pass
try:                                                              # F5/F6 внутри базы — падение, а не запись
    fo.Transfer(fo.NullUI(), True, fs, fs).run([("/app/users", "/app/users2")]); assert 0
except NotImplementedError:
    pass
assert not any("RENAME" in q.upper() or "DROP" in q.upper() for q, _ in fs.sessions[None].log)
# закрытие
s0 = fs.sessions[None]; fs.close(); assert s0.closed and not fs.sessions

# ---------- PostgreSQL: сеанс на каждую базу ----------
opened = []
pg = DbFS(DbConn(name="pg", kind="postgres", user="ro", port=5432), lambda db: (opened.append(db), FakeSession("pg", db))[1])
assert pg.ensure("/") and opened == ["postgres"]
assert [e.name for e in pg.listdir("/")] == ["shop", "secret"]
assert pg.listdir("/")[1].size is None                            # нет права CONNECT — размера нет, но не падаем
assert pg.ensure("/shop") and opened == ["postgres", "shop"]
t = {e.name: e for e in pg.listdir("/shop")}
assert t["orders"].rows == 5_000_000 and t["audit.log"].rows is None and t["v1"].kind == "view"
# отменил ввод пароля — сеанса нет, панель просто не перейдёт
pg2 = DbFS(DbConn(name="pg2", kind="postgres", user="ro"), lambda db: None)
assert pg2.ensure("/shop") is False
try: pg2.listdir("/shop"); assert 0
except ConnectionError: pass
# ---------- F1: схема ----------
import csv, tempfile
from vfs import LOCAL
class SchemaSession(FakeSession):
    def __init__(s, kind, rows_n=0, pk="id"):
        super().__init__(kind); s.n = rows_n; s.pk = pk
    def query(s, sql, args=None):
        s.log.append((sql, args))
        if "TABLE_ROWS, DATA_LENGTH + INDEX_LENGTH" in sql:
            return [], [(5_000_000, 2_000_000_000)]
        if "reltuples::bigint, pg_total_relation_size" in sql:
            return [], [(42, 8192)]
        if "information_schema.COLUMNS" in sql:
            return [], [("id", "int(11)", "NO", None, "PRI", "auto_increment", ""),
                        ("name", "varchar(64)", "YES", None, "", "", "имя"), ("data", "blob", "YES", None, "", "", "")]
        if "information_schema.STATISTICS" in sql:
            pkrows = [("PRIMARY", 0, s.pk, "BTREE", None)] if s.pk else []
            return [], pkrows + [("ix_name", 1, "name", "BTREE", 10)]
        if sql.startswith("SHOW CREATE TABLE"):
            assert sql == "SHOW CREATE TABLE `app`.`users`"
            return [], [("users", "CREATE TABLE `users` (...)")]
        if "pg_attribute a LEFT JOIN" in sql:
            assert args == ('"audit"."log"',)
            return [], [("id", "bigint", False, "nextval('log_id_seq'::regclass)", ""), ("msg", "text", True, None, "текст")]
        if "pg_index ix" in sql:
            return [], [("log_pkey", True, True, "btree", "CREATE UNIQUE INDEX log_pkey ON audit.log USING btree (id)", ["id"], "log_pkey")]
        if sql.startswith("SELECT * FROM"):                       # выгрузка: «таблица» из s.n строк
            ids = list(range(1, s.n + 1))
            if "WHERE `id` > %s" in sql: ids = [i for i in ids if i > args[0]]
            lim = int(sql.split("LIMIT ")[1].split()[0]); off = int(sql.split("OFFSET ")[1]) if "OFFSET" in sql else 0
            ids = ids[off:off + lim]
            return ["id", "name", "data"], [(i, f"n,{i}" if i % 2 else None, b"\x01\xff") for i in ids]
        return super().query(sql, args)

fs = DbFS(DbConn(name="prod", user="ro"), lambda db: SchemaSession("mysql", 12_345))
fs.ensure("/app")
info = fs.describe("app", "users")
assert [c["name"] for c in info["columns"]] == ["id", "name", "data"] and info["columns"][1]["null"]
assert info["pk"] == ["id"] and info["indexes"][0]["primary"] and info["indexes"][1]["columns"] == ["name(10)"]
assert info["indexes"][1]["unique"] is False and info["ddl"].startswith("CREATE TABLE")
assert all(a == ("app", "users") for q, a in fs.sessions[None].log if "information_schema" in q)   # параметрами
pg = DbFS(DbConn(name="pg", kind="postgres", user="ro"), lambda db: SchemaSession("pg"))
pg.ensure("/shop")
info = pg.describe("shop", "audit.log")
assert info["pk"] == ["id"] and info["columns"][0]["key"] == "PRI" and info["columns"][1]["null"]
assert "CREATE UNIQUE INDEX" in info["ddl"] and info["indexes"][0]["constraint"] == "log_pkey"
assert (info["rows"], info["size"]) == (42, 8192)
assert (fs.describe("app", "users")["rows"], fs.describe("app", "users")["size"]) == (5_000_000, 2_000_000_000)
# уровень «структура таблицы»: таблица — каталог, поля — записи с типом/размером/NULL/ключом
assert fs.isdir("/app/users") and not fs.isdir("/app/users/id") and fs.lexists("/app/users/id")
assert fs.existing_dir("/app/users/id") == "/app/users"
cols = {e.name: e for e in fs.listdir("/app/users")}
assert cols["id"].keys == "PRI" and cols["id"].kind == "int" and cols["id"].length == "11" and not cols["id"].nullable
assert cols["name"].keys == "IDX" and cols["name"].length == "64" and cols["name"].nullable and cols["name"].comment == "имя"
assert cols["data"].keys == "" and cols["data"].path == "/app/users/data"

# ---------- F5: CSV ----------
class UI:
    def __init__(s, stop_at=None): s.stop_at, s.last = stop_at, None
    def begin(s, *a): pass
    def end(s): pass
    def progress(s, label, done, total):
        s.last = (done, total)
        if s.stop_at and done >= s.stop_at: raise fo.Cancelled
with tempfile.TemporaryDirectory() as d:
    out = f"{d}/users.csv"
    ui = UI()
    n = fs.export_csv(ui, "app", "users", LOCAL, out, page=5000, total=12_000)
    rows = list(csv.reader(open(out, encoding="utf-8")))
    assert n == 12_345 and len(rows) == 12_346 and rows[0] == ["id", "name", "data"]
    assert rows[1] == ["1", "n,1", "0x01ff"] and rows[2] == ["2", "", "0x01ff"]           # запятая в значении, NULL — пусто
    assert [r[0] for r in rows[1:]] == [str(i) for i in range(1, 12_346)]               # без дублей и пропусков
    keyset = [q for q, a in fs.sessions[None].log if q.startswith("SELECT * FROM")]
    assert "OFFSET" not in " ".join(keyset) and any("WHERE `id` > %s" in q for q in keyset)   # по ключу, а не OFFSET
    assert ui.last == (12_345, 12_345) and not os.path.exists(out + ".tclinux-part")
    # таблица без первичного ключа — через OFFSET
    nopk = DbFS(DbConn(name="np", user="ro"), lambda db: SchemaSession("mysql", 7, pk=None)); nopk.ensure("/app")
    assert nopk.export_csv(UI(), "app", "t", LOCAL, f"{d}/t.csv", page=3) == 7
    assert len(open(f"{d}/t.csv").read().splitlines()) == 8
    # отмена посреди — ни полуфайла, ни «настоящего» файла
    try: fs.export_csv(UI(stop_at=5000), "app", "users", LOCAL, f"{d}/x.csv", page=5000); assert 0
    except fo.Cancelled: pass
    assert sorted(os.listdir(d)) == ["t.csv", "users.csv"]
    # старый файл при отмене перезаписи остаётся целым
    try: fs.export_csv(UI(stop_at=1), "app", "users", LOCAL, out, page=5000); assert 0
    except fo.Cancelled: pass
    assert len(open(out).read().splitlines()) == 12_346
# ---------- правка строки: UPDATE ровно той строки, что видишь ----------
from dbfs import build_row_update
import datetime as dt
cols = ["id", "name", "note", "created"]
row = (5, "old", None, dt.datetime(2026, 1, 2, 3, 4, 5))
sql, args = build_row_update("mysql", "`app`.`users`", {}, ["id"], cols, row, {"name": "new", "note": "x"})
assert sql == "UPDATE `app`.`users` SET `name` = %s, `note` = %s WHERE `id` = %s AND `name` <=> %s AND `note` <=> %s"
assert args == ("new", "x", 5, "old", None)                    # старые значения — для защиты от чужой правки
sql, args = build_row_update("mysql", "`t`", {}, ["id"], cols, row, {"name": None})
assert "`name` = NULL" in sql and args == (5, "old")            # NULL — не параметром-строкой
types = {"id": "bigint", "name": "character varying(64)", "meta": "jsonb", "created": "timestamp without time zone"}
sql, args = build_row_update("postgres", '"audit"."log"', types, ["id"], cols + ["meta"], row + ({"a": 1},),
                             {"created": "2026-02-02 10:00:00", "meta": '{"a": 2}'})
assert 'CAST(%s AS timestamp without time zone)' in sql and 'CAST(%s AS jsonb)' in sql
assert '"created" IS NOT DISTINCT FROM %s' in sql and '"meta" IS NOT DISTINCT FROM' not in sql   # jsonb не сравниваем
assert args[-2:] == (5, dt.datetime(2026, 1, 2, 3, 4, 5))
sql, _ = build_row_update("mysql", "`t`", {}, ["a", "b"], ["a", "b", "c"], (1, 2, 3), {"c": "9"})
assert "WHERE `a` = %s AND `b` = %s AND `c` <=> %s" in sql      # составной ключ
for bad_args in [(["id"], cols, {}), ([], cols, {"name": "x"}), (["id"], ["name"], {"name": "x"}),
                 (["id"], cols, {"evil`col": "x"})]:
    pk_, cols_, ch_ = bad_args
    try: build_row_update("mysql", "`t`", {}, pk_, cols_, (1,) * len(cols_), ch_); assert 0, bad_args
    except ValueError: pass
sql, _ = build_row_update("mysql", "`t`", {}, ["id"], ["id", "we`ird"], (1, "a"), {"we`ird": "b"})
assert "`we``ird` = %s" in sql                                  # имя колонки экранировано
print("dbfs ok")
