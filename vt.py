"""Экран терминала (xterm-256color) без Qt: байты от программы -> строки с цветами.

Понимает то, чем пользуются bash/zsh, make, git, less, vim, htop, mc: курсор, стирание, области прокрутки,
второй экран (?1049), 16/256/24-битный цвет, псевдографику, перенос, широкие и составные символы,
bracketed paste, мышь. Картинки, DRCS и прочая экзотика молча пропускаются; запись в буфер обмена
(OSC 52) — намеренно: программа из консоли не должна подменять его незаметно.

Скорость: текст без управляющих символов кладётся в строку срезом целиком, а не по букве.
Память: история ограничена (lines), старое вытесняется.
"""
import codecs
import re
import unicodedata
from collections import deque

BOLD, DIM, ITALIC, UNDER, BLINK, REVERSE, HIDDEN, STRIKE = (1 << i for i in range(8))
RGB = 1 << 24                         # цвет: None — обычный, 0-255 — палитра, RGB | 0xRRGGBB — прямой
MAX_PENDING = 1 << 16                 # недочитанная последовательность длиннее — мусор

# текст | CSI | OSC | DCS и подобные | ESC с буквой | управляющий символ
TOKEN = re.compile(
    "([^\x00-\x1f\x7f-\x9f]+)"
    r"|\x1b\[([0-?]*)([ -/]*)([@-~])"
    "|\x1b\\]([^\x07\x1b]*)(?:\x07|\x1b\\\\)"
    "|\x1b[PX^_](?:[^\x1b]|\x1b(?!\\\\))*\x1b\\\\"
    r"|\x1b([ -/]*)([0-OQ-WYZ`-~])"
    "|([\x00-\x1a\x1c-\x1f\x7f-\x9f])")
PARTIAL = re.compile("\x1b(?:\\[[0-?]*[ -/]*|\\][^\x07\x1b]*\x1b?|[PX^_](?:[^\x1b]|\x1b(?!\\\\))*\x1b?|[ -/]*)")
# где ширина может быть не 1: составные знаки, невидимые, восточноазиатские, эмодзи
ODD = re.compile("[\u0300-\u036f\u0483-\u0489\u0591-\u06ff\u0900-\u0eff\u1100-\u11ff\u1ab0-\u1aff\u1dc0-\u1dff"
                 "\u200b-\u200f\u2028-\u202e\u2060-\u206f\u20d0-\u20ff\u231a-\u231b\u23e9-\u23f3\u25fd-\u25fe"
                 "\u2614-\u2615\u2648-\u2653\u267f-\u27bf\u2b1b-\u2b55\u2e80-\ua4cf\ua960-\ua97f\uac00-\ud7ff"
                 "\uf900-\ufaff\ufe00-\ufe6f\uff00-\uffef\U00010000-\U0010ffff]")
GRAPHICS = str.maketrans("`afgjklmnopqrstuvwxyz{|}~", "◆▒°±┘┐┌└┼⎺⎻─⎼⎽├┤┴┬│≤≥π≠£·")


def width(ch):
    if unicodedata.combining(ch) or unicodedata.category(ch) in ("Mn", "Me", "Cf"):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in "WF" else 1


class Line:
    """Строка: символы и номера оформления. У широкого символа вторая ячейка — "". wrapped — продолжается
    на следующей строке (перенос по ширине, а не Enter)."""
    __slots__ = ("ch", "at", "wrapped")

    def __init__(self, cols, attr=0):
        self.ch, self.at, self.wrapped = [" "] * cols, [attr] * cols, False


class Old:
    """Строка в истории: сжата."""
    __slots__ = ("text", "at", "wrapped")

    def __init__(self, ln):
        if "" in ln.ch or any(len(c) > 1 for c in ln.ch):
            self.text = tuple(ln.ch)
        else:
            self.text = "".join(ln.ch)
        at = ln.at
        self.at = at[0] if at.count(at[0]) == len(at) else at
        if self.at == 0 and isinstance(self.text, str):
            self.text = self.text.rstrip()
        self.wrapped = ln.wrapped

    @property
    def ch(self):
        return self.text


