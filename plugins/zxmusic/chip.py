"""Звук AY-3-8910/8912 (ZX Spectrum 128) на чистом Python — без numpy и компиляции.

Не перебираем каждый такт: выход чипа — ступеньки, поэтому считаем только моменты, когда уровень
меняется (переключение тона, сдвиг шума, шаг огибающей), и раскладываем ступеньку на два соседних
отсчёта по доле времени (это точное усреднение уровня внутри отсчёта — меньше призвуков, чем у
мгновенных значений). Сумму ступенек собирает itertools.accumulate, заодно убирая постоянную
составляющую. Так минута музыки считается за секунды.

Единица времени — «тик», 8 тактов чипа: полупериод тона — TP тиков, сдвиг шума — 2*NP, шаг
огибающей (16 уровней) — 2*EP.
"""
from array import array
from itertools import accumulate
import sys

RATE = 44100
CLOCK = 1773400                       # ZX Spectrum 128
# измеренная шкала громкости AY (Matthew Westcott) — доля от полного уровня
DAC = (0.0, 0.00999, 0.01445, 0.02106, 0.03070, 0.04555, 0.06450, 0.10736, 0.12659, 0.20499, 0.29221,
       0.37284, 0.49253, 0.63532, 0.80558, 1.0)
PAN = ((1.0, 0.35), (0.7, 0.7), (0.35, 1.0))      # ABC: A слева, B в центре, C справа
LEAK = 0.9995                         # фильтр постоянной составляющей, ~3,5 Гц
ULTRASOUND = 5                        # тон выше 22 кГц не слышен: остаётся половина уровня


def _noise():
    """Период генератора шума (17 бит, 131071 шаг) — один раз на все чипы."""
    out, r = bytearray(131071), 1
    for i in range(131071):
        out[i] = r & 1
        r = r >> 1 | ((r ^ r >> 3) & 1) << 16
    return bytes(out)


def _envelope(shape):
    """Уровни огибающей: 16 шагов один раз, дальше по кругу 32."""
    up, down, zero, top = list(range(16)), list(range(15, -1, -1)), [0] * 16, [15] * 16
    attack = shape & 4
    first = up if attack else down
    if not shape & 8:                                  # 0-7: один раз и тишина
        return first + zero * 2
    if shape & 1:                                      # держать последний уровень (или обратный ему)
        return first + (top if bool(attack) != bool(shape & 2) else zero) * 2
    return first + ((down + up if attack else up + down) if shape & 2 else first * 2)


NOISE = None
ENVELOPES = [_envelope(s) for s in range(16)]


