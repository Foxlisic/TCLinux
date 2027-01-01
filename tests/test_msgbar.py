"""Сообщения программы — справа на панели инструментов: окно не сдвигается, кнопки (и плагинов) левее,
длинное — в две строки с подсказкой, по времени и по щелчку исчезает."""
import os, shutil, sys, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
try:
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QStatusBar
except ImportError:
    print("msgbar skip (нет PySide6)")
    sys.exit(0)

app = QApplication.instance() or QApplication([])
tmp = tempfile.mkdtemp()
try:
    os.environ["HOME"] = os.path.join(tmp, "home")
    os.makedirs(os.environ["HOME"])
    import plugins, tclinux, theme
    from settings import Settings
    theme.apply(app, "light")
    plugins.USER_DIR = os.path.join(tmp, "nouser")
    w = tclinux.MainWindow(tmp, tmp, Settings(os.path.join(tmp, "s.json")))
    w.resize(1000, 600)
    w.show()
    app.processEvents()
    bar, was = w.statusBar(), w.split.geometry()
    bar.showMessage("Скопировано в буфер: a.txt")
    app.processEvents()
    assert w.split.geometry() == was and w.findChild(QStatusBar) is None     # окно не дёрнулось
    acts = w.toolbar.actions()
    assert acts[-1] is w.toolbar_end and len(acts) > 12                      # и кнопки git — левее
    assert bar.isVisible() and bar.mapTo(w, QPoint(bar.width(), 0)).x() > w.width() - 30
    assert bar.width() > 300 and bar.lines(bar.width() - 16) == ["Скопировано в буфер: a.txt"]
    w.grab()
    # длинное: две строки, хвост с «…», целиком — в подсказке; путь без пробелов тоже переносится
    for long in ("слово " * 100, "/очень/длинный/путь" * 30, "строка\nвторая " * 40):
        bar.showMessage(long)
        ls = bar.lines(300)
        assert len(ls) == 2 and ls[1].endswith("…") and bar.toolTip() == long == bar.currentMessage()
        assert all(bar.fontMetrics().horizontalAdvance(s) <= 300 for s in ls), ls
        w.grab()
    QTest.mouseClick(bar, Qt.LeftButton)
    assert bar.currentMessage() == "" and bar.toolTip() == ""
    bar.showMessage("на миг", 50)
    assert bar.currentMessage()
    t = time.monotonic()
    while bar.currentMessage() and time.monotonic() - t < 5:
        QTest.qWait(20)
    assert not bar.currentMessage()
    # новое сообщение без срока не гаснет по таймеру прежнего
    bar.showMessage("раз", 50)
    bar.showMessage("два")
    QTest.qWait(150)
    assert bar.currentMessage() == "два"
    # узкое окно — кнопки важнее, сообщение не мешает сузить
    w.resize(w.minimumSizeHint())
    app.processEvents()
    w.grab()
    # перезагрузка плагинов — кнопки снова перед сообщением
    w.plugins.load_all()
    assert w.toolbar.actions()[-1] is w.toolbar_end
    print("msgbar ok")
finally:
    shutil.rmtree(tmp, ignore_errors=True)
