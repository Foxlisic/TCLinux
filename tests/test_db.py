"""Шаг 1 баз: конфиг (без паролей на диске), туннель, принудительное «только чтение» (fail closed).
Драйверы и SSH подменены: проверяется наша логика, не pymysql/psycopg/paramiko."""
import json, os, socket, stat, sys, tempfile, threading, types
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import dbconf, dbdrv
from dbconf import DbConn
from tunnel import Tunnel

# ---------- конфиг ----------
with tempfile.TemporaryDirectory() as d:
    p = f"{d}/cfg/databases.json"
    ok = DbConn(name="prod-main", user="ro", host="127.0.0.1", port=3306, ssh="prod", save_password=True)
    assert ok.validate() == []
    assert DbConn(name="bad name/", user="u").validate()          # в адрес db://имя/ такое не пустим
    assert DbConn(name="x", user="").validate()
    sec = dbconf.Secrets(); sec.kr = None                          # без keyring
    sec.put(ok, "S3cret!")
    dbconf.save([ok, DbConn(name="pg", kind="postgres", port=5432, user="u")], p)
    raw = open(p).read()
    assert "S3cret" not in raw and "password\"" not in raw.replace("save_password", "")   # пароля на диске нет
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(os.path.dirname(p)).st_mode) == 0o700
    got = dbconf.load(p)
    assert [c.name for c in got] == ["prod-main", "pg"] and got[0].id == ok.id and got[0].ssh == "prod"
    # битые записи и дубли имён пропускаются
    json.dump([{"name": "a", "user": "u"}, {"name": "a", "user": "v"}, {"name": "", "user": "u"},
               {"name": "b", "user": "u", "port": "x"}, "junk", {"name": "c", "user": "u", "evil": 1}], open(p, "w"))
    assert [c.name for c in dbconf.load(p)] == ["a", "c"]
    assert dbconf.load(f"{d}/nope.json") == []
    # пароль — только в памяти, без keyring «запомнить» не пишет никуда
    assert sec.get(ok) == "S3cret!"
    sec2 = dbconf.Secrets(); sec2.kr = None
    assert sec2.get(ok) is None
    assert "prod" in ok.where() and "ssh" in ok.where()

# ---------- туннель ----------
echo = socket.socket(); echo.bind(("127.0.0.1", 0)); echo.listen(4)
def serve():
    while True:
        try: c, _ = echo.accept()
        except OSError: return
        def h(c=c):
            while (b := c.recv(4096)): c.sendall(b.upper())
            c.close()
        threading.Thread(target=h, daemon=True).start()
threading.Thread(target=serve, daemon=True).start()

class FakeTransport:
    """Как paramiko.Transport: open_channel(direct-tcpip, (host, port), origin) -> «канал».
    Каналом служит настоящий сокет к эхо-серверу — select/recv/sendall у него такие же."""
    def __init__(s): s.calls = []; s.refuse = False
    def is_active(s): return True
    def open_channel(s, kind, dest, origin):
        s.calls.append((kind, dest)); assert kind == "direct-tcpip"
        if s.refuse: return None
        return socket.create_connection(("127.0.0.1", echo.getsockname()[1]))

tr = FakeTransport()
t = Tunnel(tr, "10.0.0.5", 3306)
assert t.sock.getsockname()[0] == "127.0.0.1"                    # только локально
c = socket.create_connection(("127.0.0.1", t.port)); c.sendall(b"select 1"); 
assert c.recv(100) == b"SELECT 1"
assert tr.calls == [("direct-tcpip", ("10.0.0.5", 3306))]        # на сервере стучимся туда, куда сказано
big = os.urandom(300_000).hex().encode()                         # 600 КБ туда и обратно
c.sendall(big); back = b""
while len(back) < len(big): back += c.recv(65536)
assert back == big.upper(); c.close()
tr.refuse = True
c2 = socket.create_connection(("127.0.0.1", t.port)); c2.settimeout(3)
assert c2.recv(10) == b"" and t.last_error                       # отказ сервера — соединение закрыто, причина запомнена
t.close()
try:
    socket.create_connection(("127.0.0.1", t.port), timeout=1); assert 0, "порт должен закрыться"
