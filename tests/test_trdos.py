"""Плагин trdarc: образы дискет TR-DOS (.trd, .scl) как папки. Без Qt — через ядро arcfs."""
import os, shutil, struct, sys, tempfile, threading
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "plugins"))

from arcfs import ArchiveFS
from trdarc.trdos import SclReader, TrdReader
from vfs import LOCAL


def entry(name, typ, p1, p2, secs, sec, trk):
    return name.ljust(8, b" ")[:8] + typ + struct.pack("<HH", p1, p2) + bytes([secs, sec, trk])


def make_trd(files, extra_catalog=b"", tracks=6, cut=None, label=b"TESTDISK"):
    """files: [(имя8, тип1, p1, p2, данные)] -> байты образа. Данные подряд с дорожки 1, сектора 0."""
    img = bytearray(tracks * 4096)
    pos, cat = 16, b""                                   # в секторах: дорожка 1 = сектор 16
    for name, typ, p1, p2, data in files:
        secs = (len(data) + 255) // 256
        cat += entry(name, typ, p1, p2, secs, pos % 16, pos // 16)
        img[pos * 256:pos * 256 + len(data)] = data
        pos += secs
    cat += extra_catalog
    img[:len(cat)] = cat
    img[0x8E3], img[0x8E7] = 0x16, 0x10
    img[0x8F5:0x8FD] = label
    return bytes(img[:cut] if cut else img)


def make_scl(files):
    body, data = b"SINCLAIR" + bytes([len(files)]), b""
    for name, typ, p1, p2, dat in files:
        secs = (len(dat) + 255) // 256
        body += name.ljust(8, b" ")[:8] + typ + struct.pack("<HH", p1, p2) + bytes([secs])
        data += dat.ljust(secs * 256, b"\0")
    body += data
    return body + struct.pack("<I", sum(body) & 0xFFFFFFFF)


tmp = tempfile.mkdtemp()
try:
    def write(name, data):
        p = os.path.join(tmp, name)
        with open(p, "wb") as f:
            f.write(data)
        return p

    def open_fs(reader, p):
        return ArchiveFS(reader, LOCAL, p, "TR-DOS").build_index()

    code = os.urandom(6000)
    basic = b"\x00\x0a\x05\x00\xef\x22\x22\x0d" + os.urandom(300)
    files = [(b"game", b"C", 32768, len(code), code),
             (b"boot", b"B", len(basic), len(basic) - 50, basic + b"\x80\xaa\x0a\x00"),  # + автостарт
             (b"a/b\x60\x90", b"D", 0, 4, b"data")]
    p = write("t.trd", make_trd(files))
    fs = open_fs(TrdReader(p), p)
    assert sorted(e.name for e in fs.listdir("/")) == ["a_b£_.D", "boot.B", "game.C"]
    assert fs.stat("/game.C").size == len(code) and fs.open_read("/game.C").read() == code
    assert fs.open_read("/boot.B").read() == basic                  # без 80 AA 0A 00
    assert fs.count == 3

    # дубликаты: ни один файл не теряется, даже если на диске уже есть настоящий «game~2.C»
    dups = [(b"game", b"C", 0, 3, b"one"), (b"game", b"C", 0, 3, b"two"),
            (b"game~2", b"C", 0, 3, b"own"), (b"game", b"C", 0, 3, b"thr")]
    p = write("dup.trd", make_trd(dups))
    fs = open_fs(TrdReader(p), p)
    got = {e.name: fs.open_read(e.path).read() for e in fs.listdir("/")}
    assert got == {"game.C": b"one", "game~3.C": b"two", "game~2.C": b"own", "game~4.C": b"thr"}, got
    assert fs.count == 4 and fs.skipped["dup"] == 0

    # удалённый и всё после терминатора — не показываем
    extra = b"\x01" + b"x" * 15 + b"\x00" + b"y" * 15 + entry(b"ghost", b"C", 0, 4, 1, 0, 1)
    p = write("del.trd", make_trd(files[:1], extra))
    assert [e.name for e in open_fs(TrdReader(p), p).listdir("/")] == ["game.C"]

    # обрезанный образ: файл за концом — скрыт, программа это сообщит
    p = write("cut.trd", make_trd(files[:1], cut=4096 + 3000))
    fs = open_fs(TrdReader(p), p)
    assert fs.listdir("/") == [] and fs.skipped["other"] == 1

    # два потока одновременно
    p = write("t.trd", make_trd(files))
    fs, out = open_fs(TrdReader(p), p), {}

    def rd(n):
        with fs.open_read(n) as f:
            out[n] = f.read()
    ths = [threading.Thread(target=rd, args=(n,)) for n in ("/game.C", "/boot.B")]
    for t in ths: t.start()
    for t in ths: t.join()
    assert out == {"/game.C": code, "/boot.B": basic}

    # не TR-DOS
    for bad in (os.urandom(10000), b"\0" * 100, bytes(0x900)):
        try:
            TrdReader(write("bad.trd", bad)); assert 0
        except ValueError as e:
            assert "TR-DOS" in str(e)

    # SCL, в том числе пустой (0 файлов — законный диск) и оборванный
    p = write("t.scl", make_scl(files[:2]))
    fs = open_fs(SclReader(p), p)
    assert sorted(e.name for e in fs.listdir("/")) == ["boot.B", "game.C"]
    assert fs.open_read("/boot.B").read() == basic and fs.open_read("/game.C").read() == code
    p = write("empty.scl", make_scl([]))
    assert open_fs(SclReader(p), p).listdir("/") == []
    for bad in (b"NOTSINCL\x01" + bytes(40), make_scl(files[:1])[:-1000]):
        try:
            SclReader(write("bad.scl", bad)); assert 0
        except ValueError:
            pass
    print("trdos ok")
finally:
    shutil.rmtree(tmp, ignore_errors=True)
