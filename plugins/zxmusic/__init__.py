"""Музыка ZX Spectrum в просмотрщике F3: модули Pro Tracker 3 (.pt3, в том числе TurboSound) и .ay.

Плагин превращает файл в звук (PCM), а окно, кнопки и клавиши — у программы (audioview.py).
pt3.py — модуль -> регистры чипа; ay.py + z80.py — код из .ay -> регистры; chip.py — регистры -> звук.
Без Qt, без numpy и внешних программ.
"""
from plugin_api import AudioTrack

from .ay import AyFile
from .chip import CLOCK, RATE, Mixer
from .pt3 import NO_ENVELOPE, Module

LIMIT = 1 << 20                       # таких файлов больше не бывает: это что-то другое


def _read(path):
    with open(path, "rb") as f:
        data = f.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("слишком большой файл для музыки ZX Spectrum")
    return data


class Pt3:
    rate = RATE
    first = 0

    def __init__(self, path):
        self.m = Module(_read(path))
        kind = "Pro Tracker 3" + (f", TurboSound ×{self.m.chips}" if self.m.chips > 1 else "")
        self.tracks = [AudioTrack(self.m.title, self.m.frames / 50, self.m.author, kind)]

    def render(self, _n):
        mix, players = Mixer(self.m.chips), self.m.players()
        ticks = CLOCK / 8 / 50
        for f in range(self.m.frames):
            for p, chip in zip(players, mix.chips):
                regs = p.frame()
                for r in range(13):
                    chip.regs[r] = regs[r]
                if regs[13] != NO_ENVELOPE:
                    chip.write(13, regs[13])
            mix.advance(ticks)
            if f % 25 == 24 or f == self.m.frames - 1:
                yield mix.take()


class Ay:
    rate = RATE

    def __init__(self, path):
        self.f = AyFile(_read(path))
        self.first = self.f.first
        self.tracks = [AudioTrack(s.title, s.seconds + s.fade, self.f.author, self.f.misc) for s in self.f.songs]
        self.render = self.f.render


def register(api):
    api.audio([".pt3"], Pt3, "Pro Tracker 3")
    api.audio([".ay"], Ay, "AY")
