"""Git без интерфейса: поиск репозитория, безопасная командная строка git, разбор вывода, метки.

Здесь нет Qt и нет вопросов пользователю (GIT.md §0). Именно отсюда — и только отсюда —
запускается git (GIT.md §0.3): все вызовы идут через git_cmd() + _spawn().
"""
import os
import shutil
import subprocess

GIT = "git"
STATUS_TIMEOUT = 3          # status вызывается часто (каждый показ каталога)
READ_TIMEOUT = 15
WRITE_TIMEOUT = 30

# метки — те же имена, что plugin_api.STATUS_TAGS (цвета подбирает программа)
MODIFIED, ADDED, RENAMED, UNTRACKED, CONFLICT, IGNORED, INSIDE = (
    "modified", "added", "renamed", "untracked", "conflict", "ignored", "changed_inside")

# приоритет метки на одном имени (GIT.md §3.6)
_RANK = {CONFLICT: 6, MODIFIED: 5, RENAMED: 4, ADDED: 3, UNTRACKED: 2, INSIDE: 1, IGNORED: 0}


def decode(data) -> str:
    """Пути и текст из git — UTF-8 с surrogateescape (имена, которых нет в UTF-8)."""
    if isinstance(data, bytes):
        return data.decode("utf-8", "surrogateescape")
    return str(data)


def err_text(res) -> str:
    """Что git сказал на stderr (для сообщений пользователю)."""
    if res is None:
        return "git не ответил (прошло время ожидания)"
    text = decode(res.stderr).strip() or decode(res.stdout).strip()
    return text or f"git вернул код {res.returncode}"


def git_available() -> bool:
    return shutil.which(GIT) is not None


# ------------------------------------------------------------------ репозиторий (без процессов)
def find_root(path: str) -> str | None:
    """Корень репозитория для path: вверх до .git (каталог или файл «gitdir: …»). GIT.md §3.1."""
    if not path:
        return None
    cur = os.path.abspath(path)
    if not os.path.isdir(cur):
        cur = os.path.dirname(cur)
    while cur:
        if _gitdir_ok(os.path.join(cur, ".git")):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:                      # упёрлись в /
            return None
        cur = parent
    return None


def _gitdir_ok(cand: str) -> bool:
    """Каталог .git либо файл с «gitdir: …», который куда-то ведёт (symlink os.path.exists видит)."""
    try:
        if os.path.isdir(cand):
            return True
        if not os.path.isfile(cand):
            return False
        with open(cand, "rb") as fh:
            first = fh.readline().decode("utf-8", "surrogateescape")
        if not first.startswith("gitdir:"):
            return False
        target = first[len("gitdir:"):].strip()
        if not target:
            return False
        if not os.path.isabs(target):
            target = os.path.join(os.path.dirname(cand), target)
        return os.path.isdir(os.path.normpath(target))
    except OSError:
        return False


def inside_git_dir(root: str, path: str) -> bool:
    """path — сам .git или что-то внутри него (GIT.md §3.2: там меток не будет)."""
    git = os.path.join(root, ".git")
    p = os.path.abspath(path)
    return p == git or p.startswith(git + os.sep)


def rel_to_root(root: str, path: str) -> str:
    """Путь относительно корня репозитория, через / (для git и для сравнений). '' — сам корень."""
    p = os.path.abspath(path)
    r = os.path.abspath(root)
    if p == r:
        return ""
    if p.startswith(r + os.sep):
        return p[len(r) + 1:].replace(os.sep, "/")
    return os.path.relpath(p, r).replace(os.sep, "/")


# ------------------------------------------------------------------ безопасная командная строка
_filters_cache: dict[str, tuple[float, list]] = {}


def local_filters(root: str) -> list:
    """Имена filter.* из LOCAL config репозитория (GIT.md §2). Только local — global не трогаем."""
    cfg = os.path.join(root, ".git", "config")
    try:
        stamp = os.stat(cfg).st_mtime
    except OSError:
        stamp = 0.0
    hit = _filters_cache.get(root)
    if hit and hit[0] == stamp:
        return hit[1]
    argv = [GIT, "-C", root, "--no-optional-locks", "-c", "core.fsmonitor=false",
            "-c", "core.hooksPath=/dev/null", "config", "--local", "--includes",
            "--name-only", "--get-regexp", r"^filter\..*\.(clean|smudge|process)$"]
    names = []
    res = _spawn(argv, READ_TIMEOUT)
    if res is not None and res.returncode == 0:
        for line in decode(res.stdout).splitlines():
            line = line.strip()
            # filter.<name>.clean  ->  <name> (имя может содержать точки — берём середину)
            if line.startswith("filter.") and "." in line[len("filter."):]:
                names.append(line[len("filter."):].rsplit(".", 1)[0])
    names = sorted(set(names))
    _filters_cache[root] = (stamp, names)
    return names


