"""EXIF в JPEG: перенести в пересохранённый файл (Qt его не пишет). Без Qt.

Дата съёмки, камера и координаты остаются. Поворот сбрасывается (картинка уже повёрнута), размеры — новые.
Встроенная миниатюра стирается: в ней осталось бы то, что отрезали.
"""
import struct

HEAD = b"Exif\0\0"


def take(jpeg: bytes):
    """Блок EXIF из JPEG или None."""
    if jpeg[:2] != b"\xff\xd8":
        return None
    i = 2
    while i + 4 <= len(jpeg) and jpeg[i] == 0xFF:
        m = jpeg[i + 1]
        if m == 0xFF:                          # заполнитель
            i += 1
            continue
        if m in (0xDA, 0xD9):                  # дальше — сама картинка
            break
        n = int.from_bytes(jpeg[i + 2:i + 4], "big")
        if m == 0xE1 and jpeg[i + 4:i + 10] == HEAD:
            return jpeg[i + 4:i + 2 + n]
        i += 2 + n
    return None


def clean(block: bytes, width: int, height: int):
    """Поправить EXIF под новую картинку; None — разобрать не удалось (лучше без него, чем с неверным)."""
    t = bytearray(block[len(HEAD):])
    try:
        e = {b"II": "<", b"MM": ">"}[bytes(t[:2])]

        def u16(o): return struct.unpack_from(e + "H", t, o)[0]
        def u32(o): return struct.unpack_from(e + "I", t, o)[0]

        def entries(o):
            """{тег: смещение записи}, смещение указателя на следующий каталог."""
            n = u16(o)
            return {u16(o + 2 + 12 * i): o + 2 + 12 * i for i in range(n)}, o + 2 + 12 * n

        def value(o): return u16(o + 8) if u16(o + 2) == 3 else u32(o + 8)

        def put(o, v):
            kind, count = u16(o + 2), u32(o + 4)
            if count == 1 and kind in (3, 4):
                struct.pack_into(e + ("H" if kind == 3 else "I"), t, o + 8, v)

        main, tail = entries(u32(4))
        if 0x0112 in main:                     # Orientation
            put(main[0x0112], 1)
        for tag, v in ((0x0100, width), (0x0101, height)):
            if tag in main:
                put(main[tag], v)
        if 0x8769 in main:
            sub, _ = entries(u32(main[0x8769] + 8))
            for tag, v in ((0xA002, width), (0xA003, height)):
                if tag in sub:
                    put(sub[tag], v)
        if u32(tail):
            thumb, _ = entries(u32(tail))
            for at, size in ((0x0201, 0x0202), (0x0111, 0x0117)):
                if at in thumb and size in thumb:
                    o, n = value(thumb[at]), value(thumb[size])
                    if u32(thumb[at] + 4) != 1 or o + n > len(t):
                        return None            # стереть миниатюру не можем
                    t[o:o + n] = bytes(n)
            struct.pack_into(e + "I", t, tail, 0)
    except (struct.error, KeyError, ValueError):
        return None
    return HEAD + bytes(t)


def put(jpeg: bytes, block: bytes) -> bytes:
    """Вставить EXIF в JPEG — первым блоком, как требует стандарт (JFIF, если есть, — перед ним)."""
    if jpeg[:2] != b"\xff\xd8" or len(block) + 2 > 0xFFFF:
        return jpeg
    i = 2
    if jpeg[2:4] == b"\xff\xe0":
        i += 2 + int.from_bytes(jpeg[4:6], "big")
    return jpeg[:i] + b"\xff\xe1" + (len(block) + 2).to_bytes(2, "big") + block + jpeg[i:]
