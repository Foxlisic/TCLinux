"""Запасной разбор, когда нет ctags (и для Python с синтаксической ошибкой): Pygments режет текст
на токены — комментарии и строки уже не мешают, — а вложенность считаем сами: по {} для PHP,
JS/TS и C/C++, по module…endmodule / task…endtask для Verilog, по отступам для Python.
Это эвристика: обычный код разбирается верно, хитрые макросы и шаблоны — как получится."""
import os
import re

try:
    from pygments.lexers import get_lexer_for_filename
    from pygments.token import Comment, Keyword, Name, Operator, Punctuation, String, Text
    from pygments.util import ClassNotFound
except ImportError:                              # без pygments — только Python по отступам
    get_lexer_for_filename = None

FAMILY = {
    ".php": "php", ".phtml": "php", ".php5": "php", ".php7": "php", ".php8": "php", ".inc": "php",
    ".js": "js", ".mjs": "js", ".cjs": "js", ".jsx": "js", ".ts": "js", ".mts": "js", ".cts": "js", ".tsx": "js",
    ".c": "c", ".h": "c", ".cc": "c", ".cpp": "c", ".cxx": "c", ".c++": "c", ".hh": "c", ".hpp": "c",
    ".hxx": "c", ".h++": "c", ".ino": "c", ".cu": "c", ".cuh": "c",
    ".v": "verilog", ".vh": "verilog", ".sv": "verilog", ".svh": "verilog",
    ".py": "py", ".pyw": "py", ".pyi": "py",
}
LEXER_NAME = {".ino": "x.cpp", ".cu": "x.cpp", ".cuh": "x.cpp", ".inc": "x.php", ".phtml": "x.php",
              ".mts": "x.ts", ".cts": "x.ts", ".h": "x.hpp", ".vh": "x.v", ".svh": "x.sv"}
TYPES = {"class", "interface", "trait", "enum", "struct", "union"}
CONTAINERS = TYPES | {"namespace"}


def parse(path, text):
    ext = os.path.splitext(path)[1].lower()
    fam = FAMILY.get(ext)
    if fam == "py":
        return python_indent(text)
    if fam is None or get_lexer_for_filename is None:
        return None
    toks = tokens(LEXER_NAME.get(ext, os.path.basename(path)), text, keep_preproc=fam == "c")
    if toks is None:
        return None
    if fam == "verilog":
        return Verilog(toks).run()
    return Braces(toks, fam).run()


# ------------------------------------------------------------------ токены
class Tok:
    __slots__ = ("cls", "v", "line")

    def __init__(self, cls, v, line):
        self.cls, self.v, self.line = cls, v, line

    def __repr__(self):
        return f"{self.cls}:{self.v}@{self.line}"


_PUNCT = re.compile(r"[{}()\[\];,]|[^{}()\[\];,\s]+")