def git_cmd(root: str, *args, readonly: bool = True) -> list:
    """Готовая argv одного вызова git со всеми защитными опциями (GIT.md §2)."""
    argv = [GIT, "-C", root, "--no-optional-locks", "-c", "core.fsmonitor=false"]
    for name in local_filters(root):
        for key in ("clean", "smudge", "process"):
            argv += ["-c", f"filter.{name}.{key}="]
    if readonly:
        argv += ["-c", "core.hooksPath=/dev/null"]
    return argv + list(args)


def git_env() -> dict:
    """Среда git: никаких вопросов про пароль, никаких пуш-хуков редактора и пейджера."""
    env = dict(os.environ)
    env.update({"GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "GIT_PAGER": "cat",
                "PAGER": "cat", "LC_ALL": "C", "GIT_EDITOR": "true",
                # пути — буквально: файл «:(top)» или «:!x» иначе стал бы «магией» git и задел все файлы
                "GIT_LITERAL_PATHSPECS": "1"})
    return env


def _spawn(argv: list, timeout: float, data: bytes | None = None):
    """Единственное место, где git запускается. Таймаут и «git не найден» -> None."""
    try:
        return subprocess.run(argv, capture_output=True, input=data, env=git_env(), timeout=timeout)
    except subprocess.TimeoutExpired:
        return None
    except FileNotFoundError:
        return None
    except OSError:
        return None


def run_git(root: str, *args, readonly: bool = True, input: bytes | None = None,
            timeout: float = READ_TIMEOUT):
    """Вызвать git в репозитории. None — таймаут или git недоступен (исключений не бывает)."""
    return _spawn(git_cmd(root, *args, readonly=readonly), timeout, input)


def run_status(root: str, paths=(), timeout: float = STATUS_TIMEOUT):
    """git status --porcelain=v2 -z --branch (GIT.md §3.3). None — ошибка/таймаут."""
    args = ["status", "--porcelain=v2", "-z", "--branch", "--untracked-files=normal",
            "--ignored=matching", "--ignore-submodules=all"]
    if paths:
        args += ["--"] + list(paths)
    return run_git(root, *args, readonly=True, timeout=timeout)


# ------------------------------------------------------------------ разбор status
class Entry:
    """Одна запись porcelain v2: метка, путь, XY (нужен для «что попадёт в коммит»)."""
    __slots__ = ("tag", "path", "xy", "old")

    def __init__(self, tag: str, path: str, xy: str = "", old: str = ""):
        self.tag, self.path, self.xy, self.old = tag, path, xy, old

    def __repr__(self):
        return f"Entry({self.tag!r}, {self.path!r}, xy={self.xy!r})"

    @property
    def staged(self) -> bool:
        """Изменение уже в индексе (левая буква XY)."""
        return self.tag in (ADDED, MODIFIED, RENAMED) and self.xy[:1] not in (" ", ".", "?")


class Status:
    """Разобранный `git status --porcelain=v2 -z --branch`."""
    __slots__ = ("entries", "branch", "head_oid", "upstream", "ahead", "behind")

    def __init__(self, entries=(), branch="", head_oid="", upstream="", ahead=0, behind=0):
        self.entries = list(entries)
        self.branch, self.head_oid = branch, head_oid
        self.upstream, self.ahead, self.behind = upstream, ahead, behind

    def __repr__(self):
        return f"Status(branch={self.branch!r}, oid={self.head_oid!r}, +{self.ahead} -{self.behind}, {len(self.entries)} записей)"

    @property
    def initial(self) -> bool:
        return self.head_oid == "(initial)"

    @property
    def detached(self) -> bool:
        return self.branch in ("(detached)", "")

    def counts(self) -> dict:
        res = {}
        for e in self.entries:
            res[e.tag] = res.get(e.tag, 0) + 1
        return res


def _tag_for_1(xy: str) -> str:
    """Запись '1': X == A — добавлен, иначе изменён (GIT.md §3.5)."""
    return ADDED if xy[:1] == "A" else MODIFIED


