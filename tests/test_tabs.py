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
    RS.bar.setCurrentIndex(0)                    # программно — активная сторона не меняется
    assert w.active is LS.current()
    activate(LS)
    w.op_open_in_tab(other_side=True)            # Ctrl+Shift+↑
    assert w.active is LS.current() and app.focusWidget() is LS.current().tree
    # закреплённая вкладка: меню, Ctrl+W, средняя кнопка, «Закрыть остальные», запоминается
    def act(side, i, name):
        next(a for a in side.tab_menu(i).actions() if a.text() == name).trigger()
    n, P = RS.bar.count(), RS.panels()[1]
    act(RS, 1, "Закрепить")
    assert P.pinned and RS.state()[0][1]["pinned"] is True and "pinned" not in RS.state()[0][0]
    from settings import clean_tabs
    assert [t.get("pinned") for t in clean_tabs(RS.state()[0])][:2] == [None, True]
    px = RS.bar.grab().toImage()
    r = RS.bar.tabRect(1)
    assert px.pixelColor(r.x() + 4, r.center().y()).name() == theme.LIGHT["PIN"].lower()
    assert not next(a for a in RS.tab_menu(1).actions() if a.text() == "Закрыть").isEnabled()
    click(RS, 1, Qt.MiddleButton)
    assert RS.bar.count() == n and "закреплена" in w.statusBar().currentMessage()
    click(RS, 1); w.op_close_tab()
    assert RS.bar.count() == n and RS.current() is P
    extra = RS.add_tab(d); RS.add_tab(d)
    act(RS, RS.index_of(extra), "Закрыть остальные")
    assert RS.panels() == [P, extra]
    RS.close_tab(1)
    assert RS.bar.count() == 1 and RS.bar.isVisible()               # одна, но закреплена — полоса нужна
    act(RS, 0, "Открепить")
    assert not P.pinned and not RS.bar.isVisible()
    while RS.bar.count() < n:
        RS.add_tab(os.path.join(d, "two"))
    activate(LS)
    w.statusBar().clearMessage()
    n = RS.bar.count()
    click(RS, 1, Qt.MiddleButton)                # закрыли вкладку соседней стороны средней кнопкой
    assert RS.bar.count() == n - 1 and w.active is LS.current()

    # ---------- Ctrl+W на единственной вкладке ----------
    import zipfile
    from PySide6.QtGui import QAction
    from vfs import LOCAL, REGISTRY, LocalFS

    class Remote(LocalFS):
        local, scheme, alias, prefix = False, "sftp", "fake@host", "sftp://fake@host"
        def uri(self, path):
            return self.prefix + path
        def close(self):
            closed.append(self)
    closed = []
    rfs = Remote()
    REGISTRY.add(rfs.prefix, rfs)
    home = os.environ["HOME"]
    for side in (LS, RS):
        side.close_others(0)
        REGISTRY.add(rfs.prefix, rfs)
        closed.clear()
        activate(side)
        side.current().load(d, fs=rfs)
        other = (RS if side is LS else LS).current()
        was = other.fs, other.path
        QTest.keyClick(side.current().tree, Qt.Key_W, Qt.ControlModifier)
        app.processEvents()
        assert side.bar.count() == 1 and side.current().fs is LOCAL and side.current().path == home
        check(side, 0)                                         # активна и с фокусом, соседняя не тронута
        assert (other.fs, other.path) == was 
        assert closed == [rfs] and REGISTRY.find(rfs.prefix) is None      # сервер больше не нужен — отключились
        w.op_close_tab()                                       # на диске — как раньше, ничего
        assert side.bar.count() == 1 and side.current().path == home
    # вкладок две — обычное закрытие, без выхода в ~
    REGISTRY.add(rfs.prefix, rfs)
    closed.clear()
    LS.add_tab(d, fs=rfs); activate(LS)
    LS.add_tab(d, fs=rfs)
    w.op_close_tab()
    app.processEvents()
    assert LS.bar.count() == 2 and LS.current().fs is rfs and not closed  # есть ещё вкладка — не рвём
    # сервер открыт и в соседней панели (в архиве на нём) — тоже
    with zipfile.ZipFile(os.path.join(d, "r.zip"), "w") as z:
        z.writestr("f", "1")
    RS.current().load(d, fs=rfs, select="r.zip")
    RS.current().enter()
    assert tclinux.scheme(RS.current().fs) == "arc" and tclinux.server_of(RS.current().fs) is rfs
    w.op_close_tab(); app.processEvents()
    assert not closed and LS.bar.count() == 1
    # файл с сервера на правке: «Нет» — остаёмся, «Да» — отключаемся; последняя правка успевает
    from PySide6.QtWidgets import QMessageBox
    asked, answer, opened = [], [QMessageBox.No], []
    QMessageBox.question = staticmethod(lambda *a, **k: (asked.append(a[2]), answer[0])[1])
    w.open_in_editor = lambda fs, p: opened.append(p)
    open(os.path.join(d, "e.txt"), "w").write("1")
    RS.current().load(d, fs=rfs)
    w.open_remote(rfs, os.path.join(d, "e.txt"), editor=True)
    open(opened[0], "w").write("правка")
    os.utime(opened[0], (1, 1))
    activate(RS)
    w.op_close_tab(); app.processEvents()
    assert len(asked) == 1 and "e.txt" in asked[0] and not closed and RS.current().path == home
    assert open(os.path.join(d, "e.txt")).read() == "правка"
    answer[0] = QMessageBox.Yes
    RS.current().load(d, fs=rfs); activate(RS)
    # в буфере файлы с сервера — держим соединение, пока не вставят
    RS.current().load(d, fs=rfs, select="e.txt")
    w.clip_put(RS.current(), cut=False)
    w.op_close_tab(); app.processEvents()
    assert not closed and "в буфере" in w.statusBar().currentMessage()
    w.file_clip = None
    RS.current().load(d, fs=rfs); activate(RS)
    w.op_close_tab(); app.processEvents()
    assert closed == [rfs] and not w.watches and len(asked) == 2
    # из архива — в его папку, курсор на нём
    arc = os.path.join(d, "a.zip")
    with zipfile.ZipFile(arc, "w") as z:
        z.writestr("x/y", "1")
    activate(LS)
    LS.current().load(d, fs=LOCAL, select="a.zip")
    LS.current().enter()
    LS.current().load("/x", fs=LS.current().fs)
    w.op_close_tab()
    assert LS.bar.count() == 1 and LS.current().path == d and LS.current().current_path() == arc
    print("tabs ok")
finally:
    app.clipboard().clear()                                  # иначе Qt удалит его после Python — падение на выходе
    shutil.rmtree(tmp, ignore_errors=True)
