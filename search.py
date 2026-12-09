"""Поиск файлов (Alt+F7) — без Qt: обход каталога через FS (локально, SFTP, архив), маски имён,
текст внутри файлов. Окно — search_dialog.py.

Устроено просто и предсказуемо:
- обход в ширину не нужен — обычный обход в глубину со стеком (без рекурсии: глубокие деревья не
  упираются в лимит Python);
- по ссылкам на каталоги НЕ спускаемся (имя ссылки найти можно) — иначе петли и «весь диск»;
- текст ищется построчно: номер строки и кусок строки — сразу в результате; двоичные файлы
  (NUL в первых 8 КБ) и слишком большие — пропускаются, но считаются, чтобы было видно, что пропущено;
- найденное отдаётся по мере нахождения (on_hit), отмена — cancel() между файлами и между строками.
"""
import codecs
import fnmatch
import posixpath
import re
import time
from dataclasses import dataclass, field

BINARY_PROBE = 8192
MAX_TEXT_SIZE = 64 << 20          # файлы больше — внутрь не смотрим (счётчик «пропущено: большие»)
MAX_RESULTS = 10_000              # дальше — стоп: столько глазами всё равно не разобрать
SNIPPET = 160
DEFAULT_EXCLUDE = ".git;node_modules"


@dataclass
class Query:
    root: str
    masks: str = "*"                    # «*.php;*.js», без * и ? — подстрока имени
    text: str = ""                      # пусто — только по именам
    case: bool = False                  # учитывать регистр (имён и текста)
    regex: bool = False                 # text — регулярное выражение
    subdirs: bool = True
    hidden: bool = True                 # заходить в .каталоги и искать .файлы
    binary: bool = False                # искать текст и в двоичных файлах
    exclude: str = DEFAULT_EXCLUDE      # имена каталогов, куда не заходить: «.git;node_modules;vendor»
    dirs: bool = True                   # каталоги тоже результат (если подходят под маску и нет text)


@dataclass
class Hit:
    path: str
    is_dir: bool
    size: int
    mtime: float
    line: int = 0                       # для поиска текста: номер первой найденной строки
    snippet: str = ""                   # и кусок этой строки
    count: int = 0                      # сколько строк в файле подошло
    mode: int = 0                       # права и тип (st_mode)
    is_link: bool = False


@dataclass
class Stats:
    dirs: int = 0
    files: int = 0
    found: int = 0
    skipped_big: int = 0
    skipped_binary: int = 0
    errors: list = field(default_factory=list)
    truncated: bool = False
    current: str = ""
    seconds: float = 0.0


def compile_masks(masks: str, case: bool):
    """«*.php; *.JS ; readme» -> функция name -> bool. Пусто или «*» — всё подходит."""
    parts = [m.strip() for m in re.split(r"[;,]", masks or "") if m.strip()]
    if not parts or "*" in parts:
        return lambda name: True
    pats = []
    for m in parts:
        if not any(ch in m for ch in "*?["):
            m = f"*{m}*"                 # без шаблона — подстрока имени: «readme» найдёт README.md
        pats.append(m if case else m.lower())
    if case:
        return lambda name: any(fnmatch.fnmatchcase(name, p) for p in pats)
    return lambda name: any(fnmatch.fnmatchcase(name.lower(), p) for p in pats)


def compile_text(text: str, case: bool, regex: bool):
    """Строка поиска -> скомпилированный regex (str) или None, если текст не задан.
    Неверное регулярное выражение — ValueError с понятным текстом."""
    if not text:
        return None
    flags = 0 if case else re.IGNORECASE
    try:
        return re.compile(text if regex else re.escape(text), flags)
    except re.error as e:
        raise ValueError(f"Ошибка в регулярном выражении: {e}") from None


def _excluded(names: str):
    return {n.strip() for n in re.split(r"[;,]", names or "") if n.strip()}