def parse_status(data: bytes) -> Status:
    """Pure: байты вывода -> Status (GIT.md §3.4). Пути не котируются, разделитель — NUL."""
    records = decode(data).split("\0")
    entries, pending = [], None
    branch, head_oid, upstream, ahead, behind = "", "", "", 0, 0
    for rec in records:
        if pending is not None:                       # следующий NUL-record — старый путь rename
            pending.old = rec
            entries.append(pending)
            pending = None
            continue
        if not rec:
            continue
        kind = rec[:1]
        if kind == "#":
            parts = rec.split(" ")
            key = parts[1] if len(parts) > 1 else ""
            val = parts[2] if len(parts) > 2 else ""
            if key == "branch.oid":
                head_oid = val
            elif key == "branch.head":
                branch = val
            elif key == "branch.upstream":
                upstream = val
            elif key == "branch.ab":
                ahead, behind = _int(val, 0), _int(parts[3] if len(parts) > 3 else "", 0)
            continue
        if kind == "1":
            fields = rec.split(" ", 8)
            if len(fields) < 9:
                continue
            entries.append(Entry(_tag_for_1(fields[1]), fields[8], fields[1]))
        elif kind == "2":
            fields = rec.split(" ", 9)
            if len(fields) < 10:
                continue
            pending = Entry(RENAMED, fields[9], fields[1])
        elif kind == "u":
            fields = rec.split(" ", 10)
            if len(fields) < 11:
                continue
            entries.append(Entry(CONFLICT, fields[10], fields[1]))
        elif kind == "?":
            entries.append(Entry(UNTRACKED, rec[2:], "??"))
        elif kind == "!":
            entries.append(Entry(IGNORED, rec[2:], "!!"))
    if pending is not None:                           # rename без старого пути (не должно быть)
        entries.append(pending)
    return Status(entries, branch, head_oid, upstream, ahead, behind)


def _int(text: str, default: int) -> int:
    text = (text or "").lstrip("+-")
    try:
        return int(text)
    except ValueError:
        return default


# ------------------------------------------------------------------ метки панели (pure)
def _is_dir_path(path: str) -> bool:
    return path.endswith("/")


def _project(entries, rel: str) -> dict:
    """Записи status -> {имя в каталоге rel: метка} (GIT.md §3.6). rel — путь панели от корня."""
    rel = (rel or "").strip("/")
    marks = {}
    for e in entries:
        path = e.path
        if rel:
            prefix = rel + "/"
            if not path.startswith(prefix):
                continue
            rest = path[len(prefix):]
        else:
            rest = path
        if not rest or rest.split("/", 1)[0] == ".git":      # .git не помечаем никогда
            continue
        name, _, tail = rest.partition("/")
        tag = e.tag
        if tail or _is_dir_path(rest):
            # изменение глубже, чем этот каталог, или это каталог: помечаем сам каталог
            if tag not in (UNTRACKED, IGNORED):
                tag = INSIDE
        old = marks.get(name)
        if old is None or _RANK[tag] > _RANK[old]:
            marks[name] = tag
    return marks


def panel_marks(status: Status, rel: str) -> dict:
    """Метки для панели, открытой в rel ("" — корень репозитория). Pure-функция."""
    if status is None:
        return {}
    return _project(status.entries, rel)


def header_text(status: Status) -> str:
    """Текст после пути в заголовке панели: `main ↑2 ↓1 ●3` (GIT.md §3.7). Pure-функция."""
    if status is None:
        return ""
    if status.detached:
        name = "detached " + (status.head_oid or "")[:7]
    else:
        name = status.branch or "(detached)"
    if status.initial:
        return f"{name} (пусто)"
    out = [name]
    if status.ahead:
        out.append(f"↑{status.ahead}")
    if status.behind:
        out.append(f"↓{status.behind}")
    changes = sum(1 for e in status.entries
                  if e.tag in (MODIFIED, ADDED, RENAMED, CONFLICT))
    if changes:
        out.append(f"●{changes}")
    return " ".join(out)


# ------------------------------------------------------------------ status для панели и команд
def read_status(root: str):
    """Свежий Status репозитория или None. Без кэша: panel_status зовут только при перечитывании
    каталога (F5, Ctrl+R, изменения на диске) — именно тогда и нужен свежий ответ."""
    res = run_status(root)
    return parse_status(res.stdout) if res is not None and res.returncode == 0 else None


