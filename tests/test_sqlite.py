"""SQLite-файлы как базы (плагин sqlite, API 8): драйвер, сеанс «только чтение», панель базы, консоль SQL,
запись по Insert, «..» назад к файлу, копии с сервера/из архива — только чтение."""
import io, os, shutil, sqlite3, sys, tarfile, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "plugins", "sqlite"))

import dbdrv, sqlguard
from dbfs import FileDbFS, build_row_update
from plugin_api import DatabaseFormat, PluginAPI
from vfs import LOCAL, REGISTRY
import driver as drv

tmp = tempfile.mkdtemp()


def make_db(path):
    c = sqlite3.connect(path)
    c.executescript("""
        CREATE TABLE users(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, mail TEXT UNIQUE, note);
        CREATE INDEX idx_users_name ON users(name);
        CREATE TABLE "odd""name x"(k TEXT, v BLOB, PRIMARY KEY(k)) WITHOUT ROWID;
        CREATE TABLE nopk(a, b);
        CREATE VIEW active AS SELECT * FROM users WHERE note IS NULL;
        CREATE TRIGGER t_users AFTER DELETE ON users BEGIN SELECT 1; END;
        INSERT INTO users(name, mail, note) VALUES ('ann', 'a@x', NULL), ('bob', NULL, 'x'), ('100%', 'p@x', NULL);
        INSERT INTO "odd""name x" VALUES ('k1', x'00ff');
        INSERT INTO nopk VALUES (1, 2);
    """)
    c.close()


