"""Плагины: разбор Makefile, манифесты, загрузка, изоляция ошибок, клавиши, плагин Make целиком."""
import json, os, shutil, sys, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "plugins", "make"))

# ---------- разбор Makefile (без Qt) ----------
from makefile_parser import parse_targets

MK = """\
# комментарий
CC := gcc
FLAGS = -O2 -DX=a:b
export PATH := $(PATH):/opt/bin
.PHONY: all build test clean
all: build test          ## всё сразу
build: src/main.o \\
\tsrc/util.o             ## собрать
\t$(CC) -o app $^
test: build ## тесты
\t./run-tests
%.o: %.c
\t$(CC) -c $<
$(OUT)/x: y
clean deploy::
\trm -rf build
define TEMPLATE
fake: target
endef
ifeq ($(X),1)
debug: ; echo debug
endif
"""
t, default = parse_targets(MK)
names = [n for n, _ in t]
assert names == ["all", "build", "test", "clean", "deploy", "debug"], names
assert dict(t)["build"] == "собрать" and dict(t)["all"] == "всё сразу" and dict(t)["clean"] == ""
assert default == "all"
assert parse_targets(".DEFAULT_GOAL := test\nbuild:\ntest:\n")[1] == "test"
assert parse_targets("A = 1\n")[0] == [] and parse_targets("")[1] is None
print("makefile parser ok")

try:
    from PySide6.QtWidgets import QApplication, QDialog
except ImportError:
    print("plugins: Qt-часть пропущена (нет PySide6)")
    sys.exit(0)

app = QApplication.instance() or QApplication([])
import plugins, plugin_api
from plugin_api import API_VERSION

