"""Запись в архивы (arcwrite): новый zip/tar.*, дописать в существующий, совпадения имён (заменить /
пропустить / отмена), файл против каталога, ссылки, права; при любой ошибке и отмене архив цел."""
import io, os, shutil, stat, sys, tarfile, tempfile, zipfile, zlib
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

import arcwrite, fileops
from arcwrite import Deleter, DirMaker, FileMaker, Packer, Renamer, Updater, writable_format
from errors import Cancelled
from vfs import LOCAL

assert writable_format("a.ZIP") == "zip" and writable_format("a.tar.gz") == "tar:gz"
assert writable_format("a.tgz") == "tar:gz" and writable_format("a.tar") == "tar"
assert writable_format("a.gz") is None and writable_format("a.7z") is None and writable_format(".zip") is None
assert arcwrite.strip_suffix("x.tar.xz") == "x" and arcwrite.strip_suffix("x.txt") == "x.txt"


class UI(fileops.NullUI):
    def __init__(self, answers=()):
        self.answers, self.asked = list(answers), []

    def ask_overwrite(self, src, dst, s, d):
        self.asked.append(dst)
        return self.answers.pop(0) if self.answers else fileops.OVERWRITE


def names(path):
    if path.endswith(".zip"):
        with zipfile.ZipFile(path) as z:
            return sorted(z.namelist())
    with tarfile.open(path) as t:
        return sorted(m.name + ("/" if m.isdir() else "") for m in t)


def read(path, name):
    if path.endswith(".zip"):
        with zipfile.ZipFile(path) as z:
            return z.read(name).decode()
    with tarfile.open(path) as t:
        return t.extractfile(name).read().decode()


