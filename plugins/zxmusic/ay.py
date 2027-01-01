"""Файлы .ay (ZXAYEMUL): внутри — машинный код проигрывателя с данными, вынутый из игры или демо.

Выполняем его процессором z80.py: вызываем init, затем 50 раз в секунду interrupt (или прерывание
IM 2, если музыка ставит его сама) и слушаем порты: AY (#FFFD/#BFFD), «динамик» (#FE), Amstrad CPC
(#F4xx/#F6xx). Код из файла видит только свои 64 КБ памяти и эти порты — до компьютера ему не добраться.
"""
from array import array
import sys

from .chip import CLOCK, RATE, Mixer

FRAME = 70908                         # тактов Z80 между прерываниями ZX Spectrum 128
CPC_CLOCK, CPC_FRAME = 1000000, 80000
DEFAULT, FADE = 180, 4                # длина не указана: играем 3 минуты и плавно затихаем
MAX = 60 * 60
BEEPER = 0.6


class Song:
    def __init__(self, title, seconds, fade, regs, stack, init, play, blocks):
        self.title, self.seconds, self.fade = title, seconds, fade
        self.regs, self.stack, self.init, self.play, self.blocks = regs, stack, init, play, blocks


class AyFile:
    def __init__(self, data: bytes):
        self.d = data
        if data[:8] != b"ZXAYEMUL" or len(data) < 20:
            raise ValueError("это не музыка ZXAYEMUL (.ay)")
        self.author = self._string(12)
        self.misc = self._string(14)
        table = self._ptr(18)
        if table is None:
            raise ValueError("файл .ay повреждён: нет списка мелодий")
        self.songs = []
        for i in range(data[16] + 1):
            song = self._song(table + i * 4, i)
            if song:
                self.songs.append(song)
        if not self.songs:
            raise ValueError("файл .ay повреждён: ни одной целой мелодии")
        self.first = min(data[17], len(self.songs) - 1)

    def _w(self, a):
        if not 0 <= a <= len(self.d) - 2:
            raise ValueError("файл .ay оборван")
        return self.d[a] << 8 | self.d[a + 1]

    def _ptr(self, a):
        """Ссылки — смещения от собственного адреса, со знаком; 0 — нет."""
        off = self._w(a)
        to = a + (off ^ 0x8000) - 0x8000
        return to if off and 0 <= to < len(self.d) else None

    def _string(self, a):
        p = self._ptr(a)
        if p is None:
            return ""
        raw = self.d[p:p + 256].split(b"\0")[0]
        return raw.decode("latin-1" if all(b < 128 for b in raw) else "cp1251", "replace").strip()

    def _song(self, a, n):
        try:
            p = self._ptr(a + 2)
            points, blocks_at = self._ptr(p + 10), self._ptr(p + 12)
            stack, init, play = (self._w(points + i) for i in (0, 2, 4))
            blocks = []
            while self._w(blocks_at):
                addr, size, src = self._w(blocks_at), self._w(blocks_at + 2), self._ptr(blocks_at + 4)
                if src is not None:
                    size = min(size, 65536 - addr, len(self.d) - src)     # длина бывает с запасом
                    blocks.append((addr, self.d[src:src + size]))
                blocks_at += 6
                if blocks_at > len(self.d) - 2 or len(blocks) > 1000:
                    break
        except (TypeError, ValueError):
            return None
        if not blocks:
            return None
        frames, fade = self._w(p + 4), self._w(p + 6)
        known = frames > 0
        return Song(self._string(a) or f"Мелодия {n + 1}", min(MAX, frames / 50 if known else DEFAULT),
                    min(fade / 50, 10) if known else FADE,
                    (self.d[p + 8], self.d[p + 9]), stack, init or blocks[0][0], play, blocks)

    def render(self, n):
        """PCM s16le стерео кусками примерно по полсекунды."""
        return Machine(self.songs[n]).render()