class Screen:
    def __init__(self, cols=80, rows=24, lines=10_000, reply=None, on_osc=None):
        """reply(bytes) — ответы программе (где курсор, что за терминал); on_osc(номер, текст) — незнакомые OSC."""
        self.on_osc = on_osc
        self.cols, self.rows = max(2, cols), max(1, rows)
        self.reply = reply or (lambda b: None)
        self.history = deque(maxlen=max(0, lines))
        self.pushed = 0                              # сколько строк ушло в историю за всё время
        self.styles, self._ids = [(None, None, 0)], {(None, None, 0): 0}
        self.colors = ("#000000", "#ffffff")         # текст и фон — для вопроса программы (OSC 10/11)
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._rest = ""
        self.bells = 0
        self.reset()

    def reset(self):
        self.main = [Line(self.cols) for _ in range(self.rows)]
        self.lines, self.alt = self.main, False
        self.x = self.y = 0
        self.style, self.attr = (None, None, 0), 0
        self.top, self.bottom = 0, self.rows - 1
        self.wrap_next = False
        self.saved = {False: None, True: None}
        self.charsets, self.shift = [False, False], 0
        self.modes = {7, 25}                         # включённые «?»-режимы: перенос, курсор виден
        self.insert = False
        self.tabs = set(range(0, 1000, 8))
        self.title = ""
        self.cursor_shape = 0
        self.last = " "

    # ---------- вход ----------
    def feed(self, data: bytes):
        text = self._rest + self._decoder.decode(data)
        self._rest = ""
        pos, end, match = 0, len(text), TOKEN.match
        while pos < end:
            m = match(text, pos)
            if m is None:
                part = PARTIAL.match(text, pos)
                if part and part.end() == end and end - pos < MAX_PENDING:
                    self._rest = text[pos:]          # последовательность пришла не целиком
                    return
                pos += 1                             # битая — пропускаем ESC, остальное как текст
                continue
            pos = m.end()
            kind = m.lastindex
            if kind == 1:
                self._text(m.group(1))
            elif kind == 8:
                self._control(m.group(8))
            elif kind == 4:
                self._csi(m.group(2), m.group(3), m.group(4))
            elif kind == 5:
                self._osc(m.group(5))
            elif kind == 7:
                self._esc(m.group(6), m.group(7))

    # ---------- текст ----------
    def _text(self, s):
        if self.charsets[self.shift]:
            s = s.translate(GRAPHICS)
        self.last = s[-1]
        if ODD.search(s):
            self._odd(s)
            return
        cols, attr, i, n = self.cols, self.attr, 0, len(s)
        auto = 7 in self.modes
        while i < n:
            if self.wrap_next:
                if auto:
                    self._wrap()
                else:
                    self.x, self.wrap_next = cols - 1, False
            ln, x = self.lines[self.y], self.x
            k = min(n - i, cols - x)
            if self.insert:
                self._shift_right(ln, x, k)
            if x and ln.ch[x] == "":                  # попали на вторую половину широкого
                ln.ch[x - 1] = " "
            if x + k < cols and ln.ch[x + k] == "":
                ln.ch[x + k] = " "
            ln.ch[x:x + k] = s[i:i + k]
            ln.at[x:x + k] = [attr] * k
            i += k
            if x + k >= cols:
                self.x, self.wrap_next = cols - 1, True
                if not auto and i < n:                # без переноса видна только последняя буква
                    ln.ch[cols - 1] = s[-1]
                    return
            else:
                self.x = x + k

    def _odd(self, s):
        """То же по одному символу: есть широкие или составные."""
        for c in s:
            w = width(c)
            if w == 0:
                x = self.x if self.wrap_next else self.x - 1
                ln = self.lines[self.y]
                if x > 0 and ln.ch[x] == "":
                    x -= 1
                if x >= 0 and len(ln.ch[x]) < 8:
                    ln.ch[x] += c
                continue
            if self.wrap_next or self.x + w > self.cols:
                if 7 in self.modes:
                    if not self.wrap_next:
                        self._erase(self.lines[self.y], self.x, self.cols)
                    self._wrap()
                else:
                    self.x, self.wrap_next = self.cols - w, False
            ln, x = self.lines[self.y], self.x
            if self.insert:
                self._shift_right(ln, x, w)
            if x and ln.ch[x] == "":
                ln.ch[x - 1] = " "
            if x + w < self.cols and ln.ch[x + w] == "":
                ln.ch[x + w] = " "
            ln.ch[x], ln.at[x] = c, self.attr
            if w == 2:
                ln.ch[x + 1], ln.at[x + 1] = "", self.attr
            if x + w >= self.cols:
                self.x, self.wrap_next = self.cols - 1, True
            else:
                self.x = x + w

    def _wrap(self):
        self.lines[self.y].wrapped = True
        self.x, self.wrap_next = 0, False
        self._index()

    def _shift_right(self, ln, x, n):
        ln.ch[x:x] = [" "] * n
        ln.at[x:x] = [self.attr] * n
        del ln.ch[self.cols:], ln.at[self.cols:]
        if ln.ch[-1] and width(ln.ch[-1][0]) == 2:
            ln.ch[-1] = " "

    # ---------- строки ----------
    def _blank(self):
        """Оформление пустого места: только фон (так закрашивают экран цветом)."""
        fg, bg, flags = self.style
        return self._id((None, bg, 0)) if bg is not None else 0

    def _id(self, style):
        n = self._ids.get(style)
        if n is None:
            if len(self.styles) > 50_000:            # программа перебирает все 16 млн цветов
                return 0
            n = self._ids[style] = len(self.styles)
            self.styles.append(style)
        return n

    def _index(self):
        """Курсор вниз, на нижней границе области — прокрутка."""
        if self.y == self.bottom:
            self.scroll_up(1)
        elif self.y < self.rows - 1:
            self.y += 1

    def scroll_up(self, n):
        n = min(n, self.bottom - self.top + 1)
        for _ in range(n):
            ln = self.lines.pop(self.top)
            if self.top == 0 and not self.alt and self.history.maxlen:
                self.history.append(Old(ln))
                self.pushed += 1
            self.lines.insert(self.bottom, Line(self.cols, self._blank()))

    def scroll_down(self, n):
        for _ in range(min(n, self.bottom - self.top + 1)):
            self.lines.pop(self.bottom)
            self.lines.insert(self.top, Line(self.cols, self._blank()))

    def _erase(self, ln, a, b):
        b = min(b, self.cols)
        if a >= b:
            return
        if a and ln.ch[a] == "":
            ln.ch[a - 1] = " "
        if b < self.cols and ln.ch[b] == "":
            ln.ch[b] = " "
        ln.ch[a:b] = [" "] * (b - a)
        ln.at[a:b] = [self._blank()] * (b - a)
        if b == self.cols:
            ln.wrapped = False

    def _goto(self, x, y):
        self.x = max(0, min(self.cols - 1, x))
        self.y = max(0, min(self.rows - 1, y))
        self.wrap_next = False

    # ---------- управляющие символы и ESC ----------
    def _control(self, c):
        if c in "\n\x0b\x0c":
            self.wrap_next = False
            self._index()
        elif c == "\r":
            self.x, self.wrap_next = 0, False
        elif c == "\b":
            self.x, self.wrap_next = max(0, self.x - 1), False
        elif c == "\t":
            self._tab(1)
        elif c == "\x07":
            self.bells += 1
        elif c == "\x0e":
            self.shift = 1
        elif c == "\x0f":
            self.shift = 0
        elif c == "\x85":
            self.x = 0
            self._control("\n")
        elif c == "\x84":
            self._control("\n")
        elif c == "\x8d":
            self._esc("", "M")

    def _tab(self, n):
        x = self.x
        while n > 0:
            x = next((t for t in range(x + 1, self.cols) if t in self.tabs), self.cols - 1)
            n -= 1
        while n < 0:
            x = next((t for t in range(x - 1, -1, -1) if t in self.tabs), 0)
            n += 1
        self.x, self.wrap_next = x, False

    def _esc(self, mid, c):
        if mid in ("(", ")"):
            self.charsets[mid == ")"] = c == "0"
        elif mid == "#" and c == "8":
            for ln in self.lines:
                ln.ch[:], ln.at[:] = ["E"] * self.cols, [0] * self.cols
            self.top, self.bottom = 0, self.rows - 1
            self._goto(0, 0)
        elif mid:
            pass
        elif c == "7":
            self._save()
        elif c == "8":
            self._restore()
        elif c == "D":
            self._control("\n")
        elif c == "E":
            self._control("\x85")
        elif c == "M":
            self.wrap_next = False
            if self.y == self.top:
                self.scroll_down(1)
            elif self.y:
                self.y -= 1
        elif c == "H":
            self.tabs.add(self.x)
        elif c == "c":
            self.reset()
        elif c == "=":
            self.modes.add("keypad")
        elif c == ">":
            self.modes.discard("keypad")

    def _save(self):
        self.saved[self.alt] = (self.x, self.y, self.style, self.attr, self.charsets[:], self.shift,
                                6 in self.modes, self.wrap_next)

    def _restore(self):
        s = self.saved[self.alt] or (0, 0, (None, None, 0), 0, [False, False], 0, False, False)
        self._goto(s[0], s[1])
        self.style, self.attr, self.charsets, self.shift = s[2], s[3], s[4][:], s[5]
        (self.modes.add if s[6] else self.modes.discard)(6)
        self.wrap_next = s[7]

    # ---------- CSI ----------
    def _csi(self, args, mid, c):
        private = args[:1] if args[:1] in ("?", ">", "<", "=") else ""
        if c == "m" and not private and not mid:
            self._sgr(args)
            return
        p = []
        for a in args[len(private):].split(";"):
            a = a.split(":")[0]
            p.append(min(int(a), 100_000) if a.isdigit() else None)
        a = p[0]
        n = a or 1
        if mid:
            if mid == " " and c == "q":
                self.cursor_shape = a or 0
            elif mid == "!" and c == "p":             # мягкий сброс
                self.style, self.attr, self.insert = (None, None, 0), 0, False
                self.top, self.bottom = 0, self.rows - 1
                self.modes = (self.modes | {7, 25}) - {1, 6}
            elif mid == "$" and c == "p" and private == "?":
                self.reply(b"\x1b[?%d;%d$y" % (a or 0, 1 if a in self.modes else 2))
            return
        if private:
            if private == "?" and c in "hl":
                for v in p:
                    self._mode(v, c == "h")
            elif private == ">" and c == "c":
                self.reply(b"\x1b[>41;0;0c")
            elif private == "?" and c in "JK":
                self._csi(args[1:], "", c)
            return
        origin = self.top if 6 in self.modes else 0
        if c in "Hf":
            y = (a or 1) - 1 + origin
            self._goto((p[1] if len(p) > 1 and p[1] else 1) - 1, min(y, self.bottom) if origin or 6 in self.modes else y)
        elif c == "A":
            self._goto(self.x, max(self.y - n, self.top if self.y >= self.top else 0))
        elif c in "Be":
            self._goto(self.x, min(self.y + n, self.bottom if self.y <= self.bottom else self.rows))
        elif c in "Ca":
            self._goto(self.x + n, self.y)
        elif c == "D":
            self._goto(self.x - n, self.y)
        elif c == "E":
            self._goto(0, min(self.y + n, self.bottom if self.y <= self.bottom else self.rows))
        elif c == "F":
            self._goto(0, max(self.y - n, self.top if self.y >= self.top else 0))
        elif c in "G`":
            self._goto(n - 1, self.y)
        elif c == "d":
            self._goto(self.x, n - 1 + origin)
        elif c == "J":
            self._erase_screen(a or 0)
        elif c == "K":
            if (a or 0) <= 2:
                self._erase(self.lines[self.y], *((self.x, self.cols), (0, self.x + 1), (0, self.cols))[a or 0])
                self.wrap_next = False
        elif c in "LM":
            if self.top <= self.y <= self.bottom:
                for _ in range(min(n, self.bottom - self.y + 1)):
                    self.lines.pop(self.bottom if c == "L" else self.y)
                    self.lines.insert(self.y if c == "L" else self.bottom, Line(self.cols, self._blank()))
                self.x, self.wrap_next = 0, False
        elif c in "P@":
            ln, x = self.lines[self.y], self.x
            n = min(n, self.cols - x)
            if x and ln.ch[x] == "":
                ln.ch[x - 1] = ln.ch[x] = " "
            blank = [self._blank()] * n
            if c == "P":
                del ln.ch[x:x + n], ln.at[x:x + n]
                if ln.ch[x:x + 1] == [""]:
                    ln.ch[x] = " "
                ln.ch += [" "] * n
                ln.at += blank
            else:
                ln.ch[x:x], ln.at[x:x] = [" "] * n, blank
                del ln.ch[self.cols:], ln.at[self.cols:]
            self.wrap_next = False
        elif c == "X":
            self._erase(self.lines[self.y], self.x, self.x + n)
            self.wrap_next = False
        elif c == "S":
            self.scroll_up(n)
        elif c == "T" and len(p) < 2:
            self.scroll_down(n)
        elif c == "r":
            top, bottom = (a or 1) - 1, min((p[1] if len(p) > 1 and p[1] else self.rows), self.rows) - 1
            if top < bottom:
                self.top, self.bottom = top, bottom
                self._goto(0, top if 6 in self.modes else 0)
        elif c in "hl":
            if 4 in p:
                self.insert = c == "h"
        elif c == "n":
            if a == 5:
                self.reply(b"\x1b[0n")
            elif a == 6:
                self.reply(b"\x1b[%d;%dR" % (self.y + 1 - origin, self.x + 1))
        elif c == "c":
            self.reply(b"\x1b[?62;22c")
        elif c == "s":
            self._save()
        elif c == "u":
            self._restore()
        elif c == "b":
            self._text(self.last * min(n, self.cols * self.rows))
        elif c == "I":
            self._tab(min(n, self.cols))
        elif c == "Z":
            self._tab(-min(n, self.cols))
        elif c == "g":
            self.tabs = set() if a == 3 else self.tabs - {self.x}

    def _erase_screen(self, how):
        if how >= 3:
            if how == 3:
                self.history.clear()
            return
        self.wrap_next = False
        a, b = ((self.y + 1, self.rows), (0, self.y), (0, self.rows))[how]
        for y in range(a, b):
            self._erase(self.lines[y], 0, self.cols)
        if how == 0:
            self._erase(self.lines[self.y], self.x, self.cols)
        elif how == 1:
            self._erase(self.lines[self.y], 0, self.x + 1)

    def _mode(self, v, on):
        if v in (47, 1047, 1049):
            if on != self.alt:
                if v == 1049 and on:
                    self._save()
                self.alt = on
                if on:
                    self.lines = [Line(self.cols, self._blank()) for _ in range(self.rows)]
                else:
                    self.lines = self.main
                if v == 1049 and not on:
                    self._restore()
                self.wrap_next = False
            elif v == 1049 and not on and self.saved[False]:
                self._restore()                       # выключили второй раз — как xterm, только курсор
        elif v == 1048:
            (self._save if on else self._restore)()
        elif v is not None:
            (self.modes.add if on else self.modes.discard)(v)
            if v == 6:
                self._goto(0, self.top if on else 0)

    def _sgr(self, args):
        fg, bg, fl = self.style
        items = args.split(";")
        i = 0
        while i < len(items):
            sub = items[i].split(":")
            n = int(sub[0]) if sub[0].isdigit() else 0
            i += 1
            if n == 0:
                fg, bg, fl = None, None, 0
            elif n < 10:
                if n == 4 and len(sub) > 1 and sub[1] == "0":
                    fl &= ~UNDER
                else:
                    fl |= (0, BOLD, DIM, ITALIC, UNDER, BLINK, BLINK, REVERSE, HIDDEN, STRIKE)[n]
            elif n == 21:
                fl |= UNDER
            elif 22 <= n <= 29:
                fl &= ~{22: BOLD | DIM, 23: ITALIC, 24: UNDER, 25: BLINK, 27: REVERSE, 28: HIDDEN, 29: STRIKE}.get(n, 0)
            elif 30 <= n <= 37:
                fg = n - 30
            elif 40 <= n <= 47:
                bg = n - 40
            elif 90 <= n <= 97:
                fg = n - 82
            elif 100 <= n <= 107:
                bg = n - 92
            elif n == 39:
                fg = None
            elif n == 49:
                bg = None
            elif n in (38, 48, 58):
                if len(sub) > 1:                      # 38:2::r:g:b или 38:5:n — всё в одном поле
                    rest = [x for k, x in enumerate(sub[1:]) if x or k]
                    if rest[0] == "2":
                        rest = ["2"] + [x for x in rest[1:] if x][-3:]
                else:
                    rest = items[i:i + (4 if items[i:i + 1] == ["2"] else 2)]
                    i += len(rest)
                v = [min(255, int(x)) if x.isdigit() else 0 for x in rest]
                color = None
                if len(v) >= 2 and v[0] == 5:
                    color = v[1]
                elif len(v) >= 4 and v[0] == 2:
                    color = RGB | v[1] << 16 | v[2] << 8 | v[3]
                if color is not None:
                    if n == 38:
                        fg = color
                    elif n == 48:
                        bg = color
        self.style = (fg, bg, fl)
        self.attr = self._id(self.style)

    def _osc(self, s):
        num, _, arg = s.partition(";")
        if num in ("0", "2"):
            self.title = arg[:200]
        elif num in ("10", "11") and arg == "?":
            h = self.colors[num == "11"].lstrip("#")
            self.reply(f"\x1b]{num};rgb:{h[0:2] * 2}/{h[2:4] * 2}/{h[4:6] * 2}\x1b\\".encode())
        elif self.on_osc is not None:
            self.on_osc(num, arg)

    # ---------- размер ----------
    def resize(self, cols, rows):
        cols, rows = max(2, cols), max(1, rows)
        if (cols, rows) == (self.cols, self.rows):
            return
        on_main = not self.alt
        if on_main:
            x, y = self.x + self.wrap_next, self.y
        else:
            s = self.saved[False] or (0, self.rows - 1)
            x, y = s[0], min(s[1], self.rows - 1)
        x, y = self._reflow(cols, rows, x, y)
        self.cols, self.rows = cols, rows
        self.top, self.bottom, self.wrap_next = 0, rows - 1, False
        if on_main:
            self.lines = self.main
            self.x, self.y, self.wrap_next = min(x, cols - 1), y, x >= cols
        else:                                         # полноэкранная программа перерисует себя сама
            if self.saved[False]:
                self.saved[False] = (min(x, cols - 1), y) + self.saved[False][2:-1] + (x >= cols,)
            lines = self.lines[:rows]
            for ln in lines:
                del ln.ch[cols:], ln.at[cols:]
                ln.ch += [" "] * (cols - len(ln.ch))
                ln.at += [0] * (cols - len(ln.at))
            self.lines = lines + [Line(cols) for _ in range(rows - len(lines))]
            self._goto(self.x, self.y)

    def _reflow(self, cols, rows, cx, cy):
        """Переложить основной экран под новую ширину: перенесённые строки — снова по ширине."""
        out, pos, i = [], (0, 0), 0
        last = max([cy] + [k for k, ln in enumerate(self.main) if any(c != " " for c in ln.ch)])
        src = self.main[:last + 1]
        while i < len(src):
            ch, at, cur = [], [], None
            while True:                               # одна логическая строка
                ln = src[i]
                if i == cy:
                    cur = len(ch) + cx
                ch += ln.ch
                at += ln.at
                i += 1
                if not ln.wrapped or i >= len(src):
                    break
            n = len(ch)
            while n and ch[n - 1] == " " and self.styles[at[n - 1]][1] is None:
                n -= 1
            if cur is not None:
                n = max(n, cur)
            a = 0
            while True:
                ln = Line(cols)
                b = min(a + cols, n)
                if b < n and b > a + 1 and ch[b] == "":   # широкий символ не рвём
                    b -= 1
                ln.ch[:b - a], ln.at[:b - a] = ch[a:b], at[a:b]
                out.append(ln)
                if cur is not None and a <= cur <= b:
                    pos = (cur - a, len(out) - 1)          # == cols — сразу за последним столбцом
                a = b
                if a >= n:
                    break
                ln.wrapped = True
        extra = max(0, min(len(out) - rows, pos[1]))
        for ln in out[:extra]:
            if self.history.maxlen:
                self.history.append(Old(ln))
                self.pushed += 1
        out = out[extra:extra + rows]
        self.main = out + [Line(cols) for _ in range(rows - len(out))]
        return pos[0], pos[1] - extra

    # ---------- чтение ----------
    def line(self, n):
        """Строка по сквозному номеру: 0 — самая старая в истории."""
        h = len(self.history)
        return self.history[n] if n < h else self.lines[n - h]

    def total(self):
        return len(self.history) + self.rows

    def text(self, a, b):
        """Текст между позициями (строка, столбец) — b не включается. Перенесённые строки склеиваются."""
        (y1, x1), (y2, x2) = sorted((a, b))
        out = []
        for y in range(y1, min(y2, self.total() - 1) + 1):
            ln = self.line(y)
            s = "".join(ln.ch[x1 if y == y1 else 0:x2 if y == y2 else None])
            out.append(s if ln.wrapped and y != y2 else s.rstrip() + ("" if y == y2 else "\n"))
        return "".join(out)

    def display(self):
        return ["".join(ln.ch).rstrip() for ln in self.lines]