def compute_for(path: str):
    """Ответ для api.panel_status: PanelStatus для каталога path или None (GIT.md §3).

    Вне репозитория — ни одного процесса; внутри репозитория — не больше двух
    (status + чтение local config за filter.*).
    """
    from plugin_api import PanelStatus
    root = find_root(path)
    if root is None or inside_git_dir(root, path):
        return None
    status = read_status(root)
    if status is None:
        return None
    return PanelStatus(panel_marks(status, rel_to_root(root, path)), header_text(status))


# ------------------------------------------------------------------ мелочи для команд
def restorable(status, selected):
    """Что «Вернуть файлы» реально вернёт для выбранных путей (файлы и папки) и что пропустит.

    Возвращаем из HEAD только изменённые отслеживаемые файлы (в том числе удалённые с диска).
    Пропускаем: неотслеживаемые (их нечем вернуть), только что добавленные и переименованные
    (их нет в HEAD — git restore УДАЛИЛ бы их с диска), конфликты (их решают, а не откатывают).
    -> (вернуть: [путь], пропустить: [(путь, метка)])"""
    def chosen(path):
        return any(path == s or path.startswith(s.rstrip("/") + "/") for s in selected)

    take, skip = [], []
    for e in (status.entries if status else ()):
        if e.tag == IGNORED or not chosen(e.path.rstrip("/")):
            continue
        if e.tag == MODIFIED:
            take.append(e.path)
        else:
            skip.append((e.path, e.tag))
    return take, skip


def hooks_present(root: str) -> bool:
    """Есть ли в репозитории хуки, которые git выполнит (GIT.md §2): исполняемый файл в
    .git/hooks (не .sample) или core.hooksPath в local config."""
    hooks = os.path.join(root, ".git", "hooks")
    try:
        for name in os.listdir(hooks):
            if name.endswith(".sample"):
                continue
            if os.access(os.path.join(hooks, name), os.X_OK) and os.path.isfile(os.path.join(hooks, name)):
                return True
    except OSError:
        pass
    res = _spawn([GIT, "-C", root, "--no-optional-locks", "-c", "core.hooksPath=/dev/null",
                  "config", "--local", "--get", "core.hooksPath"], READ_TIMEOUT)
    return res is not None and res.returncode == 0 and bool(decode(res.stdout).strip())


def hooks_note(root: str) -> str:
    return ("Будут выполнены хуки репозитория, если они есть." if hooks_present(root) else "")


# ------------------------------------------------------------------ окно «Состояние»
_LETTER = {"M": "изменён", "T": "тип изменён", "A": "новый", "D": "удалён", "R": "переименован",
           "C": "скопирован", "U": "конфликт"}


class Row:
    """Строка окна «Состояние»: файл, его состояние в группе, галочка по умолчанию."""
    __slots__ = ("group", "path", "state", "tag", "old", "checked")

    def __init__(self, group, path, state, tag, old="", checked=True):
        self.group, self.path, self.state, self.tag, self.old, self.checked = group, path, state, tag, old, checked

    def __repr__(self):
        return f"Row({self.group}, {self.path!r}, {self.state!r}, checked={self.checked})"


GROUPS = (("changed", "Изменения"), ("staged", "Добавлено"), ("untracked", "Не добавлено в коммит"))


def state_rows(status) -> list:
    """Status -> строки трёх групп:
    changed   — отслеживаемые файлы, изменённые на диске, но не добавленные (буква Y), и конфликты;
    staged    — уже в индексе, пойдут в коммит (буква X);
    untracked — новые файлы, о которых git ещё не знает.
    Файл, у которого часть изменений добавлена, а часть — нет (XY = MM), есть в обеих группах.
    Конфликты по умолчанию без галочки: «добавить» = объявить конфликт решённым."""
    rows = []
    for e in (status.entries if status else ()):
        x, y = (e.xy + "..")[:2]
        if e.tag == CONFLICT:
            rows.append(Row("changed", e.path, "конфликт", CONFLICT, checked=False))
            continue
        if e.tag == UNTRACKED:
            rows.append(Row("untracked", e.path, "новая папка" if e.path.endswith("/") else "новый",
                            UNTRACKED))
            continue
        if e.tag == IGNORED:
            continue
        if x not in (".", " ", "?"):
            state = _LETTER.get(x, x)
            if e.tag == RENAMED and e.old:
                state = f"{state} (было: {e.old})"
            rows.append(Row("staged", e.path, state, ADDED if x == "A" else (RENAMED if x in "RC" else MODIFIED),
                            old=e.old if x in "RC" else ""))
        if y not in (".", " ", "?"):
            rows.append(Row("changed", e.path, _LETTER.get(y, y), MODIFIED))
    return sorted(rows, key=lambda r: (r.group, r.path.lower()))


