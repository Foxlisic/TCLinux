"""Процессор Z80 на Python — ровно столько, сколько нужно музыке из файлов .ay.

Каждая команда — маленькая функция над общими переменными-регистрами (nonlocal); их исходник собирается
из шаблонов при первом обращении: 256 команд × префиксы CB/ED/DD/FD руками не пишут, а общий
интерпретатор с разбором полей команды был бы в разы медленнее.

make(out, inp) -> Cpu: mem (bytearray 64К), run(until) — выполнять, пока время t < until (HALT — сразу до
конца), interrupt() — маскируемое прерывание, regs()/set(**r) — регистры. out(port, value, t) — запись
в порт; inp(port) — чтение (по умолчанию #FF: на клавиатуре ничего не нажато).
Флаги — с недокументированными битами 3 и 5; длительности — документированные такты.
"""
S, Z, Y, H, X, P, N, C = 128, 64, 32, 16, 8, 4, 2, 1

SZ = [(v & 0xA8) | (Z if v == 0 else 0) for v in range(256)]
SZP = [SZ[v] | (0 if bin(v).count("1") & 1 else P) for v in range(256)]
INC = [SZ[v] | (P if v == 0x80 else 0) | (0 if v & 15 else H) for v in range(256)]
DEC = [SZ[v] | N | (P if v == 0x7F else 0) | (H if v & 15 == 15 else 0) for v in range(256)]

# такты команд без префикса (условные переходы — без перехода, добавка в самой команде)
T = [int(x) for x in (
    "4 10 7 6 4 4 7 4 4 11 7 6 4 4 7 4 8 10 7 6 4 4 7 4 12 11 7 6 4 4 7 4 "
    "7 10 16 6 4 4 7 4 7 11 16 6 4 4 7 4 7 10 13 6 11 11 10 4 7 11 13 6 4 4 7 4 "
    + "4 4 4 4 4 4 7 4 " * 6 + "7 7 7 7 7 7 4 7 4 4 4 4 4 4 7 4 " + "4 4 4 4 4 4 7 4 " * 8 +
    "5 10 10 10 10 11 7 11 5 10 10 0 10 17 7 11 5 10 10 11 10 11 7 11 5 4 10 11 10 0 7 11 "
    "5 10 10 19 10 11 7 11 5 4 10 4 10 0 7 11 5 10 10 4 10 11 7 11 5 6 10 4 10 0 7 11").split()]

R8 = ["b", "c", "d", "e", "h", "l", None, "a"]
CC = ["not f & 64", "f & 64", "not f & 1", "f & 1", "not f & 4", "f & 4", "not f & 128", "f & 128"]
REGS = "a f b c d e h l ixh ixl iyh iyl a_ f_ b_ c_ d_ e_ h_ l_ sp pc i r iff1 iff2 im t".split()

ALU = (
    "",                                # ADD — ниже, из ADC
    "x = a + {v} + (f & 1); f = SZ[x & 255] | (a ^ {v} ^ x) & 16 | ((a ^ x) & ({v} ^ x) & 128) >> 5 | x >> 8; a = x & 255",
    "x = a - {v}; f = SZ[x & 255] | 2 | (a ^ {v} ^ x) & 16 | ((a ^ {v}) & (a ^ x) & 128) >> 5 | x >> 8 & 1; a = x & 255",
    "x = a - {v} - (f & 1); f = SZ[x & 255] | 2 | (a ^ {v} ^ x) & 16 | ((a ^ {v}) & (a ^ x) & 128) >> 5 | x >> 8 & 1; a = x & 255",
    "a &= {v}; f = SZP[a] | 16",
    "a ^= {v}; f = SZP[a]",
    "a |= {v}; f = SZP[a]",
    "x = a - {v}; f = SZ[x & 255] & 0xD7 | {v} & 0x28 | 2 | (a ^ {v} ^ x) & 16 | ((a ^ {v}) & (a ^ x) & 128) >> 5 | x >> 8 & 1",
)
ALU = (ALU[1].replace(" + (f & 1)", ""),) + ALU[1:]
# сдвиги: v -> v, перенос в y
ROT = (
    "y = v >> 7; v = v << 1 & 255 | y", "y = v & 1; v = v >> 1 | y << 7",
    "y = v >> 7; v = v << 1 & 255 | f & 1", "y = v & 1; v = v >> 1 | (f & 1) << 7",
    "y = v >> 7; v = v << 1 & 255", "y = v & 1; v = v >> 1 | v & 128",
    "y = v >> 7; v = v << 1 & 255 | 1", "y = v & 1; v >>= 1",
)
IMM = "v = m[pc]; pc = pc + 1 & 65535"                                     # байт за командой
IMM16 = "w = m[pc] | m[pc + 1 & 65535] << 8; pc = pc + 2 & 65535"
PUSH = "sp = sp - 1 & 65535; m[sp] = {h}; sp = sp - 1 & 65535; m[sp] = {l}"
POP = "{l} = m[sp]; sp = sp + 1 & 65535; {h} = m[sp]; sp = sp + 1 & 65535"
CALL = PUSH.format(h="pc >> 8", l="pc & 255") + "; pc = w"
RET = "pc = m[sp] | m[sp + 1 & 65535] << 8; sp = sp + 2 & 65535"


