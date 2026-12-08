"""Образы дискет ZX Spectrum (TR-DOS / Beta Disk) как папки: Enter — внутрь, «..» — обратно,
F3 — просмотр файла, F5 — скопировать наружу.

Только чтение: образ диска не меняется (это обеспечивает программа). Плагин знает только формат:
trdos.py (без Qt).
"""
from .trdos import SclReader, TrdReader


def register(api):
    api.archive([".trd"], TrdReader, "TR-DOS")
    api.archive([".scl"], SclReader, "SCL")
