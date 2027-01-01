"""Экран терминала (vt.py): текст, перенос, стирание, прокрутка и история, второй экран, цвета, широкие символы,
ответы, изменение размера, разорванные и битые последовательности. Сверялось с tmux на случайных данных."""
import os, random, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import vt

CSI = "\x1b["


def scr(data, cols=10, rows=4, lines=100, cut=None):
    got = []
    s = vt.Screen(cols, rows, lines, reply=got.append)
    data = data.encode() if isinstance(data, str) else data
    for i in range(0, len(data), cut or max(1, len(data))):
        s.feed(data[i:i + (cut or len(data))])
    s.got = b"".join(got)
    return s


def show(data, **k):
    return scr(data, **k).display()


assert show("ab\r\ncd\te") == ["ab", "cd      e", "", ""]
# перенос отложен: строка ровно по ширине не даёт пустой следом
assert show("0123456789\r\nx") == ["0123456789", "x", "", ""]
assert show("0123456789abc") == ["0123456789", "abc", "", ""]
assert show("\x1b[?7l0123456789abc") == ["012345678c", "", "", ""]
s = scr("1\r\n2\r\n3\r\n4\r\n5\r\n6")
assert s.display() == ["3", "4", "5", "6"] and [o.text for o in s.history] == ["1", "2"] and s.pushed == 2
assert len(scr("x\r\n" * 500, lines=50).history) == 50                     # история ограничена
assert len(scr("x\r\n" * 50, lines=0).history) == 0
assert show(f"aaaa\r\nbbbb\r\ncccc{CSI}2;2H{CSI}K") == ["aaaa", "b", "cccc", ""]
assert show(f"aaaa\r\nbbbb\r\ncccc{CSI}2;2H{CSI}J") == ["aaaa", "b", "", ""]
assert show(f"aaaa\r\nbbbb\r\ncccc{CSI}2;2H{CSI}1J") == ["", "  bb", "cccc", ""]
assert show(f"abcdef{CSI}3G{CSI}2P") == ["abef", "", "", ""] and show(f"abcdef{CSI}3G{CSI}2@") == ["ab  cdef", "", "", ""]
assert show(f"abcdef{CSI}3G{CSI}2X") == ["ab  ef", "", "", ""]
# область прокрутки: строки вне неё стоят, в историю из середины не уходит
s = scr(f"1\r\n2\r\n3\r\n4{CSI}2;3r{CSI}3;1H\n\nX")
assert s.display() == ["1", "", "X", "4"] and not s.history
assert show(f"1\r\n2\r\n3{CSI}2;1H{CSI}L") == ["1", "", "2", "3"] and show(f"1\r\n2\r\n3{CSI}1;1H\x1bM") == ["", "1", "2", "3"]
# второй экран: после выхода прежний на месте, истории от него нет
s = scr(f"до\r\n{CSI}?1049h{CSI}2J" + "vim\r\n" * 9 + f"{CSI}?1049lпосле")
assert s.display() == ["до", "после", "", ""] and not s.history and not s.alt
# цвета
s = scr(f"{CSI}1;31mA{CSI}0;38;5;200mB{CSI}48;2;1;2;3mC{CSI}38:2::4:5:6mD{CSI}mE{CSI}97;100;4:3;7mF{CSI}22;27;24mG")
st = [s.styles[a] for a in s.lines[0].at[:7]]
assert st == [(1, None, vt.BOLD), (200, None, 0), (200, vt.RGB | 0x010203, 0), (vt.RGB | 0x040506, vt.RGB | 0x010203, 0),
              (None, None, 0), (15, 8, vt.UNDER | vt.REVERSE), (15, 8, 0)], st
s = scr(f"{CSI}44m{CSI}2J")                                               # закраска фоном
assert s.styles[s.lines[2].at[5]] == (None, 4, 0)
# широкие и составные
s = scr("漢字e\u0301!")
assert s.lines[0].ch[:6] == ["漢", "", "字", "", "e\u0301", "!"] and s.x == 6
assert show("12345678漢x9") == ["12345678漢", "x9", "", ""] and show("123456789漢") == ["123456789", "漢", "", ""]
assert scr(f"漢{CSI}2Gx").lines[0].ch[:2] == [" ", "x"]                    # перекрыли половину
assert show("\x1b(0lqk\x1b(Bq") == ["┌─┐q", "", "", ""]
# ответы программе; опасное и незнакомое — мимо
s = scr(f"ab{CSI}6n{CSI}c{CSI}?2004h{CSI}?2004$p\x1b]11;?\x07\x1b]0;имя\x07")
assert s.got == b"\x1b[1;3R\x1b[?62;22c\x1b[?2004;1$y\x1b]11;rgb:ffff/ffff/ffff\x1b\\" and s.title == "имя", s.got
s = scr("a\x1b]52;c;ZXZpbA==\x07b\x1bPqпикселы\x1b\\c\x1b]8;;http://x\x1b\\ссылка\x1b]8;;\x1b\\" + CSI + "99999;99999Hz")
assert s.display() == ["abcссылка", "", "", "         z"] and not s.got
# как ни режь поток — результат один; UTF-8 тоже
data = (f"{CSI}1;32mПривет{CSI}0m 漢\r\n\x1b]0;т\x1b\\{CSI}3;2H{CSI}38;5;7mмир\x1b(0qq\x1b(B").encode()
whole = scr(data).display()
assert all(scr(data, cut=n).display() == whole for n in range(1, 12)) and whole[0] == "Привет 漢", whole
# незаконченная и бесконечная последовательность не глотает вывод навсегда
assert show("\x1b[12\x01;ok")[0].endswith("ok") and "конец" in "".join(show(b"\x1b]0;" + b"x" * 70000 + "\r\nконец".encode()))
# мусор не роняет
r = random.Random(7)
for _ in range(300):
    s = vt.Screen(r.randrange(2, 30), r.randrange(1, 9), 20)
    for _ in range(4):
        s.feed(bytes(r.choice(b"\x1b\x1b[[;?0123456789ABCDHJKLMPSTXhlmr@ \n\r\t\x08abc\xd0\x9f\xe6\xbc\xa2") for _ in range(200)))
        s.resize(r.randrange(2, 30), r.randrange(1, 9))
        assert len(s.lines) == s.rows and all(len(ln.ch) == len(ln.at) == s.cols for ln in s.lines)
        assert 0 <= s.x < s.cols and 0 <= s.y < s.rows
# размер: перенесённые строки перекладываются, курсор — на том же месте
s = scr("0123456789abcdef\r\n$ cmd")
s.resize(20, 4)
assert s.display()[:2] == ["0123456789abcdef", "$ cmd"] and (s.x, s.y) == (5, 1), (s.display(), s.x, s.y)
s.resize(5, 4)
assert s.display() == ["56789", "abcde", "f", "$ cmd"] and [o.text for o in s.history] == ["01234"] and s.y == 3
s.feed(b"!")
assert s.text((0, 0), (s.total() - 1, 5)).replace("\n", "|") == "0123456789abcdef|$ cmd!", s.text((0, 0), (s.total() - 1, 5))
s = scr("1\r\n2\r\n3\r\n4")
s.resize(10, 2)
assert s.display() == ["3", "4"] and [o.text for o in s.history] == ["1", "2"]
# выделение: перенесённая строка копируется одной, хвостовые пробелы — нет
s = scr("0123456789ab   \r\nхвост")
assert s.text((0, 2), (2, 3)) == "23456789ab\nхво"
print("vt ok")