class Search:
    """Один поиск. run() — в рабочем потоке; on_hit(hit) зовётся для каждой находки."""

    def __init__(self, fs, query: Query, on_hit=None, cancel=None):
        self.fs, self.q = fs, query
        self.on_hit = on_hit or (lambda h: None)
        self.cancel = cancel or (lambda: False)
        self.stats = Stats()
        self.name_ok = compile_masks(query.masks, query.case)
        self.rx = compile_text(query.text, query.case, query.regex)
        self.exclude = _excluded(query.exclude)

    def run(self) -> Stats:
        t0 = time.monotonic()
        try:
            self._walk()
        finally:
            self.stats.seconds = time.monotonic() - t0
            self.stats.current = ""
        return self.stats

    # ---------- обход ----------
    def _walk(self):
        stack = [self.q.root]
        while stack:
            if self.cancel() or self.stats.truncated:
                return
            d = stack.pop()
            self.stats.current = d
            self.stats.dirs += 1
            try:
                entries = self.fs.listdir(d)
            except OSError as e:
                self.stats.errors.append(f"{d}: {e.strerror or e}")
                continue
            subdirs = []
            for e in sorted(entries, key=lambda x: x.name.lower()):
                if self.cancel() or self.stats.truncated:
                    return
                hidden = e.name.startswith(".")
                if hidden and not self.q.hidden:
                    continue
                if e.is_dir:
                    if self.q.dirs and self.rx is None and self.name_ok(e.name):
                        self._hit(Hit(e.path, True, 0, e.mtime, mode=e.mode, is_link=e.is_link))
                    # в каталоги-ссылки не спускаемся: петли и «внезапно весь диск»
                    if self.q.subdirs and not e.is_link and e.name not in self.exclude:
                        subdirs.append(e.path)
                    continue
                self.stats.files += 1
                if not self.name_ok(e.name):
                    continue
                if self.rx is None:
                    self._hit(Hit(e.path, False, e.size, e.mtime, mode=e.mode, is_link=e.is_link))
                elif e.is_reg:
                    self._grep(e)
            stack.extend(reversed(subdirs))        # по алфавиту: первый подкаталог — следующим

    def _hit(self, hit: Hit):
        if self.stats.found >= MAX_RESULTS:
            self.stats.truncated = True
            return
        self.stats.found += 1
        self.on_hit(hit)

    # ---------- текст внутри ----------
    def _grep(self, e):
        if e.size > MAX_TEXT_SIZE:
            self.stats.skipped_big += 1
            return
        try:
            with self.fs.open_read(e.path) as f:
                head = f.read(BINARY_PROBE)
                if b"\0" in head and not self.q.binary:
                    self.stats.skipped_binary += 1
                    return
                first_line, first_snip, count = 0, "", 0
                dec = codecs.getincrementaldecoder("utf-8")(errors="replace")
                tail, lineno, data = "", 0, head
                while True:
                    text = tail + dec.decode(data, final=not data)
                    lines = text.split("\n")
                    tail = lines.pop()                       # неполная строка — ждём продолжения
                    for line in lines:
                        lineno += 1
                        if self.rx.search(line):
                            count += 1
                            if not first_line:
                                first_line, first_snip = lineno, line
                    if not data:
                        break
                    if self.cancel():
                        return
                    data = f.read(1 << 20)
                if tail:                                     # последняя строка без \n
                    lineno += 1
                    if self.rx.search(tail):
                        count += 1
                        if not first_line:
                            first_line, first_snip = lineno, tail
        except OSError as err:
            self.stats.errors.append(f"{e.path}: {err.strerror or err}")
            return
        if count:
            self._hit(Hit(e.path, False, e.size, e.mtime, first_line, _snippet(first_snip, self.rx), count,
                          mode=e.mode, is_link=e.is_link))


def _snippet(line: str, rx) -> str:
    """Кусок строки вокруг первого совпадения, без лишних пробелов."""
    line = line.replace("\t", " ").rstrip("\r")
    m = rx.search(line)
    start = max(0, (m.start() if m else 0) - 40)
    s = line[start:start + SNIPPET].strip()
    return ("…" if start else "") + s + ("…" if start + SNIPPET < len(line) else "")


def relpath(root: str, path: str) -> str:
    r = posixpath.relpath(path, root)
    return path if r.startswith("..") else r
