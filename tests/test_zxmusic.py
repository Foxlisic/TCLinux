"""Плагин zxmusic: Z80, PT3 (регистры, длина, TurboSound), .ay (IM 1, IM 2, «динамик», CPC), звук чипа —
на самодельных файлах; и в окне F3: мелодии в файле, отмена, временные файлы, битый файл, плагин выключен."""
import glob, os, shutil, sys, tempfile, time
from array import array
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path[:0] = [ROOT, os.path.join(ROOT, "plugins")]
import zxmusic
from zxmusic import ay, chip, pt3, z80


def w16(v):
    return bytes((v & 255, v >> 8))


def pcm(chunks):
    a = array("h")
    a.frombytes(b"".join(chunks))
    if sys.byteorder == "big":
        a.byteswap()
    return a


def pitch(a, ch=0):
    """Частота по переходам через ноль вверх."""
    x = a[ch::2]
    n = sum(1 for p, q in zip(x, x[1:]) if p < 0 <= q)
    return n * chip.RATE / len(x)


# ---------- Z80 ----------
ports = []
cpu = z80.make(lambda p, v, t: ports.append((p, v)))
#        LD B,10; XOR A; L: ADD A,B; DJNZ L; LD (8000),A; LD HL,1234; PUSH HL; POP IX; LD (IX+1),7  ; OUT (FE),A; HALT
prog = bytes.fromhex("060A AF 80 10FD 320080 213412 E5 DDE1 DD360107 D3FE 76")
cpu.mem[:len(prog)] = prog
cpu.set(sp=0x9000)
cpu.run(5000)
r = cpu.regs()
assert cpu.mem[0x8000] == 55 and cpu.mem[0x1235] == 7 and ports == [(55 << 8 | 0xFE, 55)] and r["halted"] and r["t"] >= 5000
assert not cpu.interrupt()                                            # DI — прерывания нет
cpu.set(iff1=1, im=1)
assert cpu.interrupt() and cpu.regs()["pc"] == 0x38 and not cpu.regs()["halted"]
cpu.mem[0:4] = bytes.fromhex("3E992776")[:4]                          # LD A,99h; DAA; HALT
cpu.set(pc=0, a=0, f=0, halted=False, iff1=0); cpu.run(cpu.regs()["t"] + 20)
assert cpu.regs()["a"] == 0x99
cpu.mem[0x4000:0x4003] = b"abc"                                       # LDIR
cpu.mem[0:14] = bytes.fromhex("210040 110050 010300 EDB0 76 0000")[:14]
cpu.set(pc=0, halted=False); cpu.run(cpu.regs()["t"] + 300)
assert cpu.mem[0x5000:0x5003] == b"abc" and cpu.regs()["c"] == 0


# ---------- PT3 ----------
def module(notes, name=b"ProTracker 3.5 compilation of ", title=b"Test", tail=b"", positions=(0,), volume=15, env=False):
    """Канал A играет ноты по 4 строки; B и C молчат."""
    m = bytearray(name.ljust(30)[:30] + title.ljust(32) + b" by " + "Автор".encode("cp1251").ljust(32) + b" ")
    assert len(m) == 99
    m += bytes((1, 3, len(positions), 0)) + bytes(2 + 64 + 32) + bytes(positions) + b"\xff"
    def at(pos, data):
        m[pos:pos + 2] = w16(len(m))
        m.extend(data)
    at(105 + 2, bytes((0, 1, 0 if env else 1, 0x8F, 0, 0)))             # сэмпл 1: тон, полная громкость, без шума
    at(169, bytes((0, 1, 0)))                                          # орнамент 0
    rows = bytes((0xB1, 4, 0xC0 + volume)) + (bytes((0xBE, 1, 0x20)) if env else b"") + bytes(0x50 + n for n in notes) + b"\0"
    a = len(m); m.extend(rows)
    b = len(m); m.extend(bytes((0xB1, 4)) + b"\xC0" * len(notes))
    at(103, w16(a) + w16(b) + w16(b))
    return bytes(m) + tail


