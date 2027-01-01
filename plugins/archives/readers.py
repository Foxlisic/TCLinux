"""Читатели форматов — без Qt. Только «что лежит в архиве» и «дай содержимое элемента»;
имена, ссылки, права, размеры и «только чтение» проверяет программа (arcfs.py).

Потокобезопасность: open() каждый раз открывает свой дескриптор файла — копирование и F3 могут
читать один архив одновременно из разных потоков.
"""
import bz2
import errno
import gzip
import io
import lzma
import os
import stat as st
import tarfile
import time
import zipfile

from plugin_api import ArchiveEntry

CHUNK = 1 << 20


def _decompressor(path):
    """Функция «открыть заново» для файла: по сигнатуре, а не по имени (.tgz бывает и просто tar)."""
    with open(path, "rb") as f:
        head = f.read(6)
    if head.startswith(b"\x1f\x8b"):
        return lambda: gzip.open(path, "rb")
    if head.startswith(b"BZh"):
        return lambda: bz2.open(path, "rb")
    if head.startswith(b"\xfd7zXZ\x00"):
        return lambda: lzma.open(path, "rb")
    return lambda: open(path, "rb")


# ---------- tar, tar.gz, tar.bz2, tar.xz ----------
class TarReader:
    def __init__(self, path):
        self.path = path
        self.reopen = _decompressor(path)
        with self.reopen() as f:                 # сразу понятная ошибка, если это не tar
            head = f.read(512)
        empty = head == bytes(512)               # архив без элементов: сразу нулевые блоки конца
        if len(head) < 512 or not empty and head[257:262] != b"ustar" and not _old_tar(head):
            raise ValueError("это не tar-архив (или он повреждён)")

    def entries(self):
        seen = {}                                # имя -> (смещение данных, размер): для жёстких ссылок
        with tarfile.open(self.path, "r:*") as tar:
            for m in tar:
                if m.isdir():
                    yield ArchiveEntry(m.name, "dir", 0, m.mtime, m.mode)
                elif m.isreg() and not m.issparse():
                    seen[m.name] = (m.offset_data, m.size)
                    yield ArchiveEntry(m.name, "file", m.size, m.mtime, m.mode, key=(m.offset_data, m.size))
                elif m.islnk() and m.linkname in seen:
                    off, size = seen[m.linkname]     # жёсткая ссылка — те же данные, это обычный файл
                    yield ArchiveEntry(m.name, "file", size, m.mtime, m.mode, key=(off, size))
                else:
                    yield ArchiveEntry(m.name, "other")   # симлинки, устройства, sparse — программа скроет

    def open(self, entry):
        offset, _size = entry.key
        f = self.reopen()                        # свой дескриптор на каждое чтение
        try:
            f.seek(offset)                       # в сжатом потоке — распаковкой до нужного места
        except BaseException:
            f.close()
            raise
        return f

    def close(self):
        pass


def _old_tar(head: bytes) -> bool:
    """Старый tar без «ustar»: проверяем контрольную сумму заголовка."""
    try:
        stored = int(head[148:156].replace(b"\0", b" ").strip() or b"-1", 8)
    except ValueError:
        return False
    calc = sum(head[:148]) + 8 * 32 + sum(head[156:512])
    return stored == calc


# ---------- zip ----------
class _ZipMember(io.RawIOBase):
    """Поток элемента + свой ZipFile: закрываются вместе."""

    def __init__(self, zf, stream):
        self.zf, self.stream = zf, stream

    def readable(self):
        return True

    def read(self, n=-1):
        return self.stream.read(n)

    def close(self):
        try:
            self.stream.close()
        finally:
            self.zf.close()
        super().close()


class ZipReader:
    def __init__(self, path):
        self.path = path
        if not zipfile.is_zipfile(path):
            raise ValueError("это не zip-архив (или он повреждён)")

    def entries(self):
        with zipfile.ZipFile(self.path) as z:
            for zi in z.infolist():
                mode = zi.external_attr >> 16
                mtime = _zip_time(zi.date_time)
                if zi.is_dir():
                    yield ArchiveEntry(zi.filename, "dir", 0, mtime)
                elif mode and st.S_ISLNK(mode):
                    yield ArchiveEntry(zi.filename, "other")
                else:
                    yield ArchiveEntry(zi.filename, "file", zi.file_size, mtime, mode, key=zi)

    def open(self, entry):
        zi = entry.key
        if zi.flag_bits & 0x1:
            raise OSError(errno.EACCES, "файл в zip зашифрован — пароли пока не поддерживаются")
        zf = zipfile.ZipFile(self.path)          # свой дескриптор на каждое чтение
        try:
            return _ZipMember(zf, zf.open(zi))
        except BaseException:
            zf.close()
            raise

    def close(self):
        pass


def _zip_time(dt) -> float:
    try:
        return time.mktime(tuple(dt) + (0, 0, -1))
    except (OverflowError, ValueError):
        return 0


# ---------- один сжатый файл: .gz, .bz2, .xz ----------
class SingleReader:
    """Архив из одного файла: внутри — имя без суффикса. Размер узнаём, распаковав один раз
    (yield None между блоками — чтобы «Отмена» успевала сработать)."""

    def __init__(self, path, suffix):
        self.path = path
        self.reopen = _decompressor(path)
        base = os.path.basename(path)
        self.name = base[: -len(suffix)] if base.lower().endswith(suffix) else base + ".out"

    def entries(self):
        size = 0
        with self.reopen() as f:
            while True:
                block = f.read(CHUNK)
                if not block:
                    break
                size += len(block)
                yield None                       # «я ещё работаю»: программа проверит «Отмену»
        yield ArchiveEntry(self.name, "file", size, os.stat(self.path).st_mtime, 0o644)

    def open(self, entry):
        return self.reopen()

    def close(self):
        pass