except OSError: pass

# ---------- «только чтение»: fail closed ----------
class FakeCur:
    def __init__(s, conn): s.c = conn; s.res = None; s.description = None
    def execute(s, sql, args=None):
        c = s.c; c.log.append(sql); s.description = None
        if sql == "SET SESSION TRANSACTION READ ONLY":
            if not c.ignore_ro: c.ro = 1
        elif sql in ("SET SESSION lock_wait_timeout = 10", "SET lock_timeout = '5s'", "BEGIN"): c.ddl.append(sql)
        elif sql.startswith("SET SESSION MAX_EXECUTION_TIME") and c.mariadb: raise Exception("unknown var")
        elif sql.startswith("SET SESSION"): pass
        elif sql == "SELECT @@SESSION.transaction_read_only":
            if c.old: raise Exception("Unknown system variable")
            s.res = [(c.ro,)]
        elif sql == "SELECT @@SESSION.tx_read_only": s.res = [(c.ro,)]
        elif sql == "SELECT VERSION()": s.res = [("8.0.36",)]
        elif sql == "SELECT CONNECTION_ID()": s.res = [(777,)]
        elif sql.startswith("USE "): c.db = sql[4:]
        elif sql.startswith("KILL QUERY"): c.killed = sql
        elif sql in ("START TRANSACTION READ WRITE", "BEGIN READ WRITE"): c.tx = "open"
        elif sql == "COMMIT": c.tx = "commit"
        elif sql == "ROLLBACK": c.tx = "rollback"
        elif sql.startswith(("ALTER ", "CREATE ", "DROP ")):
            if "FAILDDL" in sql: raise Exception("Lock wait timeout exceeded")
            c.ddl.append(sql)
        elif sql.startswith("WRITESQL"):
            if "fail" in sql: raise Exception("deadlock")
            s.rowcount = 0 if "none" in sql else 7
        elif sql == "SHOW default_transaction_read_only": s.res = [("on" if c.ro else "off",)]
        elif sql.startswith("USERSQL"):                     # «пользовательский» запрос теста
            if "drop-ro" in sql: c.ro = 0                    # имитация обхода защиты на сервере
            s.res = [(1, "a"), (2, "b"), (3, "c")]
        elif sql == "SHOW GRANTS": s.res = [(g,) for g in c.grants]
        elif sql == "SHOW transaction_read_only": s.res = [("on" if c.ro else "off",)]
        elif sql == "SHOW server_version": s.res = [("16.2",)]
        elif "rolsuper" in sql: s.res = [(False,)]
        elif "role_table_grants" in sql: s.res = [(False,)]
        else: raise Exception("unexpected " + sql)
        if s.res is not None: s.description = [("x",)]
    rowcount = -1
    def fetchone(s): r = s.res; s.res = None; return r[0]
    def fetchmany(s, n): r = s.res[:n]; s.res = None; return r
    def fetchall(s): r = s.res; s.res = None; return r
    def close(s): pass
class FakeConn:
    def __init__(s, **kw): s.kw = kw; s.log = []; s.ro = 0; s.closed = False; s.ignore_ro = False; s.old = False; s.mariadb = False; s.ddl = []
    def cursor(s): return FakeCur(s)
    def close(s): s.closed = True
def driver(**flags):
    made = []
    def connect(**kw):
        c = FakeConn(**kw); c.__dict__.update({k: v for k, v in flags.items() if k != "grants"}); c.grants = flags.get("grants", ["GRANT SELECT ON `app`.* TO `ro`@`%`"])
        if "options" in kw and "default_transaction_read_only=on" in kw["options"]: c.ro = 0 if flags.get("ignore_ro") else 1
        made.append(c); return c
    return types.SimpleNamespace(connect=connect), made

