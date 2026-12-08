"""Журнал изменений структуры: строгий порядок шагов и честный статус при сбое на любом шаге."""
import os, sys, types
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import ddllog
from dbddl import Plan
from dbdrv import DdlFailed

class Cur:
    def __init__(s, conn): s.c = conn; s.lastrowid = None; s._ret = None
    def execute(s, sql, args=None):
        c = s.c; c.log.append((sql, args))
        for marker in c.fail:
            if marker in sql: raise Exception(f"сбой: {marker}")
        if sql.startswith("INSERT INTO") and "tclinux_ddl_log" in sql:
            c.next_id += 1; s.lastrowid = c.next_id; s._ret = (c.next_id,); c.rows[c.next_id] = dict(status=args[6], args=args)
        elif sql.startswith("UPDATE") and "tclinux_ddl_log" in sql:
            st, err, i = args; c.rows[i].update(status=st, error=err)
        elif "INTO" in sql and "migrations" in sql: c.migrations.append(args[0])
        elif sql in ("BEGIN", "COMMIT", "ROLLBACK") or sql.startswith(("ALTER", "CREATE")): c.ddl.append(sql)
    def fetchone(s): return s._ret
class Conn:
    def __init__(s, fail=()): s.log, s.fail, s.rows, s.next_id, s.migrations, s.ddl = [], list(fail), {}, 0, [], []
    def cursor(s): return Cur(s)
class Sess:
    def __init__(s, kind, conn, tables=("migrations", "tclinux_ddl_log"), mig_cols=("id", "migration", "batch")):
        s.conf = types.SimpleNamespace(kind=kind); s.conn = conn; s.tables = tables; s.mig_cols = mig_cols; s.use = None
    def with_rw(s, fn, use_db=None): s.use = use_db; return fn(s.conn)
    def query(s, sql, args=None):
        if "information_schema.TABLES" in sql: return [], [(t,) for t in s.tables]
        if "information_schema.COLUMNS" in sql or "information_schema.columns" in sql: return [], [(c,) for c in s.mig_cols]
        if "to_regclass" in sql: return [], [("migrations" in s.tables, "tclinux_ddl_log" in s.tables)]
        raise AssertionError(sql)

plan = Plan([("ALTER TABLE `users` ADD COLUMN `a` int NULL, LOCK=NONE", False)])
class File:
    def __init__(s, fail=False): s.written = s.removed = False; s.fail = fail
    def write(s):
        if s.fail: raise OSError("нет прав на каталог")
        s.written = True
    def remove(s): s.removed = True
def mig(f): return {"name": "2026_12_08_000000_add_a_to_users_table", "write": f.write, "remove": f.remove}

# состояние таблиц
assert ddllog.status(Sess("mysql", Conn()), "app") == {"log": True, "migrations": "laravel"}
assert ddllog.status(Sess("mysql", Conn(), tables=()), "app") == {"log": False, "migrations": None}
assert ddllog.status(Sess("mysql", Conn(), mig_cols=("id", "version")), "app")["migrations"] == "foreign"   # не Laravel — не трогаем
assert ddllog.status(Sess("postgres", Conn(), tables=("tclinux_ddl_log",)), "app") == {"log": True, "migrations": None}

# 1. всё хорошо: журнал started -> файл -> ALTER -> migrations -> done
c = Conn(); f = File(); s = Sess("mysql", c)
log_id, warn = ddllog.apply(s, "app", "users", "add_column", plan, "Сергей", eloquent="<?php ...", migration=mig(f))
order = [sql.split()[0] + (" log" if "tclinux_ddl_log" in sql else " mig" if "migrations" in sql else "") for sql, _ in c.log]
assert order == ["INSERT log", "ALTER", "INSERT mig", "UPDATE log"] and f.written and not f.removed and warn is None
row = c.rows[log_id]
assert row["status"] == "done" and row["args"][0] == "Сергей" and row["args"][1] == "app.users" and "ALTER TABLE" in row["args"][3]
assert "CURRENT_USER()" in c.log[0][0]                                           # пользователя БД пишет сама база
assert c.migrations == ["2026_12_08_000000_add_a_to_users_table"] and s.use == "app"
assert "COALESCE(MAX(batch), 0) + 1" in c.log[2][0]                               # новый batch

