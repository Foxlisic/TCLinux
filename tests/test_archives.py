"""Архивы как папки: безопасность ядра (arcfs), читатели форматов, сценарий в окне (Enter, «..», F5, запреты)."""
import bz2, gzip, io, lzma, os, shutil, stat, sys, tarfile, tempfile, threading, zipfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "plugins"))

import arcfs
from arcfs import ArchiveFS, LimitedReader, clean_name, safe_mode, split_uri
from errors import Cancelled
from plugin_api import ArchiveEntry, match_suffix, _suffixes
from vfs import LOCAL, REGISTRY

# ---------- имена ----------
assert clean_name("a/b.txt") == "a/b.txt" and clean_name("./a//b/") == "a/b" and clean_name("/etc/passwd") == "etc/passwd"
assert clean_name("a\\b") == "a/b"
for bad in ("../x", "a/../../x", "..", "", None, "a\x00b", "a\nb", ".", "/", "./"):
    assert clean_name(bad) is None, bad

# ---------- права ----------
assert safe_mode(0o4777, False) == stat.S_IFREG | 0o755 and safe_mode(0o600, False) == stat.S_IFREG | 0o644
assert safe_mode(0o7777, True) == stat.S_IFDIR | 0o755

# ---------- суффиксы ----------
sx = _suffixes(["gz", ".TAR.GZ", ".tgz"], "t")
assert sx[0] == ".tar.gz" and match_suffix("X.Tar.Gz", sx) == ".tar.gz" and match_suffix(".gz", sx) is None

# ---------- индекс на фальшивом читателе ----------
DATA = {"k1": b"hello", "k2": b"0123456789", "short": b"abc", "huge": b"A" * 100}


class Fake:
    def __init__(self, items):
        self.items, self.closed = items, False

    def entries(self):
        yield from self.items

    def open(self, e):
        return io.BytesIO(DATA[e.key])

    def close(self):
        self.closed = True


items = [
    ArchiveEntry("dir/a.txt", "file", 5, 1000, 0o4755, key="k1"),     # setuid срежется, x останется
    ArchiveEntry("../evil", "file", 5, key="k1"),
    ArchiveEntry("/abs/b.txt", "file", 10, key="k2"),
    ArchiveEntry("link", "other"),
    ArchiveEntry("dir", "dir"),
    ArchiveEntry("x/y", "file", 5, key="k1"),
    ArchiveEntry("x", "file", 5, key="k1"),                             # файл с именем каталога — нет
    ArchiveEntry("dup.txt", "file", 5, key="k1"),
    ArchiveEntry("dup.txt", "file", 10, key="k2"),                      # последний побеждает
    ArchiveEntry("liar", "file", 10, key="huge"),                       # «врёт» о размере
    ArchiveEntry("broken", "file", 10, key="short"),                    # короче заявленного
    None,                                                               # «ещё работаю»
]
fake = Fake(items)
a = ArchiveFS(fake, LOCAL, "/tmp/t.tar", "tar").build_index()
assert sorted(e.name for e in a.listdir("/")) == ["abs", "broken", "dir", "dup.txt", "liar", "x"]
assert [e.name for e in a.listdir("/x")] == ["y"]
assert a.skipped == {"name": 1, "other": 1, "dup": 2}, a.skipped
assert a.count == 6, a.count                                          # замена дубликата — не новый файл
e = a.stat("/dir/a.txt")
assert e.mode == stat.S_IFREG | 0o755 and e.size == 5 and e.mtime == 1000
with a.open_read("/dir/a.txt") as f:
    assert f.read() == b"hello"
with a.open_read("/dup.txt") as f:
    assert f.read() == b"0123456789"
with a.open_read("/liar") as f:
    assert f.read() == b"A" * 10                                         # ни байтом больше заявленного
try:
    with a.open_read("/broken") as f:
        f.read()
    assert 0
except OSError as ex:
    assert "короче" in str(ex)
