"""Git: применение .patch/.diff — список файлов (имена от git, вид из разбора: новый, удалён,
переименован, права, двоичный; кириллица, пробелы, «[»), только отмеченные, сначала --check
(не сходится — ничего не меняется), diff -u без git; окно и Enter на патче."""
import os, shutil, subprocess, sys, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
if not shutil.which("git"):
    print("git patch skip (нет git)")
    sys.exit(0)
for k, v in (("GIT_AUTHOR_NAME", "T"), ("GIT_AUTHOR_EMAIL", "t@t"), ("GIT_COMMITTER_NAME", "T"),
             ("GIT_COMMITTER_EMAIL", "t@t")):
    os.environ.setdefault(k, v)

tmp = tempfile.mkdtemp()


def sh(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True).stdout


def put(repo, name, data, mode=None):
    p = os.path.join(repo, name)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "wb").write(data if isinstance(data, bytes) else data.encode())
    if mode:
        os.chmod(p, mode)


def read(repo, name):
    return open(os.path.join(repo, name), "rb").read()


try:
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication, QDialog, QMessageBox
    except ImportError:
        QApplication = None
    if QApplication:
        app = QApplication.instance() or QApplication([])
    os.environ["HOME"] = os.path.join(tmp, "home")
    os.makedirs(os.environ["HOME"])
    import importlib.util
    folder = os.path.join(ROOT, "plugins", "git")
    spec = importlib.util.spec_from_file_location("tclinux_plugin_git", os.path.join(folder, "__init__.py"),
                                                  submodule_search_locations=[folder])
    pkg = importlib.util.module_from_spec(spec)
    sys.modules["tclinux_plugin_git"] = pkg
    spec.loader.exec_module(pkg)
    gc = pkg.gitcore

    repo = os.path.join(tmp, "r")
    os.makedirs(repo)
    sh("init", "-q", cwd=repo)
    put(repo, "f.txt", "a\nb\n")
    put(repo, "old.txt", "x\n")
    put(repo, "b.bin", b"bin\0x")
    put(repo, "d/sp ace.txt", "q\n")
    put(repo, "Файл.txt", "один\n")
    put(repo, "br[1].txt", "1\n")
    sh("add", ".", cwd=repo)
    sh("commit", "-qm", "init", cwd=repo)
    base = {n: read(repo, n) for n in ("f.txt", "old.txt", "b.bin", "d/sp ace.txt", "Файл.txt", "br[1].txt")}
    # изменения -> патч -> назад
    put(repo, "f.txt", "a\nB\nc\n")
    sh("mv", "old.txt", "new.txt", cwd=repo)
    put(repo, "added.txt", "n\n")
    sh("rm", "-q", "d/sp ace.txt", cwd=repo)
    put(repo, "b.bin", b"bin\0y")
    os.chmod(os.path.join(repo, "f.txt"), 0o755)
    put(repo, "Файл.txt", "два\n")
    put(repo, "br[1].txt", "2\n")
    sh("add", "-A", cwd=repo)
    patch = os.path.join(tmp, "change.patch")
    open(patch, "wb").write(sh("diff", "--cached", "--binary", cwd=repo))
    sh("reset", "-q", "--hard", cwd=repo)

    files = {f.path: f for f in gc.patch_files(repo, patch)}
    kinds = {p: f.kind for p, f in files.items()}
    assert kinds == {"added.txt": "new", "b.bin": "binary", "d/sp ace.txt": "deleted", "f.txt": "modified",
                     "new.txt": "renamed", "Файл.txt": "modified", "br[1].txt": "modified"}, kinds
    assert files["new.txt"].old == "old.txt" and files["b.bin"].added is None
    assert files["f.txt"].added == 2 and files["f.txt"].deleted == 1 and "@@" in files["f.txt"].text
    assert "два" in files["Файл.txt"].text

    # только отмеченные: «br[1].txt» (скобки — буквально, не шаблон) и кириллица
    sel = gc.patch_files(repo, patch)
    for f in sel:
        f.checked = f.path in ("br[1].txt", "Файл.txt")
    ok, err = gc.apply_patch(repo, patch, sel)
    assert ok, err
    assert read(repo, "br[1].txt") == b"2\n" and read(repo, "Файл.txt") == "два\n".encode()
    assert read(repo, "f.txt") == base["f.txt"] and os.path.exists(os.path.join(repo, "old.txt"))
    # повторно те же — --check не пройдёт, и ничего не меняется (остальное тоже не применится)
    sel2 = gc.patch_files(repo, patch)
    ok, err = gc.apply_patch(repo, patch, sel2)
    assert not ok and "--check" in err and "ничего не изменено" in err, err
    assert read(repo, "f.txt") == base["f.txt"] and not os.path.exists(os.path.join(repo, "added.txt"))
    # остальное — применяется
    for f in sel2:
        f.checked = f.path not in ("br[1].txt", "Файл.txt")
    ok, err = gc.apply_patch(repo, patch, sel2)
    assert ok, err
    assert read(repo, "f.txt") == b"a\nB\nc\n" and os.stat(os.path.join(repo, "f.txt")).st_mode & 0o111
    assert read(repo, "new.txt") == b"x\n" and not os.path.exists(os.path.join(repo, "old.txt"))
    assert read(repo, "b.bin") == b"bin\0y" and not os.path.exists(os.path.join(repo, "d", "sp ace.txt"))
    ok, err = gc.apply_patch(repo, patch, [])
    assert not ok and "Ничего" in err
    sh("reset", "-q", "--hard", cwd=repo)
    sh("clean", "-qfd", cwd=repo)

    # обычный diff -u (без «diff --git»)
    plain = os.path.join(tmp, "plain.diff")
    open(plain, "w").write("--- a/f.txt\t2026-01-01\n+++ b/f.txt\t2026-01-02\n@@ -1,2 +1,2 @@\n a\n-b\n+bb\n")
    files = gc.patch_files(repo, plain)
    assert [(f.path, f.kind) for f in files] == [("f.txt", "modified")], files
    # не патч — понятная ошибка
    junk = os.path.join(tmp, "junk.patch")
    open(junk, "w").write("hello\n")
    try:
        gc.patch_files(repo, junk); assert 0
    except ValueError as e:
        assert "No valid patches" in str(e)
    # патч за пределы репозитория — git сам отказывает
    evil = os.path.join(tmp, "evil.patch")
    open(evil, "w").write("diff --git a/../x.txt b/../x.txt\nnew file mode 100644\n--- /dev/null\n"
                          "+++ b/../x.txt\n@@ -0,0 +1 @@\n+boom\n")
    try:
        files = gc.patch_files(repo, evil)
        ok, err = gc.apply_patch(repo, evil, files)
        assert not ok
    except ValueError:
        pass
    assert not os.path.exists(os.path.join(tmp, "x.txt"))
    print("git patch core ok")

    if not QApplication:
        sys.exit(0)
    # ---------- окно и Enter ----------
    import plugins, tclinux, theme
    from settings import Settings
    theme.apply(app, "light")
    plugins.USER_DIR = os.path.join(tmp, "nouser")
    shutil.copy(patch, os.path.join(repo, "change.patch"))
    w = tclinux.MainWindow(repo, tmp, Settings(os.path.join(tmp, "s.json")))
    L = w.lside.current()
    w.set_active(L)
    L.load(repo, select="change.patch")
    from tclinux_plugin_git import patch_dialog
    seen = {}
    warned = []
    QMessageBox.warning = staticmethod(lambda *a, **k: warned.append(str(a[2])))

    def fake_exec(dlg):
        seen["rows"] = [dlg.tree.topLevelItem(i).text(0) for i in range(dlg.tree.topLevelItemCount())]
        seen["roots"] = list(dlg.roots)
        for i in range(dlg.tree.topLevelItemCount()):        # снимем галочку с двоичного
            it = dlg.tree.topLevelItem(i)
            if it.text(0) == "b.bin":
                it.setCheckState(0, Qt.Unchecked)
        seen["note"] = dlg.note.text()
        dlg.check()
        seen["check"] = dlg.note.text()
        dlg.apply()
        return dlg.result()
    patch_dialog.PatchDialog.exec = fake_exec
    L.enter()
    assert L.fs is not None and L.path == repo                                    # не «открылся» как файл
    assert "new.txt  ← old.txt" in seen["rows"] and len(seen["rows"]) == 7, seen
    assert seen["roots"] == [repo] and "отмечено: 6" in seen["note"] and "пройдена" in seen["check"], seen
    assert read(repo, "f.txt") == b"a\nB\nc\n" and read(repo, "b.bin") == base["b.bin"]
    assert "Патч применён" in w.statusBar().currentMessage()
    # правая кнопка: «Применить патч…» на .patch
    L.load(repo, select="change.patch")
    m = w.build_context_menu(L, L.tree.currentItem())
    texts = [a.text().replace("&", "") for a in m.actions()]
    for a in m.actions():
        if a.menu():
            texts += [x.text().replace("&", "") for x in a.menu().actions()]
    assert any("Применить патч" in t for t in texts), texts
    m.deleteLater()
    # не в репозитории — сообщение, окна нет
    out = os.path.join(tmp, "out")
    os.makedirs(out)
    shutil.copy(patch, os.path.join(out, "p.patch"))
    L.load(out, select="p.patch")
    w.rside.current().load(tmp)
    warned.clear()
    seen.clear()
    L.enter()
    assert not seen and warned and "репозитори" in warned[-1], warned
    # соседняя панель в репозитории — туда
    w.rside.current().load(repo)
    sh("reset", "-q", "--hard", cwd=repo)
    sh("clean", "-qfd", "-e", "change.patch", cwd=repo)
    L.load(out, select="p.patch")
    L.enter()
    assert seen["roots"] == [repo] and read(repo, "f.txt") == b"a\nB\nc\n"
    print("git patch window ok")
finally:
    shutil.rmtree(tmp, ignore_errors=True)
