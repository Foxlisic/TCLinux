"""Запись в архивы (arcwrite): новый zip/tar.*, дописать в существующий, совпадения имён (заменить /
пропустить / отмена), файл против каталога, ссылки, права; при любой ошибке и отмене архив цел."""
import io, os, shutil, stat, sys, tarfile, tempfile, zipfile
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

import arcwrite, fileops
from arcwrite import Packer, writable_format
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

    # не тот формат
    try:
        Packer(UI(), os.path.join(tmp, "a.7z"), []); assert 0
    except fileops.OpError:
        pass
    print("arcwrite ok")
finally:
    shutil.rmtree(tmp, ignore_errors=True)
