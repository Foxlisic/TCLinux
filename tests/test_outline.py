"""«Структура» в просмотрщике F3: ядро (проверка дерева от плагина, заголовки md, «где я»),
плагин «Структура кода» (ast / ctags / токены Pygments: Python, PHP, JS/TS, C/C++, Verilog),
панель в окне: F8, переход к строке, подсветка текущего символа, фильтр, markdown."""
import json, os, shutil, stat, sys, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

import importlib.util
import outline as oc                          # ядро
import plugin_api

# плагин — как его грузит программа: пакет tclinux_plugin_outline
folder = os.path.join(ROOT, "plugins", "outline")
spec = importlib.util.spec_from_file_location("tclinux_plugin_outline", os.path.join(folder, "__init__.py"),
                                              submodule_search_locations=[folder])
pkg = importlib.util.module_from_spec(spec)
sys.modules["tclinux_plugin_outline"] = pkg
spec.loader.exec_module(pkg)
scan, pyast, ctags = pkg.scan, pkg.pyast, pkg.ctags

tmp = tempfile.mkdtemp()


def names(tree, depth=0):
    out = []
    for s in tree:
        out.append("  " * depth + f"{s['kind']} {s['name']}")
        out += names(s["children"], depth + 1)
    return out


try:
    # ---------- ядро: проверка того, что вернул плагин ----------
    assert tuple(oc.KINDS) == tuple(plugin_api.OUTLINE_KINDS)
    assert "F8" in plugin_api.VIEWER_KEYS
    junk = [1, None, {"name": "", "line": 1}, {"name": "x", "line": "3"}, {"name": "y", "line": True},
            {"name": "b", "line": 9, "kind": "weird", "children": [{"name": "c", "line": 10, "end": 5}]},
            {"name": "  a\n b ", "line": 2, "kind": "class", "end": 4, "detail": 7},
            {"name": "far", "line": 999}]
    t = oc.clean(junk, max_line=100)
    assert [(s["name"], s["kind"]) for s in t] == [("a b", "class"), ("b", "other")], t
    assert t[1]["children"][0]["end"] is None and t[0]["detail"] == ""
    assert oc.clean("nope") == [] and oc.count(t) == 3

    md = ("# Заголовок\n\nтекст\n\n```bash\n# не заголовок\n```\n## Раздел A\n### Под\nВторой\n======\n"
          "~~~\n## тоже нет\n~~~\n## Раздел B ##\n#без пробела\n")
    m = oc.md_outline(md)
    assert names(m) == ["heading Заголовок", "  heading Раздел A", "    heading Под", "heading Второй",
                        "  heading Раздел B"], names(m)
    assert [s["line"] for s in oc.flatten(m)] == [1, 8, 9, 10, 15]
    tree = [{"name": "A", "kind": "class", "line": 1, "end": 10, "children": [
        {"name": "m1", "kind": "method", "line": 2, "end": None, "children": []},
        {"name": "m2", "kind": "method", "line": 5, "end": None, "children": []}]},
        {"name": "f", "kind": "function", "line": 12, "end": None, "children": []}]
    assert [s["name"] for s in oc.path_at(tree, 3)] == ["A", "m1"]
    assert [s["name"] for s in oc.path_at(tree, 7)] == ["A", "m2"]
    assert [s["name"] for s in oc.path_at(tree, 11)] == []          # после конца класса, до f
    assert [s["name"] for s in oc.path_at(tree, 50)] == ["f"]
    print("outline core ok")

    # ---------- Python: ast ----------
    py = '''import typing
MAX_SIZE = 10
lower = 1
if typing.TYPE_CHECKING:
    class Hidden: pass

class Foo(Base, metaclass=Meta):
    """doc"""
    X = 1

    @property
    def size(self):
        return 1

    async def run(self, a, *args, b=2, **kw):
        def inner():
            pass
        return inner

    class Nested:
        def deep(self): pass

@decorator
def top(x: int) -> str:
    return str(x)
'''
    t = pyast.parse(py)
    assert names(t) == ["constant MAX_SIZE", "class Hidden", "class Foo", "  property size", "  method run",
                        "    function inner", "  class Nested", "    method deep", "function top"], names(t)
    foo = t[2]
    assert foo["line"] == 7 and foo["end"] == 21 and foo["detail"] == "(Base, metaclass=Meta)"
    run = foo["children"][1]
    assert run["detail"].startswith("async (self, a, *args, b=2, **kw)") and run["line"] == 15
    assert t[-1]["line"] == 24                                     # строка def, не декоратора
    assert pyast.parse("def broken(:\n") is None

    # ---------- токены Pygments ----------
    php = '''<?php
namespace App\\Http;

/** class Fake { } */
class Foo extends Bar implements I {
    const X = 1;
    private $s = "function nope() {}";
    public function baz($a, int $b = 2): string {
        $f = function($x) use ($a) { return $x; };
        if ($a) { function_in_if(); }
        return fn($x) => $x;
    }
    abstract protected function q();
}
interface I { function m(); }
trait T { function t() {} }
function top() {}
enum E: string { case A = 'a'; public function label(): string { return 'x'; } }
'''
    t = scan.parse("a.php", php)
    assert names(t) == ["namespace App\\Http", "  class Foo", "    method baz", "    method q", "  interface I",
                        "    method m", "  trait T", "    method t", "  function top", "  enum E",
                        "    method label"], names(t)
    assert t[0]["children"][0]["end"] == 14 and "$b = 2" in t[0]["children"][0]["children"][0]["detail"]

    ts = '''interface Shape { area(): number; name?: string }
export class Circle implements Shape {
  private r: number;
  constructor(r: number) { this.r = r; }
  area(): number { return Math.PI * this.r ** 2; }
  static unit<T>(x: T): Circle { return new Circle(1); }
  handler = (e: Event) => { console.log(e); };
  get radius() { return this.r; }
}
export function make(n: number): Circle { const inner = () => 1; return new Circle(n); }
const arrow = (x: number): number => x * 2;
let fn2 = async function () {};
const obj = { m() { return 1; } };
(function () { function hidden() {} })();
'''
    t = scan.parse("a.ts", ts)
    assert names(t) == ["interface Shape", "  method area", "class Circle", "  method constructor", "  method area",
                        "  method unit", "  method handler", "  method radius", "function make", "function arrow",
                        "function fn2"], names(t)
    js = "class A extends B {\n  #priv() {}\n  static async *gen() {}\n}\nfunction* g() {}\nmodule.exports = { a };\n"
    assert names(scan.parse("a.js", js))[:1] == ["class A"]
    assert "function g" in names(scan.parse("a.js", js))

    cpp = '''#include <vector>
#define MAX 10
namespace ns {
template <class T>
class A : public B<T> {
public:
    A();
    ~A();
    void m(int x);
    int g() const { return 1; }
    struct Inner { int y; };
};
A::A() : y(1) {}
void A::m(int x) { if (x) { call(x); } }
struct S { int x; };
}
static int helper(const char *s);
int main(int c, char **v) { return helper(v[0]); }
typedef struct { int a; } Anon;
MODULE_THING(foo);
extern "C" { void c_api(void); }
'''
    t = scan.parse("a.cpp", cpp)
    assert names(t) == ["macro MAX", "namespace ns", "  class A", "    method A", "    method ~A", "    method m",
                        "    method g", "    struct Inner", "  method A::A", "  method A::m", "  struct S",
                        "prototype helper", "function main", "struct Anon", "prototype c_api"], names(t)
    c = "struct point { int x, y; };\nstruct point make(int x) { struct point p = {x, 0}; return p; }\n" \
        "static void (*cb)(int);\nint arr[] = {1, 2};\n"
    assert names(scan.parse("a.c", c)) == ["struct point", "function make"], names(scan.parse("a.c", c))

    v = '''module top #(parameter W=8) (input clk, output [W-1:0] q);
  wire a;
  sub u1 (.clk(clk));
  sub #(.W(4)) u2 (.clk(clk));
  task t; begin end endtask
  function [7:0] f; input x; f = x; endfunction
  always @(posedge clk) begin : blk
    $display("x");
    other_t not_inst;
  end
endmodule : top

module sub (input clk);
endmodule
'''
    t = scan.parse("a.v", v)
    assert names(t) == ["module top", "  instance u1", "  instance u2", "  task t", "  function f", "module sub"], \
        names(t)
    assert t[0]["end"] == 11 and t[0]["children"][0]["detail"] == "sub"
    sv = "package p; class C; function new(); endfunction task run(); endtask endclass endpackage\n" \
         "interface bus_if; modport m(input a); endinterface\n"
    assert names(scan.parse("a.sv", sv))[:4] == ["package p", "  class C", "    method new", "    task run"], \
        names(scan.parse("a.sv", sv))
    assert names(scan.parse("b.py", "class A:\n    def m(self):\n  oops(\ndef f():\n")) == [
        "class A", "  method m", "function f"]
    assert scan.parse("x.unknown", "x") is None
    print("outline scan ok")

    # ---------- ассемблер: NASM и GNU as ----------
    nasm = """; загрузчик
%define STACK 0x7C00
SECTORS equ 4
%macro PRINT 1
  .inner:
  mov si, %1
%endmacro
struc point
  .x: resw 1
  .y: resw 1
endstruc

section .text
global start
start:
    mov ax, STACK    ; fake: в комментарии
.loop:
    jmp .loop
.done: ret
print_str:
.next: lodsb
    db "a;b:", 0
section .data
msg: db "hi", 0
..@internal:
draw PROC
draw ENDP
"""
    t = pkg.symbols("boot.asm", nasm)
    assert names(t) == ["constant STACK", "constant SECTORS", "macro PRINT", "struct point", "  property .x",
                        "  property .y", "namespace .text", "  label start", "    label .loop", "    label .done",
                        "  label print_str", "    label .next", "namespace .data", "  label msg",
                        "  function draw"], names(t)
    assert t[3]["children"][1]["line"] == 10
    gas = """\t.text
\t.globl\tmain
\t.type\tmain, @function
main:
.LFB0:
\tpushq\t%rbp     # comment fake:
\tcall\thelper
helper:
1:\tjmp 1b
\t.section .rodata
.LC0:
\t.string "x: y"
\t.macro SAVE reg
\tpush \\reg
\t.endm
\t.equ BUFSZ, 64
/* other:
 */
"""
    t = pkg.symbols("f.S", gas)
    assert names(t) == ["namespace .text", "  function main", "  label helper", "namespace .rodata",
                        "  macro SAVE", "  constant BUFSZ"], names(t)
    # .inc: <?php — PHP, иначе NASM (и подсветка тоже)
    assert names(pkg.symbols("x.inc", "<?php\nfunction f() {}\n")) == ["function f"]
    assert names(pkg.symbols("x.inc", "lbl:\n  ret\n")) == ["label lbl"]
    import syntax
    assert syntax.lexer_for("x.inc", "<?php x").name == "PHP" and syntax.lexer_for("x.inc", "mov ax, 1").name == "NASM"
    # из ctags (Asm): то же дерево
    ct = [{"_type": "tag", "name": ".text", "line": 1, "kind": "section"},
          {"_type": "tag", "name": "start", "line": 2, "kind": "label"},
          {"_type": "tag", "name": ".loop", "line": 3, "kind": "label"},
          {"_type": "tag", "name": "N", "line": 4, "kind": "define"},
          {"_type": "tag", "name": ".L5", "line": 5, "kind": "label"},
          {"_type": "tag", "name": "x", "line": 6, "kind": "parameter"}]
    assert names(pkg.asm.tree(pkg.asm.from_ctags(ct))) == ["namespace .text", "  label start", "    label .loop",
                                                          "  constant N"]
    print("outline asm ok")

    # ---------- ctags ----------
    tags = [
        {"_type": "tag", "name": "App\\Http", "line": 2, "kind": "namespace"},
        {"_type": "tag", "name": "Foo", "line": 5, "kind": "class", "scope": "App\\Http", "scopeKind": "namespace",
         "end": 14},
        {"_type": "tag", "name": "X", "line": 6, "kind": "constant", "scope": "App\\Http\\Foo"},
        {"_type": "tag", "name": "s", "line": 7, "kind": "variable", "scope": "App\\Http\\Foo"},
        {"_type": "tag", "name": "baz", "line": 8, "kind": "function", "scope": "App\\Http\\Foo", "end": 12,
         "signature": "($a, int $b = 2)"},
        {"_type": "tag", "name": "local", "line": 9, "kind": "local", "scope": "App\\Http\\Foo\\baz"},
        {"_type": "tag", "name": "top", "line": 17, "kind": "function", "scope": "App\\Http"},
        {"_type": "tag", "name": "A", "line": 20, "kind": "class", "end": 25},
        {"_type": "tag", "name": "m", "line": 30, "kind": "function", "scope": "A", "scopeKind": "class"},
        {"_type": "tag", "name": "__anon1", "line": 31, "kind": "struct"},
        {"_type": "tag", "name": "w", "line": 32, "kind": "field", "scope": "__anon1"},
        {"_type": "ptag", "name": "JSON_OUTPUT_VERSION"},
    ]
    t = ctags.build(tags)
    assert names(t) == ["namespace App\\Http", "  class Foo", "    constant X", "    method baz", "  function top",
                        "class A", "method A::m"], names(t)
    assert t[0]["children"][0]["children"][1]["detail"] == "($a, int $b = 2)"
    # настоящий запуск — подставной ctags (проверяем аргументы и разбор JSON по строкам)
    fake = os.path.join(tmp, "bin")
    os.makedirs(fake)
    log = os.path.join(tmp, "ctags.args")
    script = os.path.join(fake, "ctags")
    lines = "\n".join(json.dumps(x, ensure_ascii=False) for x in tags[:6])
    open(script, "w").write(f'''#!/bin/sh
case "$1" in
  --version) echo "Universal Ctags 6.1.0, Copyright (C) 2015-2023 Universal Ctags Team"; exit 0;;
  --list-features) printf 'wildcards\\njson\\nregex\\n'; exit 0;;
esac
printf '%s\\n' "$@" > {log}
cat <<'JSON'
{lines}
not json
JSON
''')
    os.chmod(script, 0o755)
    src = os.path.join(tmp, "a.inc")
    open(src, "w").write(php)
    old_path = os.environ["PATH"]
    os.environ["PATH"] = fake + os.pathsep + old_path
    try:
        ctags.reset()
        assert ctags.find() == script
        t = ctags.parse(src)
        args = open(log).read().split("\n")
        assert "--options=NONE" in args and "--output-format=json" in args and "--language-force=PHP" in args
        assert args[-3:-1] == ["--", src], args
        assert names(t)[:2] == ["namespace App\\Http", "  class Foo"], names(t)
        # exuberant-ctags (без JSON) — не годится
        open(script, "w").write('#!/bin/sh\necho "Exuberant Ctags 5.9~svn20110310"\n')
        ctags.reset()
        assert ctags.find() is None and ctags.parse(src) is None
    finally:
        os.environ["PATH"] = old_path
        ctags.reset()
    print("outline ctags ok")

    # ---------- в окне ----------
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QApplication
    except ImportError:
        print("outline window skip (нет PySide6)")
        sys.exit(0)
    app = QApplication.instance() or QApplication([])
    os.environ["HOME"] = os.path.join(tmp, "home")
    os.makedirs(os.environ["HOME"])
    import plugins, tclinux, theme, viewer
    from settings import Settings
    theme.apply(app, "dark")
    plugins.USER_DIR = os.path.join(tmp, "nouser")
    docs = os.path.join(tmp, "docs")
    os.makedirs(docs)
    pyf = os.path.join(docs, "mod.py")
    open(pyf, "w").write(py + "\n" * 200 + "def tail():\n    pass\n")
    mdf = os.path.join(docs, "README.md")
    open(mdf, "w").write(md)
    txt = os.path.join(docs, "notes.txt")
    open(txt, "w").write("plain")
    st = Settings(os.path.join(tmp, "s.json"))
    w = tclinux.MainWindow(docs, docs, st)
    assert {p.id: p for p in w.plugins.plugins}["outline"].loaded

    def wait(v):
        end = time.time() + 10
        while v._outline_future is not None:
            app.processEvents()
            QTest.qWait(10)
            assert time.time() < end

    v = viewer.ViewerWindow(pyf, w)
    v.show()
    wait(v)
    assert v.outline.isVisible() and v.mode == "code"
    tree = v.outline.tree
    top = [tree.topLevelItem(i).text(0) for i in range(tree.topLevelItemCount())]
    assert top == ["MAX_SIZE", "Hidden", "Foo", "top", "tail"], top
    assert "Структура (10)" == v.outline.windowTitle(), v.outline.windowTitle()
    foo = tree.topLevelItem(2)
    # по умолчанию свёрнуто; у свёрнутых — (сколько внутри, только следующий уровень)
    assert not foo.isExpanded() and foo.text(1) == "(3)" and tree.topLevelItem(0).text(1) == ""
    foo.setExpanded(True)
    assert foo.text(1) == "" and foo.child(1).text(1) == "(1)"
    foo.setExpanded(False)
    assert foo.text(1) == "(3)"
    run = foo.child(1)
    assert run.text(0) == "run" and "метод, строка 15" in run.toolTip(0)
    # клик — переход к строке, строка подсвечена, фокус остаётся в дереве
    tree.itemClicked.emit(run, 0)
    assert v.code.textCursor().blockNumber() == 14 and v.code.extraSelections()
    assert "run — строка 15" in v.statusBar().currentMessage()
    # Enter — переход и фокус в текст
    tail = tree.topLevelItem(4)
    tree.itemActivated.emit(tail, 0)
    assert v.code.textCursor().blockNumber() == 225
    # курсор в тексте -> выделен символ, где он стоит
    from PySide6.QtGui import QTextCursor
    cur = QTextCursor(v.code.document().findBlockByNumber(16))   # строка 17: внутри inner
    v.code.setTextCursor(cur)
    v.code.centerCursor()
    v._outline_track()
    assert tree.currentItem().text(0) == "Foo" and not foo.isExpanded()   # свёрнутое — не раскрываем
    foo.setExpanded(True)
    v._outline_track()
    assert tree.currentItem().text(0) == "run"
    run.setExpanded(True)
    v._outline_track()
    assert tree.currentItem().text(0) == "inner", tree.currentItem().text(0)
    # фильтр: остаются совпавшие и их родители
    v.outline.filter.setText("dee")
    shown = [it.text(0) for it in tree.findItems("", Qt.MatchContains | Qt.MatchRecursive) if not it.isHidden()]
    assert shown == ["Foo", "Nested", "deep"], shown
    v.outline.filter.clear()
    # F8 — спрятать (запоминается), снова — показать
    v.a_outline.trigger()
    assert not v.outline.isVisible() and st["viewer_outline"] is False
    v.a_outline.trigger()
    wait(v)
    assert v.outline.isVisible() and st["viewer_outline"] is True
    # hex — без структуры; обратно — снова есть (без нового разбора)
    v.set_mode("hex")
    assert not v.outline.isVisible()
    v.set_mode("code")
    wait(v)
    assert v.outline.isVisible() and v.outline.tree.topLevelItemCount() == 5
    v.close()

    # markdown: в виде «2» — заголовки документа, переход — к блоку
    vm = viewer.ViewerWindow(mdf, w)
    vm.show()
    assert vm.mode == "md" and vm.outline.isVisible()
    t = vm.outline.tree
    assert [t.topLevelItem(i).text(0) for i in range(t.topLevelItemCount())] == ["Заголовок", "Второй"]
    sub = t.topLevelItem(0).child(0)
    assert sub.text(0) == "Раздел A"
    t.itemActivated.emit(sub, 0)
    assert vm.md.textCursor().block().text() == "Раздел A"
    vm.set_mode("text")                                          # в тексте — заголовки по строкам
    assert vm.outline.isVisible() and vm.outline.tree.topLevelItem(0).child(0).text(0) == "Раздел A"
    vm.outline.tree.itemClicked.emit(vm.outline.tree.topLevelItem(0).child(0), 0)
    assert vm.text.textCursor().blockNumber() == 7
    vm.close()

    asmf = os.path.join(docs, "boot.asm")
    open(asmf, "w").write(nasm)
    va = viewer.ViewerWindow(asmf, w)
    va.show()
    wait(va)
    assert va.outline.isVisible() and va.outline.tree.topLevelItemCount() >= 2   # с ctags дерево может отличаться
    va.close()
    # без структуры (txt) — панели нет; F8 — подсказка
    vt = viewer.ViewerWindow(txt, w)
    vt.show()
    assert not vt.outline.isVisible()
    vt.close()
    # плагин выключен — .py без панели
    st["plugins"] = {"outline": False}
    w.plugins.load_all()
    vp = viewer.ViewerWindow(pyf, w)
    vp.show()
    assert not vp.outline.isVisible()
    vp.close()
    st["plugins"] = {}
    w.plugins.load_all()
    # сломанный плагин структуры — подпись в панели, окно живо
    user = os.path.join(tmp, "uplug", "bad")
    os.makedirs(user)
    open(os.path.join(user, "plugin.json"), "w").write('{"api": 7}')
    open(os.path.join(user, "__init__.py"), "w").write(
        'def register(api):\n    api.viewer_outline(lambda p, t: 1 / 0, [".txt"])\n')
    plugins.USER_DIR = os.path.join(tmp, "uplug")
    st["plugins"] = {"bad": True}
    w.plugins.load_all()
    vb = viewer.ViewerWindow(txt, w)
    vb.show()
    wait(vb)
    assert vb.outline.isVisible() and "ZeroDivisionError" in vb.outline.tree.topLevelItem(0).text(0)
    vb.close()
    print("outline window ok")
finally:
    shutil.rmtree(tmp, ignore_errors=True)
