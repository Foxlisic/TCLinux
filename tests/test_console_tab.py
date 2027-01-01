"""Консоль вкладкой (Ctrl+Shift+O): вкладки и панели с клавиатуры, её каталог — каталог панели, команды над
файлами её не трогают, закрытие, на всё окно, запоминание; make и git — в консоли (F9), где именно."""
import os, shutil, sys, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
try:
    from PySide6.QtCore import QEvent, QEventLoop, Qt, QTimer
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QMessageBox
except ImportError:
    print("console tab skip (нет PySide6)")
    sys.exit(0)

app = QApplication.instance() or QApplication([])
tmp = os.path.realpath(tempfile.mkdtemp())
w = None
try:
    os.environ["HOME"] = os.path.join(tmp, "home")
    os.makedirs(os.environ["HOME"])
    os.environ["SHELL"] = "/bin/bash" if os.path.exists("/bin/bash") else "/bin/sh"
    open(os.path.join(os.environ["HOME"], ".bashrc"), "w").write("PS1='$ '\nHISTCONTROL=ignorespace\n")
    # «make» — свой: в песочнице его может не быть, а проверяем мы запуск, а не его
    bindir = os.path.join(tmp, "bin")
    os.makedirs(bindir)
    open(os.path.join(bindir, "make"), "w").write('#!/bin/sh\necho "MAKE[$*] в $(pwd)"\ntouch "built-$1"\nsleep "${SLOW:-0}"\n')
    os.chmod(os.path.join(bindir, "make"), 0o755)
    os.environ["PATH"] = bindir + ":" + os.environ["PATH"]
    import plugins, tclinux, theme
    from settings import Settings
    from tclinux import ConsolePanel
    theme.apply(app, "light")
    plugins.USER_DIR = os.path.join(tmp, "nouser")
    one, two = os.path.join(tmp, "one"), os.path.join(tmp, "two")
    for d in (one, two, os.path.join(one, "sub")):
        os.makedirs(d)
    open(os.path.join(one, "Makefile"), "w").write("all:\n\ttrue\n")
    open(os.path.join(one, "file.txt"), "w").write("x")
    conf = os.path.join(tmp, "s.json")
    warned, asked, answer = [], [], [QMessageBox.Yes]
    QMessageBox.warning = staticmethod(lambda *a, **k: warned.append(str(a[2])))
    QMessageBox.question = staticmethod(lambda *a, **k: (asked.append(str(a[2])), answer[0])[1])

    def window(*a):
        x = tclinux.MainWindow(*a, Settings(conf))
        x.resize(1000, 500)
        x.show()
        x.activateWindow()
        QTest.qWaitForWindowActive(x)
        return x
    w = window(one, two)
    LS, RS = w.lside, w.rside
    L, R = LS.current(), RS.current()
    w.set_active(L)
    L.tree.setFocus()
    N, S, K = Qt.NoModifier, Qt.ShiftModifier, Qt.ControlModifier

    def wait(ms):
        loop = QEventLoop()
        QTimer.singleShot(ms, loop.quit)
        loop.exec()

    def until(cond, what, sec=15):
        t = time.monotonic()
        while not cond():
            assert time.monotonic() - t < sec, (what, [c.screen.display()[:8] for c in w.consoles()], w.statusBar().currentMessage())
            wait(20)

    def idle(p):
        c = p.console
        return c.shell is not None and not c.shell.busy() and c.screen.display()[c.screen.y] == "$"

    def text(c):
        return c.screen.text((0, 0), (c.screen.total() - 1, c.screen.cols))

    def typ(p, s):
        QTest.keyClicks(p.console, s)
        QTest.keyClick(p.console, Qt.Key_Return)

    # ---------- открыть ----------
    QTest.keyClick(L.tree, Qt.Key_O, K | S)
    T = LS.current()
    assert isinstance(T, ConsolePanel) and w.active is T and LS.bar.count() == 2 and w.fkeys.isVisible()
    until(lambda: idle(T), "нет приглашения")
    assert app.focusWidget() is T.console and T.console.shell.cwd() == one and T.path == one
    img = T.console.viewport().grab().toImage()
    assert img.pixelColor(img.width() - 5, img.height() - 5).name() == "#000000"      # чёрная и в светлой теме
    w.grab()
    # cd — и заголовок, вкладка, путь панели следом; F5 соседней панели копирует сюда
    typ(T, "cd sub")
    until(lambda: T.path == one + "/sub", "cd")
    assert T.header.text().startswith(one + "/sub") and LS.bar.tabText(1) == "sub"
    w.set_active(R)
    assert w.other() is T and w.other().uri() == one + "/sub"
    w.set_active(T)
    T.tree.setFocus()
    assert app.focusWidget() is T.console
    # команды над файлами в консоли ничего не делают и не падают
    before = sorted(os.listdir(one))
    for op in (w.op_view, w.op_edit, w.op_delete, lambda: w.op_transfer(False), lambda: w.op_transfer(True), w.op_rename,
               w.op_multirename, w.op_pack, w.op_open_external, lambda: w.active.mark_all(True), lambda: w.active.invert_marks(),
               lambda: w.clip_put(w.active, False), w.refresh, lambda: w.set_hidden(True), lambda: w.set_hidden(False)):
        op()
    assert sorted(os.listdir(one)) == before and not warned and not asked, (warned, asked)
    # «Вверх», путь в заголовке — это cd
    w.active.go_up()
    until(lambda: T.path == one and idle(T), "вверх")
    T.go_location(two)
    until(lambda: T.path == two and idle(T), "адрес")
    T.go_location(one)
    until(lambda: T.path == one and idle(T), "обратно")

    # ---------- клавиатура: вкладки и панели ----------
    QTest.keyClick(T.console, Qt.Key_Tab, K)
    assert LS.current() is L and app.focusWidget() is L.tree
    QTest.keyClick(L.tree, Qt.Key_Tab, K)
    assert LS.current() is T and app.focusWidget() is T.console
    QTest.keyClick(T.console, Qt.Key_Backtab, K | S)
    assert LS.current() is L
    QTest.keyClick(L.tree, Qt.Key_O, K | S)                             # свободная консоль рядом — в неё
    assert LS.current() is T and LS.bar.count() == 2
    QTest.keyClick(T.console, Qt.Key_Right, K | S)
    assert w.active is R and app.focusWidget() is R.tree
    QTest.keyClick(R.tree, Qt.Key_Tab)                                  # Tab из файлов — в консоль
    assert w.active is T and app.focusWidget() is T.console
    # Ctrl+O — на всё окно и обратно
    QTest.keyClick(T.console, Qt.Key_O, K)
    assert not RS.isVisible() and not w.fkeys.isVisible() and T.isVisible() and app.focusWidget() is T.console
    QTest.keyClick(T.console, Qt.Key_O, K)
    assert RS.isVisible() and w.fkeys.isVisible()
    w.toggle_console()
    w.focus_side(RS)                                                    # ушли в соседнюю — она снова видна
    assert RS.isVisible() and w.active is R

    # ---------- F9 ----------
    w.set_active(R)
    R.load(one)
    R.tree.setFocus()
    QTest.keyClick(R.tree, Qt.Key_F9)                                   # консоль видна в соседней панели — там
    until(lambda: f"MAKE[all] в {one}" in text(T.console) and idle(T), "F9 из файлов")
    assert app.focusWidget() is R.tree and text(T.console).count("make all") == 1
    until(lambda: any(R.tree.topLevelItem(i).data(0, tclinux.ROLE_PATH) == one + "/built-all"
                      for i in range(R.tree.topLevelItemCount())), "панель не обновилась")
    # из самой консоли — в её каталоге; одна цель — без окна
    w.set_active(T)
    T.tree.setFocus()
    typ(T, "cd sub; clear")
    until(lambda: idle(T) and T.console.shell.cwd() == one + "/sub", "sub")
    open(os.path.join(one, "sub", "Makefile"), "w").write("inner:\n\ttrue\n")
    ev = QKeyEvent(QEvent.ShortcutOverride, Qt.Key_F9, N)
    QApplication.sendEvent(T.console, ev)
    assert not ev.isAccepted() and T.path == one + "/sub"
    QTest.keyClick(T.console, Qt.Key_F9)
    until(lambda: f"MAKE[inner] в {one}/sub" in text(T.console) and idle(T), "F9 из консоли")
    # идёт команда — F9 уходит ей
    typ(T, "sleep 30")
    until(lambda: T.console.shell.running() == "sleep", "sleep")
    ev = QKeyEvent(QEvent.ShortcutOverride, Qt.Key_F9, N)
    QApplication.sendEvent(T.console, ev)
    assert ev.isAccepted()
    until(lambda: "sleep" in T.status.text(), "строка состояния")
    # вкладка занята — запуск в консоли Ctrl+O
    w.set_active(R)
    assert w.run_in_console(R.fs, one, "make full")
    until(lambda: w.console_shown() and f"MAKE[full] в {one}" in text(w.console), "Ctrl+O")
    until(lambda: not w.console.shell.busy(), "make full")
    # занята и она — новая вкладка в соседней (от активной) стороне
    w.console.send(b"sleep 31\r")
    until(lambda: w.console.shell.running() == "sleep", "sleep 31")
    w.hide_console()
    assert w.run_in_console(R.fs, two, "make new") and LS.bar.count() == 3
    T2 = LS.current()
    until(lambda: f"MAKE[new] в {two}" in text(T2.console) and idle(T2), "новая вкладка")
    assert w.active is R
    # каталога нет — команда не выполнится где попало
    T2.console.run("make nowhere", os.path.join(tmp, "нет"))
    until(lambda: "не перешла" in w.statusBar().currentMessage(), "отказ", 12)
    assert "MAKE[nowhere]" not in text(T2.console)
    # сервер — через ssh
    class Srv:
        local, alias = False, "user@host:2222"
    got = []
    T2.console.run = lambda line, cwd=None: got.append((line, cwd))
    T2.console.send(b"\x15")
    until(lambda: T2.console.available(), "свободна")
    w.run_in_console(Srv, "/srv/a b", "make 'x y'")
    del T2.console.run
    import shlex
    assert shlex.split(got[0][0]) == ["ssh", "-t", "-p", "2222", "user@host", "cd '/srv/a b' && make 'x y'"] and got[0][1] is None, got
    # выключено в настройках — в отдельном терминале
    ran = []
    w.settings["plugins_in_console"] = False
    plugins.subprocess = type("P", (), {"Popen": staticmethod(lambda *a, **k: ran.append(a)), "DEVNULL": None})
    w.settings["terminal"] = "xterm"
    w.plugins.host.run_in_terminal(R.fs, one, "make t", True)
    assert ran and ran[0][0][0] == "xterm"

    # ---------- закрыть ----------
    answer[0] = QMessageBox.No                                          # занята: «Нет» — остаётся
    LS.close_tab(LS.index_of(T))
    assert "sleep" in asked[-1] and LS.bar.count() == 3
    assert w.finish_console() is False and asked[-1].count("sleep") == 2
    answer[0] = QMessageBox.Yes
    LS.close_tab(LS.index_of(T))
    assert LS.bar.count() == 2
    w.set_active(T2)
    LS.bar.setCurrentIndex(LS.index_of(T2))
    T2.tree.setFocus()
    until(lambda: idle(T2), "T2")
    LS.close_tab(LS.index_of(L))                                        # осталась одна консоль
    assert LS.bar.count() == 1 and LS.current() is T2
    typ(T2, "exit")
    until(lambda: not isinstance(LS.current(), ConsolePanel), "exit")
    assert LS.bar.count() == 1 and LS.current().path == two and w.active is LS.current()

    # ---------- запоминается ----------
    w.op_console_tab()
    T3 = LS.current()
    until(lambda: idle(T3), "T3")
    T3.console.change_dir(one)
    until(lambda: T3.path == one, "one")
    w.toggle_console()                                                  # закрыли на всё окно — ширина сторон не портится
    quit_ = QApplication.quit
    QApplication.quit = staticmethod(lambda: None)
    w.close()
    QApplication.quit = quit_
    s = Settings(conf)
    assert s["tabs"]["left"][-1] == {"path": one, "name": "", "console": True} and 0.3 < s["splitter"] < 0.7, (s["tabs"], s["splitter"])
    w = window(None, None)
    T4 = w.lside.current()
    assert isinstance(T4, ConsolePanel) and w.active is T4
    until(lambda: idle(T4), "после запуска")
    assert T4.console.shell.cwd() == one and app.focusWidget() is T4.console
    print("console tab ok")
finally:
    if w is not None:
        for c in w.consoles():
            c.stop()
    app.clipboard().clear()
    shutil.rmtree(tmp, ignore_errors=True)
