"""Pro Tracker 3.x (.pt3): разбор модуля -> значения регистров AY, 50 раз в секунду.

Формат и алгоритм — по проигрывателю С. В. Бульбы (Ay_Emul) и его версии на C:
https://github.com/Volutar/pt3player — Copyright (c) 2023 Volutar, лицензия MIT; оттуда же таблицы нот и
громкости Pro Tracker. Проверено по дампам регистров Ay_Emul (модули версий 3.3-3.7).
TurboSound (два-три чипа) — оба вида: общий модуль и несколько модулей с подписью «02TS»/«03TS» в конце.
"""

NO_ENVELOPE = 0xFF                    # R13: форму огибающей не писать (запись начала бы её заново)


def _table(text):
    return [int(text[i:i + 3], 16) for i in range(0, 288, 3)]


# номер таблицы в модуле -> (для версий до 3.3, для 3.4 и новее)
_PT = _table(
    "C21B73ACEA339A09168938187A47366CE66D6105B95675194D048B44940C3D239B367336"
    "3082DC2B328C2682452242061E91CD1B319B18416E1591461341221121030F40E60D90CD"
    "0C20B70AC0A309A09108908107A07306C06606105B05605104D04804404003D039036033"
    "03002D02B02802602402202001E01C01B01901801601501401301201101000F00E00D00C"), _table(
    "C22B73ACFA339A19178948197A47376CF66D6115BA56751A4D048B44A40C3D239B367337"
    "3082DD2B428D2682462252061E91CE1B419B18416E15A1461341231121030F50E70DA0CE"
    "0C20B70AD0A309A09108908207A07306D06706105C05605204D04904504103D03A036033"
    "03102E02B02902702402202001F01D01B01A01801701601401301201101000F00E00D00C")
_ST = _table(
    "EF8E10D60C80BD8B28A889F09608E08587E077C7086B06405EC5945444F84B047042C3FD"
    "3BE3843583202F62CA2A227C2582382161F81DF1C21AC19017B16515113E12C11C10A0FC"
    "0EF0E10D60C80BD0B20A809F09608E08507E07707006B06405E05905404F04B04704203F"
    "03B03803503202F02C02A02702502302101F01D01C01A01901701601501301201101000F")
_ASM = _table(
    "D3EC80BCCB22A829EC95C8D68587E076E70469F6405E65915414F64AE46B42C3F03B7382"
    "34F3202F32C82A127B2572362161F81DC1C11A819017916415013D12C11B10B0FC0EE0E0"
    "0D40C80BD0B20A809F09608D08507E07707006A06405E05905405004B04704303F03C038"
    "03503202F02D02A02802602402202001E01D01B01A01901801501401301201101000F00E"), _table(
    "D10C55BA4AFCA5F9CA93D8B883B7C57556EC68862A5D257E52F4E549E45C41D3E23AB376"
    "3443152E92BF29827224F22E20F1F11D51BB1A218B17416014C1391281171070F90EB0DD"
    "0D10C50BA0B00A609D09408C08407C07506F06906305D05805304E04A04604203E03B037"
    "03403102F02C02902702502302101F01D01C01A01901701601501401201101000F00E00D")
_REAL = _table(
    "CDAC22B73ACFA339A19178948197A47376CF66D6115BA56751A4D048B44A40C3D239B367"
    "3373082DD2B428D2682462252061E91CE1B419B18416E15A1461341231121030F50E70DA"
    "0CE0C20B70AD0A309A09108908207A07306D06706105C05605204D04904504103D03A036"
    "03303102E02B02902702402202001F01D01B01A01801701601401301201101000F00E00D")
_REAL_OLD = _REAL[:43] + [_REAL[43] + 1] + _REAL[44:]     # в 3.3 отличается одна нота
NOTES = (_PT, (_ST, _ST), _ASM, (_REAL_OLD, _REAL))
_V = (
    "0000000000000000000000001111111100000011111222220000111122223333"
    "0000111222333444000111223334445500011223334455660011223344556677"
    "00112233455667780011233455667889001223445667889A00123345667899AB"
    "0012344567889ABC001234567789ABCD00123456789ABCDE0123456789ABCDEF")
