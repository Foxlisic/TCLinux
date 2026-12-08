"""Читатели форматов образов дискет ZX Spectrum (TR-DOS / Beta Disk) — без Qt.

Только «что лежит в образе» и «дай содержимое элемента». Имена, безопасность, лимиты и права —
за программой (arcfs).

.trd  — сырой дамп дискеты без заголовка: последовательность секторов по 256 байт,
        16 секторов на логическую дорожку (4096 байт). Смещение = дорожка*4096 + сектор*256.
        Файл часто короче полных 655360 байт: хвостовые дорожки обрезают.
.scl  — компактный контейнер TR-DOS: те же файлы, но без пустого места.
"""
import io
import os
import struct

from plugin_api import ArchiveEntry

SECTOR = 256
SECTORS_PER_TRACK = 16
TRACK_SIZE = SECTOR * SECTORS_PER_TRACK          # 4096
CATALOG_OFFSET = 0                                # секторы 0-7 дорожки 0
CATALOG_BYTES = 8 * SECTOR                         # 0x800: секторы 0-7
ENTRY_SIZE = 16
MAX_ENTRIES = CATALOG_BYTES // ENTRY_SIZE          # 128
INFO_OFFSET = 8 * SECTOR                          # сектор 8 дорожки 0 = 0x800
INFO_ID_OFFSET = 0xE7                                    # TR-DOS id, всегда 0x10
INFO_ID_VALUE = 0x10
INFO_TYPE = 0xE3                                  # тип диска (0x16/0x17/0x18/0x19)
INFO_LABEL = 0xF5                                 # метка диска, 8 байт
MIN_SIZE = INFO_OFFSET + SECTOR                   # 0x900: каталог + сектор информации
MAX_SIZE = 2 * 1024 * 1024                        # образ не бывает больше

SCL_MAGIC = b"SINCLAIR"
SCL_HEADER = 8 + 1                                # подпись + число файлов
SCL_ENTRY = 14                                    # первые 14 байтов каталожной записи
SCL_MAX_FILES = 128

MODE_FILE = 0o644


# ---------- имена и длины ----------

# Знакосимвольный набор ZX Spectrum отличается от ASCII двумя символами: 0x60 -> '£', 0x7F -> '©'.
ZX_REPLACEMENTS = {0x60: "£", 0x7F: "©"}


def _char(b: int) -> str:
    """Знакосимвольный набор ZX Spectrum: 0x20..0x7E как ASCII, 0x60 -> '£', 0x7F -> '©',
    всё остальное (управляющие и старшие) -> '_'."""
    if b in ZX_REPLACEMENTS:
        return ZX_REPLACEMENTS[b]
    if 0x20 <= b <= 0x7E:
        return chr(b)
    return "_"


def name_from_bytes(raw: bytes) -> str:
    """Имя файла: байты 0-7 без хвостовых пробелов; '/' и '\\' -> '_' (имя не должно создавать
    каталоги); пустое -> '_'."""
    out = "".join(_char(b) for b in raw.rstrip(b" "))
    out = out.replace("/", "_").replace("\\", "_")
    return out or "_"


def _type_char(b: int) -> str:
    return _char(b)


def disk_info(reader) -> dict:
    """Сектор информации диска (дорожка 0, сектор 8): id, тип, метка, свободные сектора.

    Нужен только чтобы объяснить пользователю, что за образ; на чтение файлов не влияет.
    """
    with open(reader.path, "rb") as f:
        f.seek(INFO_OFFSET)
        info = f.read(SECTOR)
    return {
        "id": info[INFO_ID_OFFSET],
        "type": info[INFO_TYPE],
        "label": name_from_bytes(info[INFO_LABEL:INFO_LABEL + 8]),
        "free_sectors": int.from_bytes(info[0xE5:0xE7], "little"),
        "first_free_sector": info[0xE1],
        "first_free_track": info[0xE2],
        "files": info[0xE4],
        "deleted": info[0xF4],
    }


def data_length(typ: int, p1: int, p2: int, sectors: int) -> int:
    """Точная длина данных файла (в байтах) по типу и параметрам каталожной записи.

    B — параметр 1 (программа + переменные), остальные типы — параметр 2. Точная длина не может
    превышать `sectors * 256`; если больше (битый каталог) — берём `sectors * 256`.
    """
    exact = p1 if typ == 0x42 else p2            # 'B' — p1, всё остальное — p2
    limit = sectors * SECTOR
    return min(exact, limit)