data = module([45, 57])
M = pt3.Module(data)
assert (M.title, M.author, M.chips, M.frames) == ("Test", "Автор", 1, 24), (M.title, M.author, M.frames)
p = M.players()[0]
f = [p.frame() for _ in range(25)]
lo, hi = pt3.NOTES[1][1][45], pt3.NOTES[1][1][57]
assert f[0] == f[11] == [lo & 255, lo >> 8, 0, 0, 0, 0, 0, 8, 15, 0, 0, 0, 0, 255], f[0]
assert f[12][:2] == [hi & 255, hi >> 8] and p.looped and f[24] == f[0]
assert pt3.Module(module([45] * 2, positions=(0, 0, 0))).frames == 72
e = pt3.Module(module([45], env=True)).players()[0].frame()
assert e[8] == 31 and e[11:] == [0x20, 1, 13], e
# громкость старых версий: у 3.4 своя таблица, у 3.5 — формула
assert pt3.VOLUME_OLD[12] == [0, 0, 1, 2, 3, 4, 4, 5, 6, 7, 8, 8, 9, 10, 11, 12] and pt3.VOLUME[7][15] == 7
assert pt3.Module(module([45], name=b"ProTracker 3.3 compilation of ")).players()[0].version == 3
# TurboSound: два модуля и подпись
two = module([57])
ts = data + two + b"PT3!" + w16(len(data)) + b"PT3!" + w16(len(two)) + b"02TS"
M = pt3.Module(ts)
assert M.chips == 2 and M.frames == 24 and M.players()[1].frame()[0] == hi & 255
for bad in (b"", b"x" * 100, b"\0" * 5000, data[:150], os.urandom(3000), b"<html>" * 100):
    try:
        pt3.Module(bad)
        assert 0, bad[:10]
    except ValueError:
        pass


# ---------- звук чипа ----------
def play(regs, sec=1.0, chips=1):
    mix = chip.Mixer(chips)
    for r, v in regs:
        for c in mix.chips:
            c.write(r, v)
    mix.advance(chip.CLOCK / 8 * sec)
    return pcm([mix.take()])


tone = play([(0, 252), (7, 0x3E), (8, 15)])
assert len(tone) in (2 * chip.RATE, 2 * chip.RATE - 2) and abs(pitch(tone) - chip.CLOCK / 16 / 252) < 2, pitch(tone)
assert max(tone[::2]) > 1.5 * max(tone[1::2]) > 0                       # A — слева
assert max(play([(0, 252), (7, 0x3E), (8, 8)])) < max(tone) / 4
assert not any(play([(7, 0x3F), (8, 0)]))
assert len(set(play([(6, 5), (7, 0x37), (8, 15)]))) > 1000              # шум
E = chip.ENVELOPES                                                     # чем кончается огибающая
assert [E[s][16:] == [15] * 32 for s in (11, 13)] == [True] * 2
assert all(E[s][16:] == [0] * 32 for s in (0, 1, 2, 3, 4, 5, 6, 7, 9, 15))
assert E[8][:17] == list(range(15, -1, -1)) + [15] and E[12][:17] == list(range(16)) + [0]
assert E[10][:20] == list(range(15, -1, -1)) + [0, 1, 2, 3] and E[14][:20] == list(range(16)) + [15, 14, 13, 12]
# период резко уменьшился, счётчик уже больше него — не выходим за буфер (так падал TurboSound)
mix = chip.Mixer(2)
for period in (4095, 1, 3000, 6, 4095, 2):
    for c in mix.chips:
        for r, v in ((0, period & 255), (1, period >> 8), (6, 31 if period > 9 else 1), (7, 0x36), (8, 31), (11, period & 255),
                     (12, period >> 8), (13, 14)):
            c.write(r, v)
    mix.advance(4433.5)
    assert len(mix.take()) > 3000


# ---------- .ay ----------
def ayfile(songs, author=b"Me", first=0):
    """songs — [(название, кадров, затухание, init, play, [(адрес, код)])]"""
    d = bytearray(b"ZXAYEMUL" + bytes(8) + bytes((len(songs) - 1, first)) + bytes(2))
    def link(pos, data):
        d[pos:pos + 2] = ((len(d) - pos) & 0xFFFF).to_bytes(2, "big")
        d.extend(data)
        return len(d) - len(data)
    be = lambda *v: b"".join(x.to_bytes(2, "big") for x in v)
    link(12, author + b"\0")
    table = link(18, bytes(4 * len(songs)))
    for i, (name, frames, fade, init, play_, blocks) in enumerate(songs):
        link(table + i * 4, name + b"\0")
        s = link(table + i * 4 + 2, bytes(4) + be(frames, fade) + bytes(2) + bytes(4))
        link(s + 10, be(0xF000, init, play_))
        b = link(s + 12, b"".join(be(a, len(c), 0) for a, c in blocks) + be(0))
        for n, (_a, c) in enumerate(blocks):
            link(b + n * 6 + 4, c)
    return bytes(d)


