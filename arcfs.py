"""Архив как каталог: файловая система «только чтение» поверх читателя из плагина.

Плагин (plugin_api.PluginAPI.archive) умеет одно — читать формат: перечислить элементы и открыть
содержимое элемента. Всё, от чего зависит безопасность, — здесь, в ядре, и плагин это обойти не может:

- имена: '\\' -> '/', ведущие '/' и './' срезаются, элементы с '..', пустыми частями, NUL и
  управляющими символами — пропускаются; промежуточные каталоги достраиваются; файл и каталог с одним
  именем — побеждает каталог;
- ссылки, устройства и прочее (kind="other") не показываются: при копировании наружу симлинк из
  чужого архива мог бы указать куда угодно;
- права: setuid/setgid/sticky и запись для группы/всех срезаются (как фильтр 'data' у tarfile),
  исполняемость сохраняется;
- лимиты: не больше MAX_ENTRIES элементов; чтение элемента отдаёт ровно заявленный размер — ни байтом
  больше (бомба, которая «врёт» о размере, не раздуется), а оборванный — ошибка, не тихий обрезок;
- только чтение: все пишущие методы — OSError(EROFS).

Читатель вызывается из рабочих потоков, и open() может идти из нескольких сразу (копирование + F3) —
плагин обязан открывать свежий дескриптор на каждый open() (см. PLUGIN.md).
"""
import errno
import hashlib
import posixpath
import stat as st
import time

from errors import Cancelled
from vfs import FS, Entry

MAX_ENTRIES = 200_000
_BAD_CHARS = {chr(c) for c in range(32)} | {"\x7f"}


