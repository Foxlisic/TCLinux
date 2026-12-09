"""Плагин git — правки после ревью: «магия» путей, «Вернуть» не удаляет новые файлы и показывает,
что вернёт, свежие пометки после изменений на диске, окно F12 по Enter и по букве."""
import os, shutil, subprocess, sys, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
if not shutil.which("git"):
    print("git fixes skip (нет git)")
    sys.exit(0)
for k, v in (("GIT_AUTHOR_NAME", "T"), ("GIT_AUTHOR_EMAIL", "t@t"), ("GIT_COMMITTER_NAME", "T"),
             ("GIT_COMMITTER_EMAIL", "t@t")):
    os.environ.setdefault(k, v)

import importlib.util
folder = os.path.join(ROOT, "plugins", "git")
spec = importlib.util.spec_from_file_location("tclinux_plugin_git", os.path.join(folder, "__init__.py"),
                                              submodule_search_locations=[folder])
pkg = importlib.util.module_from_spec(spec)
sys.modules["tclinux_plugin_git"] = pkg
spec.loader.exec_module(pkg)
gc = pkg.gitcore
import plugin_api

tmp = tempfile.mkdtemp()


def sh(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def put(repo, name, text):
    p = os.path.join(repo, name)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(text)


def get(repo, name):
    return open(os.path.join(repo, name)).read()


class Ctx:
    """Контекст команды, как его даёт программа: локальная панель в repo, выделено selected."""

    def __init__(self, repo, selected, answer=True):
        self.kind, self.path, self.selected, self.current = "local", repo, selected, selected[0]
        self.window, self.asked, self.infos, self.msgs, self.reloaded = None, [], [], [], 0
        self._answer = answer

    def ask(self, text):
        self.asked.append(text)
        return self._answer

    def info(self, text):
        self.infos.append(text)

    def status(self, text, ms=0):
        self.msgs.append(text)

    def reload(self, both=False):
        self.reloaded += 1


try:
    repo = os.path.join(tmp, "r")
    os.makedirs(repo)
    sh("init", "-q", cwd=repo)
    for n in ("a.txt", "b.txt", ":(top)", "dir/x.txt", "dir/y.txt"):
        put(repo, n, "1\n")
    sh("add", "-A", cwd=repo)
    sh("commit", "-qm", "init", cwd=repo)

    # 1. «магия» путей git: файл «:(top)» — это просто файл, а не «весь репозиторий»
    assert gc.git_env()["GIT_LITERAL_PATHSPECS"] == "1"
    for n in ("a.txt", "b.txt", ":(top)"):
        put(repo, n, "CHANGED\n")
    pkg.cmd_add(Ctx(repo, [os.path.join(repo, ":(top)")]))
    staged = subprocess.run(["git", "diff", "--cached", "--name-only"], cwd=repo, capture_output=True,
                            text=True).stdout.split()
    assert staged == [":(top)"], staged
    sh("reset", "-q", cwd=repo)
    c = Ctx(repo, [os.path.join(repo, ":(top)")])
    pkg.cmd_restore(c)
    assert get(repo, ":(top)") == "1\n" and get(repo, "a.txt") == "CHANGED\n" == get(repo, "b.txt")

    # 2. «Вернуть» на папке: в вопросе — каждый файл, который потеряет изменения
    put(repo, "dir/x.txt", "X\n"); put(repo, "dir/y.txt", "Y\n")
    c = Ctx(repo, [os.path.join(repo, "dir")])
    pkg.cmd_restore(c)
    assert "dir/x.txt" in c.asked[0] and "dir/y.txt" in c.asked[0] and "(2)" in c.asked[0], c.asked
    assert get(repo, "dir/x.txt") == "1\n" == get(repo, "dir/y.txt")

    # 3. новый файл в индексе (git add, ещё не в коммите) — НЕ удаляется; неотслеживаемый — не трогаем
    put(repo, "new.txt", "мой новый файл\n")
    sh("add", "--", "new.txt", cwd=repo)
    put(repo, "free.txt", "не в git\n")
    c = Ctx(repo, [os.path.join(repo, n) for n in ("new.txt", "free.txt", "a.txt")])
    pkg.cmd_restore(c)
    assert get(repo, "new.txt") == "мой новый файл\n" and get(repo, "free.txt") == "не в git\n"
    assert get(repo, "a.txt") == "1\n"
    assert "new.txt" in c.asked[0] and "удалить" in c.asked[0] and "free.txt" in c.asked[0]
    # только новые — вернуть нечего, объясняем почему, ничего не делаем
    c = Ctx(repo, [os.path.join(repo, "new.txt")])
    pkg.cmd_restore(c)
    assert not c.asked and c.infos and "new.txt" in c.infos[0] and os.path.exists(os.path.join(repo, "new.txt"))
    # отказ в вопросе — ничего не меняется
    put(repo, "b.txt", "keep\n")
    pkg.cmd_restore(Ctx(repo, [os.path.join(repo, "b.txt")], answer=False))
    assert get(repo, "b.txt") == "keep\n"

    # 4. пометки свежие: файл появился (F5) — следующий же вызов его видит (кэша больше нет)
    assert "fresh.txt" not in pkg._panel_status(repo).marks
    put(repo, "fresh.txt", "x\n")
    assert pkg._panel_status(repo).marks["fresh.txt"] == "untracked"

    # 5. diff в репозитории без коммитов не падает
    empty = os.path.join(tmp, "empty")
    os.makedirs(empty)
    sh("init", "-q", cwd=empty)
    put(empty, "f.txt", "x\n")
    sh("add", "f.txt", cwd=empty)
    shown = []
    c = Ctx(empty, [os.path.join(empty, "f.txt")])
    c.view_text = lambda title, text, lang="": shown.append(text)
    pkg.cmd_diff(c)
    assert shown and "+x" in shown[0]

    # 6. pull/push в терминале — тоже без fsmonitor из чужого конфига, буквы меню не повторяются
    ran = []
    c = Ctx(repo, [repo])
    c.run_in_terminal = lambda cmd: ran.append(cmd)
    pkg.cmd_pull(c)
    assert ran == ["git -c core.fsmonitor=false pull --ff-only"], ran
    letters = [pkg._plain(t)[pkg._mnemonic_pos(t)].lower() for _, t, _ in pkg._COMMANDS]
    assert len(letters) == len(set(letters)), letters

    # 7. окно F12: Enter выполняет выбранное СЕЙЧАС, буква — сразу свою команду
    try:
        from PySide6.QtCore import QEvent, Qt, QTimer
        from PySide6.QtGui import QKeyEvent
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QApplication, QDialog, QListWidget
    except ImportError:
        print("git fixes: окно F12 пропущено (нет PySide6)")
    else:
        app = QApplication.instance() or QApplication([])
        titles = [t for _, t, _ in pkg._COMMANDS]

        def run_dialog(keys):
            def drive():
                dlg = [w for w in app.topLevelWidgets() if isinstance(w, QDialog) and w.isVisible()][0]
                lst = dlg.findChild(QListWidget)
                for k in keys:
                    if isinstance(k, tuple):          # клавиша + символ (русская раскладка)
                        QApplication.sendEvent(lst, QKeyEvent(QEvent.KeyPress, k[0], Qt.NoModifier, k[1]))
                    else:
                        QTest.keyClick(lst, k)
            QTimer.singleShot(100, drive)
            return pkg._choose_dialog(Ctx(repo, [repo]), "Git", titles, "&Коммит…")

        assert run_dialog([Qt.Key_Down, Qt.Key_Down, Qt.Key_Return]) == "В&етка…"
        assert run_dialog([(Qt.Key_J, "ж")]) == "&Журнал"
        assert run_dialog([Qt.Key_Escape]) is None
    print("git fixes ok")
finally:
    shutil.rmtree(tmp, ignore_errors=True)
