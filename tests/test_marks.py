"""Выделение группами, как в TC: Num* — инвертировать (файлы), Ctrl+A / Ctrl+Num+ — всё,
Ctrl+Num- — снять всё, Num+ / Num- — по маске (папки — маской с «/» на конце)."""
import os, shutil, sys, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
try:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
except ImportError:
    print("marks skip (нет PySide6)")
    sys.exit(0)

app = QApplication.instance() or QApplication([])
tmp = tempfile.mkdtemp()
try:
    os.environ["HOME"] = os.path.join(tmp, "home")
    os.makedirs(os.environ["HOME"])
    d = os.path.join(tmp, "d")
    os.makedirs(os.path.join(d, "src"))
    os.makedirs(os.path.join(d, "lib"))
    for n in ("a.php", "b.PHP", "c.js", "README", ".env"):
        open(os.path.join(d, n), "w").write(n)

    import plugins, tclinux, theme
    from settings import Settings
    theme.apply(app, "light")
    plugins.USER_DIR = os.path.join(tmp, "nouser")
    w = tclinux.MainWindow(d, d, Settings(os.path.join(tmp, "s.json")))
    L = w.lside.current()
    w.set_active(L)
    L.tree.setFocus()
    names = lambda: sorted(os.path.basename(p) for p in L.marked)
    KP = Qt.KeypadModifier

    QTest.keyClick(L.tree, Qt.Key_Asterisk, KP)                       # ничего не было — все файлы (скрытые .env не видны — не трогаем)
    assert names() == ["README", "a.php", "b.PHP", "c.js"], names()
    assert "файлов: 4 из 4" in L.status.text() and "папок: 0" in L.status.text()
    L.marked.add(os.path.join(d, "src")); L.marked.discard(os.path.join(d, "c.js"))
    QTest.keyClick(L.tree, Qt.Key_Asterisk, KP)                       # инверсия: папки не трогаем
    assert names() == ["c.js", "src"], names()
    QTest.keyClick(L.tree, Qt.Key_Minus, KP | Qt.ControlModifier)
    assert names() == []
    QTest.keyClick(L.tree, Qt.Key_A, Qt.ControlModifier)
    assert names() == ["README", "a.php", "b.PHP", "c.js", "lib", "src"], names()
    QTest.keyClick(L.tree, Qt.Key_Minus, KP | Qt.ControlModifier)
    QTest.keyClick(L.tree, Qt.Key_Plus, KP | Qt.ControlModifier)
    assert len(names()) == 6
    L.mark_all(False)
    # обычная «*» (Shift+8) — не выделение
    QTest.keyClick(L.tree, Qt.Key_Asterisk, Qt.ShiftModifier)
    assert names() == []

    # Num+ / Num- с маской (без учёта регистра); *.* — все файлы, «/» — папки
    asked = []
    w.ask_text = lambda title, label, text="", allow_empty=False: (asked.append(text), answer[0])[1]
    answer = ["*.php"]
    QTest.keyClick(L.tree, Qt.Key_Plus, KP)
    assert names() == ["a.php", "b.PHP"] and asked == ["*.*"], (names(), asked)
    answer = ["src/; *.js"]
    QTest.keyClick(L.tree, Qt.Key_Plus, KP)
    assert names() == ["a.php", "b.PHP", "c.js", "src"] and asked[-1] == "*.php"   # прошлая маска
    answer = ["b*"]
    QTest.keyClick(L.tree, Qt.Key_Minus, KP)
    assert names() == ["a.php", "c.js", "src"], names()
    answer = ["*.*"]
    L.mark_all(False)
    w.op_mark_mask(True)
    assert names() == ["README", "a.php", "b.PHP", "c.js"], names()        # и без расширения
    answer = ["*/"]
    w.op_mark_mask(True)
    assert "lib" in names() and "src" in names()
    answer = [""]                                                                   # отмена — ничего
    before = names()
    w.op_mark_mask(False)
    assert names() == before
    # меню «Выделение» включено
    m = [a.menu() for a in w.menuBar().actions() if a.text() == "&Выделение"][0]
    assert m.isEnabled() and len([a for a in m.actions() if a.text()]) == 5
    print("marks ok")
finally:
    shutil.rmtree(tmp, ignore_errors=True)