def _main(op, H_="h", L_="l"):
    """Команда без префикса. H_/L_ — чем заменить HL (ixh/ixl…); обращение к (HL) у них — (IX+d)."""
    idx = H_ != "h"
    r = ["b", "c", "d", "e", H_, L_, None, "a"]
    pair = [("b", "c"), ("d", "e"), (H_, L_), None]
    hl = f"({H_} << 8 | {L_})"
    # (IX+d): смещение — байт за командой; +8 тактов
    at = f"z = m[pc]; pc = pc + 1 & 65535; w = {hl} + (z ^ 128) - 128 & 65535; t += 8" if idx else f"w = {hl}"
    x, y, z = op >> 6, op >> 3 & 7, op & 7
    p, q = y >> 1, y & 1
    if x == 1:
        if op == 0x76:
            return "halted = True"
        if z == 6:
            return f"{at}; {R8[y]} = m[w]"
        if y == 6:
            return f"{at}; m[w] = {R8[z]}"
        return "pass" if y == z else f"{r[y]} = {r[z]}"
    if x == 2:
        return f"{at}; v = m[w]; " + ALU[y].format(v="v") if z == 6 else ALU[y].format(v=r[z])
    if x == 0:
        if z == 0:
            if y == 0:
                return "pass"
            if y == 1:
                return "a, a_, f, f_ = a_, a, f_, f"
            jump = IMM + "\n    " + "{c}pc = pc + (v ^ 128) - 128 & 65535"
            if y == 2:
                return IMM + "\n    b = b - 1 & 255\n    if b: pc = pc + (v ^ 128) - 128 & 65535; t += 5"
            return jump.format(c="") if y == 3 else jump.format(c=f"if {CC[y - 4]}: t += 5; ")
        if z == 1:
            if q == 0:
                return IMM16 + ("; sp = w" if p == 3 else f"; {pair[p][0]} = w >> 8; {pair[p][1]} = w & 255")
            v = "sp" if p == 3 else f"({pair[p][0]} << 8 | {pair[p][1]})"
            return (f"w = {hl}; v = {v}; x = w + v; f = f & 0xC4 | x >> 8 & 0x28 | (w ^ v ^ x) >> 8 & 16 | x >> 16; "
                    f"{H_} = x >> 8 & 255; {L_} = x & 255")
        if z == 2:
            return ("m[b << 8 | c] = a", "a = m[b << 8 | c]", "m[d << 8 | e] = a", "a = m[d << 8 | e]",
                    IMM16 + f"; m[w] = {L_}; m[w + 1 & 65535] = {H_}", IMM16 + f"; {L_} = m[w]; {H_} = m[w + 1 & 65535]",
                    IMM16 + "; m[w] = a", IMM16 + "; a = m[w]")[y]
        if z == 3:
            s = "+" if q == 0 else "-"
            if p == 3:
                return f"sp = sp {s} 1 & 65535"
            a, b = pair[p]
            return f"w = ({a} << 8 | {b}) {s} 1; {a} = w >> 8 & 255; {b} = w & 255"
        if z in (4, 5):
            s, tab = ("+", "INC") if z == 4 else ("-", "DEC")
            if y == 6:
                return f"{at}; v = m[w] = m[w] {s} 1 & 255; f = f & 1 | {tab}[v]"
            return f"{r[y]} = {r[y]} {s} 1 & 255; f = f & 1 | {tab}[{r[y]}]"
        if z == 6:
            if y == 6:
                return at + ("; t -= 3; " if idx else "; ") + IMM + "; m[w] = v"
            return IMM + f"; {r[y]} = v"
        if y < 4:
            return ("v = a; " + ROT[y] + "; a = v; f = f & 0xC4 | a & 0x28 | y")
        return (
            "v = 6 if f & 16 or a & 15 > 9 else 0\n    y = f & 1\n    if y or a > 0x99: v |= 0x60; y = 1\n"
            "    x = a - v if f & 2 else a + v\n    f = SZP[x & 255] | (a ^ x) & 16 | f & 2 | y; a = x & 255",
            "a ^= 255; f = f & 0xC5 | a & 0x28 | 18",
            "f = f & 0xC4 | a & 0x28 | 1", "f = f & 0xC4 | a & 0x28 | (16 if f & 1 else 1)")[y - 4]
    # x == 3
    if z == 0:
        return f"if {CC[y]}: {RET}; t += 6"
    if z == 1:
        if q == 0:
            return POP.format(h="a", l="f") if p == 3 else POP.format(h=pair[p][0], l=pair[p][1])
        return (RET, "b, c, d, e, h, l, b_, c_, d_, e_, h_, l_ = b_, c_, d_, e_, h_, l_, b, c, d, e, h, l",
                f"pc = {hl}", f"sp = {hl}")[p]
    if z == 2:
        return IMM16 + f"\n    if {CC[y]}: pc = w"
    if z == 3:
        return (IMM16 + "; pc = w", None, IMM + "; out(a << 8 | v, a, t)", IMM + "; a = inp(a << 8 | v)",
                f"v = m[sp]; w = sp + 1 & 65535; x = m[w]; m[sp] = {L_}; m[w] = {H_}; {L_} = v; {H_} = x",
                "d, e, h, l = h, l, d, e", "iff1 = iff2 = 0", "iff1 = iff2 = 1")[y]
    if z == 4:
        return IMM16 + f"\n    if {CC[y]}: {CALL}; t += 7"
    if z == 5:
        if q == 0:
            return PUSH.format(h="a", l="f") if p == 3 else PUSH.format(h=pair[p][0], l=pair[p][1])
        return IMM16 + "; " + CALL if p == 0 else None
    if z == 6:
        return IMM + "; " + ALU[y].format(v="v")
    return f"w = {y * 8}; " + CALL


