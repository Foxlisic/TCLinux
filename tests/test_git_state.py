"""Git «Состояние»: группы, галочки -> индекс (добавить / убрать из коммита), окно, меню GIT и правая кнопка."""
import os, shutil, subprocess, sys, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
if not shutil.which("git"):
    print("git state skip (нет git)")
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

tmp = tempfile.mkdtemp()


def sh(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def put(repo, name, text):
    p = os.path.join(repo, name)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(text)


def staged(repo):
    return sorted(sh("diff", "--cached", "--name-only", cwd=repo).split())


try:
    repo = os.path.join(tmp, "r")
    os.makedirs(repo)
    sh("init", "-q", cwd=repo)
    for n in ("mod.txt", "both.txt", "gone.txt", "old.txt", "keep.txt"):
        put(repo, n, "1\n")
    sh("add", "-A", cwd=repo)
    sh("commit", "-qm", "init", cwd=repo)
    put(repo, "mod.txt", "2\n")                                     # изменён, не добавлен
    put(repo, "both.txt", "2\n"); sh("add", "both.txt", cwd=repo); put(repo, "both.txt", "3\n")  # MM
    os.remove(os.path.join(repo, "gone.txt"))                        # удалён с диска
    sh("mv", "old.txt", "new.txt", cwd=repo)                         # переименован (в индексе)
    put(repo, "added.txt", "a\n"); sh("add", "added.txt", cwd=repo)  # новый в индексе
    put(repo, "fresh.txt", "f\n")                                    # не отслеживается
    put(repo, "newdir/x.txt", "x\n")                                 # новая папка

    st = gc.read_status(repo)
    rows = gc.state_rows(st)
    by = {(r.group, r.path): r for r in rows}
    assert by[("changed", "mod.txt")].state == "изменён"
    assert by[("changed", "gone.txt")].state == "удалён"
    assert ("changed", "both.txt") in by and ("staged", "both.txt") in by     # MM — в обеих группах
    assert by[("staged", "added.txt")].state == "новый" and by[("staged", "added.txt")].tag == "added"
    assert by[("staged", "new.txt")].state == "переименован (было: old.txt)" and by[("staged", "new.txt")].old == "old.txt"
    assert by[("untracked", "fresh.txt")].state == "новый" and by[("untracked", "newdir/")].state == "новая папка"
    assert all(r.checked for r in rows)
    assert [g for g, _ in gc.GROUPS] == ["changed", "staged", "untracked"]

    # галочки: снять у «fresh.txt» и у переименования в «Добавлено», остальное — добавить
    by[("untracked", "fresh.txt")].checked = False
    by[("staged", "new.txt")].checked = False
    added, dropped, errors = gc.apply_rows(repo, rows)
    assert not errors and dropped == 1, errors
    s = staged(repo)
    assert "fresh.txt" not in s and "new.txt" not in s and "old.txt" not in s, s   # переименование целиком убрано
    for n in ("mod.txt", "both.txt", "gone.txt", "added.txt", "newdir/x.txt"):
        assert n in s, (n, s)
    assert os.path.exists(os.path.join(repo, "new.txt"))               # файл на диске не тронут
    assert open(os.path.join(repo, "both.txt")).read() == "3\n"

    # репозиторий без коммитов: «убрать из коммита» через rm --cached, файл остаётся
    empty = os.path.join(tmp, "empty")
    os.makedirs(empty)
    sh("init", "-q", cwd=empty)
    put(empty, "a.txt", "a\n"); put(empty, "b.txt", "b\n")
    sh("add", "-A", cwd=empty)
    est = gc.read_status(empty)
    erows = gc.state_rows(est)
    for r in erows:
        r.checked = r.path == "a.txt"
    _a, d, errors = gc.apply_rows(empty, erows, initial=est.initial)
    assert not errors and d == 1 and staged(empty) == ["a.txt"] and os.path.exists(os.path.join(empty, "b.txt"))

    # конфликт — в «Изменения», по умолчанию без галочки
    conf = os.path.join(tmp, "c")
    os.makedirs(conf)
    sh("init", "-q", "-b", "main", cwd=conf)
    put(conf, "f", "base\n"); sh("add", "f", cwd=conf); sh("commit", "-qm", "b", cwd=conf)
    sh("checkout", "-qb", "side", cwd=conf); put(conf, "f", "side\n"); sh("commit", "-qam", "s", cwd=conf)
    sh("checkout", "-q", "main", cwd=conf); put(conf, "f", "main\n"); sh("commit", "-qam", "m", cwd=conf)
    subprocess.run(["git", "merge", "side"], cwd=conf, capture_output=True)
    (cr,) = [r for r in gc.state_rows(gc.read_status(conf)) if r.path == "f"]
    assert cr.group == "changed" and cr.state == "конфликт" and not cr.checked
    print("state rows ok")

    try:
        import PySide6  # noqa: F401
    except ImportError:
        print("git state: окно пропущено (нет PySide6)")
        print("git state ok")
        sys.exit(0)
finally:
    pass

try:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    os.environ["HOME"] = os.path.join(tmp, "home")
    os.makedirs(os.environ["HOME"], exist_ok=True)
    import plugins, tclinux, theme
    from settings import Settings
    theme.apply(app, "light")
    plugins.USER_DIR = os.path.join(tmp, "nouser")
    w = tclinux.MainWindow(repo, tmp, Settings(os.path.join(tmp, "s.json")))
    bar = [a.text() for a in w.menuBar().actions()]
    assert bar.index("G&IT") == bar.index("&Плагины") - 1, bar
    gitmenu = [a.menu() for a in w.menuBar().actions() if a.text() == "G&IT"][0]
    assert [a.text().split("\t")[0] for a in gitmenu.actions()][0] == "&Состояние…"
    assert gitmenu.actions()[0].shortcut().toString() == "Ctrl+I"           # «Состояние» — Ctrl+I
    # кнопки git на панели инструментов: pull, push, diff — со значками; вне репозитория — неактивны
    btns = {a.text(): a for a, c in w.plugins.tool_actions if c is not None}
    assert set(btns) == {"Получить (pull)", "Отправить (push)", "Изменения (diff)"}, set(btns)
    assert all(not a.icon().isNull() for a in btns.values())
    tb_actions = w.toolbar.actions()
    assert tb_actions.index(btns["Получить (pull)"]) > [x.text() for x in tb_actions].index("★ Закладки")
    w.set_active(w.lside.current())
    assert all(a.isEnabled() for a in btns.values())
    w.set_active(w.rside.current())                                   # tmp — не репозиторий
    assert not any(a.isEnabled() for a in btns.values())
    w.set_active(w.lside.current())
    # окно просмотра из модального окна плагина — дочернее ему (иначе модальное его блокирует)
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QDialog
    from viewer import ViewerWindow
    modal = QDialog(w)
    seen = {}

    def open_view():
        w.plugins.host.view_text("diff", "+a\n", "diff")
        v = [x for x in app.topLevelWidgets() if isinstance(x, ViewerWindow)][-1]
        seen["parent"] = v.parentWidget()
        seen["window"] = v.isWindow()
        v.close()
        modal.reject()
    QTimer.singleShot(50, open_view)
    modal.exec()
    assert seen == {"parent": modal, "window": True}, seen

    # правая кнопка: в репозитории — подменю GIT, вне — нет
    L = w.lside.current()
    m = w.build_context_menu(L, None)
    sub = [a.menu() for a in m.actions() if a.menu() and a.text() == "GIT"]
    assert sub and [a.text() for a in sub[0].actions()][0] == "&Состояние…"
    m2 = w.build_context_menu(w.rside.current(), None)                  # tmp — не репозиторий
    assert not [a for a in m2.actions() if a.menu() and a.text() == "GIT"]

    # окно «Состояние» на свежем состоянии: снять галочку с группы «Не добавлено» и применить
    import plugin_api
    ctx = plugin_api.Context(w.plugins.host, {}, lambda: None, panel=L)
    from importlib import import_module
    sdm = import_module("tclinux_plugin_git.state_dialog")
    put(repo, "late.txt", "l\n")
    dlg = sdm.StateDialog(ctx, repo)
    groups = {dlg.tree.topLevelItem(i).text(0).split(" (")[0]: dlg.tree.topLevelItem(i)
              for i in range(dlg.tree.topLevelItemCount())}
    assert set(groups) == {"Изменения", "Добавлено", "Не добавлено в коммит"}, set(groups)
    un = groups["Не добавлено в коммит"]
    names = [un.child(i).text(0) for i in range(un.childCount())]
    assert "late.txt" in names and "fresh.txt" in names
    for i in range(un.childCount()):
        if un.child(i).text(0) == "fresh.txt":
            un.child(i).setCheckState(0, Qt.Unchecked)
    assert un.checkState(0) == Qt.PartiallyChecked                       # группа показывает «частично»
    assert "добавить: " in dlg.note.text()
    dlg.apply()
    assert "late.txt" in staged(repo) and "fresh.txt" not in staged(repo)
    groups = {dlg.tree.topLevelItem(i).text(0).split(" (")[0] for i in range(dlg.tree.topLevelItemCount())}
    assert "Добавлено" in groups                                          # окно перечитано
    # галочка на заголовке группы — снимает со всех в группе; сняли со всех групп — индекс пуст
    for i in range(dlg.tree.topLevelItemCount()):
        gi = dlg.tree.topLevelItem(i)
        gi.setCheckState(0, Qt.Unchecked)
        assert all(gi.child(j).checkState(0) == Qt.Unchecked for j in range(gi.childCount()))
    dlg.apply()
    assert staged(repo) == [], staged(repo)
    print("git state ok")
finally:
    shutil.rmtree(tmp, ignore_errors=True)