my = DbConn(name="m", user="ro", database="app")
mod, made = driver()
s = dbdrv.open_session(my, "pw", "127.0.0.1", 40001, drivers={"mysql": mod})
kw = made[0].kw
assert kw["client_flag"] == 0 and kw["autocommit"] is True and kw["port"] == 40001 and kw["database"] == "app"
assert made[0].log[0] == "SET SESSION TRANSACTION READ ONLY"     # первым делом
assert s.version == "MySQL 8.0.36" and s.can_write is False and not made[0].closed
assert s.writable == set()                                         # запись нигде не разрешена
# сервер «проглотил» SET, но режим не включил — сеанса нет, соединение закрыто
mod, made = driver(ignore_ro=True)
try: dbdrv.open_session(my, "pw", "h", 1, drivers={"mysql": mod}); assert 0
except dbdrv.ReadOnlyNotConfirmed: pass
assert made[0].closed
# старый MySQL/MariaDB: tx_read_only вместо transaction_read_only; MariaDB-тайм-аут
mod, made = driver(old=True, mariadb=True)
s = dbdrv.open_session(my, "pw", "h", 1, drivers={"mysql": mod})
assert "SELECT @@SESSION.tx_read_only" in made[0].log and any("max_statement_time" in q for q in made[0].log)
# права на запись видны в отчёте
for grants, expect in [(["GRANT USAGE ON *.* TO x"], False), (["GRANT SELECT, INSERT ON `app`.* TO x"], True),
                       (["GRANT ALL PRIVILEGES ON *.* TO x"], True), (["GRANT SELECT (id, name) ON `app`.`t` TO x"], False)]:
    mod, made = driver(grants=grants)
    assert dbdrv.open_session(my, "pw", "h", 1, drivers={"mysql": mod}).can_write is expect, grants
# PostgreSQL: режим в параметрах подключения + проверка
pg = DbConn(name="p", kind="postgres", user="ro", port=5432)
mod, made = driver()
s = dbdrv.open_session(pg, "pw", "h", 5432, drivers={"postgres": mod})
assert "default_transaction_read_only=on" in made[0].kw["options"] and "statement_timeout" in made[0].kw["options"]
assert made[0].kw["dbname"] == "postgres" and s.version == "PostgreSQL 16.2" and s.can_write is False
mod, made = driver(ignore_ro=True)
try: dbdrv.open_session(pg, "pw", "h", 1, drivers={"postgres": mod}); assert 0
except dbdrv.ReadOnlyNotConfirmed: pass
assert made[0].closed
# нет драйвера — понятная ошибка с подсказкой
# None в sys.modules = «модуля нет» для import, даже если pymysql на машине стоит
# (иначе тест полез бы на настоящий сервер «h»)
_saved = sys.modules.get("pymysql", ...)
sys.modules["pymysql"] = None
try:
    try: dbdrv.open_session(my, "pw", "h", 1); assert 0
    except dbdrv.DriverMissing as e: assert "pip install pymysql" in str(e)
finally:
    if _saved is ...: del sys.modules["pymysql"]
    else: sys.modules["pymysql"] = _saved
# ---------- запрос из консоли: USE, проверка режима после, отмена ----------
mod, made = driver()
s = dbdrv.open_session(my, "pw", "h", 1, drivers={"mysql": mod})
cols, rows, _ = s.run_user("USERSQL select", use_db="ap`p", max_rows=2)
assert rows == [(1, "a"), (2, "b")] and made[0].db == "`ap``p`"              # имя базы экранировано
assert made[0].log[-1] == "SELECT @@SESSION.transaction_read_only"         # после запроса — проверка режима
try:
    s.run_user("USERSQL drop-ro"); assert 0
except dbdrv.ReadOnlyLost:
    pass
assert made[0].closed and s.closed                                          # режим пропал — сеанс закрыт
try:
    s.run_user("USERSQL again"); assert 0
except dbdrv.DbError:
    pass
s = dbdrv.open_session(my, "pw", "h", 1, drivers={"mysql": mod})
s.cancel()                                                                  # отмена: отдельное соединение, KILL QUERY своего id
k = made[-1]
assert k.log == ["SET SESSION TRANSACTION READ ONLY", "KILL QUERY 777"] and k.closed and not made[-2].closed
# PostgreSQL: после запроса проверяется default_transaction_read_only (его снял бы set_config)
mod, made = driver()
s = dbdrv.open_session(pg, "pw", "h", 1, drivers={"postgres": mod})
assert s.ro_check == ("SHOW default_transaction_read_only", "on")
s.run_user("USERSQL x")
try:
    s.run_user("USERSQL drop-ro"); assert 0