tmp = tempfile.mkdtemp()
try:
    src = os.path.join(tmp, "src")
    os.makedirs(os.path.join(src, "dir", "sub"))
    open(os.path.join(src, "a.txt"), "w").write("A")
    open(os.path.join(src, "dir", "b.txt"), "w").write("B" * 5000)
    open(os.path.join(src, "dir", "sub", "c.sh"), "w").write("#!/bin/sh")
    os.chmod(os.path.join(src, "dir", "sub", "c.sh"), 0o755)
    os.symlink("a.txt", os.path.join(src, "link"))
    os.symlink(src, os.path.join(src, "dir", "loop"))               # петля — не ходим внутрь
    S = lambda *p: (LOCAL, os.path.join(src, *p))

    for suf in (".zip", ".tar", ".tar.gz", ".tar.xz", ".tar.bz2"):
        arc = os.path.join(tmp, "out" + suf)
        errs = Packer(UI(), arc, [S("a.txt"), S("dir"), S("link")]).run()
        assert not errs, (suf, errs)
        n = names(arc)
        assert n == sorted(["a.txt", "dir/", "dir/b.txt", "dir/loop", "dir/sub/", "dir/sub/c.sh", "link"]), (suf, n)
        assert read(arc, "dir/b.txt") == "B" * 5000
        # дописать: новый файл в подкаталог архива и замена существующего
        open(os.path.join(tmp, "new.txt"), "w").write("NEW")
        open(os.path.join(tmp, "a.txt"), "w").write("A2")
        ui = UI([fileops.OVERWRITE])
        errs = Packer(ui, arc, [(LOCAL, os.path.join(tmp, "new.txt"))], base="dir/sub").run()
        assert not errs and not ui.asked and "dir/sub/new.txt" in names(arc), errs
        errs = Packer(ui, arc, [(LOCAL, os.path.join(tmp, "a.txt"))]).run()
        assert not errs and ui.asked and ui.asked[0].endswith("→ a.txt") and read(arc, "a.txt") == "A2"
        assert names(arc).count("a.txt") == 1 and read(arc, "dir/b.txt") == "B" * 5000
        # пропустить — архив тот же
        before = open(arc, "rb").read()
        errs = Packer(UI([fileops.SKIP]), arc, [S("a.txt")]).run()
        assert errs == ["Нечего добавлять — всё пропущено"] and open(arc, "rb").read() == before
        # отмена в вопросе — архив тот же, временных файлов нет
        errs = Packer(UI([fileops.CANCEL]), arc, [S("a.txt")]).run()
        assert "не изменён" in errs[0] and open(arc, "rb").read() == before
        assert not [f for f in os.listdir(tmp) if f.endswith(".tclinux-tmp")]
        # файл поверх каталога — ошибка, ничего не меняем
        os.makedirs(os.path.join(tmp, "x"), exist_ok=True)
        shutil.copy(os.path.join(tmp, "a.txt"), os.path.join(tmp, "x", "dir"))
        errs = Packer(UI(), arc, [(LOCAL, os.path.join(tmp, "x", "dir"))]).run()
        assert "каталог «dir»" in errs[0] and open(arc, "rb").read() == before
        # каталог в уже существующий каталог — сливается
        os.makedirs(os.path.join(tmp, "y", "dir"), exist_ok=True)
        open(os.path.join(tmp, "y", "dir", "z.txt"), "w").write("Z")
        errs = Packer(UI(), arc, [(LOCAL, os.path.join(tmp, "y", "dir"))]).run()
        assert not errs and "dir/z.txt" in names(arc) and read(arc, "dir/b.txt") == "B" * 5000
        print(suf, "ok")

    # права и ссылки
    with tarfile.open(os.path.join(tmp, "out.tar")) as t:
        assert t.getmember("dir/sub/c.sh").mode & 0o111
        assert t.getmember("link").issym() and t.getmember("link").linkname == "a.txt"
        assert t.getmember("dir/loop").issym()
    with zipfile.ZipFile(os.path.join(tmp, "out.zip")) as z:
        i = z.getinfo("link")
        assert stat.S_ISLNK(i.external_attr >> 16) and z.read(i) == b"a.txt"
        assert (z.getinfo("dir/sub/c.sh").external_attr >> 16) & 0o111

    # права самого архива сохраняются
    arc = os.path.join(tmp, "out.zip")
    os.chmod(arc, 0o600)
    Packer(UI(), arc, [(LOCAL, os.path.join(tmp, "new.txt"))]).run()
    assert stat.S_IMODE(os.stat(arc).st_mode) == 0o600

    # архив сам в себя — нельзя
    errs = Packer(UI(), arc, [(LOCAL, arc)]).run()
    assert "сам в себя" in errs[0]

    # старые элементы с «опасными» именами и ссылками переносятся как есть
    evil = os.path.join(tmp, "evil.tar")
    with tarfile.open(evil, "w") as t:
        for name, data in (("../up.txt", b"u"), ("/abs.txt", b"a")):
            ti = tarfile.TarInfo(name); ti.size = len(data); t.addfile(ti, io.BytesIO(data))
        ti = tarfile.TarInfo("sl"); ti.type = tarfile.SYMTYPE; ti.linkname = "/etc/passwd"; t.addfile(ti)
    Packer(UI(), evil, [S("a.txt")]).run()
    with tarfile.open(evil) as t:
        got = {m.name: m for m in t}
    assert {"../up.txt", "abs.txt", "sl", "a.txt"} <= set(got) or {"../up.txt", "/abs.txt", "sl", "a.txt"} <= set(got), got
    assert got["sl"].linkname == "/etc/passwd"

    # зашифрованный zip — не трогаем
    enc = os.path.join(tmp, "enc.zip")
    with zipfile.ZipFile(enc, "w") as z:
        z.writestr("s.txt", "secret")
    data = bytearray(open(enc, "rb").read())
    data[6] |= 1                                                      # бит «зашифрован» в локальном заголовке
    cd = data.rfind(b"PK\x01\x02"); data[cd + 8] |= 1                 # и в центральном каталоге
    open(enc, "wb").write(data)
    before = open(enc, "rb").read()
    errs = Packer(UI(), enc, [S("a.txt")]).run()
    assert "зашифрован" in errs[0] and open(enc, "rb").read() == before

    # источник «врёт» о размере (менялся во время упаковки) — архив не тронут
    class Liar:
        local = True
        def __init__(self): self.f = LOCAL
        def uri(self, p): return p
        def lstat(self, p):
            e = LOCAL.lstat(p); e.size += 10; return e
        def open_read(self, p): return LOCAL.open_read(p)
    for name in ("out.zip", "out.tar.gz"):
        arc = os.path.join(tmp, name)
        before = open(arc, "rb").read()
        errs = Packer(UI(), arc, [(Liar(), os.path.join(tmp, "new.txt"))], base="liar").run()
        assert errs and "не изменён" in errs[-1] and open(arc, "rb").read() == before, (name, errs)

    # отмена во время записи — архив тот же
    class CancelUI(UI):
        def progress(self, label, done, total):
            if done:
                raise Cancelled
    arc = os.path.join(tmp, "out.tar.xz")
    before = open(arc, "rb").read()
    errs = Packer(CancelUI(), arc, [S("dir")], base="again").run()
    assert "прервана" in errs[0] and open(arc, "rb").read() == before
    assert not [f for f in os.listdir(tmp) if f.endswith(".tclinux-tmp")]

    # ---------- удаление ----------
    for suf in (".zip", ".tar", ".tar.gz", ".tar.xz", ".tar.bz2"):
        arc = os.path.join(tmp, "del" + suf)
        assert not Packer(UI(), arc, [S("a.txt"), S("dir"), S("link")]).run()
        errs = Deleter(UI(), arc, ["/a.txt"]).run()
        assert not errs and names(arc) == ["dir/", "dir/b.txt", "dir/loop", "dir/sub/", "dir/sub/c.sh", "link"], (suf, errs)
        before = open(arc, "rb").read()
        for bad in ("/a.txt", "/", "/di"):                            # нет такого, корень, часть имени
            errs = Deleter(UI(), arc, [bad]).run()
            assert errs and open(arc, "rb").read() == before, (suf, bad)
        errs = Deleter(CancelUI(), arc, ["/link"]).run()
        assert "прервана" in errs[0] and open(arc, "rb").read() == before
        assert not Deleter(UI(), arc, ["/dir/sub"]).run()             # каталог — со всем содержимым
        assert names(arc) == ["dir/", "dir/b.txt", "dir/loop", "link"] and read(arc, "dir/b.txt") == "B" * 5000
        assert not Deleter(UI(), arc, ["/dir", "/link"]).run() and names(arc) == []
        assert not Packer(UI(), arc, [S("a.txt")]).run() and names(arc) == ["a.txt"]   # в пустой — снова можно
    assert not [f for f in os.listdir(tmp) if f.endswith(".tclinux-tmp")]

    # zip: каталог без своей записи не исчезает; комментарий цел; повторы имени уходят все
    arc = os.path.join(tmp, "nodirs.zip")
    with zipfile.ZipFile(arc, "w") as z:
        z.comment = "привет".encode()
        z.writestr("d/e/one", "1"); z.writestr("d\\e\\two", "2"); z.writestr("dd", "x")
    assert not Deleter(UI(), arc, ["/d/e/one", "/d/e/two"]).run()
    assert names(arc) == ["d/e/", "dd"] and zipfile.ZipFile(arc).comment.decode() == "привет"
    arc = os.path.join(tmp, "dup.tar")

    def put(t, name, data=None, link=None):
        ti = tarfile.TarInfo(name)
        if link:
            ti.type, ti.linkname = tarfile.LNKTYPE, link
            return t.addfile(ti)
        ti.size = len(data)
        t.addfile(ti, io.BytesIO(data))
    with tarfile.open(arc, "w") as t:
        put(t, "./f", b"old"); put(t, "f", b"new"); put(t, "../up", b"u"); put(t, "g", b"g")
    assert not Deleter(UI(), arc, ["/f"]).run() and names(arc) == ["../up", "g"]

    # tar: удалили (или заменили) файл, на который есть жёсткие ссылки, — их данные целы
    long = "очень-длинное-имя-" * 12
    for how in ("delete", "replace"):
        arc = os.path.join(tmp, how + "-hard.tar.gz")
        with tarfile.open(arc, "w:gz", format=tarfile.PAX_FORMAT) as t:
            put(t, long, b"DATA" * 1000); put(t, "h1", link=long); put(t, "h2", link=long); put(t, "z", b"z")
        if how == "delete":
            assert not Deleter(UI(), arc, ["/" + long]).run()
        else:
            open(os.path.join(tmp, "x", "r"), "w").write("R")
            with tarfile.open(arc, "w:gz") as t:
                put(t, "r", b"DATA" * 1000); put(t, "h1", link="r"); put(t, "h2", link="r"); put(t, "z", b"z")
            assert not Packer(UI(), arc, [(LOCAL, os.path.join(tmp, "x", "r"))]).run()
            assert read(arc, "r") == "R"
        assert read(arc, "h1") == read(arc, "h2") == "DATA" * 1000 and read(arc, "z") == "z"
        with tarfile.open(arc) as t:
            assert t.getmember("h1").isreg() and t.getmember("h2").linkname == "h1"

    errs = Deleter(UI(), enc, ["/s.txt"]).run()
    assert "зашифрован" in errs[0]
    nope = os.path.join(tmp, "nope.zip")
    assert Deleter(UI(), nope, ["/a"]).run() and not os.path.exists(nope)

    # ---------- переименование и новый каталог ----------
    for suf in (".zip", ".tar", ".tar.gz", ".tar.xz", ".tar.bz2"):
        arc = os.path.join(tmp, "ren" + suf)
        assert not Packer(UI(), arc, [S("a.txt"), S("dir"), S("link")]).run()
        assert not Renamer(UI(), arc, "/a.txt", "/Имя.txt").run()
        assert not Renamer(UI(), arc, "/dir", "/Папка").run()
        assert names(arc) == sorted(["Имя.txt", "link", "Папка/", "Папка/b.txt", "Папка/loop", "Папка/sub/",
                                     "Папка/sub/c.sh"]), (suf, names(arc))
        assert read(arc, "Папка/b.txt") == "B" * 5000 and read(arc, "Имя.txt") == "A"
        assert not DirMaker(UI(), arc, "/new/deep").run() and "new/deep/" in names(arc)
        assert not Renamer(UI(), arc, "/Имя.txt", "/new/deep/a").run() and read(arc, "new/deep/a") == "A"
        before = open(arc, "rb").read()
        for job in (Renamer(UI(), arc, "/link", "/Папка"), Renamer(UI(), arc, "/Папка", "/link"),
                    Renamer(UI(), arc, "/Папка", "/Папка/x"), Renamer(UI(), arc, "/нет", "/x"),
                    Renamer(UI(), arc, "/link", "/a\\b"), Renamer(UI(), arc, "/link", "/"),
                    Renamer(UI(), arc, "/", "/x"), Renamer(UI(), arc, "/link", "/Папка/b.txt/x"),
                    Renamer(CancelUI(), arc, "/link", "/x"), DirMaker(CancelUI(), arc, "/x"),
                    DirMaker(UI(), arc, "/new"), DirMaker(UI(), arc, "/link"), DirMaker(UI(), arc, "/"),
                    DirMaker(UI(), arc, "/Папка/b.txt/x")):
            assert job.run() and open(arc, "rb").read() == before, suf
    assert not [f for f in os.listdir(tmp) if f.endswith(".tclinux-tmp")]
    # права целы, у похожих имён — ничего; каталог без своей записи; опустевший каталог остаётся
    with tarfile.open(os.path.join(tmp, "ren.tar")) as t:
        assert t.getmember("Папка/sub/c.sh").mode & 0o111 and t.getmember("link").linkname == "a.txt"
    arc = os.path.join(tmp, "nodirs2.zip")
    with zipfile.ZipFile(arc, "w") as z:
        z.writestr("d/one", "1"); z.writestr("d2/two", "2")
        zi = zipfile.ZipInfo("u.txt")
        zi.extra = b"\x75\x70\x05\x00" + b"\x01" + zlib.crc32(b"u.txt").to_bytes(4, "little")
        z.writestr(zi, "u")
    assert not Renamer(UI(), arc, "/d", "/e").run() and names(arc) == ["d2/two", "e/one", "u.txt"]
    assert not Renamer(UI(), arc, "/e/one", "/one").run() and names(arc) == ["d2/two", "e/", "one", "u.txt"]
    assert not Renamer(UI(), arc, "/u.txt", "/v.txt").run()
    with zipfile.ZipFile(arc) as z:
        assert z.read("v.txt") == b"u" and z.getinfo("v.txt").extra == b"" and z.testzip() is None
    # tar: жёсткие ссылки следуют за переименованным, в том числе с длинными именами (pax)
    arc = os.path.join(tmp, "renhard.tar.gz")
    with tarfile.open(arc, "w:gz", format=tarfile.PAX_FORMAT) as t:
        put(t, "d/" + long, b"DATA"); put(t, "h", link="d/" + long); put(t, "d/h2", link="d/" + long)
    assert not Renamer(UI(), arc, "/d", "/e").run()
    assert names(arc) == sorted(["e/" + long, "e/h2", "h"]) and read(arc, "h") == read(arc, "e/h2") == "DATA"
    assert not Renamer(UI(), arc, "/e/" + long, "/e/s").run()
    assert names(arc) == ["e/h2", "e/s", "h"] and read(arc, "h") == read(arc, "e/h2") == read(arc, "e/s") == "DATA"
    assert "зашифрован" in Renamer(UI(), enc, "/s.txt", "/t.txt").run()[0]
    assert DirMaker(UI(), nope, "/a").run() and not os.path.exists(nope)

    # ---------- правка файла ----------
    new = os.path.join(tmp, "edited")
    open(new, "w").write("НОВОЕ" * 900)
    sha = lambda data: arcwrite.digest(io.BytesIO(data))
    for suf in (".zip", ".tar", ".tar.gz", ".tar.xz", ".tar.bz2"):
        arc = os.path.join(tmp, "upd" + suf)
        assert not Packer(UI(), arc, [S("a.txt"), S("dir"), S("link")]).run()
        order = [m.name for m in tarfile.open(arc)] if suf != ".zip" else zipfile.ZipFile(arc).namelist()
        u = Updater(UI(), arc, "/dir/sub/c.sh", new, sha(b"#!/bin/sh"))
        assert not u.run() and u.now == arcwrite.file_digest(new), suf
        assert read(arc, "dir/sub/c.sh") == "НОВОЕ" * 900 and read(arc, "dir/b.txt") == "B" * 5000
        assert order == ([m.name for m in tarfile.open(arc)] if suf != ".zip" else zipfile.ZipFile(arc).namelist())
        before = open(arc, "rb").read()
        u = Updater(UI(), arc, "/dir/sub/c.sh", new, sha(b"#!/bin/sh"))      # в архиве уже другое
        assert u.run() and u.conflict and open(arc, "rb").read() == before
        for bad in ("/нет", "/dir"):
            u = Updater(UI(), arc, bad, new)
            assert u.run() and u.missing and open(arc, "rb").read() == before
        assert Updater(UI(), arc, "/a.txt", new + "-нет").run() and open(arc, "rb").read() == before
        assert Updater(CancelUI(), arc, "/a.txt", new).run() and open(arc, "rb").read() == before
    with tarfile.open(os.path.join(tmp, "upd.tar")) as t:
        m = t.getmember("dir/sub/c.sh")
        assert m.mode & 0o111 and abs(m.mtime - os.stat(new).st_mtime) < 60
    with zipfile.ZipFile(os.path.join(tmp, "upd.zip")) as z:
        assert (z.getinfo("dir/sub/c.sh").external_attr >> 16) & 0o111 and z.testzip() is None
    # повторы имени: правили последний — остаётся один; длинные имена и дробные даты pax; жёсткие ссылки
    arc = os.path.join(tmp, "upd-dup.tar")
    with tarfile.open(arc, "w", format=tarfile.PAX_FORMAT) as t:
        put(t, "f", b"old"); put(t, "f", b"last")
        ti = tarfile.TarInfo(long); ti.size, ti.mtime = 1, 1000.5
        t.addfile(ti, io.BytesIO(b"1"))
        put(t, "h", link=long)
    u = Updater(UI(), arc, "/f", new, sha(b"last"))
    assert not u.run() and names(arc).count("f") == 1 and read(arc, "f") == "НОВОЕ" * 900
    assert not Updater(UI(), arc, "/h", new).run() and read(arc, "h") == "НОВОЕ" * 900 and read(arc, long) == "1"
    assert not Updater(UI(), arc, "/" + long, new).run() and read(arc, long) == "НОВОЕ" * 900
    with tarfile.open(arc) as t:
        assert t.getmember(long).mtime > 1e9
    assert Updater(UI(), nope, "/a", new).run() and not os.path.exists(nope)
    assert not [f for f in os.listdir(tmp) if f.endswith(".tclinux-tmp")]

    # ---------- новый пустой файл ----------
    for suf in (".zip", ".tar", ".tar.gz", ".tar.xz", ".tar.bz2"):
        arc = os.path.join(tmp, "new" + suf)
        assert not Packer(UI(), arc, [S("a.txt"), S("dir")]).run()
        assert not FileMaker(UI(), arc, "/dir/нов/f.txt").run() and read(arc, "dir/нов/f.txt") == ""
        assert read(arc, "dir/b.txt") == "B" * 5000
        before = open(arc, "rb").read()
        for bad in ("/a.txt", "/dir", "/a.txt/x", "/", "/a\\b"):
            assert FileMaker(UI(), arc, bad).run() and open(arc, "rb").read() == before, (suf, bad)

    # не тот формат
    try:
        Packer(UI(), os.path.join(tmp, "a.7z"), []); assert 0
    except fileops.OpError:
        pass
    print("arcwrite ok")
finally:
    shutil.rmtree(tmp, ignore_errors=True)