try:
    # ---------- драйвер ----------
    db_path = os.path.join(tmp, "app data#1?.sqlite")          # ?, # и пробел — URI не должен ломаться
    make_db(db_path)
    assert drv.probe(open(db_path, "rb").read(512)) and not drv.probe(b"\0" * 100)
    assert drv.format_to_qmark("SELECT '%s', \"%s\", [%s] FROM t WHERE a = %s AND b LIKE '%%' -- %s\n AND c = %s") == \
        "SELECT '%s', \"%s\", [%s] FROM t WHERE a = ? AND b LIKE '%%' -- %s\n AND c = ?"
    assert drv.format_to_qmark("a = %s AND b LIKE %s || '%%'") == "a = ? AND b LIKE ? || '%%'"

    db = drv.open_database(db_path, True)
    assert db.dialect == "sqlite" and db.title.startswith("SQLite") and db.is_read_only()
    cur = db.cursor()
    for bad in ("INSERT INTO users(name) VALUES ('x')", "DELETE FROM users", "DROP TABLE nopk",
                "CREATE TEMP TABLE z(a)", "ATTACH DATABASE ':memory:' AS m", "PRAGMA query_only = 0",
                "PRAGMA journal_mode = DELETE", "BEGIN", "SAVEPOINT s", "SELECT load_extension('x')",
                "VACUUM", "REINDEX", "ANALYZE"):
        try:
            cur.execute(bad)
            raise AssertionError(f"прошло: {bad}")
        except sqlite3.Error:
            pass
    assert db.is_read_only()
    # сведения: PRAGMA-функции для чтения — можно
    assert cur.execute("SELECT name FROM pragma_table_info('users')").fetchall()[0] == ("id",)
    assert cur.execute("SELECT name FROM users WHERE name = %s", ("100%",)).fetchall() == [("100%",)]

    t = {x["name"]: x for x in db.tables()}
    assert set(t) == {"users", 'odd"name x', "nopk", "active", "sqlite_sequence"}
    assert t["users"]["rows"] == 3 and t["users"]["exact"] and t["users"]["kind"] == "table"
    assert t["active"]["kind"] == "view" and t["active"]["rows"] is None
    assert t['odd"name x']["kind"].startswith("table (без rowid)") and t["sqlite_sequence"]["system"]
    sm = db.summary()
    assert sm["tables"] == 4 and sm["encoding"] == "UTF-8" and sm["size"] == os.path.getsize(db_path)

    info = db.describe("users")
    assert info["pk"] == ["id"] and info["rows"] == 3
    cols = {c["name"]: c for c in info["columns"]}
    assert cols["id"]["extra"] == "AUTOINCREMENT" and cols["name"]["null"] is False and cols["note"]["type"] == ""
    assert info["indexes"][0]["primary"] and info["indexes"][0]["type"] == "rowid"
    assert {"idx_users_name", "sqlite_autoindex_users_1"} <= {ix["name"] for ix in info["indexes"]}
    assert "CREATE TABLE users" in info["ddl"] and "CREATE INDEX idx_users_name" in info["ddl"] and "TRIGGER" in info["ddl"]
    odd = db.describe('odd"name x')
    assert odd["pk"] == ["k"] and odd["indexes"][0]["primary"] and odd["indexes"][0]["type"] == "PRIMARY KEY"
    assert db.describe("nopk")["pk"] == []
    try:
        db.describe("nope")
        raise AssertionError
    except ValueError:
        pass

    # транзакция записи: DML — да, DDL и чужие таблицы sqlite_* — нет; после — снова только чтение
    db.begin_write()
    assert not db.is_read_only()
    c2 = db.cursor().execute("UPDATE users SET note = %s WHERE id = %s", ("n", 2))
    assert c2.rowcount == 1
    for bad in ("DROP TABLE nopk", "DELETE FROM sqlite_sequence", "ATTACH ':memory:' AS m", "COMMIT"):
        try:
            db.cursor().execute(bad)
            raise AssertionError(f"прошло в записи: {bad}")
        except sqlite3.Error:
            pass
    db.commit()
    assert db.is_read_only()
    db.begin_write()
    db.cursor().execute("DELETE FROM users")
    db.rollback()
    assert db.cursor().execute("SELECT count(*), max(note) FROM users").fetchone() == (3, "n")
    db.close()

    # чужой процесс держит запись — BEGIN IMMEDIATE ждёт и отказывает, режим не ломается
    drv_busy = drv.BUSY_TIMEOUT
    drv.BUSY_TIMEOUT = 0.2
    db = drv.open_database(db_path, True)
    other = sqlite3.connect(db_path, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    try:
        db.begin_write()
        raise AssertionError("запись при чужой блокировке")
    except sqlite3.OperationalError:
        pass
    other.execute("ROLLBACK")
    other.close()
    assert db.is_read_only()
    db.close()
    drv.BUSY_TIMEOUT = drv_busy

    # TEXT не в UTF-8 (cp1251/koi8-r/cp866 из старых программ): не ошибка запроса, а угаданный текст;
    # правка строки находит её по исходным байтам и не перекодирует нетронутые поля
    legacy = os.path.join(tmp, "legacy.db")
    lc = sqlite3.connect(legacy)
    lc.execute("CREATE TABLE m(id INTEGER PRIMARY KEY, s TEXT, n TEXT)")
    phrase = "Получить список контроллеров для текущего маршрута"
    for enc in ("cp1251", "koi8_r", "cp866"):
        lc.execute("INSERT INTO m(s, n) VALUES (CAST(? AS TEXT), 'x')", (phrase.encode(enc),))
    lc.execute("INSERT INTO m(s, n) VALUES ('Обычный UTF-8', 'x')")
    lc.commit()
    lc.close()
    ldb = drv.open_database(legacy, True)
    got = ldb.cursor().execute("SELECT id, s FROM m ORDER BY id").fetchall()
    assert [r[1] for r in got[:3]] == [phrase] * 3 and [r[1].encoding for r in got[:3]] == ["cp1251", "koi8_r", "cp866"]
    assert type(got[3][1]) is str and got[3][1] == "Обычный UTF-8"
    sql, args = build_row_update("sqlite", '"m"', {}, ["id"], ["id", "s", "n"], got[0] + ("x",), {"n": "y"})
    ldb.begin_write()
    assert ldb.cursor().execute(sql, args).rowcount == 1     # WHERE "s" IS <те же байты>
    ldb.commit()
    assert ldb.cursor().execute("SELECT n FROM m WHERE id = 1").fetchone() == ("y",)
    raw = sqlite3.connect(legacy).execute("SELECT s FROM m WHERE id = 1")
    raw.connection.text_factory = bytes
    assert raw.connection.execute("SELECT s FROM m WHERE id = 1").fetchone()[0] == phrase.encode("cp1251")
    ldb.close()

    # без права записи / копия: mode=ro, begin_write отказывает
    ro = drv.open_database(db_path, False)
    try:
        ro.begin_write()
        raise AssertionError
    except drv.NotWritable:
        pass
    assert ro.cursor().execute("SELECT count(*) FROM users").fetchone() == (3,)
    ro.close()
    junk = os.path.join(tmp, "junk.db")
    open(junk, "wb").write(b"hello" * 200)
    try:
        drv.open_database(junk, True)
        raise AssertionError
    except ValueError as e:
        assert "SQLite" in str(e)
    before = set(os.listdir(tmp))

    # ---------- API 8: регистрация ----------
    api = PluginAPI("sqlite", {})
    import importlib.util
    spec = importlib.util.spec_from_file_location("tclinux_plugin_sqlite", os.path.join(ROOT, "plugins/sqlite/__init__.py"),
                                                  submodule_search_locations=[os.path.join(ROOT, "plugins/sqlite")])
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    mod.register(api)
    fmt = api.databases[0]
    assert isinstance(fmt, DatabaseFormat) and ".sqlite" in fmt.suffixes and ".db" in fmt.suffixes
    assert fmt.title == "SQLite" and fmt.probe(open(db_path, "rb").read(512))
    for bad in (dict(suffixes=[], open=lambda p, w: None), dict(suffixes=[".x"], open=None),
                dict(suffixes=[".x"], open=lambda p, w: None, probe=1)):
        try:
            api.database(**bad)
            raise AssertionError(bad)
        except (TypeError, ValueError):
            pass

    # ---------- сеанс ----------
    class Fake:
        dialect, title, writable = "sqlite", "fake", True
        def __init__(s, ro=True): s.ro = ro
        def is_read_only(s): return s.ro
        def close(s): s.closed = True
        def interrupt(s): pass
    f = Fake(ro=False)
    try:
        dbdrv.FileSession(FileDbFS(fmt, db_path, LOCAL, db_path, True).conf, f)
        raise AssertionError("сеанс без «только чтение»")
    except dbdrv.ReadOnlyNotConfirmed:
        assert f.closed

    fs = FileDbFS(fmt, db_path, LOCAL, db_path, True)
    assert fs.prefix == "dbf:" + db_path + "#" and fs.home == "/main" and fs.uri("/main/users") == fs.prefix + "/main/users"
    assert fs.ensure("/main") and not fs.copy_only
    s = fs.session()
    assert isinstance(s, dbdrv.FileSession) and s.version.startswith("SQLite")
    try:
        s.run_ddl([("DROP TABLE nopk", True)])
        raise AssertionError
    except dbdrv.DbError:
        pass
    root = fs.listdir("/")
    assert [(e.name, e.rows, e.is_dir) for e in root] == [("main", 4, True)]
    tables = {e.name: e for e in fs.listdir("/main")}
    assert tables["users"].rows == 3 and tables["users"].exact and tables["sqlite_sequence"].system
    assert fs.isdir("/main/users") and not fs.isdir("/other") and fs.lexists("/main/users/id")
    fields = fs.listdir("/main/users")
    assert [(e.name, e.keys) for e in fields][:3] == [("id", "PRI"), ("name", "IDX"), ("mail", "IDX")]
    assert fs.ref("main", 'odd"name x') == '"odd""name x"'

    cols_, rows_, _aff = s.run_user('SELECT * FROM "odd""name x"', use_db="main")
    assert cols_ == ["k", "v"] and rows_ == [("k1", b"\x00\xff")]
    # консоль: пользователь сам снимает режим — драйвер не даст, а если бы дал — сеанс закрылся бы
    try:
        s.run_user("PRAGMA query_only = 0")
        raise AssertionError
    except sqlite3.Error:
        pass
    assert not s.closed

    # запись через сеанс: подтверждение, откат, фиксация; правка строки (build_row_update)
    aff, done = s.run_write("UPDATE users SET note = 'zz'", "main", lambda k: False)
    assert (aff, done) == (3, False)
    sql, args = build_row_update("sqlite", fs.ref("main", "users"), {}, ["id"], ["id", "name", "mail", "note"],
                                 (1, "ann", "a@x", None), {"note": "hello", "mail": None})
    assert '"note" IS %s' in sql and "<=>" not in sql and "CAST" not in sql
    assert s.run_write(sql, "main", lambda k: k == 1, args=args) == (1, True)
    assert s.run_write(sql, "main", lambda k: True, args=args) == (0, False)    # строку уже изменили — 0
    assert s.query("SELECT note, mail FROM users WHERE id = %s", (1,))[1] == [("hello", None)]
    try:
        s.run_write("DROP TABLE nopk", "main", lambda k: True)
        raise AssertionError
    except sqlite3.Error:
        pass
    assert s.raw.is_read_only()

    # сеанс потерял режим — закрыт, следующий ensure() откроет новый, снова только чтение
    s.raw._writing = True
    try:
        s.run_user("SELECT 1")
        raise AssertionError
    except dbdrv.ReadOnlyLost:
        assert s.closed
    fs.drop_session()
    assert fs.ensure("/main") and fs.session() is not s and fs.session().raw.is_read_only()

    # CSV: порциями по ключу; без ключа — OFFSET
    class UI:
        def begin(s, *a): pass
        def progress(s, *a): pass
        def end(s): pass
    out = os.path.join(tmp, "users.csv")
    assert fs.export_csv(UI(), "main", "users", LOCAL, out, page=2) == 3
    text = open(out, encoding="utf-8").read().splitlines()
    assert text[0] == "id,name,mail,note" and text[1].startswith("1,ann,,hello") and len(text) == 4
    assert fs.export_csv(UI(), "main", "nopk", LOCAL, out, page=1) == 1
    fs.close()

    # копия: Insert не разрешит, run_write откажет
    cp = FileDbFS(fmt, db_path, LOCAL, db_path, False)
    assert cp.copy_only and cp.ensure("/main")
    try:
        cp.session().run_write("DELETE FROM users", "main", lambda k: True)
        raise AssertionError
    except dbdrv.DbError as e:
        assert "только для чтения" in str(e)
    cp.close()
    after = set(os.listdir(tmp)) - {"users.csv"}
    assert after == before, after - before           # ни журналов, ни новых файлов рядом

    # ---------- консоль: проверки SQL для SQLite ----------
    W = {"main.users"}
    ok = lambda q: sqlguard.check(q, "sqlite", W, "main")
    for q in ("SELECT * FROM [users]", 'SELECT "a\\" FROM users', "EXPLAIN QUERY PLAN SELECT 1",
              "WITH x AS (SELECT 1) SELECT * FROM x", "SELECT * FROM pragma_table_info('users')"):
        assert ok(q).ok, q
    for q in ("PRAGMA query_only = 0", "ATTACH 'x.db' AS x", "SELECT load_extension('x')", "SHOW TABLES",
              "SELECT 1; DELETE FROM users", "DETACH x", "INSERT INTO nopk VALUES (1, 2)",
              "DELETE FROM temp.users", "INSERT OR BOGUS INTO users VALUES (1)", "VACUUM",
              "SELECT writefile('/tmp/x', 'y')", "UPDATE users SET a = 1 WHERE id IN (SELECT 1) AND 1 = (ANALYZE)"):
        assert not ok(q).ok, q
    for q, first in (("INSERT OR REPLACE INTO users(name) VALUES ('x')", "INSERT"),
                     ("insert or ignore into Users(name) values ('x')", "INSERT"),
                     ("UPDATE OR ROLLBACK main.users SET name = 'x' WHERE id = 1", "UPDATE"),
                     ("REPLACE INTO [users](id, name) VALUES (1, 'x')", "REPLACE"),
                     ("INSERT INTO users(name) VALUES ('x') ON CONFLICT(name) DO UPDATE SET name = excluded.name",
                      "INSERT")):
        v = ok(q)
        assert v.ok and v.write == first and v.target == "main.users", (q, v.reason)
    assert sqlguard.single_table_select("SELECT * FROM [users] WHERE id = 1", "sqlite", "main") == "users"
    assert sqlguard.single_table_select("SELECT * FROM temp.users", "sqlite", "main") is None
    assert sqlguard.table_ref("sqlite", "a.b") == '"a.b"'
    # MySQL/PostgreSQL не задеты: [x] у них не имя, «"» в MySQL — строка
    assert not sqlguard.check("SELECT 'x' FROM t; DROP", "mysql").ok
    assert sqlguard.check('SELECT "a;b" FROM t', "mysql").ok
    print("sqlite core ok")

    # ---------- окно: Enter по файлу, панель, F3, Insert, «..» ----------
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox
    except ImportError:
        print("sqlite gui skip (нет PySide6)")
        sys.exit(0)
    app = QApplication.instance() or QApplication([])
    os.environ["HOME"] = os.path.join(tmp, "home")
    os.makedirs(os.environ["HOME"])
    left, right = os.path.join(tmp, "left"), os.path.join(tmp, "right")
    os.makedirs(left)
    os.makedirs(right)
    shutil.copy(db_path, os.path.join(left, "shop.db"))
    open(os.path.join(left, "Thumbs.db"), "wb").write(b"\xd0\xcf\x11\xe0 not sqlite" * 50)
    with tarfile.open(os.path.join(left, "pack.tar"), "w") as tf:
        tf.add(db_path, arcname="inner.sqlite")
    import plugins, tclinux, theme
    from settings import Settings
    theme.apply(app, "light")
    plugins.USER_DIR = os.path.join(tmp, "no-user-plugins")
    QMessageBox.warning = staticmethod(lambda *a, **k: warned.append(a[2] if len(a) > 2 else a))
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
    warned = []
    opened_ext = []
    st = Settings(os.path.join(tmp, "s.json"))
    w = tclinux.MainWindow(left, right, st)
    w.open_external = lambda fs, path: opened_ext.append(path)
    assert any(p.id == "sqlite" and p.loaded for p in w.plugins.plugins), [(p.id, p.error) for p in w.plugins.plugins]
    side = w.lside
    a = side.panels()[0]
    w.set_active(a)

    # не SQLite с расширением .db — как обычный файл
    w.open_file(a, os.path.join(left, "Thumbs.db"))
    assert opened_ext == [os.path.join(left, "Thumbs.db")] and side.bar.count() == 1

    w.open_file(a, os.path.join(left, "shop.db"))
    assert side.bar.count() == 2, warned
    p = side.stack.currentWidget()
    assert isinstance(p, tclinux.DbPanel) and p.fs.file_db and p.path == "/main"
    assert side.bar.tabText(side.index_of(p)) == "shop.db"
    names = [p.tree.topLevelItem(i).text(0) for i in range(p.tree.topLevelItemCount())]
    assert names[0] == "[..]" and "users" in names and "sqlite_sequence" not in names, names   # системные — по Ctrl+H
    dfs = p.fs
    assert REGISTRY.find(dfs.prefix) is dfs
    # тот же файл ещё раз — тот же открытый
    assert w.mount_db_file(LOCAL, os.path.join(left, "shop.db"), dfs.fmt) is dfs
    # адрес dbf: — через реестр
    assert REGISTRY.parse(dfs.uri("/main/users")) == (dfs, "/main/users")

    # Insert на таблице — запись разрешена; F3 — окно данных; правка через консоль с подтверждением
    w.set_active(p)
    for i in range(p.tree.topLevelItemCount()):
        if p.tree.topLevelItem(i).text(0) == "users":
            p.tree.setCurrentItem(p.tree.topLevelItem(i))
    p.toggle_writable()
    assert "main.users" in dfs.writable
    w.op_db_view()
    win = [x for x in app.topLevelWidgets() if isinstance(x, tclinux.DbTableWindow) and x.isVisible()][-1]
    win.run()
    assert win.model.rowCount() >= 3, win.err.text()
    win.edit.setPlainText("DELETE FROM users WHERE id = 3")
    import db_viewer
    asked = []
    db_viewer.CommitDialog.exec = lambda self: (asked.append(self), db_viewer.QDialog.Accepted)[1]
    win.run()
    assert asked and not win.err.isVisible(), win.err.text()
    chk = sqlite3.connect(os.path.join(left, "shop.db"))
    assert chk.execute("SELECT count(*) FROM users").fetchone()[0] == 2
    chk.close()
    win.edit.setPlainText("DROP TABLE users")
    win.run()
    assert "Не выполнено" in win.err.text()
    win.close()
    app.processEvents()

    # в структуру таблицы и обратно; изменение структуры для SQLite — вежливый отказ
    p.load("/main/users")
    assert p.level == 2
    import db_struct
    db_struct.add_field(w, p)
    assert "SQLite" in w.statusBar().currentMessage()
    p.go_up()
    assert p.path == "/main"

    # «..» из main — назад во вкладку с файлом, курсор на нём; файл базы закрыт
    p.go_up()
    app.processEvents()
    assert side.bar.count() == 1 and side.stack.currentWidget() is a
    assert a.tree.currentItem().text(0).startswith("shop"), a.tree.currentItem().text(0)
    from PySide6.QtCore import QTimer
    app.processEvents()
    w.gc_archives()
    assert dfs.closed and REGISTRY.find(dfs.prefix) is None

    # из архива: копия, только чтение; Insert не разрешит
    w.open_file(a, os.path.join(left, "pack.tar"))
    arc = side.stack.currentWidget()
    assert tclinux.scheme(arc.fs) == "arc", warned
    w.open_file(arc, "/inner.sqlite")
    q = side.stack.currentWidget()
    assert isinstance(q, tclinux.DbPanel) and q.fs.copy_only, warned
    cdfs = q.fs
    for i in range(q.tree.topLevelItemCount()):
        if q.tree.topLevelItem(i).text(0) == "users":
            q.tree.setCurrentItem(q.tree.topLevelItem(i))
    q.toggle_writable()
    assert not cdfs.writable and "копия" in w.statusBar().currentMessage()
    # вкладки при выходе — каталог файла, а не адрес внутри базы
    paths = [t["path"] for t in side.state()[0]]
    assert all(not x.startswith(("dbf:", "arc:")) for x in paths), paths
    copy = cdfs.local_copy
    assert copy and os.path.exists(copy)
    w.op_disconnect()                         # Ctrl+… «Отключиться» на панели файла базы
    app.processEvents()
    assert cdfs.closed and not os.path.exists(copy)
    w.close()
    print("sqlite gui ok")
finally:
    shutil.rmtree(tmp, ignore_errors=True)
print("sqlite ok")
