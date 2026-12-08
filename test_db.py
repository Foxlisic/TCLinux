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
        elif sql.startswith("SET SESSION MAX_EXECUTION_TIME") and c.mariadb: raise Exception("unknown var")
        elif sql.startswith("SET SESSION"): pass
        elif sql == "SELECT @@SESSION.transaction_read_only":
            if c.old: raise Exception("Unknown system variable")
            s.res = [(c.ro,)]
        elif sql == "SELECT @@SESSION.tx_read_only": s.res = [(c.ro,)]
        elif sql == "SELECT VERSION()": s.res = [("8.0.36",)]
        elif sql == "SHOW GRANTS": s.res = [(g,) for g in c.grants]
        elif sql == "SHOW transaction_read_only": s.res = [("on" if c.ro else "off",)]
        elif sql == "SHOW server_version": s.res = [("16.2",)]
        elif "rolsuper" in sql: s.res = [(False,)]
        elif "role_table_grants" in sql: s.res = [(False,)]
        else: raise Exception("unexpected " + sql)
        if s.res is not None: s.description = [("x",)]
    def fetchone(s): r = s.res; s.res = None; return r[0]
    def fetchall(s): r = s.res; s.res = None; return r
    def close(s): pass
class FakeConn:
    def __init__(s, **kw): s.kw = kw; s.log = []; s.ro = 0; s.closed = False; s.ignore_ro = False; s.old = False; s.mariadb = False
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
try: dbdrv.open_session(my, "pw", "h", 1); assert 0
except dbdrv.DriverMissing as e: assert "pip install pymysql" in str(e)
print("db ok")
