"""Git, клавиши: Ctrl+I — «Состояние» (на SSH-хосте — pull), Ctrl+P — push; Ctrl+Enter — коммит в окне
коммита и в «Состоянии» (Enter в сообщении — по-прежнему новая строка)."""
import os, shutil, subprocess, sys, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
if not shutil.which("git"):
    print("git keys skip (нет git)")
    sys.exit(0)
try:
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtGui import QAction
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QPlainTextEdit
except ImportError:
    print("git keys skip (нет PySide6)")
    sys.exit(0)
for k, v in (("GIT_AUTHOR_NAME", "T"), ("GIT_AUTHOR_EMAIL", "t@t"), ("GIT_COMMITTER_NAME", "T"),
             ("GIT_COMMITTER_EMAIL", "t@t")):
    os.environ.setdefault(k, v)

app = QApplication.instance() or QApplication([])
tmp = tempfile.mkdtemp()


def sh(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


try:
    os.environ["HOME"] = os.path.join(tmp, "home")
    os.makedirs(os.environ["HOME"])
    repo = os.path.join(tmp, "r")
    os.makedirs(repo)
    sh("init", "-q", cwd=repo)
    open(os.path.join(repo, "a.txt"), "w").write("a\n")
    sh("add", ".", cwd=repo)
    sh("commit", "-qm", "init", cwd=repo)

    import plugin_api, plugins, tclinux, theme
    from settings import Settings
    theme.apply(app, "light")
    plugins.USER_DIR = os.path.join(tmp, "nouser")
    w = tclinux.MainWindow(repo, tmp, Settings(os.path.join(tmp, "s.json")))
    git = {p.id: p for p in w.plugins.plugins}["git"]
    assert git.loaded and not git.error, git.error
    keys = {a.shortcut().toString(): a.text() for a in w.findChildren(QAction) if not a.shortcut().isEmpty()}
    assert keys.get("Ctrl+I") == "&Состояние…" and keys.get("Ctrl+P") == "&Отправить (push)", keys
    pkg = sys.modules["tclinux_plugin_git"]

    # Ctrl+I на SFTP — pull в терминале; локально — окно «Состояние»
    ran = []

    class FakeCtx:
        kind = "sftp"
        path = "/srv/app"

        def run_in_terminal(self, cmd):
            ran.append(cmd)

        def status(self, *a):
            pass
    pkg.cmd_state(FakeCtx())
    assert ran and "pull" in ran[0] and "--ff-only" in ran[0], ran

    # окно коммита: Ctrl+Enter — коммит; Enter — новая строка; пусто — ничего
    st = pkg._status_of(repo)

    def run_commit(actions):
        out = {}

        def go():
            from PySide6.QtWidgets import QApplication as A
            dlg = A.activeModalWidget()
            msg = dlg.findChild(QPlainTextEdit)
            actions(dlg, msg)
            if dlg.isVisible():
                out["still_open"] = True
                dlg.reject()
        QTimer.singleShot(30, go)
        ctx = plugin_api.Context(w.plugins.host, {}, lambda: None, panel=w.lside.current())
        out["result"] = pkg._commit_dialog(ctx, st, "")
        return out

    def empty(dlg, msg):
        msg.setFocus()
        QTest.keyClick(msg, Qt.Key_Return, Qt.ControlModifier)
    r = run_commit(empty)
    assert r["result"] is None and r.get("still_open"), r              # без сообщения — не закрывается

    def typed(dlg, msg):
        msg.setFocus()
        QTest.keyClicks(msg, "first")
        QTest.keyClick(msg, Qt.Key_Return)                               # Enter — новая строка
        QTest.keyClicks(msg, "second")
        QTest.keyClick(msg, Qt.Key_Enter, Qt.ControlModifier | Qt.KeypadModifier)
    r = run_commit(typed)
    assert r["result"] == ("first\nsecond", False), r

    # «Состояние»: Ctrl+Enter — «Коммит…» (галочки -> индекс, окно закрывается с go_commit)
    open(os.path.join(repo, "b.txt"), "w").write("b\n")
    from importlib import import_module
    sdm = import_module("tclinux_plugin_git.state_dialog")
    ctx = plugin_api.Context(w.plugins.host, {}, lambda: None, panel=w.lside.current())
    dlg = sdm.StateDialog(ctx, repo)
    dlg.show()
    dlg.activateWindow()
    QTest.qWaitForWindowActive(dlg)
    dlg.tree.setFocus()
    QTest.keyClick(dlg.tree, Qt.Key_Return, Qt.ControlModifier)
    assert dlg.go_commit and not dlg.isVisible()
    assert "b.txt" in sh("diff", "--cached", "--name-only", cwd=repo)
    # нечего коммитить — Ctrl+Enter ничего не делает
    sh("reset", "-q", "--hard", cwd=repo)
    sh("clean", "-qfd", cwd=repo)
    dlg2 = sdm.StateDialog(ctx, repo)
    dlg2.show()
    dlg2.activateWindow()
    QTest.qWaitForWindowActive(dlg2)
    QTest.keyClick(dlg2.tree, Qt.Key_Return, Qt.ControlModifier)
    assert not dlg2.go_commit and dlg2.isVisible()
    dlg2.reject()
    print("git keys ok")
finally:
    app.clipboard().clear()
    shutil.rmtree(tmp, ignore_errors=True)