def _cb(op, idx=False):
    """Префикс CB. idx — DDCB/FDCB: адрес уже в w, результат ещё и в регистр."""
    x, y, z = op >> 6, op >> 3 & 7, op & 7
    mem = idx or z == 6
    get = ("v = m[w]" if idx else "w = h << 8 | l; v = m[w]") if mem else f"v = {R8[z]}"
    if x == 1:
        xy = "w >> 8" if idx else "v"                 # биты 3 и 5 у BIT n,(IX+d) — от адреса
        return f"{get}; x = v & {1 << y}; f = f & 1 | 16 | {xy} & 0x28 | (x & 128 if x else 68)"
    put = ("m[w] = v" + (f"; {R8[z]} = v" if idx and z != 6 else "")) if mem else f"{R8[z]} = v"
    if x == 0:
        return f"{get}; {ROT[y]}; f = SZP[v] | y; {put}"
    return f"{get}; v {'&= ' + str(255 - (1 << y)) if x == 2 else '|= ' + str(1 << y)}; {put}"


def _ed(op):
    """Префикс ED -> (код, такты) или None (нет такой команды — пустая, 8 тактов)."""
    x, y, z = op >> 6, op >> 3 & 7, op & 7
    p, q = y >> 1, y & 1
    pair = [("b", "c"), ("d", "e"), ("h", "l"), None][p]
    if x == 1:
        if z == 0:
            return "v = inp(b << 8 | c); f = f & 1 | SZP[v]" + ("" if y == 6 else f"; {R8[y]} = v"), 12
        if z == 1:
            return f"out(b << 8 | c, {'0' if y == 6 else R8[y]}, t)", 12
        if z == 2:
            v = "sp" if p == 3 else f"({pair[0]} << 8 | {pair[1]})"
            s, n = ("-", 2) if q == 0 else ("+", 0)
            over = "(w ^ v) & (w ^ x)" if q == 0 else "(w ^ x) & (v ^ x)"
            return (f"w = h << 8 | l; v = {v}; x = w {s} v {s} (f & 1); h = x >> 8 & 255; l = x & 255; "
                    f"f = h & 0xA8 | (0 if x & 65535 else 64) | (w ^ v ^ x) >> 8 & 16 | ({over} & 32768) >> 13 | {n} | x >> 16 & 1", 15)
        if z == 3:
            lo, hi = ("sp & 255", "sp >> 8") if p == 3 else (pair[1], pair[0])
            if q == 0:
                return IMM16 + f"; m[w] = {lo}; m[w + 1 & 65535] = {hi}", 20
            return IMM16 + ("; sp = m[w] | m[w + 1 & 65535] << 8" if p == 3 else f"; {lo} = m[w]; {hi} = m[w + 1 & 65535]"), 20
        if z == 4:
            return "v = a; a = 0; " + ALU[2].format(v="v"), 8
        if z == 5:
            return RET + "; iff1 = iff2", 14
        if z == 6:
            return f"im = {(0, 0, 1, 2)[y & 3]}", 8
        return (("i = a", 9), ("r = a", 9), ("a = i; f = f & 1 | SZ[a] | iff2 << 2", 9),
                ("a = (r & 128 | t >> 2 & 127); f = f & 1 | SZ[a] | iff2 << 2", 9),
                ("w = h << 8 | l; v = m[w]; m[w] = v >> 4 | a << 4 & 255; a = a & 240 | v & 15; f = f & 1 | SZP[a]", 18),
                ("w = h << 8 | l; v = m[w]; m[w] = v << 4 & 255 | a & 15; a = a & 240 | v >> 4; f = f & 1 | SZP[a]", 18),
                ("pass", 8), ("pass", 8))[y]
    if x == 2 and z < 4 and y > 3:
        s = "-" if y & 1 else "+"
        hl = f"w = (h << 8 | l) {s} 1; h = w >> 8 & 255; l = w & 255"
        bc = "w = (b << 8 | c) - 1; b = w >> 8 & 255; c = w & 255"
        if z == 0:
            code = (f"v = m[h << 8 | l]; m[d << 8 | e] = v; {hl}; w = (d << 8 | e) {s} 1; d = w >> 8 & 255; e = w & 255; {bc}; "
                    "v += a; f = f & 0xC1 | v & 8 | v << 4 & 32 | (4 if b | c else 0)")
            again = "b | c"
        elif z == 1:
            code = (f"v = m[h << 8 | l]; {hl}; {bc}; x = a - v & 255; y = (a ^ v ^ x) & 16; "
                    "v = x - (y >> 4); f = f & 1 | SZ[x] & 0xC0 | y | v & 8 | v << 4 & 32 | (4 if b | c else 0) | 2")
            again = "(b | c) and x"
        elif z == 2:
            code, again = f"m[h << 8 | l] = 255; {hl}; b = b - 1 & 255; f = SZ[b] | 2", "b"
        else:
            code, again = f"v = m[h << 8 | l]; b = b - 1 & 255; out(b << 8 | c, v, t); {hl}; f = SZ[b] | (v >> 6 & 2)", "b"
        return code + (f"\n    if {again}: pc = pc - 2 & 65535; t += 5" if y > 5 else ""), 16
    return None