# 2. журнал недоступен — ни файла, ни ALTER
c = Conn(fail=["INSERT INTO `tclinux_ddl_log`"]); f = File()
try: ddllog.apply(Sess("mysql", c), "app", "users", "add_column", plan, "Сергей", migration=mig(f)); assert 0
except ddllog.LogUnavailable as e: assert "НЕ выполнено" in str(e)
assert not f.written and c.ddl == [] and c.migrations == []
# 3. файл миграции не записался — ALTER не выполняется, журнал failed
c = Conn(); f = File(fail=True)
try: ddllog.apply(Sess("mysql", c), "app", "users", "add_column", plan, "Сергей", migration=mig(f)); assert 0
except ddllog.LogUnavailable: pass
assert c.ddl == [] and list(c.rows.values())[0]["status"] == "failed" and "файл" in list(c.rows.values())[0]["error"]
# 4. ALTER упал — файл удалён, migrations не тронута, журнал failed с текстом ошибки
c = Conn(fail=["ALTER"]); f = File()
try: ddllog.apply(Sess("mysql", c), "app", "users", "add_column", plan, "Сергей", migration=mig(f)); assert 0
except DdlFailed: pass
r = list(c.rows.values())[0]
assert f.written and f.removed and c.migrations == [] and r["status"] == "failed" and "сбой: ALTER" in r["error"]
# 5. PostgreSQL: поле добавилось, CONCURRENTLY-индекс — нет -> partial, видно что выполнено
pg_plan = Plan([('ALTER TABLE "t" ADD COLUMN "a" int', True), ('CREATE INDEX CONCURRENTLY "i" ON "t" ("a")', False)])
c = Conn(fail=["CONCURRENTLY"]); f = File()
try: ddllog.apply(Sess("postgres", c), "shop", "t", "add_column", pg_plan, "Сергей", migration=mig(f)); assert 0
except DdlFailed: pass
r = list(c.rows.values())[0]
assert r["status"] == "partial" and 'ADD COLUMN "a"' in r["error"] and f.removed and c.migrations == []
assert "RETURNING id" in c.log[0][0] and "current_user" in c.log[0][0] and '"public"."tclinux_ddl_log"' in c.log[0][0]
# 6. ALTER прошёл, а строка в migrations не вставилась — не теряем: предупреждение, журнал done
c = Conn(fail=["INTO `migrations`"]); f = File()
_id, warn = ddllog.apply(Sess("mysql", c), "app", "users", "add_column", plan, "Сергей", migration=mig(f))
assert "migrations не добавлена" in warn and c.rows[_id]["status"] == "done" and c.rows[_id]["error"] == warn
# 7. без migrations (база не Laravel) — только журнал
c = Conn(); ddllog.apply(Sess("mysql", c, tables=("tclinux_ddl_log",)), "app", "users", "add_column", plan, "Сергей")
assert [s.split()[0] for s, _ in c.log] == ["INSERT", "ALTER", "UPDATE"]
# 8. без подписи — отказ сразу
try: ddllog.apply(Sess("mysql", Conn()), "app", "users", "add_column", plan, "  "); assert 0
except ddllog.LogUnavailable as e: assert "подпись" in str(e)
# создание таблиц — тоже записывается в журнал
c = Conn(); made = ddllog.create_tables(Sess("mysql", c, tables=()), "app", {"log", "migrations"}, "Сергей")
assert made == ["create_log_table", "create_migrations_table"]
assert c.ddl[0].startswith("CREATE TABLE IF NOT EXISTS `tclinux_ddl_log`") and "`migration` varchar(255)" in c.ddl[1]
assert sorted(r["args"][2] for r in c.rows.values()) == ["create_log_table", "create_migrations_table"]
print("ddllog ok")
