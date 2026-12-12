"""Виртуальная файловая система TCLinux.

Панель и fileops не зовут os.* напрямую — только методы объекта FS. Сейчас есть
LocalFS; следующей будет SftpFS (paramiko) с тем же набором методов.

Пути внутри FS — всегда POSIX-строки без схемы ("/var/www"). Схема нужна только
снаружи: в заголовке панели, во вкладках, в закладках, в диалоге F5/F6:
    /home/user          — локальный путь (абсолютный путь без схемы всегда локальный)
    file:///home/user   — то же самое
    sftp://host/var/www — сервер (появится на шаге 2)
    docs/new            — относительный: от каталога текущей панели, в её FS
"""
import os
import posixpath
import stat as st
from dataclasses import dataclass


@dataclass(slots=True)
class Entry:
    name: str
    path: str
    mode: int            # для listdir/stat — режим цели симлинка, для lstat — самого симлинка
    size: int
    mtime: float
    atime: float = 0.0
    is_link: bool = False

    @property
    def is_dir(self) -> bool:
        return st.S_ISDIR(self.mode)

    @property
    def is_reg(self) -> bool:
        return st.S_ISREG(self.mode)


class FS:
    """Общий интерфейс. Наследники обязаны реализовать методы с NotImplementedError."""
    local = False
    scheme = ""
    readonly = False     # True — только чтение (архив): программа не предлагает F4/F6/F7/F8 и не пишет сюда

    def uri(self, path: str) -> str:
        raise NotImplementedError

    def same(self, other: "FS") -> bool:
        """Можно ли между ними делать rename (одна и та же система)."""
        return self is other

    # --- чтение ---
    def listdir(self, path: str) -> list[Entry]: raise NotImplementedError   # stat с переходом по симлинкам
    def stat(self, path: str) -> Entry: raise NotImplementedError
    def lstat(self, path: str) -> Entry: raise NotImplementedError
    def readlink(self, path: str) -> str: raise NotImplementedError
    def open_read(self, path: str): raise NotImplementedError

    # --- запись ---
    def open_write(self, path: str): raise NotImplementedError             # эксклюзивно: файла быть не должно
    def mkdir(self, path: str): raise NotImplementedError
    def rename(self, src: str, dst: str): raise NotImplementedError        # другой раздел — OSError(EXDEV)
    def replace(self, src: str, dst: str): raise NotImplementedError       # rename с перезаписью
    def remove(self, path: str): raise NotImplementedError
    def rmdir(self, path: str): raise NotImplementedError
    def symlink(self, target: str, path: str): raise NotImplementedError
    def set_attrs(self, path: str, src: Entry): raise NotImplementedError  # права и даты как у src

    # --- производные, общие для всех ---
    def isdir(self, path: str) -> bool:
        try:
            return self.stat(path).is_dir
        except OSError:
            return False

    def is_real_dir(self, path: str) -> bool:
        """Каталог, но не симлинк на каталог."""
        try:
            return self.lstat(path).is_dir
        except OSError:
            return False

    def lexists(self, path: str) -> bool:
        try:
            self.lstat(path)
            return True
        except OSError:
            return False

    def makedirs(self, path: str):
        if self.isdir(path):
            raise FileExistsError(17, "уже существует", path)
        parent = posixpath.dirname(path)
        if parent != path and not self.isdir(parent):
            self.makedirs(parent)
        self.mkdir(path)

    def existing_dir(self, path: str) -> str:
        """Ближайший существующий каталог вверх по дереву."""
        while not self.isdir(path) and path != "/":
            path = posixpath.dirname(path)
        return path


class LocalFS(FS):
    local = True
    scheme = "file"

    def uri(self, path):
        return path

    def _entry(self, path, s, is_link=False):
        return Entry(posixpath.basename(path) or "/", path, s.st_mode, s.st_size,
                     s.st_mtime, s.st_atime, is_link)

    def listdir(self, path):
        res = []
        with os.scandir(path) as it:
            for e in it:
                try:
                    s = e.stat(follow_symlinks=True)
                except OSError:
                    try:
                        s = e.stat(follow_symlinks=False)   # битый симлинк — покажем сам симлинк
                    except OSError:
                        continue
                res.append(Entry(e.name, e.path, s.st_mode, s.st_size, s.st_mtime,
                                 s.st_atime, e.is_symlink()))
        return res

    def stat(self, path):
        return self._entry(path, os.stat(path), os.path.islink(path))

    def lstat(self, path):
        s = os.lstat(path)
        return self._entry(path, s, st.S_ISLNK(s.st_mode))

    def readlink(self, path):
        return os.readlink(path)

    def open_read(self, path):
        return open(path, "rb")

    def open_write(self, path):
        return open(path, "xb")

    def mkdir(self, path):
        os.mkdir(path)

    def rename(self, src, dst):
        os.rename(src, dst)

    def replace(self, src, dst):
        os.replace(src, dst)

    def remove(self, path):
        os.unlink(path)

    def rmdir(self, path):
        os.rmdir(path)

    def symlink(self, target, path):
        os.symlink(target, path)

    def set_attrs(self, path, src):
        os.chmod(path, st.S_IMODE(src.mode))
        os.utime(path, (src.atime or src.mtime, src.mtime))


LOCAL = LocalFS()


class LocationError(ValueError):
    pass


class Registry:
    """Открытые файловые системы по префиксу адреса: 'sftp://user@host' -> FS.
    Локальная есть всегда и префикса не требует."""

    def __init__(self):
        self.mounts: dict[str, FS] = {}

    def add(self, prefix: str, fs: FS):
        self.mounts[prefix.rstrip("/")] = fs

    def remove(self, fs: FS):
        for k in [k for k, v in self.mounts.items() if v is fs]:
            del self.mounts[k]

    def find(self, prefix: str) -> FS | None:
        return self.mounts.get(prefix.rstrip("/"))

    def parse(self, location: str, cwd_fs: FS = LOCAL, cwd: str = "/") -> tuple[FS, str]:
        loc = location.strip()
        if not loc:
            raise LocationError("пустой путь")
        if loc.startswith("file://"):
            return LOCAL, posixpath.normpath(loc[7:] or "/")
        if loc.startswith(("arc:", "dbf:")):      # архив/файл базы: arc:<адрес архива>#/<путь внутри>
            kind = loc[:4]
            best = max((p for p in self.mounts if p.startswith(kind) and (loc.startswith(p + "/") or loc == p)),
                       key=len, default=None)
            if best is None:
                raise LocationError(f"{'архив' if kind == 'arc:' else 'файл базы'} не открыт:\n{loc}")
            return self.mounts[best], posixpath.normpath(loc[len(best):] or "/")
        if "://" in loc:
            for prefix, fs in self.mounts.items():
                if loc == prefix or loc.startswith(prefix + "/"):
                    return fs, posixpath.normpath(loc[len(prefix):] or "/")
            raise LocationError(f"нет подключения для адреса:\n{loc}")
        if loc.startswith("~"):
            loc = os.path.expanduser(loc)
        if loc.startswith("/"):
            return LOCAL, posixpath.normpath(loc)
        return cwd_fs, posixpath.normpath(posixpath.join(cwd, loc))


REGISTRY = Registry()
