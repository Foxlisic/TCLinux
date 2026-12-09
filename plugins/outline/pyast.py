"""Python — через ast из стандартной библиотеки: точно, со строками начала и конца.
Синтаксическая ошибка -> None (пусть разберут ctags или токены)."""
import ast
import warnings


def parse(text):
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")      # SyntaxWarning про «\d» в строках — не наше дело
            tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    return _body(tree.body, in_class=False)


def _body(nodes, in_class):
    out = []
    for n in nodes:
        if isinstance(n, ast.ClassDef):
            bases = [_src(b) for b in n.bases] + [f"{k.arg}={_src(k.value)}" if k.arg else f"**{_src(k.value)}"
                                                  for k in n.keywords]
            out.append({"name": n.name, "kind": "class", "line": _line(n), "end": n.end_lineno,
                        "detail": f"({', '.join(bases)})" if bases else "",
                        "children": _body(n.body, in_class=True)})
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            deco = {_src(d).split("(")[0].rsplit(".", 1)[-1] for d in n.decorator_list}
            if in_class and ({"property", "cached_property"} & deco or deco & {"setter", "getter", "deleter"}):
                kind = "property"
            else:
                kind = "method" if in_class else "function"
            prefix = "async " if isinstance(n, ast.AsyncFunctionDef) else ""
            out.append({"name": n.name, "kind": kind, "line": _line(n), "end": n.end_lineno,
                        "detail": prefix + _args(n.args),
                        # вложенные функции и классы — да; остальное тело (if/for/…) — нет
                        "children": _body([c for c in n.body if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef,
                                                                                    ast.ClassDef))], False)})
        elif isinstance(n, (ast.Assign, ast.AnnAssign)) and not in_class:
            targets = n.targets if isinstance(n, ast.Assign) else [n.target]
            for t in targets:
                if isinstance(t, ast.Name) and t.id.isupper() and len(t.id) > 1:
                    out.append({"name": t.id, "kind": "constant", "line": n.lineno, "children": []})
        elif isinstance(n, (ast.If, ast.Try)) and not in_class:
            # if TYPE_CHECKING / try: import… — определения внутри тоже на верхнем уровне
            inner = list(n.body) + list(getattr(n, "orelse", [])) + [x for h in getattr(n, "handlers", [])
                                                                       for x in h.body]
            out += [s for s in _body(inner, False) if s["kind"] in ("class", "function")]
    return out


def _line(n):
    """Строка «def»/«class», а не первого декоратора."""
    return n.lineno


def _src(node):
    try:
        return ast.unparse(node)
    except Exception:                            # noqa: BLE001
        return "…"


def _args(a):
    try:
        text = ast.unparse(a)
    except Exception:                            # noqa: BLE001
        return "(…)"
    return f"({text})" if len(text) < 160 else f"({text[:157]}…)"
