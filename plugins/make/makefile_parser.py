"""Цели Makefile — статическим разбором текста, без запуска make.

`make -qp` знает цели точнее (с include и сгенерированными), но он выполняет $(shell …) из
Makefile — то есть запускал бы чужой код просто от нажатия F9. Поэтому только текст.
"""
import re

NAMES = ("GNUmakefile", "makefile", "Makefile")        # порядок, в котором их ищет GNU make

_ASSIGN = re.compile(r"^\s*(?:export\s+|override\s+)?[A-Za-z_][\w.\-]*\s*(?:\?|\+|::?|!)?=")
_DIRECTIVE = re.compile(r"^\s*(?:-?include|sinclude|ifeq|ifneq|ifdef|ifndef|else|endif|export|unexport|"
                        r"vpath|override|undefine)\b")
_DEFAULT_GOAL = re.compile(r"^\s*\.DEFAULT_GOAL\s*(?::?:?=|\?=)\s*(\S+)")


def _logical_lines(text):
    """Склеить строки с переносом '\\' в конце."""
    buf = ""
    for raw in text.splitlines():
        if raw.endswith("\\") and not raw.startswith("\t"):
            buf += raw[:-1] + " "
            continue
        yield buf + raw
        buf = ""
    if buf:
        yield buf


def parse_targets(text: str):
    """[(цель, подсказка)] в порядке файла и цель по умолчанию.

    Берём явные цели правил; пропускаем рецепты (строки с TAB), присваивания, define…endef,
    шаблонные (%), с переменными ($), служебные (.PHONY, .SUFFIXES…).
    Подсказка — из комментария '## текст' в строке правила (частое соглашение для `make help`)."""
    targets, seen, default_goal = [], set(), None
    in_define = False
    for line in _logical_lines(text):
        if line.startswith("\t"):
            continue
        stripped = line.strip()
        if in_define:
            if stripped.startswith("endef"):
                in_define = False
            continue
        if re.match(r"^(?:override\s+|export\s+)?define\b", stripped):
            in_define = True
            continue
        if not stripped or stripped.startswith("#"):
            continue
        m = _DEFAULT_GOAL.match(line)
        if m:
            default_goal = m.group(1)
            continue
        if _ASSIGN.match(line) or _DIRECTIVE.match(line):
            continue
        help_text = ""
        if "##" in line:
            line, help_text = line.split("##", 1)
            help_text = help_text.strip()
        line = line.split("#", 1)[0]
        if ":" not in line:
            continue
        head = line.split(":", 1)[0]
        if "=" in head:                       # «a = b:c» — это присваивание
            continue
        for name in head.split():
            if name.startswith(".") or "%" in name or "$" in name or name in seen:
                continue
            seen.add(name)
            targets.append((name, help_text))
    if default_goal is None and targets:
        default_goal = targets[0][0]
    return targets, default_goal