def apply_rows(root: str, rows, initial: bool = False):
    """Сделать индекс таким, как отмечено галочками: отмеченное в «Изменения»/«Не добавлено» —
    добавить, снятое в «Добавлено» — убрать из коммита (файл на диске не меняется).
    -> (добавлено, убрано, [ошибки])"""
    unstage, add = [], []
    for r in rows:
        if r.group == "staged" and not r.checked:
            unstage += [r.path] + ([r.old] if r.old else [])
        elif r.group in ("changed", "untracked") and r.checked:
            add.append(r.path)
    errors = []
    if unstage:
        # без коммитов «restore --staged» не к чему возвращать — просто убираем из индекса
        args = (["rm", "--cached", "-r", "-q", "--"] if initial else ["restore", "--staged", "--"]) + unstage
        res = run_git(root, *args, readonly=False, timeout=WRITE_TIMEOUT)
        if res is None or res.returncode:
            errors.append(err_text(res))
    if add:
        res = run_git(root, "add", "--", *add, readonly=False, timeout=WRITE_TIMEOUT)
        if res is None or res.returncode:
            errors.append(err_text(res))
    return len(add), len([r for r in rows if r.group == "staged" and not r.checked]), errors


# ------------------------------------------------------------------ патчи (.patch / .diff)
PATCH_SUFFIXES = [".patch", ".diff"]
PATCH_LIMIT = 32 << 20                       # больше — это не патч, а что-то не то


class PatchFile:
    """Файл из патча. path — как его видит git apply (после -p1); kind — для показа:
    'modified' | 'new' | 'deleted' | 'renamed' | 'mode' | 'binary'."""
    __slots__ = ("path", "added", "deleted", "kind", "old", "text", "checked")

    def __init__(self, path, added=None, deleted=None):
        self.path, self.added, self.deleted = path, added, deleted
        self.kind, self.old, self.text, self.checked = "modified", "", "", True

    def __repr__(self):
        return f"PatchFile({self.path!r}, +{self.added} -{self.deleted}, {self.kind})"


def patch_numstat(root: str, patch: str):
    """Список файлов патча от самого git: [(путь, +строк|None, -строк|None)] (None — двоичный).
    Не тот формат — ValueError с текстом git."""
    res = run_git(root, "apply", "--numstat", "-z", "--", patch)
    if res is None:
        raise ValueError("git не ответил (нет git или таймаут)")
    if res.returncode:
        raise ValueError(err_text(res))
    out = []
    for rec in decode(res.stdout).split("\0"):
        if not rec.strip("\n"):
            continue
        parts = rec.lstrip("\n").split("\t", 2)
        if len(parts) != 3:
            continue
        a, d, path = parts
        out.append((path, None if a == "-" else _int(a, 0), None if d == "-" else _int(d, 0)))
    return out


def _unquote(name: str) -> str:
    """Имя из заголовка патча: "a/\\320\\244.txt" (git экранирует не-ASCII) -> 'a/Ф.txt'."""
    name = name.strip()
    if not (len(name) >= 2 and name[0] == '"' and name[-1] == '"'):
        return name.split("\t")[0]          # у diff -u после имени бывает «\tдата»
    body, out, i = name[1:-1], bytearray(), 0
    esc = {"n": 10, "t": 9, '"': 34, "\\": 92, "a": 7, "b": 8, "f": 12, "r": 13, "v": 11}
    while i < len(body):
        ch = body[i]
        if ch == "\\" and i + 1 < len(body):
            nx = body[i + 1]
            if nx in "01234567" and i + 3 < len(body) + 1:
                out.append(int(body[i + 1:i + 4], 8) & 0xFF)
                i += 4
                continue
            out.append(esc.get(nx, ord(nx)))
            i += 2
            continue
        out += ch.encode("utf-8")
        i += 1
    return out.decode("utf-8", "replace")


def _strip1(name: str) -> str:
    name = _unquote(name)
    return name.split("/", 1)[1] if "/" in name else name