def tokens(name, text, keep_preproc=False):
    """Значимые токены: kw / name / punct (скобки, ; и , — по одному) / op / pre. Строки — с 1.
    Склеиваем то, что лексер режет: «::», «=>», «->», A::B, ~A (по позиции: только вплотную)."""
    try:
        lexer = get_lexer_for_filename(name, stripnl=False, ensurenl=False, stripall=False)
    except ClassNotFound:
        return None
    raw, line, pos = [], 1, 0                    # (Tok, начало, конец)
    for ttype, value in lexer.get_tokens(text):
        start_line, start = line, pos
        line += value.count("\n")
        pos += len(value)
        if ttype in Comment.Preproc or ttype in Comment.PreprocFile:
            if keep_preproc:
                raw.append((Tok("pre", value, start_line), start, pos))
            continue
        if ttype in Comment or ttype in String or ttype in Text:
            continue
        if not value.strip():
            continue
        if ttype in Punctuation or ttype in Operator:
            cls = "punct" if ttype in Punctuation else "op"
            for m in _PUNCT.finditer(value):
                v = m.group(0)
                c = "punct" if v in "{}()[];," else cls
                raw.append((Tok(c, v, start_line + value[:m.start()].count("\n")), start + m.start(),
                            start + m.end()))
            continue
        lead = len(value) - len(value.lstrip())
        v = value.strip()
        cls = "kw" if ttype in Keyword else "name" if ttype in Name else "other"
        raw.append((Tok(cls, v, start_line + value[:lead].count("\n")), start + lead, start + lead + len(v)))
    ops = []                                     # 1) «:»+«:» -> «::», «=»+«>» -> «=>», «-»+«>» -> «->»
    for tk, a, b in raw:
        if ops and ops[-1][2] == a and ops[-1][0].cls in ("op", "punct") and tk.cls in ("op", "punct") \
                and ops[-1][0].v + tk.v in ("::", "=>", "->"):
            ops[-1] = (Tok("op", ops[-1][0].v + tk.v, ops[-1][0].line), ops[-1][1], b)
            continue
        ops.append((tk, a, b))
    out = []                                     # 2) A :: B -> «A::B», ~A -> «~A» (только вплотную)
    for tk, a, b in ops:
        if out and out[-1][2] == a:
            prev = out[-1][0]
            glue = (prev.cls == "name" and (tk.v == "::" or (prev.v.endswith("::") and (tk.cls == "name"
                                                                                       or tk.v == "~")))) \
                or (prev.v == "~" and tk.cls == "name") or (prev.cls == "name" and prev.v.endswith("~")
                                                            and tk.cls == "name")
            if glue:
                out[-1] = (Tok("name", prev.v + tk.v, prev.line), out[-1][1], b)
                continue
        out.append((tk, a, b))
    return [tk for tk, _a, _b in out]


def sym(name, kind, line, detail=""):
    return {"name": name, "kind": kind, "line": line, "end": None, "detail": detail, "children": []}


# ------------------------------------------------------------------ PHP, JS/TS, C/C++
class Frame:
    __slots__ = ("sym", "depth", "type", "line")

    def __init__(self, sym, depth, type_, line=0):
        self.sym, self.depth, self.type, self.line = sym, depth, type_, line


