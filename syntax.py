"""Подсветка синтаксиса для F3 (режим 2) — часть без Qt.

pygments один раз разбирает весь текст на токены, а мы раскладываем их по строкам:
{номер строки: [(начало, длина, тип токена), ...]}. Дальше QSyntaxHighlighter в viewer.py
для каждой строки (блока Qt) просто красит готовые куски — без повторного разбора.

Тонкость: позиции внутри строки у Qt считаются в UTF-16 (эмодзи и прочие символы вне BMP
занимают 2 единицы), а у Python — в символах. Поэтому длины считаем в UTF-16.
"""
try:
    from pygments.lexers import get_lexer_by_name, get_lexer_for_filename, guess_lexer
    from pygments.lexers.special import TextLexer
    from pygments.styles import get_style_by_name
    from pygments.util import ClassNotFound
    AVAILABLE = True
except ImportError:                     # без pygments режим 2 для кода просто недоступен
    AVAILABLE = False

HIGHLIGHT_LIMIT = 2 << 20               # больше — показываем без подсветки: pygments на мегабайтах думает секунды
NOT_CODE = {"Text only", "Markdown"}    # для них режим 2 — это не подсветка


def _opts():
    # stripnl/ensurenl по умолчанию обрезают/добавляют переводы строк — это сдвинет позиции
    return dict(stripnl=False, ensurenl=False, stripall=False)


def lexer_for(path: str, sample: str):
    """Лексер по имени файла; для файлов без расширения со shebang — по содержимому."""
    if not AVAILABLE:
        return None
    if path.lower().endswith(".inc"):            # Pygments считает .inc POV-Ray; у нас это PHP или NASM
        head = sample[:4096].lstrip()
        return lexer_by_name("php" if head.startswith("<?") or "<?php" in head else "nasm")
    try:
        lx = get_lexer_for_filename(path, **_opts())
    except ClassNotFound:
        if not sample.startswith("#!"):
            return None
        try:
            lx = guess_lexer(sample[:4096], **_opts())
        except ClassNotFound:
            return None
    if isinstance(lx, TextLexer) or lx.name in NOT_CODE:
        return None
    return lx


def lexer_by_name(name: str):
    """Лексер по языку блока ```lang (python, bash, sql, php…); неизвестный — None."""
    if not AVAILABLE or not name:
        return None
    try:
        lx = get_lexer_by_name(name.strip().lower(), **_opts())
    except ClassNotFound:
        return None
    return None if isinstance(lx, TextLexer) else lx


def normalize(text: str) -> str:
    """Qt превращает \\r\\n в разделитель абзаца; приводим заранее, чтобы строки совпали."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _u16(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


def token_spans(text: str, lexer) -> dict[int, list[tuple[int, int, object]]]:
    spans: dict[int, list] = {}
    line, col = 0, 0
    for ttype, value in lexer.get_tokens(text):
        parts = value.split("\n")
        for i, part in enumerate(parts):
            if i:                        # токен перешёл на следующую строку (комментарий, строка в """)
                line, col = line + 1, 0
            if part:
                n = _u16(part)
                if ttype is not None and str(ttype) != "Token.Text":
                    spans.setdefault(line, []).append((col, n, ttype))
                col += n
    return spans


def style_table(name: str | None = None) -> dict:
    """{тип токена: (цвет '#rrggbb' | None, жирный, курсив)}. Без имени — стиль текущей темы
    (светлая — default, тёмная — monokai), чтобы цвета читались на фоне."""
    if name is None:
        try:
            from theme import C
            name = C.PYGMENTS
        except ImportError:                     # без Qt (тесты) — светлый
            name = "default"
    st = get_style_by_name(name)
    res = {}
    for ttype, d in st:
        color = f"#{d['color']}" if d["color"] else None
        if color or d["bold"] or d["italic"]:
            res[ttype] = (color, d["bold"], d["italic"])
    return res


def style_for(table: dict, ttype):
    """Стиль ищется вверх по иерархии: Name.Function.Magic -> Name.Function -> Name."""
    while ttype is not None:
        if ttype in table:
            return table[ttype]
        ttype = ttype.parent
    return None
