"""Консоль на всё окно (Ctrl+Shift+O): клавиши -> байты (и в русской раскладке), оболочка, общий каталог с панелью, прокрутка,
выделение, вставка, поток вывода и Ctrl+C, команда в фоне, выход."""
import os, shutil, sys, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
try:
    from PySide6.QtCore import QEvent, QEventLoop, QPoint, QPointF, Qt, QTimer
    from PySide6.QtGui import QKeyEvent, QWheelEvent
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QMessageBox
except ImportError:
    print("console skip (нет PySide6)")
    sys.exit(0)

app = QApplication.instance() or QApplication([])
tmp = os.path.realpath(tempfile.mkdtemp())
w = None
try:
    os.environ["HOME"] = os.path.join(tmp, "home")
    os.makedirs(os.environ["HOME"])
    os.environ["SHELL"] = "/bin/bash" if os.path.exists("/bin/bash") else "/bin/sh"
    open(os.path.join(os.environ["HOME"], ".bashrc"), "w").write("PS1='$ '\nHISTCONTROL=ignorespace\n")
    import console, plugins, tclinux, theme
    from console import encode_key
    from settings import Settings

    # ---------- клавиши ----------
    N, S, A, K = Qt.NoModifier, Qt.ShiftModifier, Qt.AltModifier, Qt.ControlModifier
    for args, want in (
            ((Qt.Key_A, N, "a"), b"a"), ((ord("Ф"), N, "ф"), "ф".encode()), ((Qt.Key_Return, N, "\r"), b"\r"),
            ((Qt.Key_Backspace, N, "\b"), b"\x7f"), ((Qt.Key_Tab, N, "\t"), b"\t"), ((Qt.Key_Backtab, S, ""), b"\x1b[Z"),
            ((Qt.Key_C, K, "\x03"), b"\x03"), ((ord("С"), K, ""), b"\x03"), ((ord("В"), K, ""), b"\x04"),   # Ctrl+С, Ctrl+В
            ((Qt.Key_Space, K, " "), b"\0"), ((Qt.Key_BracketLeft, K, ""), b"\x1b"), ((ord("Ю"), A, "ю"), b"\x1b."),
            ((Qt.Key_Period, A, "."), b"\x1b."), ((Qt.Key_Up, N, ""), b"\x1b[A"), ((Qt.Key_Up, N, "", True), b"\x1bOA"),
            ((Qt.Key_Left, K, ""), b"\x1b[1;5D"), ((Qt.Key_Delete, N, ""), b"\x1b[3~"), ((Qt.Key_PageUp, K, ""), b"\x1b[5;5~"),
            ((Qt.Key_F1, N, ""), b"\x1bOP"), ((Qt.Key_F5, N, ""), b"\x1b[15~"), ((Qt.Key_F3, S, ""), b"\x1b[1;2R"),
            ((Qt.Key_Shift, S, ""), None), ((Qt.Key_Escape, N, "\x1b"), b"\x1b")):
        assert encode_key(*args) == want, (args, encode_key(*args))

    theme.apply(app, "dark")
    plugins.USER_DIR = os.path.join(tmp, "nouser")
    proj, other = os.path.join(tmp, "proj"), os.path.join(tmp, "другая 'папка'")
    for d in (proj, other, os.path.join(proj, "sub")):
        os.makedirs(d)
    open(os.path.join(proj, "m.sh"), "w").write("echo собрано > out.txt; echo готово\n")
    w = tclinux.MainWindow(proj, tmp, Settings(os.path.join(tmp, "s.json")))
    w.resize(900, 500)
    w.show()
    w.activateWindow()
    QTest.qWaitForWindowActive(w)
    L = w.lside.current()
    w.set_active(L)
    L.tree.setFocus()

    def wait(ms):
        loop = QEventLoop()
        QTimer.singleShot(ms, loop.quit)
        loop.exec()

    def until(cond, what, sec=15):
        t = time.monotonic()
        while not cond():
            assert time.monotonic() - t < sec, (what, c.screen.display() if c else "")
            wait(20)

    def text():
        return c.screen.text((0, 0), (c.screen.total() - 1, c.screen.cols))

    def typ(s):
        if s.isascii():
            QTest.keyClicks(c, s)
        else:                                                           # QTest печатает только ASCII
            c.send(s.encode())
        QTest.keyClick(c, Qt.Key_Return)
    idle = lambda: c.shell is not None and not c.shell.busy() and c.screen.display()[c.screen.y] == "$"
    c = None

    # ---------- показать, выполнить, вернуться ----------
    QTest.keyClick(L.tree, Qt.Key_O, K | S)
    c = w.console
    assert w.console_shown() and not w.fkeys.isVisible() and app.focusWidget() is c
    until(idle, "нет приглашения")
    assert c.shell.cwd() == proj and c.screen.cols > 80
    typ("sh m.sh")
    until(lambda: "готово" in text() and idle(), "команда")
    w.grab()
    # клавиши окна здесь не работают: F8, Ctrl+W, Tab уходят программе
    before = w.lside.bar.count()
    for k, m in ((Qt.Key_F8, N), (Qt.Key_W, K), (Qt.Key_U, K)):
        ev = QKeyEvent(QEvent.ShortcutOverride, k, m)
        QApplication.sendEvent(c, ev)
        assert ev.isAccepted()
    QTest.keyClicks(c, "ls ou")
    QTest.keyClick(c, Qt.Key_Tab)                                       # дополнение имени, а не смена фокуса
    until(lambda: c.screen.display()[c.screen.y].startswith("$ ls out.txt"), "Tab")
    assert app.focusWidget() is c and w.lside.bar.count() == before
    # недописанная команда: каталог не трогаем, набранное цело
    QApplication.sendEvent(c, QKeyEvent(QEvent.KeyPress, ord("Щ"), K | S, ""))   # Ctrl+Shift+O в русской раскладке
    assert not w.console_shown() and w.fkeys.isVisible() and app.focusWidget() is L.tree
    assert "out.txt" in [e.name for e in L.fs.listdir(L.path)]
    assert any(L.tree.topLevelItem(i).data(0, tclinux.ROLE_PATH).endswith("out.txt") for i in range(L.tree.topLevelItemCount()))
    L.load(other)
    w.toggle_console()
    wait(150)
    assert c.shell.cwd() == proj and "недописанная" in w.statusBar().currentMessage()
    assert c.screen.display()[c.screen.y].startswith("$ ls out.txt")
    QTest.keyClick(c, Qt.Key_C, K)
    until(idle, "Ctrl+C")

    # ---------- общий каталог ----------
    w.toggle_console()
    assert L.path == other                                              # в консоли не переходили — панель на месте
    w.toggle_console()
    until(lambda: c.shell.cwd() == other and idle(), "консоль за панелью")   # пробел и кавычки в имени
    typ("history | tail -3")
    until(lambda: text().count("history") >= 2 and idle(), "history")
    assert "cd --" not in text().split("history | tail -3")[-1]          # в историю оболочки cd не попал
    typ("cd " + proj + "/sub")
    until(lambda: c.shell.cwd() == proj + "/sub", "cd")
    w.toggle_console()
    assert L.path == proj + "/sub" and w.active is L                     # панель — за консолью

    # ---------- команда доработала за кадром ----------
    w.toggle_console()
    until(idle, "после возврата")
    typ("sleep 1.2")
    until(lambda: c.shell.running() == "sleep", "sleep")
    wait(450)                                                           # опрос успел заметить команду
    L2 = w.active
    w.toggle_console()
    assert not w.console_shown()
    until(lambda: "«sleep» завершилась" in w.statusBar().currentMessage(), "нет сообщения")

    # ---------- поток вывода: окно живёт, история ограничена, Ctrl+C останавливает ----------
    w.toggle_console()
    until(idle, "перед потоком")
    typ("yes 0123456789")
    until(lambda: len(c.screen.history) == c.lines, "поток", 60)
    ticks = []
    tm = QTimer(interval=10)
    tm.timeout.connect(lambda: ticks.append(1))
    tm.start()
    wait(500)
    tm.stop()
    assert len(ticks) > 8, len(ticks)
    QTest.keyClick(c, Qt.Key_C, K)
    until(idle, "yes не остановился")
    assert len(c.screen.history) == c.lines == 10000

    # ---------- прокрутка и выделение ----------
    bar = c.verticalScrollBar()
    wait(50)
    assert bar.value() == bar.maximum() == 10000
    QTest.keyClick(c, Qt.Key_PageUp, S)
    up = bar.value()
    assert up < bar.maximum() and not c.follow
    c.screen.feed(b"new\r\n" * 3)                                       # пришёл вывод — смотрим туда же
    c._refresh()
    assert bar.value() == up - 3
    QTest.keyClicks(c, " ")                                             # набрали — вниз
    assert c.follow
    QTest.keyClick(c, Qt.Key_U, K)
    c.clear_history()
    typ("clear; echo path/to/file.php:12 конец")
    until(lambda: idle() and c.screen.display()[0].startswith("path"), "clear")
    at = lambda col, row: QPoint(2 + int(col * c.cw), 1 + row * c.chh + c.chh // 2)
    QTest.mouseDClick(c.viewport(), Qt.LeftButton, N, at(5.5, 0))
    assert c.selected() == "path/to/file.php:12", c.selected()
    QTest.keyClick(c, Qt.Key_C, K | S)
    assert app.clipboard().text() == "path/to/file.php:12"
    QTest.mousePress(c.viewport(), Qt.LeftButton, N, at(5, 0))
    QTest.mouseMove(c.viewport(), at(12, 0))
    from PySide6.QtGui import QMouseEvent
    c.mouseMoveEvent(QMouseEvent(QEvent.MouseMove, QPointF(at(7, 0)), QPointF(at(7, 0)), Qt.NoButton, Qt.LeftButton, N))
    QTest.mouseRelease(c.viewport(), Qt.LeftButton, N, at(7, 0))
    assert c.selected() == "to", c.selected()
    w.grab()
    # вставка: в «скобках», если оболочка просит; ESC из буфера вырезан
    sent = []
    real, c.shell.write = c.shell.write, sent.append
    c.screen.modes.add(2004)
    c.paste_text("echo 1\necho \x1b[201~2")
    assert sent == [b"\x1b[200~echo 1\recho [201~2\x1b[201~"], sent
    # мышь отдаём программе, когда просит; с Shift — себе
    sent.clear()
    c.screen.modes |= {1000, 1006}
    QTest.mouseClick(c.viewport(), Qt.LeftButton, N, at(2.5, 1))
    assert sent == [b"\x1b[<0;3;2M", b"\x1b[<0;3;2m"], sent
    sent.clear()
    c.wheelEvent(QWheelEvent(QPointF(at(0.5, 0)), QPointF(at(0.5, 0)), QPoint(), QPoint(0, 120), Qt.NoButton, N, Qt.NoScrollPhase, False))
    assert sent == [b"\x1b[<64;1;1M"], sent
    c.screen.modes -= {1000, 1006, 2004}
    del c.shell.write
    c.dirty = False
    # масштаб запоминается, тема меняется на лету
    cols = c.screen.cols
    c.zoom(4)
    assert c.screen.cols < cols and w.settings["console_font_size"] == c.font_size
    typ("stty size")
    until(lambda: f"{c.screen.rows} {c.screen.cols}" in text(), "размер программе")
    w.settings["theme"] = "light"
    w.retheme()
    w.grab()

    # ---------- выход ----------
    answers = [QMessageBox.No]
    asked = []
    QMessageBox.question = staticmethod(lambda *a, **k: (asked.append(a[2]), answers[0])[1])
    typ("sleep 100")
    until(lambda: c.shell.running() == "sleep", "sleep 100")
    assert w.finish_console() is False and "«sleep»" in asked[-1]
    pg = c.shell.group()
    c.stop()
    t = time.monotonic()
    while os.path.exists(f"/proc/{pg}") and open(f"/proc/{pg}/stat").read().split(")")[-1].split()[0] != "Z":
        assert time.monotonic() - t < 5, "команда пережила консоль"
        wait(20)
    assert w.finish_console() is True
    w.hide_console()
    w.toggle_console()                                                  # новая оболочка
    until(idle, "новая оболочка")
    typ("exit")
    until(lambda: not w.console_shown() and c.shell is None, "exit — к панелям")
    # Ctrl+W — закрыть: занята — вопрос; в полноэкранной программе (второй экран) это её клавиша
    w.toggle_console()
    until(idle, "для Ctrl+W")
    sent = []
    c.shell.write = sent.append
    c.screen.feed(b"\x1b[?1049h")
    QTest.keyClick(c, Qt.Key_W, K)
    assert sent == [b"\x17"] and w.console_shown()
    c.screen.feed(b"\x1b[?1049l")
    del c.shell.write
    QTest.keyClick(c, Qt.Key_O, K)                                      # Ctrl+O — программе (nano)
    assert w.console_shown()
    QTest.keyClick(c, Qt.Key_U, K)
    typ("sleep 50")
    until(lambda: c.shell.running() == "sleep", "sleep 50")
    answers[0] = QMessageBox.No
    QTest.keyClick(c, Qt.Key_W, K)
    assert w.console_shown() and c.shell is not None and "sleep" in asked[-1]
    answers[0] = QMessageBox.Yes
    QTest.keyClick(c, Qt.Key_W, K)
    assert not w.console_shown() and c.shell is None and w.fkeys.isVisible()
    print("console ok")
finally:
    if w is not None and w.console is not None:
        w.console.stop()
    app.clipboard().clear()
    shutil.rmtree(tmp, ignore_errors=True)