class Braces:
    MODIFIERS = {"public", "private", "protected", "static", "async", "get", "set", "readonly", "abstract",
                 "override", "declare", "export", "default", "final", "virtual", "inline", "constexpr",
                 "explicit", "extern", "friend", "*"}
    NOT_CALLS = {"if", "while", "for", "foreach", "switch", "catch", "return", "sizeof", "new", "delete",
                 "typeof", "case", "do", "else", "throw", "decltype", "alignof", "defined", "elseif", "match",
                 "using", "requires", "static_assert", "fn", "function", "with", "await", "yield"}

    def __init__(self, toks, fam):
        self.t, self.fam = toks, fam
        self.roots = []
        self.stack: list[Frame] = []
        self.depth = 0
        self.pending = None          # (символ или None, тип кадра: 'type'|'func'|'ns', «объявление можно»)
        self.ns = None               # PHP: namespace X; — дальше всё внутри него

    # где мы
    def in_func(self):
        return any(f.type == "func" for f in self.stack)

    def parent(self):
        for f in reversed(self.stack):
            if f.sym is not None:
                return f
        return None

    def add(self, s):
        p = self.parent()
        if p is not None:
            p.sym["children"].append(s)
        elif self.ns is not None:
            self.ns["children"].append(s)
        else:
            self.roots.append(s)

    def parent_kind(self):
        p = self.parent()
        return p.sym["kind"] if p else ""

    def at(self, i):
        return self.t[i] if 0 <= i < len(self.t) else Tok("eof", "", 0)

    def close_paren(self, i):
        """i — индекс «(», вернуть индекс парной «)» (или -1)."""
        d = 0
        for j in range(i, min(len(self.t), i + 4000)):
            v = self.t[j].v
            if self.t[j].cls == "punct":
                if v in "([":
                    d += 1
                elif v in ")]":
                    d -= 1
                    if d == 0:
                        return j
                elif v in "{;" and d <= 1 and v == ";" and self.fam != "c":
                    return -1
        return -1

    def body_after(self, j):
        """После «)» — до «{» (тело) или «;» (объявление). -> '{' | ';' | ''"""
        d = 0
        for k in range(j + 1, min(len(self.t), j + 400)):
            tk = self.t[k]
            if tk.cls == "punct":
                if tk.v == "(":
                    d += 1
                elif tk.v == ")":
                    d -= 1
                elif d == 0 and tk.v in "{;":
                    return tk.v
                elif d == 0 and tk.v == "}":
                    return ""
            elif tk.cls == "op" and tk.v == "=>" and self.fam == "js":
                nx = self.at(k + 1)
                return "{" if nx.v == "{" else ";"
        return ""

    def run(self):
        t, i = self.t, 0
        while i < len(t):
            tk = t[i]
            v = tk.v
            if tk.cls == "pre":
                m = re.match(r"#?\s*define\s+([A-Za-z_]\w*)", v)
                if m and not self.stack:
                    self.add(sym(m.group(1), "macro", tk.line))
                i += 1
                continue
            if tk.cls == "punct" and v == "{":
                self.depth += 1
                if self.pending:
                    s, typ, _decl = self.pending
                    self.pending = None
                    if s is not None and not s.get("_added"):
                        self.add(s)
                    if s is not None:
                        s.pop("_added", None)
                    self.stack.append(Frame(s, self.depth, typ, tk.line))
                else:
                    self.stack.append(Frame(None, self.depth, "block", tk.line))
                i += 1
                continue
            if tk.cls == "punct" and v == "}":
                if self.stack and self.stack[-1].depth == self.depth:
                    f = self.stack.pop()
                    if f.sym is not None:
                        f.sym["end"] = tk.line
                    elif f.type == "type" and self.fam == "c" and self.at(i + 1).cls == "name" \
                            and self.at(i + 2).v == ";" and not self.in_func():
                        s = sym(self.at(i + 1).v, "struct", f.line)    # typedef struct {…} Name;
                        s["end"] = tk.line
                        self.add(s)
                self.depth = max(0, self.depth - 1)
                self.pending = None
                i += 1
                continue
            if tk.cls == "punct" and v == ";":
                if self.pending:
                    s, typ, decl = self.pending
                    self.pending = None
                    if typ == "ns" and s is not None:          # PHP: namespace X;
                        self.roots.append(s)
                        self.ns = s
                    elif s is not None and decl and not s.get("_added"):
                        self.add(s)
                    if s is not None:
                        s.pop("_added", None)
                i += 1
                continue
            if self.in_func():
                i += 1
                continue
            i = self.detect(i)
        return self.roots

    def detect(self, i):
        tk, t = self.t[i], self.t
        v = tk.v
        prev = self.at(i - 1)
        nxt = self.at(i + 1)
        # --- классы, интерфейсы, пространства имён
        if v in CONTAINERS and tk.cls in ("kw", "name") and not (prev.v in ("<", ",") or prev.v == "enum"):
            if self.fam != "c" and v in ("struct", "union"):
                return i + 1
            if v == "enum" and nxt.v in ("class", "struct"):
                nxt = self.at(i + 2)
            if nxt.cls == "name" or (nxt.cls == "kw" and self.fam == "php" and v == "namespace"):
                kind = v if v != "namespace" else "namespace"
                s = sym(nxt.v, kind, tk.line)
                k = i + 2
                # до «{» или «;»; «(» или «=» — это не определение (struct S f(…), const A = class…)
                while k < len(t) and t[k].v not in ("{", ";") and k < i + 200:
                    if t[k].v == "(" and self.fam == "c" or (t[k].v == "=" and t[k].cls != "punct"):
                        return i + 2              # struct S f(…) / struct S x = … — разберём дальше как обычно
                    k += 1
                if k < len(t) and t[k].v == ";" and v == "namespace":
                    self.pending = (s, "ns", False)
                elif k < len(t) and t[k].v == "{":
                    self.pending = (s, "type" if v != "namespace" else "space", False)
                return k
            if nxt.v == "{":                                   # анонимный struct {…} / class {…}
                self.pending = (None, "type", False)
                return i + 1
            return i + 1
        # --- PHP / JS: function name(…)
        if v == "function" and self.fam in ("php", "js"):
            k = i + 2 if nxt.v in ("*", "&") else i + 1       # function* gen() / PHP function &ref()
            if self.at(k).cls in ("name", "kw") and self.at(k).v != "(":
                name_tok = self.at(k)
                pk = self.parent_kind()
                kind = "method" if pk in TYPES else "function"
                s = sym(name_tok.v, kind, tk.line)
                j = self.close_paren(k + 1) if self.at(k + 1).v == "(" else -1
                if j > 0:
                    s["detail"] = self.signature(k + 1, j)
                self.pending = (s, "func", pk in TYPES)        # «;» — абстрактный / в интерфейсе
                return k + 1
            # анонимная: x = function (…) {…} / x: function — имя слева
            name = prev.v if prev.v in ("=", ":") and self.at(i - 2).cls == "name" else None
            s = sym(self.at(i - 2).v, "function", tk.line) if name else None
            self.pending = (s, "func", False)
            return i + 1
        # --- JS/TS: методы в теле класса, const f = (…) => …
        if self.fam == "js":
            r = self.js(i)
            if r:
                return r
        # --- C/C++: тип имя(…) {…} / ;
        if self.fam == "c" and tk.cls == "name" and nxt.v == "(":
            return self.c_func(i)
        return i + 1

    def js(self, i):
        tk, prev, nxt = self.t[i], self.at(i - 1), self.at(i + 1)
        top = self.stack[-1] if self.stack else None
        in_type = top is not None and top.sym is not None and top.sym["kind"] in TYPES and top.depth == self.depth
        if in_type and (tk.cls == "name" or tk.v == "constructor") and tk.v not in self.MODIFIERS:
            k = i + 1
            if nxt.v == "<":                                   # m<T>(…)
                while k < len(self.t) and self.t[k].v != ">":
                    k += 1
                k += 1
            if self.at(k).v == "?":
                k += 1
            if self.at(k).v == "(":
                j = self.close_paren(k)
                if j < 0:
                    return 0
                end = self.body_after(j)
                s = sym(tk.v, "method", tk.line, self.signature(k, j))
                if end == "{":
                    self.pending = (s, "func", False)
                    return j + 1
                self.add(s)                                    # интерфейс / abstract: m(): void;
                return j + 1
            if self.at(k).v == "=" and self.arrow_ahead(k + 1):
                s = sym(tk.v, "method", tk.line)
                self.add(s)
                s["_added"] = True
                self.pending = (s, "func", True)
                return k + 1
            return 0
        if tk.v in ("const", "let", "var") and nxt.cls == "name" and self.at(i + 2).v == "=":
            k = i + 3
            if self.at(k).v == "async":
                k += 1
            if self.at(k).v == "function" or self.arrow_ahead(k):
                s = sym(nxt.v, "function", nxt.line)
                self.add(s)
                s["_added"] = True
                self.pending = (s, "func", True)
                return k + 1 if self.at(k).v == "function" else k
        return 0

    def arrow_ahead(self, k):
        """(…) => / x => — функция-стрелка."""
        if self.at(k).v == "async":
            k += 1
        if self.at(k).cls == "name" and self.at(k + 1).v == "=>":
            return True
        if self.at(k).v == "(":
            j = self.close_paren(k)
            if j < 0:
                return False
            n = j + 1
            if self.at(n).v == ":":                            # (…): Type =>
                while n < len(self.t) and self.t[n].v not in ("=>", ";", "{") and n < j + 40:
                    n += 1
            return self.at(n).v == "=>"
        return False

    TYPEISH = {"*", "&", "&&", ">", "~", "::"}

    def c_func(self, i):
        tk, prev = self.t[i], self.at(i - 1)
        name = tk.v
        if name in self.NOT_CALLS or prev.v in (".", "->", "=", ",", "(", "!", "return", "new", "+", "-", "|",
                                                  "&&", "||", "?", ":") and not self.class_ctor(name, prev):
            return i + 1
        pk = self.parent_kind()
        typeish = prev.cls == "kw" or prev.cls == "name" or prev.v in self.TYPEISH or "::" in name \
            or self.class_ctor(name, prev)
        if not typeish:
            return i + 1
        j = self.close_paren(i + 1)
        if j < 0:
            return i + 1
        end = self.body_after(j)
        kind = "method" if pk in TYPES or "::" in name else "function"
        s = sym(name, kind, tk.line, self.signature(i + 1, j))
        if end == "{":
            self.pending = (s, "func", False)
        elif end == ";":
            if pk in TYPES:
                self.add(s)                                    # объявление метода в классе
            elif not self.stack or self.parent_kind() == "namespace" or all(f.type != "type" for f in self.stack):
                s["kind"] = "prototype"
                self.add(s)
        return j + 1

    def class_ctor(self, name, prev):
        p = self.parent()
        return bool(p and p.sym["kind"] in TYPES and name.lstrip("~") == p.sym["name"]) and prev.v in (
            ":", ";", "{", "}", "~", "explicit", "inline", "virtual", "constexpr")

    def signature(self, a, b):
        parts = []
        for tk in self.t[a:b + 1]:
            if tk.v in (",",):
                parts.append(", ")
            elif tk.v == ":" or tk.v == "?":
                parts.append(tk.v + " ")
            elif tk.v in ("(", ")", "[", "]", ".", "::", "$") or (parts and parts[-1].endswith(("(", "[", "$"))):
                parts.append(tk.v)
            else:
                parts.append((" " if parts and not parts[-1].endswith((" ", "(")) else "") + tk.v)
        text = "".join(parts)
        return text if len(text) < 160 else text[:157] + "…)"