def split_patch(text: str) -> list:
    """Патч -> [(путь после -p1, вид, старое имя, текст куска)]. Только для показа: список файлов
    и что применять решает git (patch_numstat / --include)."""
    lines = text.splitlines(keepends=True)
    starts = [i for i, l in enumerate(lines) if l.startswith("diff --git ")]
    if not starts:                           # обычный diff -u: куски начинаются с «--- » перед «+++ »
        starts = [i for i, l in enumerate(lines[:-1]) if l.startswith("--- ") and lines[i + 1].startswith("+++ ")]
    out = []
    for n, s in enumerate(starts):
        e = starts[n + 1] if n + 1 < len(starts) else len(lines)
        chunk = lines[s:e]
        path = old = ""
        kind = "modified"
        minus = plus = None
        for l in chunk:
            if l.startswith("@@"):
                break                        # дальше — содержимое, заголовков нет
            body = l.rstrip("\n")
            if body.startswith("--- "):
                minus = body[4:]
            elif body.startswith("+++ "):
                plus = body[4:]
            elif body.startswith("new file mode"):
                kind = "new"
            elif body.startswith("deleted file mode"):
                kind = "deleted"
            elif body.startswith("rename from "):
                old, kind = _unquote(body[12:]), "renamed"
            elif body.startswith("rename to "):
                path = _unquote(body[10:])
            elif body.startswith("old mode") and kind == "modified":
                kind = "mode"
            elif body.startswith(("GIT binary patch", "Binary files")) and kind == "modified":
                kind = "binary"
        if not path:
            if plus and plus.split("\t")[0].strip() != "/dev/null":
                path = _strip1(plus)
            elif minus and minus.split("\t")[0].strip() != "/dev/null":
                path = _strip1(minus)
                kind = "deleted"
            else:                            # git без ---/+++ (двоичный, права): «diff --git a/X b/X»
                head = chunk[0].rstrip("\n")[len("diff --git "):]
                if head.startswith('"'):
                    q = head.find('" ', 1)
                    path = _strip1(head[q + 2:]) if q > 0 else ""
                else:
                    half = (len(head) - 1) // 2  # «a/X b/X» — одинаковые половины
                    path = _strip1(head[half + 1:]) if head[:half][2:] == head[half + 1:][2:] else ""
        if kind == "mode" and any(l.startswith("@@") for l in chunk):
            kind = "modified"                # и права, и содержимое — главное, что содержимое
        if plus and plus.startswith("/dev/null") and kind == "modified":
            kind = "deleted"
        if minus and minus.startswith("/dev/null") and kind == "modified":
            kind = "new"
        out.append((path, kind, old, "".join(chunk)))
    return out


def patch_files(root: str, patch: str) -> list:
    """Файлы патча с числами от git и видом/текстом из разбора. -> [PatchFile]"""
    with open(patch, "rb") as f:
        data = f.read(PATCH_LIMIT + 1)
    if len(data) > PATCH_LIMIT:
        raise ValueError(f"файл больше {PATCH_LIMIT >> 20} МБ — на патч не похоже")
    parsed = {p: (k, o, t) for p, k, o, t in split_patch(decode(data))}
    files = []
    for path, a, d in patch_numstat(root, patch):
        pf = PatchFile(path, a, d)
        if path in parsed:
            pf.kind, pf.old, pf.text = parsed[path]
        if a is None and pf.kind == "modified":
            pf.kind = "binary"
        files.append(pf)
    return files


def _glob_escape(path: str) -> str:
    """--include — шаблон (wildmatch), а нам нужно имя буквально."""
    return "".join("\\" + ch if ch in "*?[]\\" else ch for ch in path)


def patch_args(patch: str, files, check: bool) -> list:
    args = ["apply", "--whitespace=nowarn"]
    if check:
        args.append("--check")
    chosen = [f for f in files if f.checked]
    if len(chosen) != len(files):            # не всё — только отмеченные
        args += [f"--include={_glob_escape(f.path)}" for f in chosen]
    return args + ["--", patch]


def apply_patch(root: str, patch: str, files):
    """Сначала --check (ничего не трогает), чисто — применяем. -> (ok, текст ошибки)
    git apply сам не пишет за пределы репозитория и не ходит по симлинкам из патча."""
    if not any(f.checked for f in files):
        return False, "Ничего не отмечено"
    res = run_git(root, *patch_args(patch, files, check=True), timeout=WRITE_TIMEOUT)
    if res is None or res.returncode:
        return False, "Проверка (git apply --check) не прошла — ничего не изменено:\n\n" + err_text(res)
    res = run_git(root, *patch_args(patch, files, check=False), timeout=WRITE_TIMEOUT)
    if res is None or res.returncode:
        return False, "git apply:\n\n" + err_text(res)
    return True, ""


