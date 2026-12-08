"""API 3: пометки плагинов в панели (panel_status), заметка в заголовке, view_text, reload(both)."""
import json, os, shutil, sys, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
try:
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
except ImportError:
    print("panel status skip (нет PySide6)")
    sys.exit(0)

app = QApplication.instance() or QApplication([])
tmp = tempfile.mkdtemp()
try:
    user = os.path.join(tmp, "plugins")
    d = os.path.join(user, "marker")
    os.makedirs(d)
    json.dump({"api": 3}, open(os.path.join(d, "plugin.json"), "w"))
    open(os.path.join(d, "__init__.py"), "w").write('''
import os, time
from plugin_api import PanelStatus

def register(api):
    api.panel_status(compute)
    api.panel_status(broken)
    api.command("show", "Show", lambda ctx: (ctx.view_text("Вывод", "--- a\\n+++ b\\n", "diff"), ctx.reload(both=True)))

def compute(path):
    if not os.path.exists(os.path.join(path, ".marker")):
        return None
    if os.path.exists(os.path.join(path, ".slow")):
        time.sleep(0.5)
    return PanelStatus({"a.txt": "modified", "b.txt": "untracked", "sub": "changed_inside",
                        "c.txt": "nonsense", "../x": "modified"}, "main ↑2")

def broken(path):
    raise RuntimeError("boom")
''')
    os.environ["HOME"] = os.path.join(tmp, "home")
    os.makedirs(os.environ["HOME"])
    repo, plain = os.path.join(tmp, "repo"), os.path.join(tmp, "plain")
    for p in (repo, plain, os.path.join(repo, "sub")):
        os.makedirs(p, exist_ok=True)
    for n in ("a.txt", "b.txt", "c.txt", ".marker"):
        open(os.path.join(repo, n), "w").write("x")

    import plugins, tclinux, theme
    from theme import C
    from settings import Settings
    theme.apply(app, "light")
    plugins.USER_DIR = user
    st = Settings(os.path.join(tmp, "s.json"))
    st["plugins"] = {"marker": True}
    st["show_hidden"] = True
    w = tclinux.MainWindow(repo, plain, st)
    pnl = w.active

    def pump(sec=0.6):
        end = time.time() + sec
        while time.time() < end:
            app.processEvents()
            QTest.qWait(20)

    def item(name):
        for i in range(pnl.tree.topLevelItemCount()):
            it = pnl.tree.topLevelItem(i)
            if os.path.basename(it.data(0, tclinux.ROLE_PATH)) == name:
                return it
        raise KeyError(name)

    pump()
    assert item("a.txt").data(0, tclinux.ROLE_STATUS) == "modified"
    assert item("a.txt").foreground(0).color() == C.ST_MODIFIED
    assert item("b.txt").toolTip(0) == "не отслеживается"
    assert item("sub").data(0, tclinux.ROLE_STATUS) == "changed_inside"
    assert item("c.txt").data(0, tclinux.ROLE_STATUS) is None             # неизвестная метка — мимо
    assert pnl.header.text().endswith("⎇ main ↑2"), pnl.header.text()
    # правка пути — без заметки
    pnl.header.start_edit()
    assert pnl.header.text() == repo
    pnl.header.stop_edit()
    assert "main ↑2" in pnl.header.text()
    # пометка важнее? нет: выделение (красное) важнее пометки
    pnl.marked.add(item("a.txt").data(0, tclinux.ROLE_PATH))
    pnl._paint(item("a.txt"))
    assert item("a.txt").foreground(0).color() == C.FG_MARKED
    # тёмная тема — цвета пометок меняются вместе с ней
    st["theme"] = "dark"; w.retheme()
    pnl.marked.clear(); pnl._paint(item("a.txt"))
    assert item("a.txt").foreground(0).color() == C.ST_MODIFIED and C.dark
    st["theme"] = "light"; w.retheme()

    # ушли в обычный каталог — пометок и заметки нет
    pnl.load(plain)
    pump()
    assert pnl.status_note == "" and "⎇" not in pnl.header.text()

    # медленный ответ для каталога, из которого уже ушли, — выбрасывается
    open(os.path.join(repo, ".slow"), "w").write("")
    pnl.load(repo)
    pnl.load(plain)
    pump(1.0)
    assert pnl.path == plain and not pnl.status_marked and pnl.status_note == ""
    os.remove(os.path.join(repo, ".slow"))

    # упавший провайдер не мешает другим и не роняет программу
    assert "marker" in w.plugins._status_errors

    # view_text + reload(both)
    pnl.load(repo)
    pump()
    act = [a for a in w.plugins.menu.actions() if a.text() == "Show"][0]
    from viewer import ViewerWindow
    n = len([x for x in app.topLevelWidgets() if isinstance(x, ViewerWindow)])
    act.trigger()
    views = [x for x in app.topLevelWidgets() if isinstance(x, ViewerWindow)]
    assert len(views) == n + 1 and any("Вывод" in v.windowTitle() for v in views), [v.windowTitle() for v in views]
    pump()
    assert item("a.txt").data(0, tclinux.ROLE_STATUS) == "modified"      # после reload — снова пришли

    # плагин выключили — старые пометки убираются
    w.plugins.set_enabled([p for p in w.plugins.plugins if p.id == "marker"][0], False)
    w.plugins.load_all()
    pump()
    assert item("a.txt").data(0, tclinux.ROLE_STATUS) is None and pnl.status_note == ""
    print("panel status ok")
finally:
    shutil.rmtree(tmp, ignore_errors=True)
