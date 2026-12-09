"""Списки файлов: результаты поиска «в панель» и файлы .list.csv — как каталог (аналог архива).

Формат .list.csv — обычный CSV (UTF-8, запятая, заголовок в первой строке), открывается и в таблицах:

    path,type,size,permissions,modified,line,match
    /home/me/app/src/App.php,file,1234,-rw-r--r--,2026-12-09 09:20:00,2,// Привет, Мир

path — абсолютный путь (для SFTP и архивов — их адрес: sftp://…, arc:…), type — file / dir / link,
line и match — для поиска текста: первая найденная строка.

ListFS показывает элементы списка одним плоским каталогом (имена — путь от общего каталога всех
файлов: «src/App.php»). Только чтение, как архив: F3 — просмотр, F5 — скопировать наружу,
Enter — перейти к самому файлу. Сами файлы — на диске; удалённые после сохранения списка не
показываются (в строке состояния — сколько). Открыть можно только локальные пути.
"""
import csv
import errno
import io
import os
import posixpath
import stat as st
import time

from arcfs import ArchiveFS
from vfs import LOCAL, Entry

SUFFIX = ".list.csv"
COLUMNS = ["path", "type", "size", "permissions", "modified", "line", "match"]


def is_list_file(name: str) -> bool:
    return name.lower().endswith(SUFFIX) and len(name) > len(SUFFIX)


# ---------- запись ----------
def write_list(path: str, fs, hits):
    """Сохранить находки поиска (search.Hit) в .list.csv. Пишем во временный файл и подменяем —
    оборванная запись не испортит старый список."""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(COLUMNS)
        for h in hits:
            kind = "link" if h.is_link else "dir" if h.is_dir else "file"
            w.writerow([fs.uri(h.path), kind, "" if h.is_dir else h.size,
                        st.filemode(h.mode) if h.mode else "",
                        time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(h.mtime)) if h.mtime else "",
                        h.line or "", h.snippet])
    os.replace(tmp, path)


# ---------- чтение ----------
def read_list(text: str):
    """Текст .list.csv -> (абсолютные локальные пути по порядку, сколько строк пропущено).
    Нужна колонка path (остальные — для людей и таблиц); пути не локальные — пропускаем."""
    rows = list(csv.reader(io.StringIO(text, newline="")))
    if not rows:
        return [], 0
    head = [c.strip().lower() for c in rows[0]]
    if "path" not in head:
        raise ValueError("в первой строке нет колонки «path» — это не список файлов TCLinux")
    i = head.index("path")
    paths, skipped, seen = [], 0, set()
    for r in rows[1:]:
        if len(r) <= i or not r[i].strip():
            continue
        p = r[i].strip()
        if p.startswith("file://"):
            p = p[7:]
        if not p.startswith("/") or "\x00" in p:
            skipped += 1                     # sftp://, arc:, относительные — не открываем
            continue
        p = posixpath.normpath(p)
        if p not in seen:
            seen.add(p)
            paths.append(p)
    return paths, skipped


class _NoReader:
    def entries(self):
        return []

    def open(self, entry):
        raise OSError(errno.EIO, "не используется")

    def close(self):
        pass


class ListFS(ArchiveFS):
    """Список файлов как каталог. Наследует от ArchiveFS всё «архивное»: только чтение, «..» из корня —
    туда, где лежит список, закрытие, когда не открыт ни в одной вкладке."""
    scheme = "list"

    def __init__(self, paths, outer_fs, outer_path, title="Список", key=None):
        super().__init__(_NoReader(), outer_fs, outer_path, title)
        if key:                                  # список без файла (поиск «в панель») — свой адрес
            self.prefix = f"list:{key}#"
        else:
            self.prefix = "list:" + outer_fs.uri(outer_path) + "#"
        self.items, self.missing = {}, 0
        for p in paths:
            try:
                e = LOCAL.stat(p)
                link = os.path.islink(p)
            except OSError:
                self.missing += 1
                continue
            self.items[p] = Entry(name=p, path=p, mode=e.mode, size=e.size, mtime=e.mtime,
                                  atime=e.atime, is_link=link)
        self.base = _common_dir(list(self.items))
        self.count = len(self.items)

    def display_name(self, path):
        rel = posixpath.relpath(path, self.base) if self.base != "/" else path.lstrip("/")
        return rel

    # корень — сам список; всё остальное — настоящие файлы на диске (для F3, F5, обхода каталогов)
    def listdir(self, path):
        if posixpath.normpath(path or "/") == "/":
            out = []
            for p, e in self.items.items():
                out.append(Entry(name=self.display_name(p), path=p, mode=e.mode, size=e.size,
                                 mtime=e.mtime, atime=e.atime, is_link=e.is_link))
            return out
        return LOCAL.listdir(path)

    def stat(self, path):
        if posixpath.normpath(path or "/") == "/":
            return Entry(name="/", path="/", mode=st.S_IFDIR | 0o755, size=0, mtime=time.time())
        return LOCAL.stat(path)

    def lstat(self, path):
        if posixpath.normpath(path or "/") == "/":
            return self.stat("/")
        return LOCAL.lstat(path)

    def readlink(self, path):
        return LOCAL.readlink(path)

    def open_read(self, path):
        if self.closed:
            raise OSError(errno.EBADF, "список уже закрыт")
        return LOCAL.open_read(path)

    def skipped_text(self):
        return f"нет на диске: {self.missing}" if self.missing else ""


def _common_dir(paths):
    if not paths:
        return "/"
    if len(paths) == 1:
        return posixpath.dirname(paths[0]) or "/"
    try:
        c = os.path.commonpath(paths)
    except ValueError:
        return "/"
    # общий путь сам есть в списке (каталог и файлы в нём) — берём уровень выше, иначе его имя было бы «.»
    return (posixpath.dirname(c) or "/") if c in paths else c