class SectionReader(io.RawIOBase):
    """Кусок образа: читает не больше `size` байт от `start`.

    `open()` возвращает именно его, а не «сырой» файл: содержимое элемента не может «врёт»
    о своём размере и вытащить наружу соседние данные образа. Потоки не переиспользуются —
    каждое чтение открывает свой (потоков может быть несколько одновременно)."""

    def __init__(self, path: str, start: int, size: int):
        self._f = open(path, "rb")
        self._start, self._pos, self._end = start, start, start + size
        try:
            self._f.seek(start)
        except BaseException:
            self._f.close()
            raise

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def readinto(self, b) -> int:
        if self._pos >= self._end:
            return 0
        data = self._f.read(min(len(b), self._end - self._pos))
        if not data:
            return 0
        b[:len(data)] = data
        self._pos += len(data)
        return len(data)

    def seek(self, offset: int, whence: int = 0) -> int:
        base = {0: self._start, 1: self._pos, 2: self._end}.get(whence)
        if base is None:
            raise ValueError("неверный whence")
        pos = base + offset
        if pos < self._start:
            raise OSError("за пределами данных файла")
        self._pos = self._f.seek(pos)
        return self._pos - self._start

    def tell(self) -> int:
        return self._pos - self._start

    def close(self):
        self._f.close()


class _Entry:
    """Запись каталога: имя, тип, точная длина, смещение данных в образе."""

    def __init__(self, name: str, typ: int, start: int, length: int):
        self.name = name
        self.type = typ
        self.start = start
        self.length = length

    @property
    def display(self) -> str:
        return f"{self.name}.{_type_char(self.type)}"


def _deduplicate(entries: list[_Entry]) -> list[_Entry]:
    """Дубликаты в каталоге TR-DOS — норма. Первый остаётся как есть, дальше name~2.T, name~3.T…
    Ни один файл не выбрасываем."""
    seen: dict[str, int] = {}
    out: list[_Entry] = []
    for e in entries:
        base = e.display
        n = seen.get(base, 0) + 1
        seen[base] = n
        if n > 1:
            e.name = f"{e.name}~{n}"
        out.append(e)
    return out


def _read_catalog(data: bytes, file_size: int) -> list[_Entry]:
    """Каталог .trd: записи по 16 байт с 0x000. 0x00 в первом байте имени — конец каталога,
    0x01 — удалённый файл (его не показываем)."""
    entries: list[_Entry] = []
    for i in range(MAX_ENTRIES):
        e = data[i * ENTRY_SIZE:(i + 1) * ENTRY_SIZE]
        if len(e) < ENTRY_SIZE:
            break
        if e[0] == 0x00:                          # конец каталога: дальше мусор
            break
        if e[0] == 0x01:                          # удалённый файл
            continue
        p1, p2 = struct.unpack_from("<HH", e, 9)
        sectors, sector, track = e[13], e[14], e[15]
        start = track * TRACK_SIZE + sector * SECTOR
        length = data_length(e[8], p1, p2, sectors)
        item = _Entry(name_from_bytes(e[0:8]), e[8], start, length)
        item.outside = sector > SECTORS_PER_TRACK - 1 or start + length > file_size
        entries.append(item)
    return _deduplicate(entries)


# ---------- .trd ----------

class TrdReader:
    """Образ дискеты TR-DOS (.trd) как папка. Только чтение: образ не меняется.

    Файл не держим открытым: `open()` каждый раз открывает его заново — можно читать несколько
    файлов из нескольких потоков сразу.
    """

    def __init__(self, path: str):
        self.path = path
        try:
            size = os.path.getsize(path)
        except OSError as e:
            raise ValueError(f"не удалось прочитать «{os.path.basename(path)}»: {e}") from e
        if not MIN_SIZE <= size <= MAX_SIZE:
            raise ValueError("это не образ диска TR-DOS (.trd)")
        with open(path, "rb") as f:
            f.seek(INFO_OFFSET + INFO_ID_OFFSET)
            if f.read(1) != bytes([INFO_ID_VALUE]):
                raise ValueError("это не образ диска TR-DOS (.trd)")
        self.size = size

    def disk_info(self) -> dict:
        """Служебные сведения о диске (для сообщений): тип, метка, свободные сектора."""
        with open(self.path, "rb") as f:
            f.seek(INFO_OFFSET)
            info = f.read(SECTOR)
        label = "".join(_char(b) for b in info[INFO_LABEL:INFO_LABEL + 8]).rstrip()
        free = struct.unpack_from("<H", info, 0xE5)[0]
        return {"type": info[INFO_TYPE], "label": label, "free_sectors": free}

    def entries(self):
        with open(self.path, "rb") as f:
            catalog = f.read(CATALOG_BYTES)
        try:
            mtime = os.path.getmtime(self.path)
        except OSError:
            mtime = 0.0
        for item in _read_catalog(catalog, self.size):
            if item.outside:                      # данных в образе нет — программа скроет и скажет
                yield ArchiveEntry(item.display, "other")
                continue
            yield ArchiveEntry(item.display, "file", item.length, mtime, MODE_FILE,
                               key=(item.start, item.length))

    def open(self, entry):
        """Заново открытый поток только с данными элемента (entry.key = смещение, длина)."""
        start, size = entry.key if entry.key else (0, 0)
        return SectionReader(self.path, int(start), int(size))

    def close(self):
        pass


