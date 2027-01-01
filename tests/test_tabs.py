"""Вкладки и активная панель: клик по вкладке неактивной стороны делает эту сторону активной,
а программное переключение вкладки (Ctrl+Shift+↑ — каталог в соседнюю панель) фокус не уводит."""
import os, shutil, sys, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
try:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
except ImportError:
    print("tabs skip (нет PySide6)")
    sys.exit(0)

app = QApplication.instance() or QApplication([])
tmp = tempfile.mkdtemp()
try:
    os.environ["HOME"] = os.path.join(tmp, "home")
    os.makedirs(os.environ["HOME"])
    d = os.path.join(tmp, "d")
    for n in ("one", "two"):
        os.makedirs(os.path.join(d, n))

    import plugins, tclinux, theme
    from settings import Settings
    theme.apply(app, "light")
    plugins.USER_DIR = os.path.join(tmp, "nouser")
    w = tclinux.MainWindow(d, d, Settings(os.path.join(tmp, "s.json")))
    w.show()
    w.activateWindow()
    QTest.qWaitForWindowActive(w)
    LS, RS = w.lside, w.rside
    for side in (LS, RS):
        side.add_tab(os.path.join(d, "one"))
        side.add_tab(os.path.join(d, "two"))
        side.bar.setCurrentIndex(0)
    app.processEvents()

    def click(side, i, button=Qt.LeftButton):
        QTest.mouseClick(side.bar, button, Qt.NoModifier, side.bar.tabRect(i).center())
        app.processEvents()

    def check(side, i):
        p = side.panels()[i]
        assert side.current() is p and side.stack.currentWidget() is p
        assert w.active is p
        assert [x for x in w.all_panels() if x.is_active] == [p]
        assert app.focusWidget() is p.tree, app.focusWidget()
        assert w.cmd_label.text() == p.uri() + ">"

    def activate(side):
        w.set_active(side.current())
        side.current().tree.setFocus()

    for a, b in ((LS, RS), (RS, LS)):
        activate(a)
        click(b, 1); check(b, 1)                 # другая вкладка соседней стороны
        activate(a)
        click(b, 1); check(b, 1)                 # и уже открытая вкладка — тоже
        click(b, 2); check(b, 2)                 # в своей стороне — как раньше

    activate(LS)
    w.cmd.setFocus() if hasattr(w, "cmd") else None
    RS.bar.setCurrentIndex(0)                    # программно — активная сторона не меняется
    assert w.active is LS.current()
    activate(LS)
    w.op_open_in_tab(other_side=True)            # Ctrl+Shift+↑
    assert w.active is LS.current() and app.focusWidget() is LS.current().tree
    n = RS.bar.count()
    click(RS, 1, Qt.MiddleButton)                # закрыли вкладку соседней стороны средней кнопкой
    assert RS.bar.count() == n - 1 and w.active is LS.current()
    print("tabs ok")
finally:
    shutil.rmtree(tmp, ignore_errors=True)
