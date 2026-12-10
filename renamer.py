"""Групповое переименование (Ctrl+M), как «Multi-Rename Tool» в Total Commander. Без Qt.

Маска имени и маска расширения:
    [N]        имя без расширения          [E]       расширение (без точки)
    [N2-5]     символы 2…5 имени (с 1)     [N3]      третий символ, [N2-] — со второго до конца
    [N-3-]     три последних символа (минус — с конца), [E1-2] — то же для расширения
    [P]        имя папки, где лежит файл   [C]       счётчик (начало, шаг, цифр — в окне)
    [Y] [M] [D] [h] [m] [s]  дата и время изменения файла (год, месяц, день, часы, минуты, секунды)
    [[ и ]]    сами скобки
Потом — «Найти / заменить» (текст или регулярное выражение, по всему новому имени) и регистр.

Безопасность (это чужие файлы, ошибиться нельзя):
- ничего не перезаписывается: новое имя занято файлом не из этой группы — строка «конфликт»,
  а при выполнении — ещё одна проверка прямо перед каждым переименованием;
- два файла с одним новым именем, пустое имя, «.», «..», «/» и NUL — ошибка строки, группа не идёт;
- обмен именами (a→b, b→a) и цепочки — через временные имена, в два прохода;
- сбой посередине — уже сделанное откатывается в обратном порядке;
- последнюю группу можно откатить (план отката возвращается из apply()).
"""
import posixpath
import re
import time

CASES = ("keep", "upper", "lower", "first", "title")
CASE_TITLES = {"keep": "Без изменений", "upper": "ВСЕ ЗАГЛАВНЫЕ", "lower": "все строчные",
               "first": "Первая заглавная", "title": "Каждое Слово С Заглавной"}

_TOKEN = re.compile(r"\[\[|\]\]|\[(N|E)(-?\d+)?(?:(-)(-?\d+)?)?\]|\[(P|C|Y|M|D|h|m|s)\]")


class Options:
    def __init__(self, name_mask="[N]", ext_mask="[E]", search="", replace="", regex=False, case_sensitive=False,
                 case="keep", start=1, step=1, digits=1):
        self.name_mask, self.ext_mask = name_mask, ext_mask
        self.search, self.replace = search, replace
        self.regex, self.case_sensitive = regex, case_sensitive
        self.case = case if case in CASES else "keep"
        self.start, self.step, self.digits = int(start), int(step), max(1, min(int(digits), 12))


class Item:
    """old — путь; name — новое имя (только имя); error — почему нельзя ('' — можно)."""
    __slots__ = ("old", "is_dir", "mtime", "name", "error")

    def __init__(self, old, is_dir=False, mtime=0.0):
        self.old, self.is_dir, self.mtime = old, is_dir, mtime
        self.name, self.error = posixpath.basename(old), ""

    @property
    def new(self):
        return posixpath.join(posixpath.dirname(self.old), self.name)

    @property
    def changed(self):
        return self.name != posixpath.basename(self.old)

    def __repr__(self):
        return f"Item({posixpath.basename(self.old)!r} -> {self.name!r}{', ' + self.error if self.error else ''})"


def split_name(name, is_dir):
    """«archive.tar.gz» -> ('archive.tar', 'gz') — расширение — после последней точки; у папок и
    «.bashrc» его нет."""
    if is_dir:
        return name, ""
    dot = name.rfind(".")
    if dot <= 0:
        return name, ""
    return name[:dot], name[dot + 1:]


def _slice(s, a, dash, b):
    """[N2-5]: a, '-', b — номера символов с 1; минус — с конца."""
    n = len(s)

    def pos(x):                                 # номер (с 1, минус — с конца) -> индекс
        x = int(x)
        return x - 1 if x > 0 else n + x if x < 0 else 0
    if a is None:
        return s
    i = max(0, pos(a))
    if not dash:
        return s[i:i + 1]
    if b is None:
        return s[i:]
    return s[i:max(i, pos(b) + 1)]


def apply_mask(mask, item, index, opt):
    name, ext = split_name(posixpath.basename(item.old), item.is_dir)
    t = time.localtime(item.mtime or 0)

    def sub(m):
        whole = m.group(0)
        if whole == "[[":
            return "["
        if whole == "]]":
            return "]"
        if m.group(1):
            return _slice(name if m.group(1) == "N" else ext, m.group(2), m.group(3), m.group(4))
        k = m.group(5)
        if k == "P":
            return posixpath.basename(posixpath.dirname(item.old).rstrip("/")) or "/"
        if k == "C":
            v = opt.start + index * opt.step
            return f"{'-' if v < 0 else ''}{abs(v):0{opt.digits}d}"
        return {"Y": f"{t.tm_year:04d}", "M": f"{t.tm_mon:02d}", "D": f"{t.tm_mday:02d}",
                "h": f"{t.tm_hour:02d}", "m": f"{t.tm_min:02d}", "s": f"{t.tm_sec:02d}"}[k]
    return _TOKEN.sub(sub, mask)


def _case(s, case):
    if case == "upper":
        return s.upper()
    if case == "lower":
        return s.lower()
    if case == "first":
        return s[:1].upper() + s[1:].lower()
    if case == "title":
        return re.sub(r"[^\W_]+", lambda m: m.group(0)[:1].upper() + m.group(0)[1:].lower(), s)
    return s


def compile_search(opt):
    """-> функция str -> str или ValueError (плохое регулярное выражение)."""
    if not opt.search:
        return lambda s: s
    flags = 0 if opt.case_sensitive else re.IGNORECASE
    if opt.regex:
        try:
            rx = re.compile(opt.search, flags)
        except re.error as e:
            raise ValueError(f"Регулярное выражение: {e}") from e
        repl = opt.replace

        def run(s):
            try:
                return rx.sub(repl, s)
            except (re.error, IndexError) as e:
                raise ValueError(f"Замена: {e}") from e
        return run
    rx = re.compile(re.escape(opt.search), flags)
    return lambda s: rx.sub(lambda _m: opt.replace, s)


