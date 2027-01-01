"""Групповое переименование (Ctrl+M): маски [N] [E] [C] [P] [Y]…, части имени, найти/заменить
(текст и регулярки), регистр; ошибки (дубликаты, занятые имена, плохие имена); обмен и цепочки
через временные имена; сбой посередине — откат; «Откатить последнее»; окно и панель."""
import os, shutil, sys, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

import renamer
from renamer import Item, Options, preview
from vfs import LOCAL

tmp = tempfile.mkdtemp()


def names(items):
    return [it.name for it in items]


def ls(d):
    return sorted(os.listdir(d))


try:
    # ---------- маски ----------
    assert renamer.split_name("a.tar.gz", False) == ("a.tar", "gz")
    assert renamer.split_name(".bashrc", False) == (".bashrc", "")
    assert renamer.split_name("dir.d", True) == ("dir.d", "")
    mt = time.mktime((2026, 3, 7, 9, 5, 2, 0, 0, -1))
    its = [Item("/p/Photo_001.JPG", mtime=mt), Item("/p/Отчёт.txt", mtime=mt), Item("/p/src", True, mt)]
    preview(its, Options("[N]", "[E]"))
    assert names(its) == ["Photo_001.JPG", "Отчёт.txt", "src"] and not any(it.changed for it in its)
    preview(its, Options("[N2-4]_[N-3-]", "[E1]"))
    assert names(its) == ["hot_001.J", "тчё_чёт.t", "rc_src"], names(its)
    preview(its, Options("[N3]|[N2-]", ""))
    assert names(its) == ["o|hoto_001", "ч|тчёт", "c|rc"], names(its)
    preview(its, Options("[P]-[C]", "[E]", start=9, step=2, digits=3))
    assert names(its) == ["p-009.JPG", "p-011.txt", "p-013"], names(its)
    preview(its, Options("[Y]-[M]-[D]_[h][m][s] [[x]]", "[E]"))
    assert its[0].name == "2026-03-07_090502 [x].JPG", its[0].name
    preview(its, Options("[C]", "", start=-1, step=1, digits=2))
    assert names(its) == ["-01", "00", "01"]
    # найти/заменить и регистр
    preview(its, Options(search="_0", replace="-"))
    assert its[0].name == "Photo-01.JPG"
    preview(its, Options(search="photo", replace="img"))              # без регистра — по умолчанию
    assert its[0].name == "img_001.JPG"
    preview(its, Options(search="photo", replace="img", case_sensitive=True))
    assert its[0].name == "Photo_001.JPG"
    preview(its, Options(search=r"(\w+)_(\d+)", replace=r"\2-\1", regex=True))
    assert its[0].name == "001-Photo.JPG", its[0].name
    try:
        preview(its, Options(search="(", regex=True)); assert 0
    except ValueError as e:
        assert "Регулярное" in str(e)
    for case, want in (("upper", "PHOTO_001.JPG"), ("lower", "photo_001.jpg"), ("first", "Photo_001.jpg"),
                       ("title", "Photo_001.Jpg")):
        preview(its, Options(case=case))
        assert its[0].name == want, (case, its[0].name)
    preview(its, Options(case="title"))
    assert its[1].name == "Отчёт.Txt"

    # ошибки строк
    its = [Item("/p/a.txt"), Item("/p/b.txt"), Item("/p/c.txt")]
    preview(its, Options("x", "txt"))
    assert all("то же имя" in it.error for it in its), its
    preview(its, Options("[N]", ""), exists=lambda p: p == "/p/a")
    assert its[0].error == "такое имя уже есть" and not its[1].error
    preview(its, Options("..", ""))
    assert all(it.error for it in its)
    preview(its, Options("a/b", ""))
    assert "«/»" in its[0].error
    preview(its, Options("", ""))
    assert its[0].error == "пустое имя"
    preview(its, Options("[N]" * 300, "[E]"))
    assert "255" in its[0].error
    # в имя того из группы, кто остаётся на месте — конфликт; кто уходит (обмен) — нет
    preview(its, Options("[N]", "[E]", search="a", replace="b"))
    assert its[0].name == "b.txt" and "не переименовывается" in its[0].error and not its[1].error
    its2 = [Item("/p/a.txt"), Item("/p/b.txt")]                        # a->b, b->c: b уходит — можно
    preview(its2, Options("[N]", "[E]", search=r"^b", replace="c", regex=True))
    preview(its2, Options("[N]", "[E]", search=r"^(a|b)", replace=r"z\1", regex=True))
    assert not any(it.error for it in its2) and names(its2) == ["za.txt", "zb.txt"]
    print("multirename masks ok")

    # ---------- на диске ----------
    d = os.path.join(tmp, "d")
    os.makedirs(os.path.join(d, "sub"))
    for n in ("a.txt", "b.txt", "c.txt", "keep.md"):
        open(os.path.join(d, n), "w").write(n)
    P = lambda *n: [os.path.join(d, x) for x in n]

    # обмен a <-> b
    its = [Item(p) for p in P("a.txt", "b.txt")]
    its[0].name, its[1].name = "b.txt", "a.txt"
    n, err, undo = renamer.apply(LOCAL, its)
    assert n == 2 and not err and open(os.path.join(d, "a.txt")).read() == "b.txt"
    assert not [f for f in os.listdir(d) if f.startswith(".tclinux-rename")]
    n, err = renamer.undo(LOCAL, undo)
    assert n == 2 and not err and open(os.path.join(d, "a.txt")).read() == "a.txt", (n, err)
    # цепочка a->b, b->c, c->d
    its = [Item(p) for p in P("a.txt", "b.txt", "c.txt")]
    for it, new in zip(its, ("b.txt", "c.txt", "d.txt")):
        it.name = new
    n, err, undo = renamer.apply(LOCAL, its)
    assert not err and ls(d) == ["b.txt", "c.txt", "d.txt", "keep.md", "sub"]
    assert open(os.path.join(d, "d.txt")).read() == "c.txt"
    renamer.undo(LOCAL, undo)
    assert ls(d) == ["a.txt", "b.txt", "c.txt", "keep.md", "sub"] and open(os.path.join(d, "a.txt")).read() == "a.txt"
    # маска + счётчик, папка тоже
    its = [Item(p) for p in P("a.txt", "b.txt", "c.txt")] + [Item(os.path.join(d, "sub"), True)]
    preview(its, Options("file-[C]", "[E]", digits=2), exists=lambda p: os.path.basename(p) in os.listdir(d))
    assert names(its) == ["file-01.txt", "file-02.txt", "file-03.txt", "file-04"], names(its)
    n, err, undo = renamer.apply(LOCAL, its)
    assert n == 4 and ls(d) == ["file-01.txt", "file-02.txt", "file-03.txt", "file-04", "keep.md"]
    renamer.undo(LOCAL, undo)
    assert ls(d) == ["a.txt", "b.txt", "c.txt", "keep.md", "sub"]
    # с ошибками — ничего не делаем
    its = [Item(p) for p in P("a.txt", "b.txt")]
    preview(its, Options("same", "txt"))
    assert renamer.apply(LOCAL, its)[0] == 0 and ls(d) == ["a.txt", "b.txt", "c.txt", "keep.md", "sub"]
    # имя появилось, пока работали — стоп, сделанное откатено
    its = [Item(p) for p in P("a.txt", "b.txt")]
    its[0].name, its[1].name = "x.txt", "keep.md"
    n, err, _ = renamer.apply(LOCAL, its)
    assert n == 0 and "появился" in err and "откатено" in err and ls(d) == ["a.txt", "b.txt", "c.txt", "keep.md",
                                                                             "sub"], (err, ls(d))
    # сбой ФС на третьем шаге — откат первых двух
    class Flaky:
        local = True

        def __init__(self):
            self.n = 0

        def lstat(self, p):
            return LOCAL.lstat(p)

        def rename(self, a, b):
            self.n += 1
            if self.n == 3:
                raise PermissionError(13, "Permission denied")
            os.rename(a, b)
    its = [Item(p) for p in P("a.txt", "b.txt", "c.txt")]
    for it, new in zip(its, ("1.txt", "2.txt", "3.txt")):
        it.name = new
    n, err, _ = renamer.apply(Flaky(), its)
    assert n == 0 and "Permission denied" in err and ls(d) == ["a.txt", "b.txt", "c.txt", "keep.md", "sub"], ls(d)
    # откат: файла уже нет — ничего не трогаем
    its = [Item(p) for p in P("a.txt")]
    its[0].name = "z.txt"
    _, _, undo = renamer.apply(LOCAL, its)
    os.rename(os.path.join(d, "z.txt"), os.path.join(d, "y.txt"))
    n, err = renamer.undo(LOCAL, undo)
    assert n == 0 and "уже нет" in err and "y.txt" in ls(d)
    os.rename(os.path.join(d, "y.txt"), os.path.join(d, "a.txt"))
    print("multirename disk ok")

    # ---------- окно ----------
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QAction, QShortcut
        from PySide6.QtWidgets import QApplication, QDialog, QMessageBox
    except ImportError:
        print("multirename window skip (нет PySide6)")
        sys.exit(0)
    app = QApplication.instance() or QApplication([])
    os.environ["HOME"] = os.path.join(tmp, "home")
    os.makedirs(os.environ["HOME"])
    import plugins, tclinux, theme, rename_dialog
    from settings import Settings
    theme.apply(app, "light")
    plugins.USER_DIR = os.path.join(tmp, "nouser")
    st = Settings(os.path.join(tmp, "s.json"))
    w = tclinux.MainWindow(d, tmp, st)
    warned = []
    QMessageBox.warning = staticmethod(lambda *a, **k: warned.append(str(a[2])))
    keys = {x.key().toString() for x in w.findChildren(QShortcut)} | {
        x.shortcut().toString() for x in w.findChildren(QAction)}
    assert "Ctrl+M" in keys
    L = w.lside.current()
    w.set_active(L)
    L.load(d, select="a.txt")
    L.marked = set(P("a.txt", "b.txt", "c.txt"))
    seen = {}

    def run(setup):
        def fake(dlg):
            seen["rows"] = dlg.tree.topLevelItemCount()
            setup(dlg)
            dlg.refresh()
            seen["ok"] = dlg.ok.isEnabled()
            seen["note"] = dlg.note.text()
            if getattr(setup, "undo", False):
                dlg._undo()
            elif dlg.ok.isEnabled():
                dlg._accept()
            return dlg.result()
        rename_dialog.RenameDialog.exec = fake
        w.op_multirename()

    def photo(dlg):
        dlg.name_mask.setText("doc_[C]")
        dlg.digits.setValue(3)
    run(photo)
    assert seen["rows"] == 3 and "Будет переименовано: 3 из 3" in seen["note"], seen
    assert ls(d) == ["doc_001.txt", "doc_002.txt", "doc_003.txt", "keep.md", "sub"], ls(d)
    assert L.current_path() == os.path.join(d, "doc_001.txt")                 # курсор — на том же файле
    assert L.marked == set(P("doc_001.txt", "doc_002.txt", "doc_003.txt"))   # пометки — тоже
    assert st["multirename"]["name_mask"] == "doc_[C]" and st["multirename"]["digits"] == 3
    assert "Откатить последнее" in w.statusBar().currentMessage()
    # конфликт с существующим — кнопка выключена, на диске ничего
    def clash(dlg):
        dlg.name_mask.setText("keep")
        dlg.ext_mask.setText("md")
    L.marked = set(P("doc_001.txt"))
    L.load(d, select="doc_001.txt", keep_marks=True)
    L.marked = set()
    run(clash)
    assert not seen["ok"] and "Ошибок: 1" in seen["note"] and "doc_001.txt" in ls(d)
    # откат последнего — через то же окно

    def undo_setup(dlg):
        assert dlg.undo_btn.isEnabled()
    undo_setup.undo = True
    run(undo_setup)
    assert ls(d) == ["a.txt", "b.txt", "c.txt", "keep.md", "sub"], ls(d)
    # плохая регулярка — сообщение, кнопка выключена
    def badrx(dlg):
        dlg.search.setText("(")
        dlg.regex.setChecked(True)
    L.load(d, select="a.txt")
    run(badrx)
    assert not seen["ok"] and "Регулярное" in seen["note"]
    st["multirename"] = {}
    # в архиве — нельзя
    import zipfile
    with zipfile.ZipFile(os.path.join(tmp, "z.zip"), "w") as z:
        z.writestr("x.txt", "x")
    L.load(tmp, select="z.zip")
    L.enter()
    seen.clear()
    w.op_multirename()
    assert not seen and "внутри архива не поддерживается" in w.statusBar().currentMessage()
    print("multirename window ok")
finally:
    shutil.rmtree(tmp, ignore_errors=True)