def out_ay(reg, val):                                                  # LD BC,FFFD; LD A,reg; OUT (C),A; LD B,BF; LD A,val; OUT (C),A
    return bytes((0x01, 0xFD, 0xFF, 0x3E, reg, 0xED, 0x79, 0x06, 0xBF, 0x3E, val, 0xED, 0x79))


init = out_ay(0, 252) + out_ay(7, 0x3E) + out_ay(8, 15) + b"\xC9"
every = bytes.fromhex("3A0090 3C 320090 E601") + b"\x28\x0E" + out_ay(0, 126) + b"\xC9" + out_ay(0, 252) + b"\xC9"
im1 = (b"IM1", 50, 0, 0x8000, 0x8100, [(0x8000, init), (0x8100, b"\xC9")])
# сам ставит IM 2 (таблица FE00..FF00 -> FDFD) и меняет тон из прерывания
vec = bytes.fromhex("F33EFEED47 ED5E 2100FE 1101FE 010001 36FD EDB0") + init[:-1] + b"\xFB\x76\x18\xFD"
im2 = (b"IM2", 50, 0, 0x8000, 0, [(0x8000, vec), (0xFDFD, b"\xC3\x00\x90"), (0x9000, b"\xF5\xC5" + out_ay(0, 126) + b"\xC1\xF1\xFB\xC9")])
# «динамик»: L: LD A,10; OUT (FE),A; LD B,n; DJNZ $; XOR A; OUT (FE),A; LD B,n; DJNZ $; JR L
beep = (b"beep", 50, 0, 0x8000, 0, [(0x8000, bytes.fromhex("F3 3E10 D3FE 0600 10FE AF D3FE 0600 10FE 18EF"))])


def out_cpc(reg, val):                                                 # F4 <- номер/значение, F6 <- C0/80
    s = b""
    for v, strobe in ((reg, 0xC0), (val, 0x80)):
        s += bytes((0x01, 0, 0xF4, 0x3E, v, 0xED, 0x79, 0x06, 0xF6, 0x3E, strobe, 0xED, 0x79))
    return s


cpc = (b"cpc", 50, 0, 0x8000, 0x8100, [(0x8000, out_cpc(0, 142) + out_cpc(7, 0x3E) + out_cpc(8, 15) + b"\xC9"), (0x8100, b"\xC9")])
A = ay.AyFile(ayfile([im1, im2, beep, cpc]))
assert [s.title for s in A.songs] == ["IM1", "IM2", "beep", "cpc"] and A.author == "Me"
for n, want in ((0, chip.CLOCK / 16 / 252), (1, chip.CLOCK / 16 / 126), (3, 1e6 / 16 / 142)):
    a = pcm(A.render(n))
    assert abs(len(a) / 2 / chip.RATE - 1) < 0.01 and abs(pitch(a) - want) < 12, (n, pitch(a), want)
a = pcm(A.render(2))
assert 430 < pitch(a) < 560 and max(a) > 5000, pitch(a)
# длина не указана — 3 минуты с затуханием; затухание указано — тише к концу
s = ay.AyFile(ayfile([im1[:1] + (0, 0) + im1[3:]])).songs[0]
assert (s.seconds, s.fade) == (180, 4)
a = pcm(ay.AyFile(ayfile([im1[:1] + (25, 50) + im1[3:]])).render(0))
assert abs(len(a) / 2 / chip.RATE - 1.5) < 0.02 and max(a[-4000:]) < max(a[40000:50000]) / 5
good = ayfile([im1])
for bad in (b"", b"ZXAYEMUL", b"ZXAYAMAD" + good[8:], good[:30], b"ZXAYEMUL" + bytes(300)):
    try:
        ay.AyFile(bad)
        assert 0, bad[:12]
    except ValueError:
        pass
next(ay.AyFile(b"ZXAYEMUL" + b"\xff" * 300).render(0))                  # мусор, похожий на файл, — не падаем
import random
rnd = random.Random(1)
for _ in range(6):                                                     # случайный код — тоже
    code = bytes(rnd.randrange(256) for _ in range(3000))
    sum(map(len, ay.AyFile(ayfile([(b"?", 25, 0, 0x8000, 0x8400, [(0x8000, code)])])).render(0)))