class Machine:
    def __init__(self, song):
        from . import z80
        self.song = song
        self.cpu = cpu = z80.make(self._out, self._in)
        self.mixer = Mixer(1, CLOCK)
        self.chip = self.mixer.chips[0]
        self.frame, self.per_tick = FRAME, 16          # тактов процессора в тике AY
        self.last = 0                                  # до какого такта звук уже посчитан
        self.reg = self.latch = self.beeper = 0
        self.mode = ""                                 # "", "zx" или "cpc" — по первому обращению к чипу
        mem = cpu.mem
        mem[0:0x100] = b"\xC9" * 0x100                 # RST и ПЗУ — сразу RET
        mem[0x100:0x4000] = b"\xFF" * 0x3F00
        mem[0x38] = 0xFB                               # прерывание IM 1: EI; RET
        for addr, data in song.blocks:
            mem[addr:addr + len(data)] = data
        w = lambda v: bytes((v & 255, v >> 8))
        if song.play:                                  # DI; CALL init; M: IM 1; EI; HALT; CALL play; JR M
            boot = b"\xF3\xCD" + w(song.init) + b"\xED\x56\xFB\x76\xCD" + w(song.play) + b"\x18\xF7"
        else:                                          # DI; CALL init; M: IM 2; EI; HALT; JR M
            boot = b"\xF3\xCD" + w(song.init) + b"\xED\x5E\xFB\x76\x18\xFA"
        mem[0:len(boot)] = boot
        hi, lo = song.regs
        regs = {k: hi for k in ("a", "b", "d", "h", "a_", "b_", "d_", "h_", "ixh", "iyh")}
        regs.update({k: lo for k in ("f", "c", "e", "l", "f_", "c_", "e_", "l_", "ixl", "iyl")})
        cpu.set(**regs, sp=song.stack, pc=0, i=3)

    def _sync(self, t):
        if t > self.last:
            self.mixer.advance((t - self.last) / self.per_tick)
            self.last = t

    def _write(self, v, t):
        r = self.reg
        # та же величина ничего не меняет — кроме формы огибающей: её запись начинает огибающую заново
        if r == 13 or r < 13 and self.chip.regs[r] != v:
            self._sync(t)
            self.chip.write(r, v)

    def _out(self, port, v, t):
        # ZX проверяет не весь адрес (A15, A14, A1), и порты CPC #F4xx/#F6xx под это подходят:
        # пока не ясно, чья музыка, требуем точный младший байт #FD
        if self.mode == "zx" or not self.mode and port & 255 in (0xFD, 0xFE):
            if port & 0xC002 == 0xC000:
                self.reg, self.mode = v & 15, "zx"
                return
            if port & 0xC002 == 0x8000:
                self.mode = "zx"
                self._write(v, t)
                return
            if port & 255 == 0xFE:
                v &= 16
                if v != self.beeper:
                    self._sync(t)
                    self.beeper = v
                    self.mixer.level((1 if v else -1) * BEEPER * self.chip.pan[1][0])
                return
        if self.mode != "zx":
            hi = port >> 8
            if hi == 0xF4:
                self.latch = v
            elif hi == 0xF6 and v & 0xC0:
                if not self.mode:
                    self._sync(t)
                    self.mode = "cpc"
                    self.frame, self.per_tick = CPC_FRAME, 32
                    self.chip.k = self.mixer.k = RATE / (CPC_CLOCK / 8)
                if v & 0xC0 == 0xC0:
                    self.reg = self.latch & 15
                elif v & 0x80:
                    self._write(self.latch, t)

    def _in(self, port):
        if port & 0xC002 == 0xC000 and self.mode != "cpc":
            return self.chip.regs[self.reg]            # так музыка проверяет, есть ли AY
        return 255

    def render(self):
        frames = max(1, round(self.song.seconds * 50))
        fade = round(self.song.fade * 50)
        total, next_int = frames + fade, 0
        for f in range(total):
            next_int += self.frame
            self.cpu.run(next_int)
            self._sync(next_int)
            self.cpu.interrupt()
            if f % 25 == 24 or f == total - 1:
                pcm = self.mixer.take()
                yield _quieter(pcm, (total - f) / fade) if f >= frames else pcm


def _quieter(pcm, k):
    a = array("h")
    a.frombytes(pcm)
    if sys.byteorder == "big":
        a.byteswap()
    a = array("h", [int(v * k) for v in a])
    if sys.byteorder == "big":
        a.byteswap()
    return a.tobytes()
