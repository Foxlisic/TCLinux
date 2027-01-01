"""F6 с архивами: в архив, из него, между архивами, внутри одного. Главное — исходное удаляется только
после записи копии: пропуск, ошибка, обрыв заливки, изменившийся файл — исходное на месте."""
import io, os, shutil, sys, tarfile, tempfile, threading, zipfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
try:
    from PySide6.QtWidgets import QApplication, QMessageBox
except ImportError:
    print("arcmove skip (нет PySide6)")
    sys.exit(0)

app = QApplication.instance() or QApplication([])
tmp = tempfile.mkdtemp()
try:
    os.environ["HOME"] = os.path.join(tmp, "home")
    os.makedirs(os.environ["HOME"])
    import arcwrite, fileops, plugins, tclinux, theme
    from arcfs import ArchiveFS
    from errors import Cancelled
    from settings import Settings
    from vfs import LOCAL, REGISTRY, LocalFS
    theme.apply(app, "light")
    plugins.USER_DIR = os.path.join(tmp, "nouser")
    left, right = os.path.join(tmp, "left"), os.path.join(tmp, "right")
    os.makedirs(left)
    os.makedirs(right)
    w = tclinux.MainWindow(left, right, Settings(os.path.join(tmp, "s.json")))
    w.watch_timer.stop()
    answers, asked = [], []

    class UI(fileops.NullUI):
        cancel = threading.Event()
        def ask_overwrite(self, *a):
            asked.append(a[1])
            return answers.pop(0)
    w.bg = lambda title, fn, **kw: fn(UI())
    warned = []
    QMessageBox.warning = staticmethod(lambda *a, **k: warned.append(str(a[2])))
    L, R = w.lside.current(), w.rside.current()

    def put(path, text="x"):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        open(path, "w").write(text)

    def names(arc):
        if arc.endswith(".zip"):
            return sorted(zipfile.ZipFile(arc).namelist())
        return sorted(m.name + ("/" if m.isdir() else "") for m in tarfile.open(arc))

    def tree(d):
        return sorted(os.path.relpath(os.path.join(r, n), d) for r, ds, fs in os.walk(d) for n in ds + fs)

    def enter(panel, arc, inner="/"):
        panel.load(os.path.dirname(arc), fs=LOCAL, select=os.path.basename(arc))
        panel.enter()
        assert isinstance(panel.fs, ArchiveFS), warned
        panel.load(inner, fs=panel.fs)

    def move(panel, items, target):
        w.set_active(panel)
        panel.marked = set(items)
        w.op_transfer(move=True, target=target)

    for suf in (".zip", ".tar.gz"):
        arc = os.path.join(right, "a" + suf)
        put(os.path.join(left, "one.txt"), "1")
        put(os.path.join(left, "dir", "sub", "two.txt"), "2")
        put(os.path.join(left, "stay.txt"), "s")
        assert not arcwrite.Packer(UI(), arc, [(LOCAL, os.path.join(left, "stay.txt"))]).run()
        # ---------- в архив ----------
        enter(R, arc)
        L.load(left, fs=LOCAL)
        move(L, [left + "/one.txt", left + "/dir"], R.uri() + "/")
        assert not warned and tree(left) == ["stay.txt"], (warned, tree(left))
        assert names(arc) == ["dir/", "dir/sub/", "dir/sub/two.txt", "one.txt", "stay.txt"], names(arc)
        # совпало имя, «пропустить» — исходный файл и его папка остаются, остальное уходит
        put(left + "/dir/sub/two.txt", "новый"); put(left + "/dir/three.txt", "3")
        L.load(left, fs=LOCAL)
        answers[:] = [fileops.SKIP]
        move(L, [left + "/dir"], R.uri() + "/")
        assert not warned and tree(left) == ["dir", "dir/sub", "dir/sub/two.txt", "stay.txt"], tree(left)
        assert "dir/three.txt" in names(arc)
        shutil.rmtree(left + "/dir")
        # ---------- внутри архива ----------
        R.load("/", fs=R.fs)
        move(R, ["/one.txt", "/stay.txt"], R.uri().rstrip("/") + "/dir/")
        assert not warned and {"dir/one.txt", "dir/stay.txt"} <= set(names(arc)) and "one.txt" not in names(arc), warned
        R.load("/", fs=R.fs)
        move(R, ["/dir"], R.uri().rstrip("/") + "/dir/sub/")
        assert "внутрь самого себя" in warned.pop()
        # ---------- из архива ----------
        R.load("/dir", fs=R.fs)
        L.load(left, fs=LOCAL)
        move(R, ["/dir/one.txt", "/dir/sub"], left + "/")
        assert not warned and tree(left) == ["one.txt", "stay.txt", "sub", "sub/two.txt"], (warned, tree(left))
        assert names(arc) == ["dir/", "dir/stay.txt", "dir/three.txt"] and R.path == "/dir", names(arc)
        # пропуск: файл остаётся в архиве
        R.load("/dir", fs=R.fs)
        answers[:] = [fileops.SKIP]
        before = open(arc, "rb").read()
        move(R, ["/dir/stay.txt"], left + "/")
        assert open(arc, "rb").read() == before and open(left + "/stay.txt").read() == "s"
        # поверх самого архива — нельзя
        move(R, ["/dir/three.txt"], arc)
        assert warned.pop() and open(arc, "rb").read() == before
        # последнее — папка в архиве остаётся
        R.load("/dir", fs=R.fs)
        answers[:] = [fileops.OVERWRITE]
        move(R, ["/dir/stay.txt", "/dir/three.txt"], left + "/")
        assert not warned and names(arc) == ["dir/"] and R.fs.listdir("/dir") == []
        for n in os.listdir(left):
            p = os.path.join(left, n)
            shutil.rmtree(p) if os.path.isdir(p) else os.unlink(p)
        R.load(right, fs=LOCAL)
        w.gc_archives()

    # ---------- между архивами ----------
    a, b = os.path.join(left, "x.zip"), os.path.join(right, "y.tar")
    with zipfile.ZipFile(a, "w") as z:
        z.writestr("d/1", "1"); z.writestr("d/2", "2"); z.writestr("k", "k")
    with tarfile.open(b, "w") as t:
        ti = tarfile.TarInfo("d/2"); ti.size = 3; t.addfile(ti, io.BytesIO(b"old"))
    enter(L, a)
    enter(R, b)
    answers[:] = [fileops.SKIP]
    move(L, ["/d"], R.uri() + "/")
    assert not warned and names(a) == ["d/2", "k"] and names(b) == ["d/1", "d/2"], (warned, names(a), names(b))

    # ---------- из архива: скрытая ссылка не копируется — и не пропадает ----------
    c = os.path.join(right, "links.tar")
    with tarfile.open(c, "w") as t:
        ti = tarfile.TarInfo("p/f"); ti.size = 1; t.addfile(ti, io.BytesIO(b"f"))
        ti = tarfile.TarInfo("p/ln"); ti.type = tarfile.SYMTYPE; ti.linkname = "f"; t.addfile(ti)
    enter(R, c)
    move(R, ["/p"], left + "/")
    assert "ссылки" in warned.pop() and names(c) == ["p/ln"] and os.path.exists(left + "/p/f")

    # ---------- исходный файл изменился, пока паковали ----------
    f = os.path.join(left, "busy.txt")
    put(f, "1234")
    job = arcwrite.Packer(UI(), os.path.join(tmp, "n.zip"), [(LOCAL, f)])
    assert not job.run()
    os.utime(f, (1, 1))
    assert "изменился" in fileops.remove_packed(UI(), job)[0] and os.path.exists(f)

    # ---------- сервер: заливка сорвалась — исходное цело; удалась — ушло ----------
    class Remote(LocalFS):
        local, scheme, alias, prefix = False, "sftp", "fake@host", "sftp://fake@host"
        broken = True
        def uri(self, path):
            return self.prefix + path
        def replace(self, src, dst):
            if self.broken:
                raise OSError(5, "обрыв связи")
            return super().replace(src, dst)
    rfs = Remote()
    REGISTRY.add(rfs.prefix, rfs)
    before = open(b, "rb").read()
    errs = w.pack_into(LOCAL, [f], rfs, b, move=True)
    assert errs and os.path.exists(f) and open(b, "rb").read() == before, errs
    rfs.broken = False
    assert not w.pack_into(LOCAL, [f], rfs, b, move=True) and not os.path.exists(f) and "busy.txt" in names(b)
    # копирование (F5) исходное не трогает
    put(f)
    assert not w.pack_into(LOCAL, [f], LOCAL, os.path.join(tmp, "n2.zip")) and os.path.exists(f)
    print("arcmove ok")
finally:
    shutil.rmtree(tmp, ignore_errors=True)