VOLUME_OLD = [[int(c, 16) for c in _V[i:i + 16]] for i in range(0, 256, 16)]          # до 3.4
VOLUME = [[(v * a * 2 + 15) // 30 for a in range(16)] for v in range(16)]             # 3.5+


def _s16(v):
    return v - 65536 if v & 0x8000 else v


class _Channel:
    __slots__ = ("addr", "orn", "orn_loop", "orn_len", "orn_pos", "smp", "smp_loop", "smp_len", "smp_pos",
                 "volume", "skip", "left", "note", "to_note", "amp", "ton", "env_on", "on", "gliss",
                 "amp_slide", "noise_slide", "env_slide", "ton_acc", "slide", "slide_cnt", "slide_delay",
                 "slide_step", "slide_delta", "onoff", "on_time", "off_time")

    def __init__(self):
        for n in self.__slots__:
            setattr(self, n, 0)
        self.volume, self.left, self.skip = 15, 1, 1

    def restart(self):
        self.smp_pos = self.orn_pos = self.amp_slide = self.noise_slide = self.env_slide = 0
        self.slide_cnt = self.slide = self.ton_acc = self.onoff = 0


class Player:
    """Один чип. frame() -> список из 14 регистров; looped — модуль дошёл до конца и начал повтор."""

    def __init__(self, data: bytes, second=0):
        """second — номер набора TurboSound внутри одного модуля (0 — обычный)."""
        if len(data) < 202:
            raise ValueError("это не модуль PT3 (файл слишком короткий)")
        self.m = m = bytes(data[:65536]) + bytes(max(0, 65536 - len(data)) + 4)
        v = m[13] - 48
        self.version = v if 0 <= v <= 9 else 6
        end = m.find(b"\xff", 201, min(len(data), 201 + 256))
        self.positions = m[201:end] if end > 0 else b""
        self.patterns = self._w(103)
        if not self.positions or not 200 < self.patterns < len(data) or any(p % 3 for p in self.positions):
            raise ValueError("это не модуль PT3 (или он повреждён)")
        self.loop = m[102] if m[102] < len(self.positions) else 0
        self.second = second
        old = self.version <= 3
        self.notes = NOTES[min(m[99], 3)][0 if old else 1]
        self.volumes = VOLUME_OLD if self.version <= 4 else VOLUME
        self.delay = m[100]
        self.counter = 1
        self.pos = 0
        self.looped = False
        self.noise = self.noise_add = 0
        self.env_base = self.env_slide = self.env_slide_add = self.env_cnt = self.env_delay = 0
        self.env_shape = NO_ENVELOPE
        self.ch = [_Channel() for _ in range(3)]
        self._pattern()
        for c in self.ch:
            self._ornament(c, 0)
            self._sample(c, 1)

    def _w(self, a):
        return self.m[a & 0xFFFF] | self.m[(a & 0xFFFF) + 1] << 8

    def _pattern(self):
        i = self.positions[self.pos]
        if self.second:
            i = self.second * 3 - 3 - i
        for n, c in enumerate(self.ch):
            c.addr = self._w(self.patterns + (i + n) * 2)

    def _ornament(self, c, n):
        a = self._w(169 + n * 2)
        c.orn_loop, c.orn_len, c.orn, c.orn_pos = self.m[a], self.m[a + 1], a + 2, 0

    def _sample(self, c, n):
        a = self._w(105 + (n & 31) * 2)
        c.smp_loop, c.smp_len, c.smp = self.m[a], self.m[a + 1], a + 2

    def _envelope(self, c, shape):
        self.env_shape = shape
        self.env_base = self.m[c.addr + 1 & 0xFFFF] << 8 | self.m[c.addr + 2 & 0xFFFF]
        c.addr += 2
        self.env_slide = self.env_cnt = 0
        c.env_on, c.orn_pos = True, 0

    def _line(self, c):
        """Прочитать строку канала: команды до ноты (или паузы), затем их параметры в обратном порядке."""
        m, was_note, was_slide, todo = self.m, c.note, c.slide, []
        for _ in range(1000):
            op = m[c.addr & 0xFFFF]
            done = False
            if op >= 0xF0:
                self._ornament(c, op - 0xF0)
                c.addr += 1
                self._sample(c, m[c.addr & 0xFFFF] // 2)
                c.env_on = False
            elif op > 0xD0:
                self._sample(c, op - 0xD0)
            elif op == 0xD0:
                done = True
            elif op > 0xC0:
                c.volume = op - 0xC0
            elif op == 0xC0:
                c.restart()
                c.on, done = False, True
            elif op > 0xB1:
                self._envelope(c, op - 0xB1)
            elif op == 0xB1:
                c.addr += 1
                c.skip = m[c.addr & 0xFFFF]
            elif op == 0xB0:
                c.env_on, c.orn_pos = False, 0
            elif op >= 0x50:
                c.note = op - 0x50
                c.restart()
                c.on, done = True, True
            elif op >= 0x40:
                self._ornament(c, op - 0x40)
            elif op >= 0x20:
                self.noise = op - 0x20
            elif op >= 0x10:
                if op > 0x10:
                    self._envelope(c, op - 0x10)
                else:
                    c.env_on = False
                c.addr += 1
                self._sample(c, m[c.addr & 0xFFFF] // 2)
                c.orn_pos = 0
            elif op in (1, 2, 3, 4, 5, 8, 9):
                todo.append(op)
            c.addr += 1
            if done:
                break
        else:
            raise ValueError("модуль повреждён: строка без конца")

        def byte():
            c.addr += 1
            return m[c.addr - 1 & 0xFFFF]

        def word():
            return byte() | byte() << 8
        for op in reversed(todo):
            if op == 1:                               # глиссандо
                c.slide_delay = c.slide_cnt = byte()
                c.slide_step, c.gliss, c.onoff = _s16(word()), True, 0
                if not c.slide_cnt and self.version >= 7:
                    c.slide_cnt = 1
            elif op == 2:                             # портаменто к новой ноте
                c.slide_delay = c.slide_cnt = byte()
                word()                                # готовая разница частот — бывает неверной, считаем сами
                c.slide_step, c.gliss, c.onoff = abs(_s16(word())), False, 0
                c.slide_delta = self._freq(c.note) - self._freq(was_note)
                c.to_note, c.note = c.note, was_note
                if self.version >= 6:
                    c.slide = was_slide
                if c.slide_delta < c.slide:
                    c.slide_step = -c.slide_step
            elif op == 3:
                c.smp_pos = byte()
            elif op == 4:
                c.orn_pos = byte()
            elif op == 5:                             # вкл/выкл канала
                c.on_time = c.onoff = byte()
                c.off_time = byte()
                c.slide_cnt = c.slide = 0
            elif op == 8:
                self.env_delay = self.env_cnt = byte()
                self.env_slide_add = word()
            elif op == 9:
                self.delay = byte()
        c.left = c.skip

    def _freq(self, note):
        return self.notes[max(0, min(95, note))]

    def _tone(self, c):
        """Один тик сэмпла и орнамента. -> вклад канала в R7 (биты тона и шума)."""
        mixer = 0
        if c.on:
            m = self.m
            a = c.smp + c.smp_pos * 4
            b0, b1, ton = m[a & 0xFFFF], m[a + 1 & 0xFFFF], self._w(a + 2) + c.ton_acc
            if b1 & 0x40:
                c.ton_acc = ton & 0xFFFF
            note = c.note + m[c.orn + c.orn_pos & 0xFFFF] & 0xFF
            c.ton = ton + c.slide + self._freq(0 if note & 0x80 else note) & 0xFFF
            if c.slide_cnt:
                c.slide_cnt -= 1
                if not c.slide_cnt:
                    c.slide += c.slide_step
                    c.slide_cnt = c.slide_delay
                    if not c.gliss and (c.slide <= c.slide_delta if c.slide_step < 0 else c.slide >= c.slide_delta):
                        c.note = c.to_note
                        c.slide_cnt = c.slide = 0
            if b0 & 0x80:
                c.amp_slide = min(15, c.amp_slide + 1) if b0 & 0x40 else max(-15, c.amp_slide - 1)
            c.amp = self.volumes[c.volume][max(0, min(15, (b1 & 15) + c.amp_slide))]
            if not b0 & 1 and c.env_on:
                c.amp |= 16
            if b1 & 0x80:                             # сдвиг огибающей (со знаком, 5 бит)
                j = (b0 >> 1 | 0xF0 if b0 & 0x20 else b0 >> 1 & 15) + c.env_slide & 0xFF
                j -= (j & 0x80) << 1
                if b1 & 0x20:
                    c.env_slide = j
                self._env_add += j
            else:
                self.noise_add = (b0 >> 1) + c.noise_slide & 0xFF
                if b1 & 0x20:
                    c.noise_slide = self.noise_add
            mixer = b1 >> 1 & 0x48
            c.smp_pos = c.smp_pos + 1 & 255                # байт: 255 + 1 = 0, как на Z80
            if c.smp_pos >= c.smp_len:
                c.smp_pos = c.smp_loop
            c.orn_pos = c.orn_pos + 1 & 255
            if c.orn_pos >= c.orn_len:
                c.orn_pos = c.orn_loop
        else:
            c.amp = 0
        if c.onoff:
            c.onoff -= 1
            if not c.onoff:
                c.on = not c.on
                c.onoff = c.on_time if c.on else c.off_time
        return mixer

    def frame(self):
        self.env_shape = NO_ENVELOPE
        self.counter = self.counter - 1 & 0xFF
        if not self.counter:
            for n, c in enumerate(self.ch):
                c.left = c.left - 1 & 0xFF
                if c.left:
                    continue
                if n == 0 and not self.m[c.addr & 0xFFFF]:      # конец паттерна
                    self.pos += 1
                    if self.pos >= len(self.positions):
                        self.pos, self.looped = self.loop, True
                    self._pattern()
                    self.noise = 0
                self._line(c)
            self.counter = self.delay
        self._env_add = mixer = 0
        for n, c in enumerate(self.ch):
            mixer |= self._tone(c) >> 3 - n
        a, b, d = self.ch
        env = self.env_base + self._env_add + self.env_slide
        if self.env_cnt:
            self.env_cnt -= 1
            if not self.env_cnt:
                self.env_cnt = self.env_delay
                self.env_slide += self.env_slide_add
        return [a.ton & 255, a.ton >> 8, b.ton & 255, b.ton >> 8, d.ton & 255, d.ton >> 8,
                self.noise + self.noise_add & 31, mixer, a.amp, b.amp, d.amp, env & 255, env >> 8 & 255,
                self.env_shape]


def _text(raw):
    """Имя из заголовка: ASCII, cp866 (Спектрум, DOS) или cp1251 (Vortex Tracker в Windows)."""
    raw = bytes(b for b in raw if b >= 32).strip()
    common = set("оеаинтсрвлкмдпОЕАИНТСРВЛКМДП")
    return max((raw.decode(e, "replace") for e in ("cp866", "cp1251")), key=lambda s: sum(c in common for c in s))


class Module:
    """Файл .pt3 целиком: заголовок и проигрыватели по числу чипов."""
    MAX = 50 * 60 * 30                # полчаса: модуль без конца — повреждён

    def __init__(self, data: bytes):
        self.parts = []               # (данные модуля, номер набора)
        tag = data[-4:]
        if tag in (b"02TS", b"03TS") and len(data) > 250:
            n = tag[1] - 48
            foot, at = data[-4 - 6 * n:-4], 0
            for i in range(n):
                size = int.from_bytes(foot[i * 6 + 4:i * 6 + 6], "little")
                if foot[i * 6:i * 6 + 3] == b"PT3" and size:
                    self.parts.append((data[at:at + size], 0))
                at += size
        if not self.parts:
            self.parts = [(data, 0)]
            if len(data) > 98 and data[98] != 0x20 and data[:13] == b"Vortex Tracke"[:13]:
                self.parts.append((data, data[98]))
        self.players()                # проверка: негодный модуль — ValueError сразу
        self.title, self.author = _text(data[30:62]), _text(data[66:98])
        self.chips = len(self.parts)
        self.frames = self._length()

    def players(self):
        return [Player(d, n) for d, n in self.parts]

    def _length(self):
        """Сколько тиков до повтора (по первому чипу)."""
        p = self.players()[0]
        for n in range(self.MAX):
            p.frame()
            if p.looped:
                return max(1, n)
        raise ValueError("модуль повреждён: не кончается")
