"""Простой редактор картинок: F4 на PNG, JPEG, WebP, BMP, TIFF, GIF (api.on_edit).

Файл с сервера или из архива программа отдаёт временной копией и сама возвращает сохранённое на место.
"""
import os

SUFFIXES = [".png", ".jpg", ".jpeg", ".jfif", ".webp", ".bmp", ".tif", ".tiff", ".gif"]
_open = {}                                   # файл -> окно: второй F4 на том же файле — в то же окно


def register(api):
    api.on_edit(edit, SUFFIXES)


def edit(ctx, path):
    from .window import EditorWindow, Unreadable
    key = os.path.realpath(path)
    w = _open.get(key)
    if w is None:
        try:
            w = EditorWindow(ctx, path)
        except Unreadable as e:
            ctx.status(f"Не открылось как картинка ({e}) — открываю обычным редактором", 8000)
            return False
        _open[key] = w
        w.closed.connect(lambda: _open.pop(key, None))
    ctx.show_window(w)
    return True
