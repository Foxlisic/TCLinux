"""universal-ctags: точный разбор 100+ языков внешней программой. Нет её (или это старый
exuberant-ctags без JSON) -> None, и разбирают токены Pygments.

Запуск: список аргументов, без shell, --options=NONE (чужие ~/.ctags.d и ./.ctags не читаются),
таймаут, вывод ограничен. Дерево строится по полям scope (кто внутри кого) и end (где кончается).
"""
import json
import os
import re
import shutil
import subprocess
import threading

TIMEOUT = 10
OUT_LIMIT = 32 << 20
NAMES = ("ctags-universal", "universal-ctags", "ctags")

# вид у ctags (полное имя, --fields=+K) -> вид в «Структуре»; остальное (поля, переменные, порты…) — мимо
KINDS = {
    "class": "class", "interface": "interface", "trait": "trait", "enum": "enum", "struct": "struct",
    "union": "union", "namespace": "namespace", "module": "module", "package": "package", "program": "module",
    "function": "function", "func": "function", "method": "method", "getter": "method", "setter": "method",
    "generator": "function", "prototype": "prototype", "macro": "macro", "define": "constant",
    "constant": "constant", "typedef": "typedef", "task": "task", "instance": "instance",
    "covergroup": "class", "checker": "module", "modport": "interface", "property": None,
}
TYPES = {"class", "interface", "trait", "enum", "struct", "union"}
FORCE = {".asm": "Asm", ".nasm": "Asm", ".s": "Asm", ".inc": "PHP", ".phtml": "PHP", ".php5": "PHP", ".php7": "PHP", ".php8": "PHP", ".ino": "C++",
         ".mts": "TypeScript", ".cts": "TypeScript", ".vh": "Verilog", ".svh": "SystemVerilog"}
_SPLIT = re.compile(r"::|\.|\\|/")

_lock = threading.Lock()
_found = []                  # [путь или None] — ищем один раз


def find():
    """Путь к universal-ctags с JSON или None."""
    with _lock:
        if not _found:
            _found.append(_probe())
        return _found[0]


def reset():
    """Для тестов и после установки ctags: искать заново."""
    with _lock:
        _found.clear()


def _probe():
    for name in NAMES:
        exe = shutil.which(name)
        if not exe:
            continue
        try:
            ver = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=TIMEOUT).stdout
            if "Universal Ctags" not in ver:
                continue                          # exuberant-ctags: JSON не умеет
            feats = subprocess.run([exe, "--list-features"], capture_output=True, text=True,
                                   timeout=TIMEOUT).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        if re.search(r"^json\b", feats, re.M):
            return exe
    return None


def command(exe, path, lang=None):
    cmd = [exe, "--options=NONE", "--output-format=json", "--fields=+nKSe", "--sort=no", "--extras=-F",
           "-f", "-"]
    lang = lang or FORCE.get(os.path.splitext(path)[1].lower())
    if lang:
        cmd.append(f"--language-force={lang}")
    return cmd + ["--", path]


def run(path, lang=None):
    """Записи ctags для файла (список dict) или None — ctags нет / не справился."""
    exe = find()
    if not exe or not os.path.isfile(path):
        return None
    try:
        r = subprocess.run(command(exe, path, lang), capture_output=True, timeout=TIMEOUT,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode or len(r.stdout) > OUT_LIMIT:
        return None
    tags = []
    for line in r.stdout.decode("utf-8", "replace").splitlines():
        try:
            t = json.loads(line)
        except ValueError:
            continue
        if isinstance(t, dict) and t.get("_type") == "tag":
            tags.append(t)
    return tags


def parse(path, text=None, lang=None):
    tags = run(path, lang)
    if tags is None:
        return None
    tree = build(tags)
    return tree or None                           # пусто — пусть попробуют токены (язык не узнан и т.п.)


def build(tags):
    """Записи ctags -> дерево. Родитель: по scope (имя через :: . \\), иначе — по вложенности строк."""
    kept = []                                     # (символ, путь имён, конец)
    roots = []
    tags = sorted((t for t in tags if isinstance(t.get("line"), int)), key=lambda t: t["line"])
    for t in tags:
        kind = KINDS.get(str(t.get("kind", "")).lower())
        name = t.get("name")
        if not kind or not isinstance(name, str) or not name or name.startswith("__anon"):
            continue
        end = t.get("end") if isinstance(t.get("end"), int) else None
        sym = {"name": name, "kind": kind, "line": t["line"], "end": end,
               "detail": str(t.get("signature") or ""), "children": []}
        parent = _parent(kept, t)
        if parent is not None and parent[2] is not None and t["line"] > parent[2]:
            # определение вне тела (void A::m() {} после class A {…}) — наверх, с полным именем
            sym["name"] = f"{'::'.join(parent[1])}::{name}"
            if kind == "function":
                sym["kind"] = "method"
            parent = None
        if parent is not None:
            if kind == "function" and parent[0]["kind"] in TYPES:
                sym["kind"] = "method"
            parent[0]["children"].append(sym)
            path = parent[1] + _parts(name)
        else:
            roots.append(sym)
            path = _parts(name)
        kept.append((sym, path, end))
    return roots


def _parts(name):
    """«App\\Http», «ns::A», «a.b» -> компоненты: так же режется и scope."""
    return [x for x in _SPLIT.split(name) if x] or [name]


def _parent(kept, t):
    scope = t.get("scope")
    if isinstance(scope, str) and scope:
        want = [x for x in _SPLIT.split(scope) if x]
        # самый длинный известный префикс: scope мог указывать на то, что мы отбросили (поле, переменная)
        while want:
            for k in reversed(kept):
                if k[1][-len(want):] == want and k[0]["line"] <= t["line"]:
                    return k
            want = want[:-1]
        return None
    for k in reversed(kept):                     # без scope — кто охватывает строку
        if k[2] is not None and k[0]["line"] < t["line"] <= k[2]:
            return k
    return None