except dbdrv.ReadOnlyLost:
    pass
# ---------- запись: транзакция, решение пользователя, откат при любой беде ----------
mod, made = driver()
s = dbdrv.open_session(my, "pw", "h", 1, drivers={"mysql": mod}); c = made[0]
asked = []
n, ok = s.run_write("WRITESQL upd", "app", lambda k: (asked.append(k), True)[1])
assert (n, ok) == (7, True) and asked == [7] and c.tx == "commit"
i = c.log.index("WRITESQL upd")
assert c.log[i-2:i] == ["USE `app`", "START TRANSACTION READ WRITE"] and c.log[-1] == "SELECT @@SESSION.transaction_read_only"
n, ok = s.run_write("WRITESQL upd", "app", lambda k: False)           # «откатить»
assert ok is False and c.tx == "rollback"
asked.clear()
n, ok = s.run_write("WRITESQL none", "app", lambda k: (asked.append(k), True)[1])
assert n == 0 and not ok and not asked and c.tx == "rollback"          # 0 строк — не спрашиваем, откат
def boom(k): raise RuntimeError("dialog died")
try: s.run_write("WRITESQL upd", "app", boom); assert 0
except RuntimeError: pass
assert c.tx == "rollback"                                              # исключение в решении — откат
try: s.run_write("WRITESQL fail", "app", lambda k: True); assert 0
except Exception as e: assert "deadlock" in str(e)
assert c.tx == "rollback"
s2 = dbdrv.open_session(pg, "pw", "h", 1, drivers={"postgres": driver()[0]})
# ---------- изменение структуры: отдельное соединение, основной сеанс не трогаем ----------
mod, made = driver()
s = dbdrv.open_session(my, "pw", "h", 1, drivers={"mysql": mod}); main = made[0]
done = s.run_ddl([("ALTER TABLE `t` ADD COLUMN `a` int NULL, LOCK=NONE", False)])
rw = made[-1]
assert rw is not main and rw.closed and not main.closed                      # короткое соединение — и закрыто
assert rw.ddl == ["SET SESSION lock_wait_timeout = 10", "ALTER TABLE `t` ADD COLUMN `a` int NULL, LOCK=NONE"]
assert "SET SESSION TRANSACTION READ ONLY" not in rw.log and main.ddl == []  # DDL — не в основном сеансе
assert done == ["ALTER TABLE `t` ADD COLUMN `a` int NULL, LOCK=NONE"]
s.run_user("USERSQL x")                                                      # основной сеанс по-прежнему «только чтение»
try: s.run_ddl([("ALTER TABLE FAILDDL", False)]); assert 0
except dbdrv.DdlFailed as e: assert e.done == [] and "Lock wait" in str(e) and made[-1].closed
# PostgreSQL: транзакционные — группой в BEGIN/COMMIT, CONCURRENTLY — отдельно
mod, made = driver()
s = dbdrv.open_session(pg, "pw", "h", 1, drivers={"postgres": mod})
s.run_ddl([("ALTER TABLE t ADD COLUMN a int", True), ("ALTER TABLE t RENAME COLUMN a TO b", True),
           ("CREATE INDEX CONCURRENTLY i ON t (b)", False)])
rw = made[-1]
assert rw.ddl == ["SET lock_timeout = '5s'", "BEGIN", "ALTER TABLE t ADD COLUMN a int",
                  "ALTER TABLE t RENAME COLUMN a TO b", "CREATE INDEX CONCURRENTLY i ON t (b)"]
assert rw.tx == "commit" and "options" not in rw.kw                          # без default_transaction_read_only
try: s.run_ddl([("ALTER TABLE t ADD COLUMN c int", True), ("CREATE INDEX FAILDDL", False)]); assert 0
except dbdrv.DdlFailed as e: assert e.done == ["ALTER TABLE t ADD COLUMN c int"]   # видно, что успело выполниться
try: s.run_ddl([("ALTER TABLE t ADD COLUMN d int", True), ("ALTER TABLE FAILDDL", True)]); assert 0
except dbdrv.DdlFailed as e: assert e.done == [] and made[-1].tx == "rollback"     # транзакция откатилась целиком
print("db ok")
