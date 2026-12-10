"""Синхронизация каталогов (как «Синхронизировать каталоги» в Total Commander). Без Qt.

Сравнение: две папки в любых ФС (диск, SFTP, архив — только как источник), рекурсивно.
    файл есть с обеих сторон — равны, если совпал размер и дата (с допуском: у SFTP и FAT — секунды);
        «по содержимому» — при разнице дат сравниваем байты (равны — значит равны);
        дата разная — новее та сторона, куда смотрит стрелка; размер разный, а дата та же — «≠»,
        направление не угадываем;
    только с одной стороны — копировать на другую (папка — целиком, одной строкой);
    файл с одной стороны и папка с другой — «конфликт», ничего не делаем.
Исключения — маски имён через «;» (.git;node_modules), любая глубина; «Только файлы» — маски файлов.

Выполнение: копирование — fileops.Transfer (дата и права сохраняются, замена — через временный
файл и атомарную подмену); удаление — только в режиме «зеркало» и только явно отмеченное.
"""
import fnmatch
import posixpath
import stat as st

from errors import Cancelled

EQUAL, LEFT_NEWER, RIGHT_NEWER, DIFFER, LEFT_ONLY, RIGHT_ONLY, CONFLICT = (
    "equal", "left_newer", "right_newer", "differ", "left_only", "right_only", "conflict")
TO_RIGHT, TO_LEFT, NONE, DELETE_RIGHT, DELETE_LEFT = ">", "<", "", "del_right", "del_left"
DEFAULT_EXCLUDE = ".git;node_modules;__pycache__;.idea;.venv;.DS_Store"
CHUNK = 1 << 20


class Options:
    def __init__(self, exclude=DEFAULT_EXCLUDE, include="*", ignore_date=False, by_content=False,
                 tolerance=2.0, direction="both", mirror=False, subdirs=True):
        self.exclude = _masks(exclude)
        self.include = _masks(include) or ["*"]
        self.ignore_date, self.by_content = ignore_date, by_content
        self.tolerance = float(tolerance)
        self.direction = direction if direction in ("both", "right", "left") else "both"
        self.mirror, self.subdirs = mirror, subdirs


def _masks(text):
    return [m.strip() for m in (text or "").replace(",", ";").split(";") if m.strip()]


def _match(name, masks):
    low = name.lower()
    return any(fnmatch.fnmatchcase(low, m.lower()) for m in masks)


class Row:
    __slots__ = ("rel", "left", "right", "state", "action", "is_dir")

    def __init__(self, rel, left, right, state, is_dir=False):
        self.rel, self.left, self.right, self.state, self.is_dir = rel, left, right, state, is_dir
        self.action = NONE

    def __repr__(self):
        return f"Row({self.rel!r}, {self.state}, {self.action!r})"


def _is_dir(e):
    return e is not None and e.is_dir and not e.is_link


def compare(lfs, lroot, rfs, rroot, opt, ui=None):
    """-> [Row] по порядку путей. ui.progress(label, done, total) — прогресс и «Отмена» (Cancelled)."""
    rows = []
    stack = [""]
    n = 0
    while stack:
        rel = stack.pop()
        if ui is not None:
            ui.progress(rel or "/", n, 0)
        n += 1
        left = _list(lfs, posixpath.join(lroot, rel) if rel else lroot)
        right = _list(rfs, posixpath.join(rroot, rel) if rel else rroot)
        sub = []
        for name in sorted(set(left) | set(right), key=str.lower):
            le, re_ = left.get(name), right.get(name)
            r = posixpath.join(rel, name) if rel else name
            if _match(name, opt.exclude):
                continue
            ld, rd = _is_dir(le), _is_dir(re_)
            if (le is not None and re_ is not None) and ld != rd:
                rows.append(Row(r, le, re_, CONFLICT))       # файл против папки — не трогаем
                continue
            if ld or rd:
                if not opt.subdirs:
                    continue
                if le is None or re_ is None:     # папка только с одной стороны: строка «создать/удалить»
                    rows.append(Row(r, le, re_, LEFT_ONLY if le is not None else RIGHT_ONLY, True))
                sub.append(r)                     # и её файлы — тоже строками (исключения работают и там)
                continue
            if not _match(name, opt.include):
                continue
            if le is None or re_ is None:
                rows.append(Row(r, le, re_, LEFT_ONLY if le is not None else RIGHT_ONLY))
                continue
            rows.append(Row(r, le, re_, _state(lfs, rfs, le, re_, opt, ui)))
        stack.extend(reversed(sub))
    rows.sort(key=lambda x: x.rel.lower())
    for row in rows:
        row.action = default_action(row, opt)
    return rows


def _list(fs, path):
    try:
        return {e.name: e for e in fs.listdir(path)}
    except FileNotFoundError:
        return {}
    except OSError as e:
        raise OSError(e.errno, f"{fs.uri(path)}: {e.strerror or e}") from e