# ------------------------------------------------------------------ экспорт изменений веток
# Файлы, которые на текущей ветке добавлены/изменены относительно другой ветки, — в папку,
# со структурой каталогов. Список даёт сам git (diff --raw -z), содержимое — из коммита HEAD
# (как его отдал бы checkout) или из рабочей копии.
EXPORT_LETTERS = {"A": "новый", "M": "изменён", "T": "тип изменён", "R": "переименован", "C": "скопирован",
                  "D": "удалён — не выгружается", "U": "конфликт — пропущен", "X": "непонятно — пропущен"}
_GITLINK, _SYMLINK, _NOMODE = "160000", "120000", "000000"


class ExportItem:
    """Файл экспорта: путь на текущей ветке, буква git (A M T R C D U), режим (100644/100755/120000),
    старый путь (у R/C), take — выгружается ли; why — почему нет."""
    __slots__ = ("path", "letter", "mode", "old", "take", "why")

    def __init__(self, path, letter, mode="100644", old=""):
        self.path, self.letter, self.mode, self.old = path, letter, mode, old
        self.take, self.why = True, ""
        if letter == "D":
            self.take, self.why = False, "удалён на ветке"
        elif letter in ("U", "X"):
            self.take, self.why = False, EXPORT_LETTERS[letter]
        elif mode == _GITLINK:
            self.take, self.why = False, "подмодуль — пропущен"

    @property
    def state(self) -> str:
        if not self.take and self.letter not in ("D", "U", "X"):
            return self.why
        s = EXPORT_LETTERS.get(self.letter, self.letter)
        return f"{s} (было: {self.old})" if self.old else s

    def __repr__(self):
        return f"ExportItem({self.letter} {self.path!r}, mode={self.mode}, take={self.take})"


def parse_raw_diff(data: bytes) -> list:
    """Pure: вывод `git diff --raw -z` -> [ExportItem]. Запись: «:mA mB shaA shaB X[score]», затем
    путь (у R/C — старый и новый) отдельными NUL-записями: пробелы и переводы строк в именах не мешают."""
    recs = decode(data).split("\0")
    out, i = [], 0
    while i < len(recs):
        head = recs[i]
        i += 1
        if not head.startswith(":"):
            continue
        f = head[1:].split(" ")
        if len(f) < 5 or i >= len(recs):
            continue
        dst_mode, letter = f[1], f[4][:1]
        if letter in ("R", "C"):
            if i + 1 >= len(recs):
                break
            old, path = recs[i], recs[i + 1]
            i += 2
        else:
            old, path = "", recs[i]
            i += 1
        if letter == "D":
            dst_mode = f[0]
        out.append(ExportItem(path, letter, dst_mode if dst_mode != _NOMODE else "100644", old))
    return out


def branch_refs(root: str):
    """Ветки для выбора «с чем сравнить»: (локальные, удалённые) — короткими именами."""
    res = run_git(root, "for-each-ref", "--format=%(refname)", "refs/heads", "refs/remotes")
    if res is None or res.returncode:
        raise ValueError(err_text(res))
    local, remote = [], []
    for ref in decode(res.stdout).split("\n"):
        if ref.startswith("refs/heads/"):
            local.append(ref[len("refs/heads/"):])
        elif ref.startswith("refs/remotes/") and not ref.endswith("/HEAD"):
            remote.append(ref[len("refs/remotes/"):])
    return local, remote


def default_base(names, current: str, last: str = "") -> str:
    """С чем сравнивать по умолчанию: прошлый выбор, иначе main/master (локальные, потом origin/…)."""
    pool = [n for n in names if n != current]
    for cand in (last, "main", "master", "origin/main", "origin/master", "develop"):
        if cand and cand in pool:
            return cand
    return pool[0] if pool else ""


def export_plan(root: str, base: str, since_fork: bool = True, worktree: bool = False):
    """Что выгрузить: -> (items, описание сравнения). Ошибки git — ValueError с его текстом.
    since_fork — от точки ответвления (как base...HEAD): изменения, сделанные потом в base, не в счёт;
    иначе — разница снимков base и HEAD. worktree — сравнивать с рабочей копией (незакоммиченное тоже)."""
    if not base:
        raise ValueError("Не выбрана ветка для сравнения")
    res = run_git(root, "rev-parse", "--verify", "--quiet", "--end-of-options", base + "^{commit}")
    if res is None or res.returncode:
        raise ValueError(f"Нет такой ветки или коммита: {base}")
    start = decode(res.stdout).strip()
    if since_fork:
        res = run_git(root, "merge-base", start, "HEAD")
        if res is None or res.returncode:
            raise ValueError(f"У текущей ветки и {base} нет общего предка — сравни снимки")
        start = decode(res.stdout).strip()
    args = ["diff", "--raw", "-z", "--no-abbrev", "--find-renames", "--no-ext-diff", "--no-textconv",
            "--ignore-submodules=all", start]
    if not worktree:
        args.append("HEAD")
    res = run_git(root, *args, timeout=WRITE_TIMEOUT)
    if res is None or res.returncode:
        raise ValueError(err_text(res))
    items = sorted(parse_raw_diff(res.stdout), key=lambda e: (not e.take, e.path.lower()))
    what = f"{base}...HEAD (от точки ответвления)" if since_fork else f"{base}..HEAD (снимки)"
    return items, what + (", рабочая копия" if worktree else "")