# ---------- .scl (необязательная часть формата: тот же каталог, без пустого места) ----------

class SclReader:
    """SCL — компактный контейнер TR-DOS: подпись 'SINCLAIR', заголовки файлов, затем их данные
    подряд. Имена и длины — как в .trd. Неверная контрольная сумма не фатальна: файл открываем."""

    def __init__(self, path: str):
        self.path = path
        try:
            size = os.path.getsize(path)
        except OSError as e:
            raise ValueError(f"не удалось прочитать «{os.path.basename(path)}»: {e}") from e
        if size < SCL_HEADER + 4 or size > MAX_SIZE:
            raise ValueError("это не образ TR-DOS (.scl)")
        with open(path, "rb") as f:
            head = f.read(SCL_HEADER + SCL_ENTRY)
        if head[:8] != SCL_MAGIC:
            raise ValueError("это не образ TR-DOS (.scl)")
        count = head[8]
        # пустого контейнера не бывает: 0 файлов — не образ; заголовков должно хватать
        if not 1 <= count <= SCL_MAX_FILES or len(head) < SCL_HEADER + SCL_ENTRY:
            raise ValueError("это не образ TR-DOS (.scl)")
        headers_end = SCL_HEADER + count * SCL_ENTRY
        if size < headers_end + 4:                # не хватает места даже под заголовки
            raise ValueError("образ TR-DOS (.scl) оборван")
        with open(path, "rb") as f:
            data = f.read(headers_end)
        total = 0
        for i in range(count):
            total += data[SCL_HEADER + i * SCL_ENTRY + 13] * SECTOR
        if headers_end + total > size - 4:        # данных меньше, чем обещают заголовки
            raise ValueError("образ TR-DOS (.scl) оборван")
        self.size = size
        self.count = count
        self.checksum_ok = self._check(size)

    def _check(self, size: int) -> bool:
        with open(self.path, "rb") as f:
            body = f.read(size - 4)
            stored = struct.unpack("<I", f.read(4))[0]
        return (sum(body) & 0xFFFFFFFF) == stored

    def entries(self):
        headers_end = SCL_HEADER + self.count * SCL_ENTRY
        with open(self.path, "rb") as f:
            head = f.read(headers_end)
        try:
            mtime = os.path.getmtime(self.path)
        except OSError:
            mtime = 0.0
        entries: list[_Entry] = []
        pos = headers_end
        for i in range(self.count):
            e = head[SCL_HEADER + i * SCL_ENTRY:SCL_HEADER + (i + 1) * SCL_ENTRY]
            if len(e) < SCL_ENTRY:
                break
            p1, p2 = struct.unpack_from("<HH", e, 9)
            sectors = e[13]
            length = data_length(e[8], p1, p2, sectors)
            item = _Entry(name_from_bytes(e[0:8]), e[8], pos, length)
            item.outside = pos + length > self.size
            entries.append(item)
            pos += sectors * SECTOR               # данные идут подряд, по числу секторов
        for item in _deduplicate(entries):
            if item.outside:
                yield ArchiveEntry(item.display, "other")
                continue
            yield ArchiveEntry(item.display, "file", item.length, mtime, MODE_FILE,
                               key=(item.start, item.length))

    def open(self, entry):
        start, size = entry.key if entry.key else (0, 0)
        return SectionReader(self.path, int(start), int(size))

    def close(self):
        pass
