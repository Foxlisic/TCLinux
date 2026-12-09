"""Структура файла для просмотрщика (дерево символов справа): общий формат, проверка того, что
вернул плагин, заголовки Markdown и поиск «в каком символе я сейчас». Без Qt.

Символ — dict:
    name     — имя ("Foo", "bar", "## Установка")
    kind     — вид (KINDS; незнакомый показывается как "other")
    line     — строка начала, с 1
    end      — строка конца (необязательно; без него конец — начало следующего соседа)
    detail   — подпись в подсказке ("(self, a, b=1)", "extends Bar")
    children — вложенные символы
"""
import re

KINDS = (
    "namespace", "module", "package", "class", "interface", "trait", "enum", "struct", "union",
    "function", "method", "prototype", "property", "constant", "macro", "typedef", "variable",
    "task", "instance", "label", "heading", "other",
)
LIMIT = 20000                 # символов на файл — дальше не показываем (минифицированный js и т.п.)
DEPTH = 32
NAME_MAX = 200


def clean(items, max_line=None):
    """Что вернул плагин -> проверенное дерево (dict с нужными полями, отсортировано по строке).
    Мусор (не dict, без имени, строка не число) молча выкидывается: плагин не уронит просмотрщик."""
    count = [0]

    def one(x, depth):
        if not isinstance(x, dict) or count[0] >= LIMIT:
            return None
        name = x.get("name")
        line = x.get("line")
        if not isinstance(name, str) or not name.strip() or isinstance(line, bool) or not isinstance(line, int):
            return None
        if line < 1 or (max_line and line > max_line):
            return None
        count[0] += 1
        kind = x.get("kind") if x.get("kind") in KINDS else "other"
        end = x.get("end")
        end = end if isinstance(end, int) and not isinstance(end, bool) and end >= line else None
        detail = x.get("detail") if isinstance(x.get("detail"), str) else ""
        kids = []
        if depth < DEPTH and isinstance(x.get("children"), (list, tuple)):
            kids = [c for c in (one(c, depth + 1) for c in x["children"]) if c]
            kids.sort(key=lambda s: s["line"])
        return {"name": " ".join(name.split())[:NAME_MAX], "kind": kind, "line": line, "end": end,
                "detail": " ".join(detail.split())[:NAME_MAX], "children": kids}

    if not isinstance(items, (list, tuple)):
        return []
    out = [s for s in (one(x, 0) for x in items) if s]
    out.sort(key=lambda s: s["line"])
    return out


def count(tree) -> int:
    return sum(1 + count(s["children"]) for s in tree)


def nest(flat):
    """[(уровень, символ)] по порядку -> дерево: символ уровня N — внутрь последнего с уровнем < N."""
    root, stack = [], []                  # stack: (уровень, символ)
    for level, sym in flat:
        sym.setdefault("children", [])
        sym.setdefault("end", None)
        sym.setdefault("detail", "")
        while stack and stack[-1][0] >= level:
            stack.pop()
        (stack[-1][1]["children"] if stack else root).append(sym)
        stack.append((level, sym))
    return root


_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_ATX = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*#*[ \t]*$")
_SETEXT = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")


def md_outline(text: str):
    """Заголовки Markdown по строкам (для вида «текст»/«код» у .md): # … ###### и подчёркнутые ===/---.
    Внутри ``` и ~~~ — не заголовки."""
    flat, fence = [], None
    lines = text.split("\n")
    for i, line in enumerate(lines):
        m = _FENCE.match(line)
        if m:
            mark = m.group(1)
            if fence is None:
                fence = mark
            elif mark[0] == fence[0] and len(mark) >= len(fence) and not line.strip()[len(mark):].strip():
                fence = None
            continue
        if fence is not None:
            continue
        m = _ATX.match(line)
        if m and (m.group(2) or "").strip():
            flat.append((len(m.group(1)), {"name": m.group(2).strip(), "kind": "heading", "line": i + 1}))
            continue
        if i > 0 and _SETEXT.match(line) and lines[i - 1].strip() and not _FENCE.match(lines[i - 1]) \
                and not _ATX.match(lines[i - 1]) and not lines[i - 1].startswith(("    ", "\t", ">", "-", "*", "|")):
            prev = flat[-1] if flat else None
            if prev and prev[1]["line"] == i:      # строка уже заголовок (бывает при «---» после «# x»)
                continue
            flat.append((1 if line.strip()[0] == "=" else 2,
                         {"name": lines[i - 1].strip(), "kind": "heading", "line": i}))
    return nest(flat)


def path_at(tree, line: int):
    """Цепочка символов, внутри которых строка line: [класс, метод]. Конец символа — end или
    начало следующего соседа (последний — до конца родителя)."""
    chain, level, limit = [], tree, None
    while level:
        hit = None
        for i, s in enumerate(level):
            if s["line"] > line:
                break
            end = s.get("end") or ((level[i + 1]["line"] - 1) if i + 1 < len(level) else limit)
            if end is None or line <= end:
                hit = (s, end)
        if hit is None:
            break
        chain.append(hit[0])
        level, limit = hit[0]["children"], hit[1]
    return chain


def flatten(tree):
    for s in tree:
        yield s
        yield from flatten(s["children"])
