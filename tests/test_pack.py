"""Упаковка в окне: Alt+F5 / Ctrl+F5 (новый архив и дописать), F5 и Ctrl+V в открытый архив (панель
переоткрывается и видит новое), F8 — удалить из архива, F6 в архив — нельзя, вложенный и .gz — только чтение."""
import gzip, os, shutil, sys, tarfile, tempfile, threading, zipfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
try:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtGui import QAction, QShortcut
    from PySide6.QtWidgets import QApplication, QDialog, QMessageBox
except ImportError:
    print("pack skip (нет PySide6)")
    sys.exit(0)

app = QApplication.instance() or QApplication([])
tmp = tempfile.mkdtemp()
try:
    os.environ["HOME"] = os.path.join(tmp, "home")
    os.makedirs(os.environ["HOME"])
    left, right = os.path.join(tmp, "left"), os.path.join(tmp, "right")
    os.makedirs(os.path.join(left, "sub"))
    os.makedirs(right)
    open(os.path.join(left, "a.txt"), "w").write("A")
    open(os.path.join(left, "b.txt"), "w").write("B")
    open(os.path.join(left, "sub", "c.txt"), "w").write("C")
    with gzip.open(os.path.join(right, "one.txt.gz"), "wb") as g:
        g.write(b"x")

    import plugins, tclinux, theme, pack_dialog
    from settings import Settings
    from arcfs import ArchiveFS
    from vfs import LOCAL
    theme.apply(app, "light")
    plugins.USER_DIR = os.path.join(tmp, "nouser")
    st = Settings(os.path.join(tmp, "s.json"))
    w = tclinux.MainWindow(left, right, st)
    w.bg = lambda title, fn, **kw: fn(type("UI", (), {"begin": lambda *a: 0, "progress": lambda *a: 0,
                                                       "end": lambda *a: 0, "ask_overwrite": lambda *a: "overwrite",
                                                       "cancel": threading.Event()})())
    warned = []
    QMessageBox.warning = staticmethod(lambda *a, **k: warned.append(str(a[2]) if len(a) > 2 else str(a)))
    L, R = w.lside.current(), w.rside.current()
    w.set_active(L)

    keys = {x.key().toString() for x in w.findChildren(QShortcut)} | {
        x.shortcut().toString() for x in w.findChildren(QAction)}
    assert {"Alt+F5", "Ctrl+F5"} <= keys, keys

    def select(panel, *names):
        panel.load(panel.path, select=names[0])
        panel.marked = {os.path.join(panel.path, n) for n in names} if len(names) > 1 else set()

    # имя по умолчанию: один файл — без расширения, несколько — имя каталога
    assert pack_dialog.default_name(["/x/a.txt"], "/x") == "a"
    assert pack_dialog.default_name(["/x/a.tar.gz"], "/x") == "a"
    assert pack_dialog.default_name(["/x/a", "/x/b"], "/home/me/proj") == "proj"

    # ---------- Alt+F5: новый архив в соседней панели ----------
    seen = {}

    def run_dialog(fmt_suffix=None, target=None):
        def fake(dlg):
            seen["target"] = dlg.target.text()
            if fmt_suffix:
                dlg.fmt.setCurrentIndex(dlg.fmt.findData(fmt_suffix))
                seen["after_fmt"] = dlg.target.text()
            if target is not None:
                dlg.target.setText(target)
            return QDialog.Accepted
        pack_dialog.PackDialog.exec = fake

    select(L, "a.txt", "sub")
    run_dialog()
    w.op_pack()
    assert seen["target"] == right + "/left.zip", seen
    arc = os.path.join(right, "left.zip")
    with zipfile.ZipFile(arc) as z:
        assert sorted(z.namelist()) == ["a.txt", "sub/", "sub/c.txt"], z.namelist()
    assert R.current_path() == arc                                       # курсор на новом архиве
    # формат меняет расширение в поле; выбор запоминается
    select(L, "b.txt")
    run_dialog(".tar.gz")
    w.op_pack()
    assert seen["target"] == right + "/b.zip" and seen["after_fmt"] == right + "/b.tar.gz", seen
    with tarfile.open(os.path.join(right, "b.tar.gz")) as t:
        assert t.getnames() == ["b.txt"]
    assert Settings(os.path.join(tmp, "s.json"))["pack_format"] == ".tar.gz"
    # без расширения — допишется выбранное; в существующий — добавится
    select(L, "b.txt")
    run_dialog(".zip", target=right + "/left")
    w.op_pack()
    with zipfile.ZipFile(arc) as z:
        assert sorted(z.namelist()) == ["a.txt", "b.txt", "sub/", "sub/c.txt"], z.namelist()
    # каталог вместо имени — архив с именем по умолчанию внутри него
    os.makedirs(os.path.join(right, "dst"))
    run_dialog(".zip", target=os.path.join(right, "dst"))
    w.op_pack()
    assert os.listdir(os.path.join(right, "dst")) == ["b.zip"]

    # ---------- F5 в открытый архив ----------
    R.load(right, select="left.zip")
    R.enter()
    assert isinstance(R.fs, ArchiveFS)
    R.load("/sub", fs=R.fs)
    old_fs = R.fs
    w.set_active(L)
    select(L, "b.txt")
    w.op_transfer(move=False, target=R.uri() + "/")
    assert R.fs is not old_fs and old_fs.closed and R.path == "/sub"     # переоткрыт, остались в /sub
    assert sorted(e.name for e in R.fs.listdir("/sub")) == ["b.txt", "c.txt"]
    with zipfile.ZipFile(arc) as z:
        assert z.read("sub/b.txt") == b"B"
    # F6 в архив — нельзя
    warned.clear()
    w.op_transfer(move=True, target=R.uri() + "/")
    assert warned and "только копированием" in warned[-1] and os.path.exists(os.path.join(left, "b.txt"))
    # Ctrl+V в архив
    select(L, "a.txt")
    w.clip_put(L, cut=True)
    w.clip_paste(R)
    assert os.path.exists(os.path.join(left, "a.txt"))                    # вырезали — а в архив только копия
    assert "a.txt" in [e.name for e in R.fs.listdir("/sub")]
    w.file_clip = None
    app.clipboard().clear()
    # меню правой кнопки: «Упаковать», «Вставить» в архиве доступна
    m = w.build_context_menu(L, L.tree.currentItem())
    assert any("Упаковать" in a.text().replace("&", "") for a in m.actions())
    m.deleteLater()

    # ---------- F8 в архиве ----------
    asked = []
    answer = [QMessageBox.No]
    QMessageBox.exec = lambda box: (asked.append(box.text()), answer[0])[1]
    w.set_active(R)
    R.load("/sub", fs=R.fs, select="b.txt")
    row = R.tree.indexOfTopLevelItem(R.tree.currentItem())
    w.op_delete()
    assert "left.zip" in asked[-1] and "b.txt" in [e.name for e in R.fs.listdir("/sub")]   # «Нет» — ничего
    answer[0] = QMessageBox.Yes
    warned.clear()
    QTest.keyClick(R.tree, Qt.Key_Delete)
    assert not warned and sorted(e.name for e in R.fs.listdir("/sub")) == ["a.txt", "c.txt"], (warned, R.fs.listdir("/sub"))
    assert R.path == "/sub" and R.tree.indexOfTopLevelItem(R.tree.currentItem()) == row    # курсор рядом
    m = w.build_context_menu(R, R.tree.currentItem())
    on = {a.text().replace("&", "").split("…")[0]: a.isEnabled() for a in m.actions()}
    assert on["Удалить"] and on["Переименовать"] and not on["Групповое переименование"], on
    m.deleteLater()
    # Shift+F6 и F7 в архиве: курсор — на новое имя
    reply = [None]
    w.ask_text = lambda *a, **k: reply[0]
    R.load("/sub", fs=R.fs, select="a.txt")
    ls = lambda p: sorted(e.name for e in R.fs.listdir(p))
    for reply[0] in (None, "", "a.txt"):                                 # отмена, пусто, то же имя
        fs0 = R.fs
        w.op_rename()
        assert R.fs is fs0
    reply[0] = "z.txt"
    w.op_rename()
    assert not warned and ls("/sub") == ["c.txt", "z.txt"] and R.current_path() == "/sub/z.txt", warned
    reply[0] = "c.txt"
    w.op_rename()
    assert "уже есть" in warned.pop() and ls("/sub") == ["c.txt", "z.txt"]
    reply[0] = "a.txt"
    w.op_rename()
    reply[0] = "n1/n2"
    w.op_mkdir()
    assert not warned and ls("/sub/n1") == ["n2"] and R.current_path() == "/sub/n1", warned
    w.op_mkdir()
    assert "уже есть" in warned.pop()
    m = w.build_context_menu(R, None)
    assert [a.isEnabled() for a in m.actions() if "каталог" in a.text()] == [True]
    m.deleteLater()
    w.op_transfer(move=True)                                             # F6 наружу — по-прежнему нельзя
    assert "не поддерживается" in w.statusBar().currentMessage()
    w.op_delete()
    R.load("/", fs=R.fs, select="sub")
    reply[0] = "sub2"
    w.op_rename()
    assert ls("/sub2") == ["a.txt", "c.txt"] and R.current_path() == "/sub2"
    reply[0] = "sub"
    w.op_rename()
    R.load("/sub", fs=R.fs)
    assert not warned, warned
    R.marked = {"/sub/a.txt", "/sub/c.txt"}
    w.op_delete()
    assert R.path == "/sub" and R.fs.listdir("/sub") == []               # опустевшая папка осталась
    L.load("/sub", fs=R.fs)                                              # вторая панель — в удаляемой папке
    w.set_active(R)
    R.load("/", fs=R.fs, select="sub")
    w.op_delete()
    assert L.path == "/" and sorted(e.name for e in L.fs.listdir("/")) == ["a.txt", "b.txt"]
    L.load(left, fs=LOCAL)
    # всё до последнего файла — и пустой tar остаётся открытым
    R.load(right, fs=LOCAL, select="b.tar.gz")
    R.enter()
    R.load("/", fs=R.fs, select="b.txt")
    w.op_delete()
    assert not warned and isinstance(R.fs, ArchiveFS) and R.fs.listdir("/") == [], warned

    # ---------- только чтение: .gz и вложенный архив ----------
    R.load(right, fs=LOCAL, select="one.txt.gz")
    R.enter()
    assert isinstance(R.fs, ArchiveFS)
    warned.clear()
    w.set_active(L)
    select(L, "b.txt")
    w.op_transfer(move=False, target=R.uri() + "/")
    assert warned and "только для чтения" in warned[-1], warned
    w.set_active(R)
    R.load("/", fs=R.fs, select="one.txt")
    n = len(asked)
    w.op_delete()
    assert "только для чтения" in warned[-1] and len(asked) == n          # и удалять — не спрашивая
    for op in (w.op_rename, w.op_mkdir):
        warned.clear()
        op()
        assert "только для чтения" in warned[-1], warned
    w.set_active(L)
    shutil.copy(arc, os.path.join(left, "inner.zip"))
    with zipfile.ZipFile(os.path.join(right, "outer.zip"), "w") as z:
        z.write(os.path.join(left, "inner.zip"), "inner.zip")
    R.load(right, fs=LOCAL, select="outer.zip")
    R.enter()
    R.load("/", fs=R.fs, select="inner.zip")
    R.enter()
    assert len(R.fs.chain()) == 3
    warned.clear()
    w.op_transfer(move=False, target=R.uri() + "/")
    assert warned and "внутри другого архива" in warned[-1], warned
    R.load(right, fs=LOCAL)
    w.gc_archives()

    # ---------- архив «на сервере»: скачать, собрать, залить атомарно (права — как были) ----------
    from vfs import LocalFS, REGISTRY

    class Remote(LocalFS):
        local, scheme, alias, prefix = False, "sftp", "fake@host", "sftp://fake@host"

        def uri(self, path):
            return self.prefix + path
    rfs = Remote()
    REGISTRY.add(rfs.prefix, rfs)
    rarc = os.path.join(right, "remote.tar.gz")
    errs = w.pack_into(LOCAL, [os.path.join(left, "a.txt")], rfs, rarc)
    assert not errs and tarfile.open(rarc).getnames() == ["a.txt"], errs
    os.chmod(rarc, 0o600)
    import arcwrite
    rm = lambda *p: w.rewrite_archive(rfs, rarc, "x", lambda ui, loc, lab: arcwrite.Deleter(ui, loc, p, lab))
    assert not w.pack_into(LOCAL, [os.path.join(left, "b.txt")], rfs, rarc)
    assert not rm("/b.txt") and tarfile.open(rarc).getnames() == ["a.txt"]
    assert rm("/b.txt")
    errs = w.pack_into(LOCAL, [os.path.join(left, "sub")], rfs, rarc, "deep")
    assert not errs and sorted(tarfile.open(rarc).getnames()) == ["a.txt", "deep/sub", "deep/sub/c.txt"], errs
    assert oct(os.stat(rarc).st_mode & 0o777) == "0o600"
    assert not [f for f in os.listdir(right) if "tclinux-tmp" in f]
    before = open(rarc, "rb").read()
    errs = w.pack_into(LOCAL, [os.path.join(left, "нет")], rfs, rarc)  # ошибка — на сервер ничего не льём
    assert errs and open(rarc, "rb").read() == before, errs
    REGISTRY.remove(rfs)
    print("pack window ok")
finally:
    app.clipboard().clear()
    shutil.rmtree(tmp, ignore_errors=True)