def _dest(target: str, path: str) -> str:
    """Куда положить path внутри target; путь, уходящий из target (.., абсолютный), — ValueError."""
    parts = path.split("/")
    if not path or path.startswith("/") or any(p in ("", ".", "..") for p in parts):
        raise ValueError(f"странный путь из git: {path!r}")
    return os.path.join(target, *parts)


def _inside(base: str, path: str) -> bool:
    b, p = os.path.realpath(base), os.path.realpath(path)
    return p == b or p.startswith(b.rstrip(os.sep) + os.sep)


def export_target_error(root: str, target: str) -> str:
    """Почему в эту папку выгружать нельзя ('' — можно)."""
    if not target:
        return "Не указана папка"
    if not os.path.isabs(target):
        return "Папка — полным путём"
    t = os.path.realpath(target)
    if t == os.path.realpath(root):
        return "Это сам репозиторий — файлы рабочей копии были бы перезаписаны"
    if _inside(os.path.join(root, ".git"), t):
        return "Внутрь .git выгружать нельзя"
    if os.path.exists(t) and not os.path.isdir(t):
        return "Это файл, а не папка"
    return ""


def export_existing(items, target: str) -> list:
    """Что в папке уже есть (будет перезаписано)."""
    out = []
    for e in items:
        if e.take:
            d = _dest(target, e.path)
            if os.path.lexists(d):
                out.append(e.path)
    return out


def _blob(root: str, path: str, filters: bool) -> bytes:
    args = ["cat-file", "--filters", f"HEAD:{path}"] if filters else ["cat-file", "blob", f"HEAD:{path}"]
    res = run_git(root, *args, timeout=WRITE_TIMEOUT)
    if res is None or res.returncode:
        raise ValueError(f"{path}: {err_text(res)}")
    return res.stdout


def export_files(root: str, items, target: str, worktree: bool = False, progress=None) -> int:
    """Выгрузить отмеченные (take) файлы в target со структурой каталогов. -> сколько выгружено.
    Из коммита — содержимое как после checkout (фильтры/eol; фильтры из чужого .git/config — нет);
    исполняемость — по режиму git; ссылки — ссылками. Через ссылки в target наружу не пишем."""
    take = [e for e in items if e.take]
    os.makedirs(target, exist_ok=True)
    done = 0
    for e in take:
        if progress:
            progress(e.path, done, len(take))
        dest = _dest(target, e.path)
        parent = os.path.dirname(dest)
        os.makedirs(parent, exist_ok=True)
        if not _inside(target, parent):
            raise ValueError(f"{e.path}: папка в выгрузке — ссылка наружу, не пишу")
        if os.path.islink(dest) or (os.path.lexists(dest) and not os.path.isdir(dest)):
            os.unlink(dest)                                  # не пишем сквозь старую ссылку
        elif os.path.isdir(dest):
            raise ValueError(f"{e.path}: в папке выгрузки на этом месте — каталог")
        src = os.path.join(root, *e.path.split("/"))
        if worktree:
            if os.path.islink(src):
                os.symlink(os.readlink(src), dest)
            elif os.path.isfile(src):
                shutil.copyfile(src, dest)
                shutil.copymode(src, dest)
            else:
                raise ValueError(f"{e.path}: нет в рабочей копии")
        elif e.mode == _SYMLINK:
            os.symlink(decode(_blob(root, e.path, False)), dest)
        else:
            with open(dest, "wb") as fh:
                fh.write(_blob(root, e.path, True))
            if e.mode == "100755":
                m = os.stat(dest).st_mode
                os.chmod(dest, m | ((m & 0o444) >> 2))
        done += 1
    if progress:
        progress("", done, len(take))
    return done
