"""Свёрнутые файлы: часть каталога показывается одной строкой-псевдопапкой («Свернуто-2027-01-01»).

Сами файлы никуда не переезжают — меняется только показ. Что свёрнуто, записано в самом каталоге, в файле
.tclinux.conf (JSON): {"version": 1, "folded": [{"name": "…", "items": ["Downloads", …]}]}. Незнакомые поля
сохраняются. Файл мог прийти с чужим каталогом, поэтому берём из него только имена, и только без путей.

Без Qt; fs — любая файловая система программы (диск, SFTP).
"""
import json
import posixpath
from datetime import date

CONF = ".tclinux.conf"
LIMIT = 4 << 20                       # больше — точно не наш файл
NAME_MAX = 200
MARK = "\0"                           # первый знак «пути» псевдопапки: такого файла быть не может


class Broken(Exception):
    """.tclinux.conf есть, но это не он (или испорчен) — переписывать не будем."""


def good_item(name) -> bool:
    return isinstance(name, str) and name not in ("", ".", "..", CONF) and "/" not in name and "\0" not in name


def good_name(name) -> bool:
    return isinstance(name, str) and bool(name.strip()) and len(name) <= NAME_MAX and "/" not in name \
        and all(c >= " " for c in name)


def parse(raw: bytes):
    """-> (весь документ, [(имя, [файлы])])."""
    try:
        doc = json.loads(raw.decode("utf-8", "surrogateescape"))
    except ValueError as e:
        raise Broken(f"{CONF}: {e}") from None
    if not isinstance(doc, dict):
        raise Broken(f"{CONF}: не тот формат")
    groups, seen, used = [], set(), set()
    items = doc.get("folded", [])
    if not isinstance(items, list):
        raise Broken(f"{CONF}: не тот формат")
    for g in items:
        if not isinstance(g, dict) or not good_name(g.get("name")) or g["name"] in used or not isinstance(g.get("items"), list):
            continue
        files = []
        for n in g["items"]:
            if good_item(n) and n not in seen:        # файл — только в одной группе
                seen.add(n)
                files.append(n)
        used.add(g["name"])
        groups.append((g["name"], files))
    return doc, groups


def read(fs, folder):
    """-> (документ, группы); файла нет — пустые."""
    try:
        with fs.open_read(posixpath.join(folder, CONF)) as f:
            raw = f.read(LIMIT + 1)
    except FileNotFoundError:
        return {}, []
    if len(raw) > LIMIT:
        raise Broken(f"{CONF}: слишком большой")
    return parse(raw) if raw.strip() else ({}, [])


def write(fs, folder, doc, groups):
    """Записать через временный файл и подмену. Ничего не свёрнуто и чужих полей нет — файл убираем."""
    path = posixpath.join(folder, CONF)
    groups = [(n, files) for n, files in groups if files]
    doc = {**doc, "version": doc.get("version", 1), "folded": [{"name": n, "items": files} for n, files in groups]}
    if not groups and set(doc) <= {"version", "folded"}:
        try:
            fs.remove(path)
        except FileNotFoundError:
            pass
        return
    tmp = path + ".tclinux-tmp"
    if fs.lexists(tmp):
        fs.remove(tmp)
    try:
        with fs.open_write(tmp) as f:
            f.write((json.dumps(doc, ensure_ascii=False, indent=1) + "\n").encode("utf-8", "surrogateescape"))
        fs.replace(tmp, path)
    except BaseException:
        try:
            fs.remove(tmp)
        except OSError:
            pass
        raise


# ---------- изменения: (группы) -> группы ----------
def default_name(groups, today=None):
    base = f"Свернуто-{(today or date.today()).isoformat()}"
    used, n, name = {g for g, _ in groups}, 1, base
    while name in used:
        n += 1
        name = f"{base} ({n})"
    return name


def add(groups, name, files):
    """Положить файлы в группу name (нет такой — создать); из прежних групп они уходят."""
    files = [f for f in dict.fromkeys(files) if good_item(f)]
    out = [(g, [f for f in old if f not in files] + (files if g == name else [])) for g, old in groups]
    return out if any(g == name for g, _ in groups) else [(name, files)] + out


def take(groups, files):
    """Вернуть файлы из групп в общий список."""
    return [(g, [f for f in old if f not in files]) for g, old in groups]


def drop(groups, names):
    return [(g, files) for g, files in groups if g not in names]


def rename_group(groups, old, new):
    return [(new if g == old else g, files) for g, files in groups]


def rename_items(groups, moved):
    """Файлы переименовали: {старое имя: новое}. Занятое новым именем место в другой группе освобождается."""
    fresh = {moved[f] for _, files in groups for f in files if f in moved}
    return [(g, list(dict.fromkeys(moved[f] if f in moved else f for f in files if f in moved or f not in fresh)))
            for g, files in groups]


def group_of(groups, file):
    return next((g for g, files in groups if file in files), None)