# ------------------------------------------------------------------ Verilog / SystemVerilog
class Verilog:
    OPEN = {"module": "endmodule", "macromodule": "endmodule", "interface": "endinterface",
            "program": "endprogram", "package": "endpackage", "class": "endclass", "checker": "endchecker"}
    KIND = {"module": "module", "macromodule": "module", "interface": "interface", "program": "module",
            "package": "package", "class": "class", "checker": "module"}
    SKIP = {"automatic", "static", "virtual", "pure", "extern", "local", "protected", "signed", "unsigned",
            "void", "int", "bit", "logic", "reg", "integer", "real", "string", "byte", "shortint", "longint",
            "new"}

    def __init__(self, toks):
        self.t = toks
        self.roots, self.stack = [], []          # stack: (символ, закрывающее слово)
        self.blocks = 0                          # begin…end / fork…join: внутри — не экземпляры

    def at(self, i):
        return self.t[i] if 0 <= i < len(self.t) else Tok("eof", "", 0)

    def add(self, s):
        (self.stack[-1][0]["children"] if self.stack else self.roots).append(s)

    def run(self):
        t, i = self.t, 0
        stmt = True                               # начало «оператора»: можно ждать экземпляр
        while i < len(t):
            tk = t[i]
            v = tk.v
            low = v.lower() if tk.cls == "kw" else v
            if tk.cls == "kw" and low in self.OPEN and not (low == "interface" and self.at(i + 1).v == "class"):
                k = i + 1
                while self.at(k).cls == "kw" and self.at(k).v in self.SKIP:
                    k += 1
                name = self.at(k)
                if name.cls == "name":
                    s = sym(name.v, self.KIND[low], tk.line)
                    self.add(s)
                    self.stack.append((s, self.OPEN[low]))
                    i = self.skip_header(k + 1)
                    stmt = True
                    continue
            if tk.cls == "kw" and low in ("task", "function"):
                ext = self.at(i - 1).v in ("extern", "pure") or self.at(i - 2).v in ("extern", "pure")
                k, name, n = i + 1, None, None
                while k < len(t) and t[k].v not in (";", "(") and k < i + 60:
                    if t[k].cls == "name" or (t[k].v == "new" and self.at(k + 1).v in ("(", ";")):
                        name, n = t[k].v, t[k]                 # SV: function new(…) — конструктор
                    k += 1
                if name:
                    parent_kind = self.stack[-1][0]["kind"] if self.stack else ""
                    kind = "task" if low == "task" else ("method" if parent_kind == "class" else "function")
                    s = sym(name, kind, tk.line)
                    self.add(s)
                    if not ext:
                        self.stack.append((s, "end" + low))
                i = k
                stmt = False
                continue
            if tk.cls == "kw" and self.stack and low == self.stack[-1][1]:
                s, _ = self.stack.pop()
                s["end"] = tk.line
                if self.at(i + 1).v == ":":                   # endmodule : name
                    i += 2
                i += 1
                stmt = True
                continue
            if v == ";":
                stmt = True
                i += 1
                continue
            if tk.cls == "kw" and low in ("begin", "fork"):
                self.blocks += 1
            elif tk.cls == "kw" and low in ("end", "join", "join_any", "join_none"):
                self.blocks = max(0, self.blocks - 1)
            if stmt and tk.cls == "name" and not self.blocks and not v.startswith(("$", "`")) and self.stack \
                    and self.stack[-1][0]["kind"] in ("module", "interface"):
                inst = self.instance(i)
                if inst:
                    s, i = inst
                    self.add(s)
                    stmt = False
                    continue
            if tk.cls == "kw" and low in ("begin", "end", "generate", "endgenerate", "else"):
                stmt = True
            elif v not in (":",):
                stmt = False
            i += 1
        return self.roots

    def skip_header(self, k):
        """module name #(…) (…); — до «;» заголовка."""
        d = 0
        while k < len(self.t):
            v = self.t[k].v
            if v == "(":
                d += 1
            elif v == ")":
                d -= 1
            elif v == ";" and d <= 0:
                return k + 1
            k += 1
        return k

    def instance(self, i):
        """тип [#(…)] имя (…); -> (символ, индекс после «(»)"""
        typ = self.t[i]
        k = i + 1
        if self.at(k).v == "#":
            if self.at(k + 1).v != "(":
                return None
            d, k = 0, k + 1
            while k < len(self.t):
                if self.t[k].v == "(":
                    d += 1
                elif self.t[k].v == ")":
                    d -= 1
                    if d == 0:
                        break
                k += 1
            k += 1
        name = self.at(k)
        if name.cls == "name" and not name.v.startswith("$") and self.at(k + 1).v in ("(", "["):
            return sym(name.v, "instance", typ.line, typ.v), k + 1
        return None


# ------------------------------------------------------------------ Python с ошибкой: по отступам
_PY = re.compile(r"^([ \t]*)(async[ \t]+)?(def|class)[ \t]+([A-Za-z_]\w*)")


def python_indent(text):
    roots, stack = [], []                         # (отступ, символ)
    for n, line in enumerate(text.split("\n"), 1):
        m = _PY.match(line)
        if not m:
            continue
        ind = len(m.group(1).expandtabs(8))
        while stack and stack[-1][0] >= ind:
            stack.pop()
        parent = stack[-1][1] if stack else None
        kind = "class" if m.group(3) == "class" else ("method" if parent and parent["kind"] == "class"
                                                      else "function")
        s = sym(m.group(4), kind, n)
        (parent["children"] if parent else roots).append(s)
        stack.append((ind, s))
    return roots