tmp = tempfile.mkdtemp()
try:
    # ---------- манифесты и обнаружение ----------
    user = os.path.join(tmp, "user")

    def mkplugin(pid, manifest, code="def register(api):\n    pass\n"):
        d = os.path.join(user, pid)
        os.makedirs(d, exist_ok=True)
        if manifest is not None:
            with open(os.path.join(d, "plugin.json"), "w") as f:
                f.write(manifest if isinstance(manifest, str) else json.dumps(manifest))
        with open(os.path.join(d, "__init__.py"), "w") as f:
            f.write(code)
        return d

    mkplugin("good", {"id": "good", "api": 1, "name": "Good"},
             "from plugin_api import PluginError\n"
             "def register(api):\n"
             "    api.command('hi', '&Hi', lambda ctx: ctx.set('n', ctx.get('n', 0) + 1), key='Ctrl+Alt+H')\n"
             "    api.command('boom', 'Boom', lambda ctx: 1 / 0)\n"
             "    api.command('nice', 'Nice', lambda ctx: (_ for _ in ()).throw(PluginError('понятная ошибка')))\n"
             "    api.command('steal', 'Steal', lambda ctx: None, key='F5')\n"
             "    api.command('alt', 'Alt', lambda ctx: None, key='Alt+M')\n")
    mkplugin("noapi", {"id": "noapi"})
    mkplugin("future", {"api": API_VERSION + 1})
    mkplugin("badjson", "{oops")
    mkplugin("wrongid", {"id": "other", "api": 1})
    mkplugin("crash", {"api": 1}, "raise RuntimeError('при импорте')\n")
    mkplugin("BadName", {"api": 1})
    mkplugin("noreg", {"api": 1}, "x = 1\n")

    found = {p.id: p for p in plugins.discover([(user, False)])}
    assert not found["good"].error
    assert "api" in found["noapi"].error and "обнови" in found["future"].error
    assert "plugin.json" in found["badjson"].error and "не совпадает" in found["wrongid"].error
    assert "a-z" in found["BadName"].error

    # ---------- менеджер поверх настоящего окна ----------
    os.environ["HOME"] = os.path.join(tmp, "home")
    os.makedirs(os.environ["HOME"])
    import theme, tclinux
    from settings import Settings
    theme.apply(app, "light")
    plugins.USER_DIR = user
    st = Settings(os.path.join(tmp, "settings.json"))
    proj = os.path.join(tmp, "proj")
    os.makedirs(proj)
    w = tclinux.MainWindow(proj, tmp, st)
    pm = w.plugins
    by = {p.id: p for p in pm.plugins}
    assert by["make"].loaded and by["make"].builtin           # встроенный — включён сам
    assert not by["good"].loaded                              # свой — выключен, пока не включить
    titles = [a.text() for a in pm.menu.actions()]
    assert "&Make…" in titles and "&Hi" not in titles

    pm.set_enabled(by["good"], True)
    pm.set_enabled(found["crash"], True)
    pm.set_enabled(found["noreg"], True)
    pm.load_all()
    by = {p.id: p for p in pm.plugins}
    assert by["good"].loaded and "занята программой" in by["good"].error   # F5 не отдали
    assert "при импорте" in by["crash"].error and not by["crash"].loaded
    assert "register" in by["noreg"].error
    acts = {a.text(): a for a in pm.menu.actions()}
    assert acts["&Hi"].shortcut().toString() == "Ctrl+Alt+H" and acts["Steal"].shortcut().isEmpty()
    assert acts["Alt"].shortcut().isEmpty()                    # Alt+буква — меню, плагину не отдаём

    # ошибки команд не роняют программу
    shown = []
    plugins.QMessageBox.warning = staticmethod(lambda *a, **k: shown.append(a[2]))
    acts["Boom"].trigger()
    assert "ZeroDivisionError" in shown[-1] and "good" in shown[-1]
    acts["Nice"].trigger()
    assert shown[-1] == "понятная ошибка"
    acts["&Hi"].trigger(); acts["&Hi"].trigger()
    assert st["plugin_data"]["good"]["n"] == 2                 # настройки плагина сохраняются
    st2 = Settings(os.path.join(tmp, "settings.json"))
    assert st2["plugin_data"]["good"]["n"] == 2 and st2["plugins"]["good"] is True

    # ---------- плагин Make ----------
    ran = []
    pm.host.run_in_terminal = lambda fs, cwd, cmd, hold: ran.append((cwd, cmd, hold))
    make_mod = sys.modules["tclinux_plugin_make"]
    w.active.load(proj)
    acts["&Make…"].trigger()                                   # Makefile нет — ничего не запускаем
    assert ran == []
    with open(os.path.join(proj, "Makefile"), "w") as f:
        f.write("only:\n\techo one\n")
    w.active.reload()
    acts["&Make…"].trigger()                                   # одна цель — сразу, без окна
    assert ran[-1] == (proj, "make only", True), ran
    with open(os.path.join(proj, "Makefile"), "w") as f:
        f.write(MK)
    answers = {"target": "test", "args": 'ENV="a b" -j4'}

    def fake_exec(dlg):
        assert dlg.target.count() == 6
        dlg.target.setCurrentIndex(dlg.target.findData(answers["target"]))
        dlg.args.setText(answers["args"])
        return QDialog.Accepted
    make_mod.MakeDialog.exec = fake_exec
    acts["&Make…"].trigger()
    assert ran[-1][1] == "make test 'ENV=a b' -j4", ran[-1]
    # запомнил цель и аргументы для каталога — окно откроется на них
    seen = {}
    make_mod.MakeDialog.exec = lambda dlg: (seen.update(t=dlg.target.currentData(), a=dlg.args.text()),
                                            QDialog.Rejected)[1]
    n = len(ran)
    acts["&Make…"].trigger()
    assert seen == {"t": "test", "a": 'ENV="a b" -j4'} and len(ran) == n      # отмена — не запускаем
    # непарная кавычка — понятная ошибка, без запуска
    make_mod.MakeDialog.exec = lambda dlg: (dlg.args.setText('"oops'), QDialog.Accepted)[1]
    acts["&Make…"].trigger()
    assert "кавычка" in shown[-1] and len(ran) == n
    # инъекция через аргументы не проходит: всё экранируется
    assert make_mod.build_command("x", "; rm -rf ~") == "make x ';' rm -rf '~'"
    # Ctrl+F9 — сразу make -jN, N — физические ядра
    def cpu(*rows):
        return "\n\n".join(f"processor\t: {i}\n" + (f"physical id\t: {r[0]}\ncore id\t\t: {r[1]}\n" if r else "")
                           for i, r in enumerate(rows)) + "\n\nHardware\t: x\n"
    pc = make_mod.physical_cores
    assert pc(cpu((0, 0), (0, 1), (0, 0), (0, 1))) == 2          # 2 ядра по 2 потока
    assert pc(cpu((0, 0), (1, 0), (0, 0), (1, 0))) == 2          # два процессора
    assert pc(cpu(None, None, None, None)) == 4 and pc("") == 0  # ARM; мусор
    fast = acts["Make на все &ядра (-j)"]
    assert fast.shortcut().toString() == "Ctrl+F9"
    make_mod._cores[None] = 16
    fast.trigger()
    assert ran[-1] == (proj, "make -j16", True)
    make_mod._cores.clear()
    fast.trigger()
    assert ran[-1][1] == f"make -j{pc(open('/proc/cpuinfo').read()) or os.cpu_count()}"
    # команда скрипта для терминала: cd, код выхода, ожидание Enter
    script = plugin_api.hold_script("make x", "/a b")
    assert script.startswith("cd '/a b' || exit 1; make x;") and "read _" in script
    print("plugins ok")
finally:
    shutil.rmtree(tmp, ignore_errors=True)
