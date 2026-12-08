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
assert fs.isdir("/") and fs.isdir("/app") and not fs.isdir("/app/users")
assert fs.existing_dir("/app/users") == "/app" and fs.existing_dir("/") == "/"
assert fs.ensure("/") and fs.ensure("/app") and opened == [None]   # у MySQL один сеанс на всё
dbs = {e.name: e for e in fs.listdir("/")}
assert dbs["app"].is_dir and dbs["app"].rows == 2 and dbs["app"].size == 5_000_000 and not dbs["app"].system
assert dbs["mysql"].system and dbs["empty"].size is None
t = {e.name: e for e in fs.listdir("/app")}
assert t["users"].rows == 12_400_000 and not t["users"].exact and t["users"].kind == "InnoDB" and t["users"].comment == "пользователи"
assert t["cfg"].exact and t["v_active"].kind == "view" and t["v_active"].rows is None
assert t["users"].path == "/app/users" and not t["users"].is_dir and t["users"].mtime == 1700000000
assert not any(e.writable for e in t.values())                     # по умолчанию писать нельзя никуда
fs.writable.add("app.cfg")
assert {e.name for e in fs.listdir("/app") if e.writable} == {"cfg"}
try: fs.listdir("/app/users"); assert 0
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
print("dbfs ok")
