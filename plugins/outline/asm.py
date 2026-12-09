"""Ассемблер: NASM/YASM (.asm .nasm .inc), GNU as (.s .S), немного MASM (PROC/ENDP).

Дерево одинаковое, откуда бы ни пришли символы (ctags или свой разбор по строкам):
    секция (section .text)
      глобальная метка  start:            — «функция», если .type start, @function или PROC
        локальная метка .loop:            — NASM: .x принадлежит последней глобальной
      макрос (%macro / .macro), константа (equ, %define, .equ), структура (struc … endstruc)
Метки компилятора .L123 и числовые 1: — шум, не показываем."""
import re

_NASM_COMMENT = ";"
_LABEL = re.compile(r"^\s*([A-Za-z_.$?@][\w.$?@#~]*)\s*:(?!:)")
_NASM_SECTION = re.compile(r"^\s*(?:\[\s*)?(?:section|segment)\s+([^\s\]]+)", re.I)
_GAS_SECTION = re.compile(r"^\s*\.section\s+([^\s,]+)|^\s*\.(text|data|bss|rodata)\b")
_NASM_MACRO = re.compile(r"^\s*%i?macro\s+([\w.$?@]+)", re.I)
_NASM_ENDMACRO = re.compile(r"^\s*%endmacro\b", re.I)
_GAS_MACRO = re.compile(r"^\s*\.macro\s+([\w.$]+)")
_GAS_ENDMACRO = re.compile(r"^\s*\.endm\b")
_NASM_DEFINE = re.compile(r"^\s*%(?:i?x?define|i?assign)\s+([\w.$?@]+)", re.I)
_EQU = re.compile(r"^\s*([A-Za-z_][\w.$?@]*)\s*:?\s+equ\b", re.I)
_GAS_EQU = re.compile(r"^\s*\.(?:equ|set|equiv|eqv)\s+([\w.$]+)\s*,")
_STRUC = re.compile(r"^\s*struc\s+([\w.$?@]+)", re.I)
_ENDSTRUC = re.compile(r"^\s*endstruc\b", re.I)
_MASM_PROC = re.compile(r"^\s*([A-Za-z_][\w$?@]*)\s+proc\b", re.I)
_MASM_ENDP = re.compile(r"^\s*([A-Za-z_][\w$?@]*)\s+endp\b", re.I)
_GAS_TYPE = re.compile(r"^\s*\.type\s+([\w.$]+)\s*,\s*[@%#]?function", re.I)
_GLOBAL = re.compile(r"^\s*(?:global|\.globl|\.global|public)\s+([\w.$?@, \t]+)", re.I)


def _strip(line, gas):
    """Отрезать комментарий (с учётом кавычек)."""
    q = None
    for i, ch in enumerate(line):
        if q:
            if ch == q:
                q = None
            continue
        if ch in "\"'`":
            q = ch
        elif not gas and ch == ";":
            return line[:i]
        elif gas and (line.startswith("//", i) or (ch == "#" and (i == 0 or line[:i].strip() == "")) or ch == "@"
                      and (i + 1 == len(line) or line[i + 1] in " \t")):
            return line[:i]
    return line


def scan(text, gas=False):
    """Свой разбор по строкам -> плоский список (kind, name, line)."""
    text = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), text, flags=re.S) if gas else text
    flat, in_macro, in_struc, funcs = [], False, None, set()
    for n, raw in enumerate(text.split("\n"), 1):
        line = _strip(raw, gas)
        if not line.strip():
            continue
        m = (_GAS_MACRO if gas else _NASM_MACRO).match(line)
        if m:
            flat.append(("macro", m.group(1), n))
            in_macro = True
            continue
        if (_GAS_ENDMACRO if gas else _NASM_ENDMACRO).match(line):
            in_macro = False
            continue
        if in_macro:
            continue                              # метки внутри макроса — макро-локальные
        m = _GAS_SECTION.match(line) if gas else _NASM_SECTION.match(line)
        if m:
            flat.append(("section", m.group(1) or "." + m.group(2), n))
            continue
        m = _GAS_TYPE.match(line) if gas else None
        if m:
            funcs.add(m.group(1))
            continue
        if _GLOBAL.match(line):
            continue
        if not gas:
            m = _STRUC.match(line)
            if m:
                in_struc = ("struct", m.group(1), n, [])
                flat.append(in_struc)
                continue
            if _ENDSTRUC.match(line):
                in_struc = None
                continue
            m = _NASM_DEFINE.match(line)
            if m:
                flat.append(("constant", m.group(1), n))
                continue
            m = _MASM_PROC.match(line)
            if m:
                funcs.add(m.group(1))
                flat.append(("label", m.group(1), n))
                continue
            if _MASM_ENDP.match(line):
                continue
        m = (_GAS_EQU if gas else _EQU).match(line)
        if m:
            flat.append(("constant", m.group(1), n))
            continue
        m = _LABEL.match(line)
        if m:
            name = m.group(1)
            if in_struc is not None:
                in_struc[3].append((name, n))    # поле структуры (.x: resb 1)
                continue
            flat.append(("label", name, n))
    return flat, funcs


def noise(name):
    return name.startswith((".L", "..@", "%%", "L.")) or name[:1].isdigit()


def tree(flat, funcs=()):
    """Плоский список -> дерево: секции > глобальные метки > локальные (.x)."""
    roots, section, glob = [], None, None

    def node(kind, name, line):
        return {"name": name, "kind": kind, "line": line, "end": None, "detail": "", "children": []}

    def put(sym):
        (section["children"] if section else roots).append(sym)

    for item in flat:
        kind, name, line = item[0], item[1], item[2]
        if noise(name):
            continue
        if kind == "section":
            section, glob = node("namespace", name, line), None
            section["detail"] = "секция"
            roots.append(section)
        elif kind == "label":
            if name.startswith(".") and not name.startswith(".."):
                s = node("label", name, line)
                (glob["children"] if glob else (section["children"] if section else roots)).append(s)
            else:
                glob = node("function" if name in funcs else "label", name, line)
                put(glob)
        elif kind == "struct":
            s = node("struct", name, line)
            s["children"] = [node("property", f, ln) for f, ln in (item[3] if len(item) > 3 else [])]
            put(s)
        else:
            put(node(kind, name, line))
    return roots


def from_ctags(tags):
    """Записи ctags (Asm) -> плоский список для tree()."""
    kinds = {"label": "label", "section": "section", "macro": "macro", "define": "constant",
             "type": "struct", "constant": "constant"}
    flat = []
    for t in sorted((t for t in tags if isinstance(t.get("line"), int)), key=lambda t: t["line"]):
        k = kinds.get(str(t.get("kind", "")).lower())
        if k and isinstance(t.get("name"), str) and t["name"]:
            flat.append((k, t["name"], t["line"]))
    return flat


def is_php(text):
    head = text[:4096].lstrip()
    return head.startswith("<?") or "<?php" in head
