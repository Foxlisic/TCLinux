"""Консоль SQL пропускает только чтение — в том числе против хитрых обходов."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from sqlguard import check, paged, table_ref

def ok(sql, d="mysql"):
    v = check(sql, d); assert v.ok, (sql, v.reason); return v
def bad(sql, d="mysql", why=None):
    v = check(sql, d); assert not v.ok, sql
    if why: assert why in v.reason, (sql, v.reason)

# --- чтение проходит ---
ok("SELECT * FROM users")
ok("select id, name from users where status = 'DELETE' and note = 'set; drop table x'")  # слова в строках — данные
ok("SELECT REPLACE(name, 'a', 'b'), INSERT(name, 1, 2, 'x') FROM t")                     # строковые функции MySQL
ok("SELECT `update`, `delete` FROM t")                                                    # имена в обратных кавычках
ok("SELECT 1; ")                                                                          # одна ; в конце — можно
ok("  -- комментарий\nSELECT 1 /* и ещё */")
ok("(SELECT 1) UNION (SELECT 2)")
ok("WITH x AS (SELECT 1 AS a) SELECT * FROM x")
ok("SHOW TABLES"); ok("SHOW CREATE TABLE users"); ok("DESCRIBE users"); ok("EXPLAIN SELECT * FROM t")
ok("SELECT * FROM t ORDER BY id DESC")
ok("SELECT 'it\\'s' AS s", "mysql")                                                       # экранирование в MySQL
ok("SELECT $$; DELETE FROM t$$ AS s", "postgres")                                         # $-строка PostgreSQL
ok('SELECT "update" FROM t', "postgres")
ok("SELECT a # b FROM t", "postgres")                                                     # # в PG — оператор

# --- запись и управление — нет ---
bad("UPDATE users SET a = 1", why="не разрешена")                                          # таблица не разрешена
bad("DELETE FROM users"); bad("INSERT INTO t VALUES (1)"); bad("REPLACE INTO t VALUES (1)")
bad("DROP TABLE users"); bad("TRUNCATE users"); bad("ALTER TABLE t ADD c INT"); bad("CREATE TABLE x (a int)")
bad("GRANT ALL ON *.* TO x"); bad("CALL proc()"); bad("USE other"); bad("LOCK TABLES t READ")
bad("SET SESSION TRANSACTION READ WRITE", why="только чтение")                            # снять защиту
bad("SET default_transaction_read_only = off", "postgres")
bad("BEGIN"); bad("COMMIT"); bad("DO $$ BEGIN DELETE FROM t; END $$", "postgres")
# --- обходы ---
bad("SELECT 1; DROP TABLE users", why="несколько")
bad("SELECT 1; SELECT 2", why="несколько")
bad("SELECT 1 /*!, (SELECT 1 FROM t) */", why="исполняемые")                              # MySQL выполнит содержимое
bad("SELECT * FROM t INTO OUTFILE '/tmp/x'"); bad("SELECT * INTO newtable FROM t", "postgres")
bad("SELECT * FROM t FOR UPDATE"); bad("SELECT * FROM t LOCK IN SHARE MODE")
bad("WITH d AS (DELETE FROM t RETURNING *) SELECT * FROM d", "postgres")
bad("SELECT set_config('default_transaction_read_only', 'off', false)", "postgres", why="set_config")
bad("SELECT SET_CONFIG ('x','y',false)", "postgres")                                      # пробел перед ( не спасает
bad("SELECT nextval('seq')", "postgres"); bad("SELECT pg_terminate_backend(123)", "postgres")
bad("SELECT pg_read_file('/etc/passwd')", "postgres"); bad("SELECT LOAD_FILE('/etc/passwd')")
bad("SELECT GET_LOCK('x', 10)"); bad("SELECT SLEEP(100)")
bad("EXPLAIN ANALYZE DELETE FROM t", "postgres")
bad("SHOW TABLES; DROP TABLE t", why="несколько")                                         # SHOW не повод ослаблять «;»
bad("SHOW /*! DROP TABLE t */ TABLES", why="исполняемые")
bad("SELECT 'unterminated", why="кавычка"); bad("SELECT 1 /* open", why="комментарий")
bad(""); bad("   ;  ")

# --- подгрузка порциями ---
v = ok("SELECT * FROM t -- хвостовой комментарий")
assert v.pageable and paged(v, 500, 1000).endswith("\nLIMIT 500 OFFSET 1000")
v = ok("SELECT * FROM t LIMIT 10;")
assert not v.pageable and paged(v, 500, 0) == "SELECT * FROM t LIMIT 10"                  # свой LIMIT — не трогаем
v = ok("SELECT * FROM (SELECT * FROM t LIMIT 5) x")
assert v.pageable                                                                         # LIMIT внутри подзапроса не считается
assert not ok("SHOW TABLES").pageable
# --- имена таблиц из панели ---
assert table_ref("mysql", "we`ird") == "`we``ird`"
assert table_ref("postgres", "audit.log") == '"audit"."log"' and table_ref("postgres", 'a"b') == '"a""b"'
# ---------- запись: только в разрешённую таблицу текущей базы ----------
W = {"app.users", "app.Orders", "shop.orders", "shop.audit.log"}
def wok(sql, d="mysql", db="app"):
    v = check(sql, d, W, db); assert v.ok, (sql, v.reason); assert v.write; return v
def wbad(sql, d="mysql", db="app", why=None):
    v = check(sql, d, W, db); assert not v.ok, sql
    if why: assert why in v.reason, (sql, v.reason)
v = wok("UPDATE users SET name = 'x' WHERE id = 5")
assert v.write == "UPDATE" and v.target == "app.users" and v.has_where and not v.pageable
assert not wok("UPDATE users SET a = 1").has_where                                        # без WHERE — отметим
wok("UPDATE LOW_PRIORITY IGNORE `users` SET a = 1 WHERE id = 1")
wok("update app.users u set u.a = 1 where u.id = 1")                                       # база.таблица и алиас
wok("DELETE FROM users WHERE id IN (SELECT id FROM tmp)")
wok("INSERT INTO users (a) VALUES (1) ON DUPLICATE KEY UPDATE a = VALUES(a)")
wok("INSERT users SET a = 1")                                                             # MySQL: INTO необязателен
wok("REPLACE INTO users VALUES (1)")
wok("INSERT INTO Orders VALUES (1)")                                                      # регистр имени в MySQL — как есть
wbad("INSERT INTO orders VALUES (1)", why="не разрешена")                                  # другая таблица (регистр важен)
wbad("UPDATE other SET a = 1", why="не разрешена")
wbad("UPDATE shop.users SET a = 1", why="текущую базу")                                    # чужая база
wbad("UPDATE users JOIN other ON 1 SET users.a = 1", why="нескольким")
wbad("UPDATE users, other SET users.a = 1", why="нескольким")
wbad("DELETE users FROM users JOIN other", why="DELETE FROM")
wbad("DELETE FROM users USING other WHERE 1", why="нескольким")
wbad("UPDATE users SET a = 1; DROP TABLE users", why="несколько")
wbad("UPDATE users SET a = (SELECT set_config('x','y',false))", "postgres", why="set_config")
wbad("UPDATE users SET a = 1 WHERE id = 1 /*! ; DROP TABLE x */", why="исполняемые")
wbad("INSERT INTO users SELECT * FROM t INTO OUTFILE '/tmp/x'", why="внутри INSERT")      # второй INTO / OUTFILE
wbad("INSERT INTO users SELECT * INTO @v FROM t", why="INTO внутри")
wbad("DROP TABLE users"); wbad("TRUNCATE users"); wbad("ALTER TABLE users ADD c INT")      # DDL — никогда
wbad("WITH x AS (SELECT 1) UPDATE users SET a = 1")                                       # запись только с самого начала
# PostgreSQL: схема, кавычки, регистр, ON CONFLICT
v = wok("UPDATE orders SET s = 1 WHERE id = 1", "postgres", "shop"); assert v.target == "shop.orders"
wok("UPDATE public.ORDERS SET s = 1 WHERE id = 1", "postgres", "shop")                    # без кавычек PG приводит к нижнему
wbad('UPDATE "ORDERS" SET s = 1', "postgres", "shop", why="не разрешена")                 # в кавычках — другое имя
v = wok('DELETE FROM audit."log" WHERE id = 1', "postgres", "shop"); assert v.target == "shop.audit.log"
wok("INSERT INTO orders (id) VALUES (1) ON CONFLICT (id) DO UPDATE SET s = 2", "postgres", "shop")
wok("INSERT INTO orders (id) VALUES (1) ON CONFLICT DO NOTHING RETURNING id", "postgres", "shop")
wbad("UPDATE orders SET s = nextval('seq')", "postgres", "shop", why="nextval")
# без разрешений запись не проходит вообще
assert not check("UPDATE users SET a=1 WHERE id=1", "mysql").ok
# ---------- правка строки: только «SELECT * FROM одна_таблица …» ----------
from sqlguard import single_table_select as one
assert one("SELECT * FROM users", "mysql", "app") == "users"
assert one("select * from `users` where id > 5 order by id desc limit 10;", "mysql", "app") == "users"
assert one("SELECT * FROM app.users", "mysql", "app") == "users"
assert one("SELECT * FROM other.users", "mysql", "app") is None                       # чужая база
assert one("SELECT id, name FROM users", "mysql", "app") is None                       # не «*»
assert one("SELECT * FROM users u", "mysql", "app") is None                             # алиас
assert one("SELECT * FROM users JOIN orders ON 1", "mysql", "app") is None
assert one("SELECT * FROM users, orders", "mysql", "app") is None
assert one("SELECT * FROM users UNION SELECT * FROM old_users", "mysql", "app") is None
assert one("SELECT * FROM users WHERE id IN (SELECT a FROM b, c)", "mysql", "app") == "users"   # запятая в подзапросе — можно
assert one("SELECT * FROM audit.log WHERE id = 1", "postgres") == "audit.log"
assert one('SELECT * FROM "Users"', "postgres") == "Users" and one("SELECT * FROM Users", "postgres") == "users"
print("sqlguard ok")