print("zxmusic ok")

# ---------- в окне ----------
try:
    from PySide6.QtCore import QEventLoop, Qt, QTimer
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from PySide6 import QtMultimedia  # noqa: F401
except ImportError:
    print("zxmusic window skip (нет PySide6 / QtMultimedia)")
    sys.exit(0)
app = QApplication.instance() or QApplication([])
tmp = tempfile.mkdtemp()
try:
    os.environ["HOME"] = os.path.join(tmp, "home")
    os.makedirs(os.environ["HOME"])
    wavs = os.path.join(tmp, "wav"); os.makedirs(wavs)
    tempfile.tempdir = wavs
    d = os.path.join(tmp, "zx"); os.makedirs(d)
    def put(name, data):
        p = os.path.join(d, name)
        open(p, "wb").write(data)
        return p
    one = put("1.PT3", module([45, 57], title="Песня".encode("cp866")))
    multi = put("2.ay", ayfile([im1, im2, cpc], first=1))
    slow = put("3.ay", ayfile([im1[:1] + (60000, 0) + im1[3:]]))
    bad = put("4.pt3", b"junk" * 300)
    import audioview, plugins, tclinux, theme, viewer
    from settings import Settings
    theme.apply(app, "light")
    plugins.USER_DIR = os.path.join(tmp, "nouser")
    w = tclinux.MainWindow(d, tmp, Settings(os.path.join(tmp, "s.json")))

    def until(cond, what, sec=20):
        t = time.monotonic()
        while not cond():
            assert time.monotonic() - t < sec, what
            loop = QEventLoop(); QTimer.singleShot(20, loop.quit); loop.exec()     # не qWait — см. test_audioview
    made = lambda: glob.glob(wavs + "/tclinux-*.wav")
    ended = lambda x: x.player.mediaStatus() == audioview._mm.QMediaPlayer.EndOfMedia

    v = viewer.ViewerWindow(one, w)
    a = v.audio
    assert v.mode == "audio" and "Готовлю" in a.note.text()
    until(a.playing, "pt3 не играет")
    assert a.title.text() == "Песня" and a.artist.text() == "Автор" and "Pro Tracker 3" in v.statusBar().currentMessage()
    assert a.songs.isHidden() and len(made()) == 1
    until(lambda: ended(a), "не доиграл")
    # N — следующий файл; в нём три мелодии, начинаем с указанной
    QTest.keyClick(a, Qt.Key_N)
    assert v.path == multi
    until(a.playing, "ay не играет")
    assert a.songs.count() == 3 and a.songs.currentIndex() == 1 and a.title.text() == "IM2" and len(made()) == 1
    assert "PgUp" in v.statusBar().currentMessage()
    QTest.keyClick(a, Qt.Key_PageDown)
    until(lambda: a.title.text() == "cpc" and a.playing(), "PgDn")
    QTest.keyClick(a, Qt.Key_PageDown)                                 # дальше некуда
    assert a.job.track == 2
    a.play_track(0)
    a.follow.setChecked(True)                                         # «подряд» — сначала мелодии этого файла
    until(lambda: a.title.text() == "IM2" and a.playing(), "подряд")
    a.follow.setChecked(False)
    # закрыли, пока готовится длинная, — поток остановлен, временных файлов нет
    QTest.keyClick(a, Qt.Key_N)
    assert v.path == slow
    job = a.job
    until(lambda: made() and "%" in a.note.text(), "прогресс")
    QTest.keyClick(a, Qt.Key_Space)                                    # играть ещё нечего — не падаем
    v.close()
    until(lambda: not job.is_alive(), "поток не остановился")
    assert not made()
    # битый — hex с причиной
    v = viewer.ViewerWindow(bad, w)
    until(lambda: v.mode == "hex", "битый")
    assert "не модуль PT3" in v.statusBar().currentMessage()
    v.close()
    # плагин выключен — обычный файл
    p = next(x for x in w.plugins.plugins if x.id == "zxmusic")
    assert p.builtin and not p.error
    w.plugins.set_enabled(p, False)
    w.plugins.load_all()
    v = viewer.ViewerWindow(one, w)
    assert v.mode == "hex"
    v.close()
    print("zxmusic window ok")
finally:
    tempfile.tempdir = None
    shutil.rmtree(tmp, ignore_errors=True)