class Ay:
    """Один чип. Пишет ступеньки в общие буферы микшера."""

    def __init__(self, clock=CLOCK, gain=1.0):
        global NOISE
        if NOISE is None:
            NOISE = _noise()
        self.k = RATE / (clock / 8)                    # отсчётов в тике
        self.regs = [0] * 16
        self.regs[7] = 0x3F
        self.tone, self.tcnt = [0, 0, 0], [0.0, 0.0, 0.0]
        self.npos, self.ncnt = 0, 0.0
        self.epos, self.ecnt, self.eseq = 0, 0.0, ENVELOPES[0]
        self.out = [0.0, 0.0, 0.0]                     # текущий уровень каналов
        self.pan = [(left * gain, right * gain) for left, right in PAN]

    def write(self, r, v):
        """Запись в регистр (r 0…13). Запись формы огибающей всегда начинает её заново."""
        if r > 13:
            return
        self.regs[r] = v & (0xFF, 0x0F, 0xFF, 0x0F, 0xFF, 0x0F, 0x1F, 0xFF, 0x1F, 0x1F, 0x1F, 0xFF, 0xFF, 0x0F)[r]
        if r == 13:
            self.epos, self.ecnt, self.eseq = 0, 0.0, ENVELOPES[v & 15]

    def run(self, start, ticks, bl, br):
        """Отыграть ticks тиков; start — место начала в буферах (в отсчётах, дробное)."""
        R, k, mixer = self.regs, self.k, self.regs[7]
        vols = R[8], R[9], R[10]
        # Период стал короче уже набежавшего счётчика — переключение сразу (min), как в чипе.
        # шум: моменты, когда бит меняется
        np = 2 * (R[6] or 1)
        noise0, nev = NOISE[self.npos], []
        cnt = min(self.ncnt, np)
        end = cnt + ticks
        n = int(end // np)
        if n:
            if mixer & 0x38 != 0x38 and any(vols):
                pos, t, bit, N = self.npos, np - cnt, noise0, NOISE
                for i in range(n):
                    pos += 1
                    if pos == 131071:
                        pos = 0
                    b = N[pos]
                    if b != bit:
                        bit = b
                        nev.append((t + i * np, 1, b))
            self.npos = (self.npos + n) % 131071
            end -= n * np
        self.ncnt = end
        # огибающая: её шаги
        ep = 2 * (R[11] | R[12] << 8 or 1)
        seq, pos = self.eseq, self.epos
        env0, eev = DAC[seq[pos]], []
        cnt = min(self.ecnt, ep)
        end = cnt + ticks
        n = int(end // ep)
        if n:
            if (vols[0] | vols[1] | vols[2]) & 16 and not (pos >= 16 and seq[16:32] == seq[32:] and len(set(seq[16:])) == 1):
                t, last = ep - cnt, seq[pos]
                for i in range(n):
                    pos += 1
                    if pos == 48:
                        pos = 16
                    if seq[pos] != last:
                        last = seq[pos]
                        eev.append((t + i * ep, 2, DAC[last]))
            else:
                pos += n
                if pos >= 48:
                    pos = 16 + (pos - 16) % 32
            self.epos = pos
            end -= n * ep
        self.ecnt = end

        for c in (0, 1, 2):
            tp = R[2 * c] | R[2 * c + 1] << 8 or 1
            tone, cnt = self.tone[c], min(self.tcnt[c], tp)
            end = cnt + ticks
            n = int(end // tp)
            self.tcnt[c] = end - n * tp
            self.tone[c] = tone ^ (n & 1)
            v, out = vols[c], self.out[c]
            gl, gr = self.pan[c]
            has_tone, has_noise = not mixer >> c & 1, not mixer >> c & 8
            env = v & 16
            level = env0 if env else DAC[v & 15]
            half = has_tone and tp <= ULTRASOUND
            if half:
                has_tone = False
            first = tp - cnt
            if level == 0.0 and not (env and eev):
                new = 0.0
                events = ()
            elif not has_noise and not (env and eev):
                # частый случай: чистый тон постоянной громкости — без общего цикла
                if half:
                    level *= 0.5
                new = level if tone or not has_tone else 0.0
                if new != out:
                    i = int(start)
                    f = start - i
                    d = new - out
                    bl[i] += d * gl * (1 - f); bl[i + 1] += d * gl * f
                    br[i] += d * gr * (1 - f); br[i + 1] += d * gr * f
                if has_tone and n:
                    dl, dr = level * gl, level * gr
                    if tone:
                        dl, dr = -dl, -dr
                    p, step = start + first * k, tp * k
                    for _ in range(n):
                        i = int(p)
                        f = p - i
                        x = dl * f
                        bl[i] += dl - x; bl[i + 1] += x
                        x = dr * f
                        br[i] += dr - x; br[i + 1] += x
                        dl, dr = -dl, -dr
                        p += step
                    new = level if tone ^ (n & 1) else 0.0
                self.out[c] = new
                continue
            else:
                events = list(nev) if has_noise else []
                if env:
                    events += eev
                if has_tone:
                    events += [(first + i * tp, 0, 0) for i in range(n)]
                events.sort()
                scale = 0.5 if half else 1.0
                t_on, n_on = tone if has_tone else 1, noise0 if has_noise else 1
                new = level * scale if t_on and n_on else 0.0
            if new != out:
                i = int(start)
                f = start - i
                d = new - out
                bl[i] += d * gl * (1 - f); bl[i + 1] += d * gl * f
                br[i] += d * gr * (1 - f); br[i + 1] += d * gr * f
                out = new
            for t, what, val in events:
                if what == 0:
                    t_on ^= 1
                elif what == 1:
                    n_on = val
                else:
                    level = val
                new = level * scale if t_on and n_on else 0.0
                if new != out:
                    p = start + t * k
                    i = int(p)
                    f = p - i
                    d = new - out
                    x = d * f
                    d -= x
                    bl[i] += d * gl; bl[i + 1] += x * gl
                    br[i] += d * gr; br[i + 1] += x * gr
                    out = new
            self.out[c] = out


class Mixer:
    """Несколько чипов -> стерео s16le. Время продвигают все чипы вместе: advance(тики), звук — take()."""

    def __init__(self, chips=1, clock=CLOCK):
        gain = 32000 / (sum(left for left, _ in PAN) * (1 if chips == 1 else 1.4 * chips / 2))
        self.peak = chips > 1                         # два чипа в полную силу могут выйти за шкалу
        self.chips = [Ay(clock, gain) for _ in range(chips)]
        self.k = self.chips[0].k
        self.pos = 0.0
        self.bl, self.br = [0.0] * 4096, [0.0] * 4096
        self.yl = self.yr = 0.0

    def advance(self, ticks):
        need = int(self.pos + ticks * self.k) + 4
        if need > len(self.bl):
            more = [0.0] * (need - len(self.bl) + 1024)
            self.bl += more
            self.br += more
        for c in self.chips:
            c.run(self.pos, ticks, self.bl, self.br)
        self.pos += ticks * self.k

    def level(self, d):
        """Ступенька «динамика» (порт #FE) — в оба канала сейчас."""
        i = int(self.pos)
        f = self.pos - i
        for b in (self.bl, self.br):
            b[i] += d * (1 - f)
            b[i + 1] += d * f

    def take(self) -> bytes:
        n = int(self.pos)
        if not n:
            return b""
        out = array("h", bytes(4 * n))
        for ch, buf, y in ((0, self.bl, self.yl), (1, self.br, self.yr)):
            part = buf[:n]
            part[0] += y * LEAK
            wave = list(accumulate(part, _leak))
            y = wave[-1]
            if self.peak or max(wave) > 32767 or min(wave) < -32768:
                wave = [32767 if v > 32767 else -32768 if v < -32768 else v for v in wave]
            out[ch::2] = array("h", map(int, wave))
            buf[:n] = []
            if ch:
                self.yr = y
            else:
                self.yl = y
        self.pos -= n
        if sys.byteorder == "big":
            out.byteswap()
        return out.tobytes()


def _leak(y, d):
    return y * LEAK + d