def _source():
    names = ", ".join(REGS + ["halted"])
    out = ["def make(out, inp):",
           "  m = bytearray(65536)",
           "  " + " = ".join(REGS) + " = 0", "  halted = False"]

    def fn(name, code):
        out.append(f"  def {name}():\n    nonlocal {names}\n    {code}")
    tables = {"ops": [], "cb": [], "ed": [], "dd": [], "fd": [], "xcb": []}
    for op in range(256):
        if op not in (0xCB, 0xDD, 0xED, 0xFD):
            fn(f"o{op}", _main(op))
        fn(f"cb{op}", f"t += {(12 if op >> 6 == 1 else 15) if op & 7 == 6 else 8}; " + _cb(op))
        fn(f"x{op}", f"t += {16 if op >> 6 == 1 else 19}; " + _cb(op, True))
        ed = _ed(op)
        fn(f"e{op}", f"t += {ed[1]}; {ed[0]}" if ed else "t += 8")
        tables["cb"].append(f"cb{op}")
        tables["ed"].append(f"e{op}")
        tables["xcb"].append(f"x{op}")
        tables["ops"].append({0xCB: "pcb", 0xDD: "pdd", 0xED: "ped", 0xFD: "pfd"}.get(op, f"o{op}"))
        for pre, hi, lo in (("dd", "ixh", "ixl"), ("fd", "iyh", "iyl")):
            plain = None if op in (0xCB, 0xDD, 0xED, 0xFD) else _main(op)
            code = None if plain is None else _main(op, hi, lo)
            if op == 0xEB:
                code = plain
            if op == 0xCB:
                fn(f"{pre}{op}", f"v = m[pc]; w = ({hi} << 8 | {lo}) + (v ^ 128) - 128 & 65535; "
                                 "v = m[pc + 1 & 65535]; pc = pc + 2 & 65535; xcb[v]()")
                tables[pre].append(f"{pre}{op}")
            elif code is None:                        # DD DD, DD ED…: первый префикс ничего не делает
                tables[pre].append(tables["ops"][op])
            elif code == plain:
                tables[pre].append(f"o{op}")
            else:
                fn(f"{pre}{op}", code)
                tables[pre].append(f"{pre}{op}")
    fetch = "v = m[pc]; pc = pc + 1 & 65535; "
    fn("pcb", fetch + "cb[v]()")
    fn("ped", fetch + "ed[v]()")
    for p in ("dd", "fd"):
        fn("p" + p, fetch + f"t += T[v] + 4; {p}[v]()")
    for n, items in tables.items():
        out.append(f"  {n} = ({', '.join(items)})")
    # w — общий адрес для DDCB: команда берёт его из внешней функции
    out.append(f"""  def run(until):
    nonlocal {names}
    o, mem, cyc = ops, m, T
    while t < until:
        if halted:
            t += (until - t + 3) // 4 * 4
            return
        op = mem[pc]
        pc = pc + 1 & 65535
        t += cyc[op]
        o[op]()
  def interrupt():
    nonlocal {names}
    if not iff1:
        return False
    halted = False
    iff1 = iff2 = 0
    {PUSH.format(h="pc >> 8", l="pc & 255")}
    if im == 2:
        w = i << 8 | 255
        pc = m[w] | m[w + 1 & 65535] << 8
        t += 19
    else:
        pc = 0x38
        t += 13
    return True
  def regs():
    return {{{', '.join(f'"{n}": {n}' for n in REGS + ['halted'])}}}
  def put(new):
    nonlocal {names}
    {'; '.join(f'{n} = new.get("{n}", {n})' for n in REGS + ['halted'])}
  return Cpu(m, run, interrupt, regs, put)
""")
    text = "\n".join(out)
    # v и w, переданные из разбора префикса в xcb, — общие; в остальных командах они местные
    return text.replace("  halted = False\n", "  halted = False\n  w = 0\n", 1)


class Cpu:
    def __init__(self, mem, run, interrupt, regs, put):
        self.mem, self.run, self.interrupt, self.regs, self._put = mem, run, interrupt, regs, put

    def set(self, **r):
        self._put(r)


_make = None


def make(out, inp=lambda port: 255) -> Cpu:
    global _make
    if _make is None:
        import re
        text = _source()
        # общий адрес w нужен только DDCB/FDCB: там объявляем его nonlocal
        for name in [f"x{i}" for i in range(256)] + ["dd203", "fd203"]:
            text = re.sub(rf"(def {name}\(\):\n    nonlocal )", r"\1w, ", text, count=1)
        space = {"SZ": SZ, "SZP": SZP, "INC": INC, "DEC": DEC, "T": T, "Cpu": Cpu}
        exec(compile(text, "z80-generated", "exec"), space)
        _make = space["make"]
    return _make(out, inp)