for fn, args in (("open_write", ("/n",)), ("mkdir", ("/n",)), ("remove", ("/dir/a.txt",)),
                 ("rename", ("/x", "/z")), ("set_attrs", ("/x", e)), ("makedirs", ("/q/w",))):
    try:
        getattr(a, fn)(*args); assert 0, fn
    except OSError as ex:
        assert ex.errno == 30                                            # EROFS
assert a.readonly and a.uri("/dir") == "arc:/tmp/t.tar#/dir"
assert split_uri("arc:/tmp/t.tar#/dir") == ("/tmp/t.tar", "/dir")
assert split_uri("arc:arc:/a.tar#/in.zip#/") == ("arc:/a.tar#/in.zip", "/")
a.close()
assert fake.closed

# лимит и отмена
try:
    ArchiveFS(Fake([ArchiveEntry(f"f{i}", "file", 0, key="k1") for i in range(50)]), LOCAL, "/t").build_index(max_entries=10)
    assert 0
except OSError as ex:
    assert "больше" in str(ex)
try:
    ArchiveFS(Fake([None] * 5), LOCAL, "/t").build_index(cancel=lambda: True)
    assert 0
except Cancelled:
    pass
print("arcfs ok")

# ---------- читатели на настоящих архивах ----------
from archives.readers import SingleReader, TarReader, ZipReader