def _state(lfs, rfs, le, re_, opt, ui):
    same_size = le.size == re_.size
    dt = (le.mtime or 0) - (re_.mtime or 0)
    same_time = opt.ignore_date or abs(dt) <= opt.tolerance
    if same_size and same_time:
        return EQUAL
    if same_size and opt.by_content and _same_bytes(lfs, le.path, rfs, re_.path, ui):
        return EQUAL
    if same_time or opt.ignore_date:
        return DIFFER                     # дата та же, а размер другой — кто прав, не знаем
    return LEFT_NEWER if dt > 0 else RIGHT_NEWER


def _same_bytes(lfs, a, rfs, b, ui):
    try:
        with lfs.open_read(a) as fa, rfs.open_read(b) as fb:
            while True:
                x, y = fa.read(CHUNK), fb.read(CHUNK)
                if ui is not None:
                    ui.progress(a, 0, 0)
                if x != y:
                    return False
                if not x:
                    return True
    except Cancelled:
        raise
    except OSError:
        return False


def default_action(row, opt):
    """Что делать со строкой по умолчанию — с учётом направления и «зеркала»."""
    want = {LEFT_ONLY: TO_RIGHT, RIGHT_ONLY: TO_LEFT, LEFT_NEWER: TO_RIGHT, RIGHT_NEWER: TO_LEFT}.get(row.state, NONE)
    if opt.direction == "right":
        if row.state == RIGHT_ONLY and opt.mirror:
            return DELETE_RIGHT
        return want if want == TO_RIGHT else NONE
    if opt.direction == "left":
        if row.state == LEFT_ONLY and opt.mirror:
            return DELETE_LEFT
        return want if want == TO_LEFT else NONE
    return want


def allowed(row, action):
    """Можно ли этой строке такое действие (копировать — нужна сторона-источник и не конфликт)."""
    if row.state == CONFLICT:
        return action == NONE
    if action == TO_RIGHT:
        return row.left is not None
    if action == TO_LEFT:
        return row.right is not None
    if action == DELETE_RIGHT:
        return row.right is not None
    if action == DELETE_LEFT:
        return row.left is not None
    return True


def summary(rows):
    """-> {действие: (строк, байт)}"""
    out = {}
    for r in rows:
        if not r.action:
            continue
        side = r.left if r.action in (TO_RIGHT, DELETE_LEFT) else r.right
        size = 0 if side is None or r.is_dir else side.size
        c, b = out.get(r.action, (0, 0))
        out[r.action] = (c + 1, b + size)
    return out


def run(rows, lfs, lroot, rfs, rroot, ui, transfer_cls, remover):
    """Выполнить отмеченное. transfer_cls — fileops.Transfer; remover(fs, paths, ui) -> ошибки.
    Папки — создать (со всеми родителями), файлы — Transfer, удаление — в конце и только если
    копирование прошло без ошибок. -> ошибки."""
    from fileops import OVERWRITE_ALL
    errors = []
    for action, sfs, sroot, dfs, droot in ((TO_RIGHT, lfs, lroot, rfs, rroot), (TO_LEFT, rfs, rroot, lfs, lroot)):
        chosen = [r for r in rows if r.action == action]
        made = set()

        def ensure(d):
            if d in made:
                return
            try:
                if not dfs.isdir(d):
                    dfs.makedirs(d)
                made.add(d)
            except OSError as e:
                errors.append(f"{dfs.uri(d)}: {e.strerror or e}")
        for r in chosen:
            if r.is_dir:
                ensure(posixpath.join(droot, r.rel))
            elif posixpath.dirname(r.rel):
                ensure(posixpath.join(droot, posixpath.dirname(r.rel)))
        pairs = [(posixpath.join(sroot, r.rel), posixpath.join(droot, r.rel)) for r in chosen if not r.is_dir]
        if not pairs:
            continue
        t = transfer_cls(ui, False, sfs, dfs)
        t.policy = OVERWRITE_ALL                    # замену уже подтвердили — по строкам не спрашиваем
        errors += t.run(pairs)
        if any("прервана" in e for e in errors):
            return errors
    if errors:
        return errors + ["Удаление не выполнялось: сначала разберись с ошибками копирования"] if any(
            r.action in (DELETE_LEFT, DELETE_RIGHT) for r in rows) else errors
    for action, fs, root in ((DELETE_RIGHT, rfs, rroot), (DELETE_LEFT, lfs, lroot)):
        rels = sorted(r.rel for r in rows if r.action == action)
        top = []                                   # внутри удаляемой папки — уже не надо
        for rel in rels:
            if not any(rel.startswith(t + "/") for t in top):
                top.append(rel)
        if top:
            errors += remover(fs, [posixpath.join(root, rel) for rel in top], ui)
    return errors


def entry_kind(e):
    if e is None:
        return ""
    if e.is_link:
        return "link"
    return "dir" if st.S_ISDIR(e.mode) else "file"