def clean_name(name) -> str | None:
    """Имя элемента архива -> 'a/b/c' или None, если элемент показывать нельзя."""
    if not isinstance(name, str) or not name:
        return None
    if any(ch in _BAD_CHARS for ch in name):
        return None
    parts = [p for p in name.replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    return "/".join(parts)


def safe_mode(mode, is_dir: bool) -> int:
    """Права без setuid/setgid/sticky и без записи для группы/всех; владелец — всегда rw(x для каталога)."""
    if is_dir:
        return st.S_IFDIR | 0o755
    perm = 0o644
    if isinstance(mode, int) and mode & 0o111:
        perm |= 0o111 & 0o755
    return st.S_IFREG | perm


class LimitedReader:
    """Отдаёт ровно size байт из потока плагина. Больше — молча не берём; меньше — ошибка."""

    def __init__(self, raw, size: int, label: str):
        self.raw, self.left, self.label = raw, size, label

    def read(self, n: int = -1) -> bytes:
        if n is None or n < 0:                  # «всё» — до заявленного размера, по кускам
            parts = []
            while self.left > 0:
                parts.append(self.read(min(self.left, 1 << 20)))
            return b"".join(parts)
        if self.left <= 0 or n == 0:
            return b""
        data = self.raw.read(min(n, self.left))
        if not data:
            raise OSError(errno.EIO, f"архив повреждён: «{self.label}» короче заявленного размера")
        self.left -= len(data)
        return data

    def close(self):
        try:
            self.raw.close()
        except Exception:                       # noqa: BLE001 — чужой код
            pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


class _Node:
    __slots__ = ("is_dir", "size", "mtime", "mode", "entry", "children")

    def __init__(self, is_dir, size=0, mtime=0.0, mode=0, entry=None):
        self.is_dir, self.size, self.mtime, self.mode, self.entry = is_dir, size, mtime, mode, entry
        self.children = {} if is_dir else None


def _erofs(*_a, **_k):
    raise OSError(errno.EROFS, "архив открыт только для чтения — скопируй нужное наружу (F5)")


class ArchiveFS(FS):
    scheme = "arc"
    local = False
    readonly = True

    def __init__(self, reader, outer_fs: FS, outer_path: str, title: str = ""):
        """reader — объект плагина (entries/open/close); outer_fs:outer_path — где лежит сам архив
        (туда ведёт «..» из корня). Индекс строится отдельно: build_index()."""
        self.reader = reader
        self.outer_fs, self.outer_path = outer_fs, outer_path
        self.title = title
        self.prefix = "arc:" + outer_fs.uri(outer_path) + "#"
        # для имён временных копий: имя + хвост хэша адреса — у двух a.zip из разных мест копии не смешаются
        self.alias = f"{posixpath.basename(outer_path) or 'archive'}-{hashlib.sha1(self.prefix.encode()).hexdigest()[:8]}"
        self.root = _Node(True, mtime=time.time(), mode=safe_mode(0, True))
        self.count = 0
        self.skipped = {"name": 0, "other": 0, "dup": 0}
        self.local_copy = None              # временная копия архива (с сервера / из другого архива)
        self.closed = False

    # ---------- индекс ----------
    def build_index(self, cancel=None, progress=None, max_entries: int = MAX_ENTRIES):
        """Пройти элементы читателя один раз. cancel() -> True — прервать (Cancelled);
        progress(n) — сколько элементов уже прочитано."""
        n = 0
        for e in self.reader.entries():
            if e is None:                       # «ещё работаю» (долгая распаковка) — шанс для «Отмены»
                if cancel and cancel():
                    raise Cancelled
                continue
            n += 1
            if cancel and n % 64 == 0 and cancel():
                raise Cancelled
            if progress and n % 256 == 0:
                progress(n)
            if n > max_entries:
                raise OSError(errno.EFBIG, f"в архиве больше {max_entries:,} элементов — не открываю".replace(",", " "))
            self._add(e)
        return self

    def _add(self, e):
        name = clean_name(getattr(e, "name", None))
        if name is None:
            self.skipped["name"] += 1
            return
        kind = getattr(e, "kind", "file")
        if kind not in ("file", "dir"):
            self.skipped["other"] += 1
            return
        mtime = getattr(e, "mtime", 0) or 0
        mtime = float(mtime) if isinstance(mtime, (int, float)) and mtime > 0 else self.root.mtime
        parts = name.split("/")
        node = self.root
        for i, part in enumerate(parts[:-1]):            # промежуточные каталоги
            child = node.children.get(part)
            if child is None or not child.is_dir:
                if child is not None:
                    self.skipped["dup"] += 1             # был файл с именем каталога — каталог важнее
                child = _Node(True, mtime=mtime, mode=safe_mode(0, True))
                node.children[part] = child
            node = child
        last = parts[-1]
        old = node.children.get(last)
        if kind == "dir":
            if old is None or not old.is_dir:
                if old is not None:
                    self.skipped["dup"] += 1
                node.children[last] = _Node(True, mtime=mtime, mode=safe_mode(0, True))
            else:
                old.mtime = mtime
        else:
            if old is not None and old.is_dir:
                self.skipped["dup"] += 1                 # каталог уже есть — файл с тем же именем не кладём
                return
            if old is not None:
                self.skipped["dup"] += 1                 # повтор имени: как tar — последний побеждает
            else:
                self.count += 1                          # замена не добавляет файл
            size = getattr(e, "size", 0)
            size = size if isinstance(size, int) and size >= 0 else 0
            node.children[last] = _Node(False, size=size, mtime=mtime,
                                        mode=safe_mode(getattr(e, "mode", 0), False), entry=e)

    def skipped_text(self) -> str:
        s = self.skipped
        parts = []
        if s["other"]:
            parts.append(f"ссылок и спецфайлов: {s['other']}")
        if s["name"]:
            parts.append(f"с опасными именами: {s['name']}")
        if s["dup"]:
            parts.append(f"повторов имён: {s['dup']}")
        return ", ".join(parts)

    # ---------- навигация ----------
    def _node(self, path: str) -> _Node:
        node = self.root
        for part in [p for p in posixpath.normpath(path or "/").split("/") if p]:
            if not node.is_dir or part not in node.children:
                raise FileNotFoundError(errno.ENOENT, "нет в архиве", path)
            node = node.children[part]
        return node

    def _entry(self, path: str, name: str, node: _Node) -> Entry:
        return Entry(name=name, path=path, mode=node.mode, size=0 if node.is_dir else node.size,
                     mtime=node.mtime, atime=node.mtime)

    def uri(self, path: str) -> str:
        return self.prefix + posixpath.normpath(path or "/")

    def same(self, other) -> bool:
        return other is self

    def listdir(self, path: str) -> list[Entry]:
        node = self._node(path)
        if not node.is_dir:
            raise NotADirectoryError(errno.ENOTDIR, "не каталог", path)
        base = posixpath.normpath(path or "/")
        return [self._entry(posixpath.join(base, n), n, c) for n, c in node.children.items()]

    def stat(self, path: str) -> Entry:
        p = posixpath.normpath(path or "/")
        return self._entry(p, posixpath.basename(p) or "/", self._node(p))

    lstat = stat

    def readlink(self, path: str) -> str:
        raise OSError(errno.EINVAL, "в архиве ссылок нет", path)

    def open_read(self, path: str):
        node = self._node(path)
        if node.is_dir:
            raise IsADirectoryError(errno.EISDIR, "это каталог", path)
        if self.closed:
            raise OSError(errno.EBADF, "архив уже закрыт")
        try:
            raw = self.reader.open(node.entry)
        except OSError:
            raise
        except Exception as e:                  # noqa: BLE001 — ошибка плагина -> обычная ошибка чтения
            raise OSError(errno.EIO, f"не удалось прочитать «{posixpath.basename(path)}»: {e}") from e
        return LimitedReader(raw, node.size, posixpath.basename(path))

    # всё пишущее — запрещено
    open_write = mkdir = rename = replace = remove = rmdir = symlink = set_attrs = _erofs

    def makedirs(self, path: str):
        _erofs()

    # ---------- жизненный цикл ----------
    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.reader.close()
        except Exception:                       # noqa: BLE001
            pass

    def chain(self):
        """Все FS снаружи внутрь: [локальная/sftp, архив, вложенный архив…, self]."""
        out, fs = [self], self.outer_fs
        while isinstance(fs, ArchiveFS):
            out.append(fs)
            fs = fs.outer_fs
        out.append(fs)
        return out[::-1]

    def root_fs(self):
        return self.chain()[0]


def split_uri(location: str):
    """'arc:<адрес архива>#<путь внутри>' -> (адрес архива, путь). Вложенные архивы — по последнему '#/'."""
    if not location.startswith("arc:"):
        raise ValueError("не адрес архива")
    outer, sep, inner = location[4:].rpartition("#/")
    if not sep or not outer:
        raise ValueError("адрес архива: arc:<путь к архиву>#/<путь внутри>")
    return outer, "/" + inner