tmp = tempfile.mkdtemp()
try:
    def path(*p):
        return os.path.join(tmp, *p)

    big = os.urandom(300_000)
    os.makedirs(path("src", "sub"))
    open(path("src", "hello.txt"), "wb").write(b"hi\n")
    open(path("src", "sub", "big.bin"), "wb").write(big)
    os.chmod(path("src", "hello.txt"), 0o4755)
    os.symlink("/etc/passwd", path("src", "lnk"))

    def make_tar(name, mode):
        with tarfile.open(path(name), mode) as t:
            t.add(path("src"), arcname="src")
            ti = tarfile.TarInfo("../escape.txt"); ti.size = 3
            t.addfile(ti, io.BytesIO(b"bad"))
            ti = tarfile.TarInfo("src/hard"); ti.type = tarfile.LNKTYPE; ti.linkname = "src/hello.txt"
            t.addfile(ti)
        return path(name)

    for name, mode in (("a.tar", "w"), ("a.tar.gz", "w:gz"), ("a.tar.bz2", "w:bz2"), ("a.tar.xz", "w:xz")):
        afs = ArchiveFS(TarReader(make_tar(name, mode)), LOCAL, path(name), "tar").build_index()
        names = {e.name for e in afs.listdir("/src")}
        assert names == {"hello.txt", "sub", "hard"}, (name, names)          # симлинк скрыт, ../ — тоже
        assert afs.skipped["other"] == 1 and afs.skipped["name"] == 1
        with afs.open_read("/src/hard") as f:
            assert f.read() == b"hi\n"                                     # жёсткая ссылка = данные цели
        assert afs.stat("/src/hello.txt").mode & 0o7777 == 0o755
        # два потока читают разное одновременно (копирование + F3)
        out = {}

        def rd(p):
            with afs.open_read(p) as f:
                out[p] = b"".join(iter(lambda: f.read(7000), b""))
        ths = [threading.Thread(target=rd, args=(p,)) for p in ("/src/sub/big.bin", "/src/hello.txt")] * 1
        for th in ths: th.start()
        for th in ths: th.join()
        assert out["/src/sub/big.bin"] == big and out["/src/hello.txt"] == b"hi\n", name
        afs.close()

    with zipfile.ZipFile(path("z.zip"), "w", zipfile.ZIP_DEFLATED) as z:
        z.write(path("src", "hello.txt"), "src/hello.txt")
        z.writestr("src/sub/", "")
        z.writestr("..\\..\\win.txt", "bad")                             # обратные слэши — тоже ловим
        zi = zipfile.ZipInfo("lnk"); zi.external_attr = (stat.S_IFLNK | 0o777) << 16
        z.writestr(zi, "/etc/passwd")
    afs = ArchiveFS(ZipReader(path("z.zip")), LOCAL, path("z.zip"), "ZIP").build_index()
    assert {e.name for e in afs.listdir("/src")} == {"hello.txt", "sub"} and afs.listdir("/") [0].name == "src"
    assert afs.skipped == {"name": 1, "other": 1, "dup": 0}
    with afs.open_read("/src/hello.txt") as f:
        assert f.read() == b"hi\n"

    for ext, mod in ((".gz", gzip), (".bz2", bz2), (".xz", lzma)):
        p = path("log.txt" + ext)
        with mod.open(p, "wb") as f:
            f.write(big)
        afs = ArchiveFS(SingleReader(p, ext), LOCAL, p, ext).build_index()
        (e,) = afs.listdir("/")
        assert e.name == "log.txt" and e.size == len(big)
        with afs.open_read("/log.txt") as f:
            assert f.read() == big
    for bad, cls in (("hello.txt", TarReader), ("hello.txt", ZipReader)):
        try:
            cls(path("src", bad)); assert 0
        except ValueError:
            pass
    print("readers ok")

    # ---------- в окне ----------
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox
    except ImportError:
        print("archives: Qt-часть пропущена (нет PySide6)")
        sys.exit(0)
    app = QApplication.instance() or QApplication([])
    os.environ["HOME"] = path("home")
    os.makedirs(path("home"))
    import plugins, tclinux, theme
    from settings import Settings
    theme.apply(app, "light")
    plugins.USER_DIR = path("noplugins")
    warned = []
    QMessageBox.warning = staticmethod(lambda *a, **k: warned.append(a[2]))
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
    work, out_dir = path("work"), path("out")
    os.makedirs(work); os.makedirs(out_dir)
    shutil.copy(path("a.tar.gz"), work)
    # архив внутри архива
    with zipfile.ZipFile(path("work", "outer.zip"), "w") as z:
        z.write(path("a.tar.gz"), "inner/a.tar.gz")
    st_ = Settings(path("s.json"))
    w = tclinux.MainWindow(work, out_dir, st_)
    w.bg = lambda title, fn, **kw: fn(type("UI", (), {"begin": lambda *a: None, "progress": lambda *a: None,
                                                       "end": lambda *a: None, "ask_overwrite": lambda *a: "overwrite",
                                                       "cancel": threading.Event()})())
    pnl = w.lside.current() if hasattr(w.lside, "current") else w.active
    w.set_active(pnl)

    def enter(name):
        it = [pnl.tree.topLevelItem(i) for i in range(pnl.tree.topLevelItemCount())
              if pnl.tree.topLevelItem(i).text(0) in (name, os.path.splitext(name)[0])
              or pnl.tree.topLevelItem(i).data(0, tclinux.ROLE_PATH).endswith("/" + name)]
        assert it, (name, [pnl.tree.topLevelItem(i).text(0) for i in range(pnl.tree.topLevelItemCount())])
        pnl.tree.setCurrentItem(it[0])
        pnl.enter(it[0])

    enter("a.tar.gz")
    assert tclinux.scheme(pnl.fs) == "arc" and pnl.path == "/", pnl.uri()
    assert pnl.uri() == "arc:" + path("work", "a.tar.gz") + "#/"
    assert REGISTRY.find(pnl.fs.prefix) is pnl.fs
    enter("src")
    assert pnl.path == "/src"
    # запреты: F6, Ctrl+M — ничего не меняют (остальное в zip/tar можно — см. test_pack.py, test_arcedit.py)
    for op in (lambda: w.op_transfer(move=True), w.op_multirename):
        w.statusBar().clearMessage()
        op()
        assert "внутри архива не поддерживается" in w.statusBar().currentMessage()
    # F5: копируем выделенное наружу (в другую панель)
    pnl.marked = {"/src/hello.txt", "/src/sub"}
    w.op_transfer(move=False, target=out_dir + "/")
    assert open(os.path.join(out_dir, "hello.txt"), "rb").read() == b"hi\n"
    assert open(os.path.join(out_dir, "sub", "big.bin"), "rb").read() == big
    assert os.stat(os.path.join(out_dir, "hello.txt")).st_mode & 0o7777 == 0o755    # без setuid
    # F5 в архив (1.11) — дописывается; архив переоткрывается, панель на том же месте
    n_warn = len(warned)
    open(os.path.join(out_dir, "added.txt"), "w").write("add")
    w.op_transfer(move=False, target="arc:" + path("work", "a.tar.gz") + "#/src")   # сам в себя — замена
    w.lside.current().marked = set()
    pnl = w.lside.current() if isinstance(w.lside.current().fs, ArchiveFS) else pnl
    assert len(warned) == n_warn, warned[n_warn:]
    with tarfile.open(path("work", "a.tar.gz")) as t:
        assert t.extractfile("src/hello.txt").read() == b"hi\n"
    # «..» до корня архива и наружу — курсор на архиве
    pnl.go_up(); pnl.go_up()
    assert pnl.fs is LOCAL and pnl.path == work and pnl.tree.currentItem().text(0).startswith("a.tar")
    w.gc_archives()
    assert not [f for f in REGISTRY.mounts.values() if isinstance(f, ArchiveFS)]   # закрыт и снят
    # вложенный: zip -> tar.gz -> файл; временная копия внутреннего архива удаляется при выходе
    enter("outer.zip"); enter("inner"); enter("a.tar.gz")
    inner = pnl.fs
    assert inner.outer_fs.scheme == "arc" and inner.local_copy and os.path.exists(inner.local_copy)
    assert pnl.uri().startswith("arc:arc:" + path("work", "outer.zip"))
    # вкладки запоминают каталог, где лежит самый внешний архив
    assert w.lside.state()[0][0]["path"] == work
    pnl.load(work, fs=LOCAL)
    w.gc_archives()
    assert not os.path.exists(inner.local_copy) and inner.closed
    # адрес arc: из закладки / Ctrl+L открывает архив сам
    got = w.resolve("arc:" + path("work", "a.tar.gz") + "#/src/sub")
    assert got and got[1] == "/src/sub" and got[0].scheme == "arc"
    # F3 / Enter по файлу внутри архива: временная копия, без «заливки обратно»
    afs, _ = got
    local = w.fetch_remote(afs, "/src/hello.txt", watch=False)
    assert open(local, "rb").read() == b"hi\n" and not w.watches
    opened = []
    tclinux.subprocess.Popen = lambda cmd, **kw: opened.append(cmd)
    pnl.load("/src", fs=afs)
    enter("hello.txt")
    assert opened and opened[-1][0] == "xdg-open" and not w.watches
    # плагины внутри архива: контекст знает, что это архив; терминал — нельзя; Make — молча мимо
    import plugin_api
    ctx = plugin_api.Context(w.plugins.host, {}, lambda: None)
    assert ctx.kind == "archive" and ctx.readonly and not ctx.is_local and ctx.host is None
    assert ctx.read_text("/src/hello.txt") == "hi\n" and "hello.txt" in ctx.listdir()
    try:
        ctx.run_in_terminal("ls"); assert 0
    except plugin_api.PluginError:
        pass
    open(path("work", "Makefile"), "w").write("a:\nb:\n")
    shown = []
    plugins.QMessageBox.warning = staticmethod(lambda *a, **k: shown.append(a[2]))
    make = [a for a in w.plugins.menu.actions() if a.text() == "&Make…"][0]
    make.trigger()
    assert not shown and "архива" in w.statusBar().currentMessage()
    # Shift+Enter на архиве — приложением системы, а не внутрь
    pnl.load(work, fs=LOCAL)
    for i in range(pnl.tree.topLevelItemCount()):
        if pnl.tree.topLevelItem(i).text(0).startswith("a.tar"):
            pnl.tree.setCurrentItem(pnl.tree.topLevelItem(i))
    w.op_open_external()
    assert opened[-1] == ["xdg-open", path("work", "a.tar.gz")] and pnl.fs is LOCAL
    print("archives ok")
finally:
    shutil.rmtree(tmp, ignore_errors=True)
