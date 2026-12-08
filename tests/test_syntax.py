"""Раскладка токенов pygments по строкам и позициям Qt (UTF-16)."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import syntax as sx
if not sx.AVAILABLE:
    print("syntax: pygments не установлен — пропуск"); sys.exit(0)

# выбор лексера
assert sx.lexer_for("a.py", "").name == "Python"
assert sx.lexer_for("index.php", "").name == "PHP"
assert sx.lexer_for("x.txt", "") is None and sx.lexer_for("README.md", "") is None
assert sx.lexer_for("Makefile", "") is not None
assert sx.lexer_for("deploy", "#!/bin/bash\necho hi\n").name in ("Bash", "Shell")
assert sx.lexer_for("noext", "просто текст") is None

src = sx.normalize('\n\n# 😀 комментарий\r\ndef f(x):\n    """doc\n    строка"""\n    return "ы" + x\n')
lines = src.split("\n")
spans = sx.token_spans(src, sx.lexer_for("a.py", src))
# ведущие пустые строки не съедены (stripnl=False): комментарий — в строке 2
c = [s for s in spans[2] if "Comment" in str(s[2])]
assert c and c[0][0] == 0 and c[0][1] == len(lines[2].encode("utf-16-le")) // 2   # эмодзи = 2 единицы UTF-16
# многострочная строка растянута на 3 строки
assert any("String" in str(t) for _, _, t in spans[5]) and any("String" in str(t) for _, _, t in spans[6])
# каждый кусок укладывается в свою строку
for ln, items in spans.items():
    w = len(lines[ln].encode("utf-16-le")) // 2
    assert all(0 <= a and a + n <= w for a, n, _ in items), (ln, items, lines[ln])
# def — ключевое слово, у него есть стиль
kw = [t for a, n, t in spans[3] if a == 0][0]
assert "Keyword" in str(kw)
table = sx.style_table()
assert sx.style_for(table, kw)[0]                      # цвет есть
from pygments.token import Name
assert sx.style_for(table, Name.Function.Magic) == sx.style_for(table, Name.Function)   # наследование
print("syntax ok")
