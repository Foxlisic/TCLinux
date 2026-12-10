"""Размер папки (Space): обход (ссылки не считаем, жёсткие ссылки — один раз, нет прав — счётчик),
очередь в фоне по ФС, промежуточные итоги, остановка; в панели — колонка «Размер», подсказка,
итог в строке состояния, Alt+Shift+Enter — все папки, сброс после операций."""
import os, shutil, sys, tempfile, threading, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

import dirsize
from vfs import LOCAL

tmp = tempfile.mkdtemp()
try:
    d = os.path.join(tmp, "big")
    os.makedirs(os.path.join(d, "a", "b", "c"))
    os.makedirs(os.path.join(d, "locked"))
    open(os.path.join(d, "f1"), "wb").write(b"x" * 1000)
    open(os.path.join(d, "a", "f2"), "wb").write(b"x" * 2000)
    open(os.path.join(d, "a", "b", "c", "f3"), "wb").write(b"x" * 3000)
    os.link(os.path.join(d, "a", "f2"), os.path.join(d, "a", "hard"))          # жёсткая ссылка — один раз
    os.symlink("/usr", os.path.join(d, "link_to_usr"))                          # по ссылкам не ходим
    os.symlink(d, os.path.join(d, "a", "loop"))
    open(os.path.join(d, "locked", "secret"), "wb").write(b"x" * 500)
    os.chmod(os.path.join(d, "locked"), 0)
    root = os.geteuid() == 0
    r = dirsize.measure(LOCAL, d, threading.Event())
    assert r.done and not r.cancelled and not r.error
    want = 6000 + (500 if root else 0)
    assert r.size == want, (r.size, want)
    assert r.dirs == 4 and r.errors == (0 if root else 1), (r.dirs, r.errors)
    os.chmod(os.path.join(d, "locked"), 0o755)
    # отмена
    ev = threading.Event()
    ev.set()
    r = dirsize.measure(LOCAL, d, ev)
    assert r.cancelled
    # нет такой папки
    r = dirsize.measure(LOCAL, os.path.join(tmp, "nope"), threading.Event())
    assert r.error
    # «архив»/другая ФС — через listdir
    from vfs import Entry
    import stat as st

    class Mem:
        local = False

        def listdir(self, p):
            if p == "/":
                return [Entry("x", "/x", st.S_IFDIR | 0o755, 0, 0, 0), Entry("f", "/f", st.S_IFREG | 0o644, 7, 0, 0)]
            return [Entry("g", "/x/g", st.S_IFREG | 0o644, 5, 0, 0)]
    r = dirsize.measure(Mem(), "/", threading.Event())
    assert r.size == 12 and r.files == 2 and r.dirs == 1
    # SFTP-ветка: отдельный канал (open_walker) — закрывается после обхода
    class Attr:
        def __init__(self, name, mode, size):
            self.filename, self.st_mode, self.st_size = name, mode, size

    class Walker:
        closed = False

        def listdir_attr(self, p):
            return {"/srv": [Attr("d", st.S_IFDIR | 0o755, 0), Attr("a", st.S_IFREG | 0o644, 10),
                             Attr("l", st.S_IFLNK | 0o777, 99)],
                    "/srv/d": [Attr("b", st.S_IFREG | 0o644, 20)]}[p]

        def close(self):
            Walker.closed = True

    class Sftp:
        local = False

        def open_walker(self):
            return Walker()
    r = dirsize.measure(Sftp(), "/srv", threading.Event())
    assert r.size == 30 and r.files == 3 and Walker.closed, (r.size, r.files)

    # очередь: промежуточные итоги и итог, повтор не ставится, остановка
    got = []
    ev_done = threading.Event()

    def cb(fs, path, res):
        got.append((path, res.done, res.size))
        if res.done:
            ev_done.set()
    sz = dirsize.Sizer(cb)
    assert sz.request(LOCAL, d)
    assert not sz.request(LOCAL, d)                                            # уже в очереди
    assert ev_done.wait(10)
    assert got[-1] == (d, True, 6500) and sz.busy() == 0
    assert not sz.request(LOCAL, d)                                            # уже посчитано
    sz.forget(under=os.path.join(d, "a"))                                      # внутри — сбросили и родителя
    assert sz.get(LOCAL, d) is None and sz.request(LOCAL, d)
    print("dirsize core ok")

    # ---------- в панели ----------
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QApplication
    except ImportError:
        print("dirsize window skip")
        sys.exit(0)
    app = QApplication.instance() or QApplication([])
    os.environ["HOME"] = os.path.join(tmp, "home")
    os.makedirs(os.environ["HOME"])
    import plugins, tclinux, theme
    from settings import Settings
    theme.apply(app, "light")
    plugins.USER_DIR = os.path.join(tmp, "nouser")
    w = tclinux.MainWindow(d, tmp, Settings(os.path.join(tmp, "s.json")))
    L = w.lside.current()
    w.set_active(L)
    L.tree.setFocus()

    def wait():
        end = time.time() + 10
        while w.sizer.busy():
            app.processEvents()
            QTest.qWait(10)
            assert time.time() < end, (w.sizer.pending, [t.name for t in threading.enumerate()])
        app.processEvents()

    def item(name):
        return [it for it in L._items() if os.path.basename(it.data(0, tclinux.ROLE_PATH)) == name][0]
    L.load(d, select="a")
    assert item("a").text(tclinux.COL_SIZE) == "<DIR>"
    QTest.keyClick(L.tree, Qt.Key_Space)                                       # пометить + посчитать
    wait()
    a = item("a")
    assert os.path.join(d, "a") in L.marked
    assert a.text(tclinux.COL_SIZE) == tclinux.human_size(5000), a.text(tclinux.COL_SIZE)
    assert "файлов: 3" in a.toolTip(tclinux.COL_SIZE), a.toolTip(tclinux.COL_SIZE)
    assert "[a]:" in w.statusBar().currentMessage()
    assert L.status.text().startswith("4 K из 5 K"), L.status.text()          # папка — в итоге выделенного
    # Insert — только пометка, без подсчёта
    L.load(d, select="locked")
    QTest.keyClick(L.tree, Qt.Key_Insert)
    assert w.sizer.busy() == 0 and item("locked").text(tclinux.COL_SIZE) == "<DIR>"
    # перечитали папку — посчитанное осталось
    L.reload()
    assert item("a").text(tclinux.COL_SIZE) == tclinux.human_size(5000)
    # Alt+Shift+Enter — все папки
    QTest.keyClick(L.tree, Qt.Key_Return, Qt.AltModifier | Qt.ShiftModifier)
    wait()
    assert item("locked").text(tclinux.COL_SIZE) == tclinux.human_size(500)
    # после операции — сброшено (могло измениться)
    w.after_op([])
    L.reload()
    assert item("a").text(tclinux.COL_SIZE) == "<DIR>"
    # Esc — остановить очередь
    block = threading.Event()
    orig = dirsize.measure

    def slow(fs, path, cancel, report=None):
        block.wait(5)
        return orig(fs, path, cancel, report)
    dirsize.measure = slow
    try:
        L.load(d, select="a")
        QTest.keyClick(L.tree, Qt.Key_Space)
        assert item("a").text(tclinux.COL_SIZE) == "…"
        QTest.keyClick(L.tree, Qt.Key_Escape)
        block.set()
        wait()
        assert item("a").text(tclinux.COL_SIZE) == "<DIR>" and "остановлен" in item("a").toolTip(tclinux.COL_SIZE)
    finally:
        dirsize.measure = orig
    print("dirsize window ok")
finally:
    try:
        os.chmod(os.path.join(tmp, "big", "locked"), 0o755)
    except OSError:
        pass
    shutil.rmtree(tmp, ignore_errors=True)
