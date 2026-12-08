"""Окно структуры: изменение идёт только через журнал; файл миграции Laravel пишется в каталог проекта."""
import os, sys, tempfile, types
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from PySide6.QtWidgets import QApplication, QMessageBox, QInputDialog
app = QApplication.instance() or QApplication([])

import db_struct, ddllog, dbconf
from dbddl import ColumnSpec, Plan
from vfs import LOCAL

# ---- заглушки: окна не показываем, фон выполняем сразу ----
db_struct.run_bg = lambda parent, title, fn, **kw: fn(None)
msgs = []
QMessageBox.warning = staticmethod(lambda *a, **k: msgs.append(a[2]))
answers = {"q": QMessageBox.Yes}
QMessageBox.question = staticmethod(lambda *a, **k: answers["q"])
QInputDialog.getText = staticmethod(lambda *a, **k: (answers.get("text", ""), True))
saved = []
dbconf.save = lambda conns, path=None: saved.append(list(conns))

class Bar:
    def showMessage(s, m, t=0): msgs.append(m)
class Main:
    def __init__(s, conf): s.settings = {"log_name": ""}; s.db_conns = [conf]
    def save_settings(s): saved.append("settings")
    def statusBar(s): return Bar()
    def resolve(s, loc): return LOCAL, loc
class Panel:
    def __init__(s, fs): s.fs, s.path, s.marked, s.reloaded = fs, "/app/users", {"x"}, 0
    def reload(s): s.reloaded += 1

calls = []
def fake_status(sess, db): return dict(st)
def fake_create(sess, db, which, author): calls.append(("create", set(which), author))
def fake_apply(sess, db, table, action, plan, author, eloquent=None, migration=None):
    calls.append(("apply", action, author, eloquent is not None, migration and migration["name"]))
    if migration: migration["write"]()
    return 7, None
ddllog.status, ddllog.create_tables, ddllog.apply = fake_status, fake_create, fake_apply

info = {"columns": [{"name": "id", "type": "int", "nullable": False, "key": "PRI", "default": None,
                     "comment": "", "extra": "auto_increment"}],
        "indexes": [], "ddl": "CREATE TABLE `users` (`id` int NOT NULL AUTO_INCREMENT, PRIMARY KEY (`id`))"}
conf = types.SimpleNamespace(id="c1", name="test", kind="mysql", migrations_dir="")
fs = types.SimpleNamespace(conf=conf, writable={"app.users"}, session=lambda db=None: object(),
                           uri=lambda p: "db://test" + p)
plan = Plan([("ALTER TABLE `app`.`users` ADD COLUMN `age` int NULL AFTER `id`", False)])
op = dict(op="add", spec=ColumnSpec("age", "int", "", True, ""), after="id", first=False)

# 1. подписи нет — спросили и сохранили
m = Main(conf); answers["text"] = "Сергей"
assert db_struct.ensure_author(m) == "Сергей" and m.settings["log_name"] == "Сергей" and "settings" in saved
answers["text"] = ""; m2 = Main(conf)
assert db_struct.ensure_author(m2) is None                          # отказ от подписи — без изменений

# 2. журнала нет, пользователь отказался его создавать — ничего не выполняется
st = {"log": False, "migrations": "foreign"}; answers["q"] = QMessageBox.No; calls.clear()
assert db_struct.execute(m, Panel(fs), plan, "Добавить поле age", "add_column", info, op, "Сергей") is False
assert calls == []

# 3. журнал создаём, migrations чужая — только журнал, но миграция есть в журнале как текст
answers["q"] = QMessageBox.Yes; calls.clear(); p = Panel(fs)
assert db_struct.execute(m, p, plan, "Добавить поле age", "add_column", info, op, "Сергей") is True
assert calls == [("create", {"log"}, "Сергей"), ("apply", "add_column", "Сергей", True, None)]
assert p.reloaded == 1 and not p.marked

# 4. Laravel: каталог не задан — спросили, сохранили в подключении, файл записан
with tempfile.TemporaryDirectory() as d:
    st = {"log": True, "migrations": "laravel"}; answers["text"] = d; calls.clear()
    assert db_struct.execute(m, Panel(fs), plan, "Добавить поле age", "add_column", info, op, "Сергей") is True
    assert conf.migrations_dir == d and saved[-1] == [conf]
    files = os.listdir(d)
    assert len(files) == 1 and files[0].endswith("_add_age_to_users_table.php"), files
    text = open(os.path.join(d, files[0]), encoding="utf-8").read()
    assert "Сергей" in text and "->after('id')" in text and "dropColumn('age')" in text
    assert calls[-1][4] == files[0][:-4]

    # 5. каталог исчез — изменение не выполняется
    conf.migrations_dir = os.path.join(d, "нет"); calls.clear()
    assert db_struct.execute(m, Panel(fs), plan, "x", "add_column", info, op, "Сергей") is False and calls == []

# 6. ошибка создания журнала (нет прав) — стоп
st = {"log": False, "migrations": "foreign"}
def deny(*a): raise Exception("CREATE command denied")
ddllog.create_tables = deny; calls.clear(); msgs.clear()
assert db_struct.execute(m, Panel(fs), plan, "x", "add_column", info, op, "Сергей") is False
assert calls == [] and "НЕ выполнено" in msgs[-1]
print("struct log ok")