def bad_name(name):
    if not name or not name.strip():
        return "пустое имя"
    if name in (".", ".."):
        return "имя «.» или «..»"
    if "/" in name or "\0" in name:
        return "«/» в имени"
    if len(name.encode("utf-8", "surrogateescape")) > 255:
        return "имя длиннее 255 байт"
    return ""


def preview(items, opt, exists=None):
    """Посчитать новые имена и ошибки. exists(path) -> bool — занято ли имя на диске (не из группы).
    -> ValueError только для плохого регулярного выражения; ошибки строк — в item.error."""
    search = compile_search(opt)
    for i, it in enumerate(items):
        it.error = ""
        base = apply_mask(opt.name_mask, it, i, opt)
        ext = apply_mask(opt.ext_mask, it, i, opt)
        new = f"{base}.{ext}" if ext else base
        new = _case(search(new), opt.case)
        it.name = new
        it.error = bad_name(new)
    moving = {it.old for it in items if it.changed and not it.error}    # освобождают свои имена
    staying = {it.old for it in items} - moving
    seen = {}
    for it in items:
        if it.error or not it.changed:
            continue
        key = it.new
        if key in seen:
            it.error = f"то же имя, что у «{posixpath.basename(seen[key].old)}»"
            if not seen[key].error:
                seen[key].error = f"то же имя, что у «{posixpath.basename(it.old)}»"
            continue
        seen[key] = it
        if key in staying:
            it.error = f"«{it.name}» уже есть (и не переименовывается)"
        elif key not in moving and exists is not None and exists(key):
            it.error = "такое имя уже есть"
    return items


def plan(items):
    """Порядок переименований: [(откуда, куда)]. Цепочки и обмены — через временные имена."""
    todo = [it for it in items if it.changed]
    olds = {it.old for it in todo}
    direct, via_tmp = [], []
    for it in todo:
        (via_tmp if it.new in olds else direct).append(it)
    steps, final = [], []
    stamp = f"{int(time.time() * 1000) % 10 ** 8:08d}"
    for k, it in enumerate(via_tmp):
        tmp = posixpath.join(posixpath.dirname(it.old), f".tclinux-rename-{stamp}-{k}")
        steps.append((it.old, tmp))
        final.append((tmp, it.new))
    return [(it.old, it.new) for it in direct] + steps + final


def apply(fs, items, progress=None):
    """Выполнить. -> (сделано, ошибка '' или текст, план отката [(откуда, куда)]).
    Ошибка — откатываем уже сделанное; не вышло откатить — это тоже в тексте ошибки."""
    if any(it.error for it in items):
        return 0, "Есть ошибки в именах — ничего не переименовано", []
    steps = plan(items)
    done = []
    for n, (src, dst) in enumerate(steps):
        if progress:
            progress(n, len(steps))
        try:
            if _exists(fs, dst):
                if not _same(fs, src, dst):
                    raise FileExistsError(f"«{posixpath.basename(dst)}» появился, пока мы работали")
                # FAT/exFAT и т.п. без регистра: «a.txt» -> «A.txt» — это тот же файл; через временное имя
                tmp = dst + ".tclinux-case"
                fs.rename(src, tmp)
                done.append((src, tmp))
                src = tmp
            fs.rename(src, dst)
            done.append((src, dst))
        except OSError as e:
            failed = _rollback(fs, done)
            msg = f"{posixpath.basename(src)} → {posixpath.basename(dst)}: {getattr(e, 'strerror', None) or e}"
            msg += "\n\nСделанное откатено." if not failed else \
                "\n\nОткатить не удалось:\n" + "\n".join(failed)
            return 0, msg, []
    undo = [(dst, src) for src, dst in _collapse(steps)]
    return sum(1 for it in items if it.changed), "", undo


def undo(fs, steps):
    """Откатить группу: steps — из apply(). Сначала проверяем, что всё на месте и не занято."""
    for cur, old in steps:
        if not _exists(fs, cur):
            return 0, f"«{posixpath.basename(cur)}» уже нет — откат отменён (ничего не тронуто)"
    items = []
    for cur, old in steps:
        it = Item(cur)
        it.name = posixpath.basename(old)
        items.append(it)
    olds = {cur for cur, _ in steps}
    for it in items:
        if it.new not in olds and _exists(fs, it.new):
            return 0, f"«{it.name}» уже занято — откат отменён (ничего не тронуто)"
    n, err, _ = apply(fs, items)
    return n, err


def _collapse(steps):
    """[(a, tmp), (tmp, b)] -> [(a, b)] — для плана отката."""
    first = {}
    out = []
    for src, dst in steps:
        if src in first:
            orig = first.pop(src)
            out.append((orig, dst))
        elif posixpath.basename(dst).startswith(".tclinux-rename-"):
            first[dst] = src
        else:
            out.append((src, dst))
    return out


def _rollback(fs, done):
    failed = []
    for src, dst in reversed(done):
        try:
            fs.rename(dst, src)
        except OSError as e:
            failed.append(f"{dst} → {src}: {getattr(e, 'strerror', None) or e}")
    return failed


def _same(fs, a, b):
    """Одно и то же ли это (без регистра в именах ФС). Только локально: на SFTP — не рискуем."""
    if not getattr(fs, "local", False):
        return False
    try:
        import os
        return os.path.samefile(a, b)
    except OSError:
        return False


def _exists(fs, path):
    try:
        fs.lstat(path)
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return True                              # не знаем — считаем занятым: не перезаписать
