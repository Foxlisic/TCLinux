"""Тема оформления: «как в системе», светлая, тёмная.

Цвета, которые рисуем сами (курсор, заголовки панелей, подложки кода…), лежат в C — общий
объект: модули читают theme.C.XXX в момент рисования, поэтому смена темы на лету = поменять
поля C, палитру приложения и перерисовать открытые окна (MainWindow.retheme).

Тёмная тема — стиль Fusion + своя палитра: системный стиль (GTK/Breeze) может игнорировать
палитру и рисовать светлые кнопки на тёмном фоне. Светлая — системный стиль, как раньше.

Заодно стиль-обёртка AltNavStyle: одиночное нажатие Alt переводит фокус в главное меню
(в Linux-стилях Qt это по умолчанию выключено).
"""
from contextlib import contextmanager
from types import SimpleNamespace

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPalette, QPen
from PySide6.QtWidgets import QProxyStyle, QStyle, QStyleFactory

MODES = [("system", "Как в системе"), ("light", "Светлая"), ("dark", "Тёмная")]

LIGHT = dict(
    BG="#FFFFFF", TEXT="#000000", ALT_BASE="#F6F6F6", CHECK_BORDER="#8A8A8A",
    FG_FILE="#000000", FG_DIR="#000000", FG_MARKED="#E00000", FG_HIDDEN="#8A8A8A",
    ACTIVE_HDR="#0A246A", INACTIVE_HDR="#808080",
    CURSOR_ACTIVE="#0A246A", CURSOR_ACTIVE_TEXT="#FFFFFF",
    CURSOR_INACTIVE="#DCDCDC", CURSOR_INACTIVE_TEXT="#000000",
    MARKED_ON_CURSOR="#FFD24A",
    REMOTE_ACTIVE_HDR="#1E6B3A", REMOTE_INACTIVE_HDR="#7A9A84", REMOTE_TAB_BG=(150, 220, 160, 90),
    DB_ACTIVE_HDR="#5B3A86", DB_INACTIVE_HDR="#9A8AAE", DB_TAB_BG=(190, 160, 230, 90),
    ARC_ACTIVE_HDR="#8A5A00", ARC_INACTIVE_HDR="#B09A74", ARC_TAB_BG=(235, 195, 120, 90),
    LIST_ACTIVE_HDR="#00796B", LIST_INACTIVE_HDR="#7FA8A3", LIST_TAB_BG=(100, 200, 190, 80),
    # пометки плагинов в панели (plugin_api.STATUS_TAGS)
    ST_MODIFIED="#B35C00", ST_ADDED="#0B7A2A", ST_RENAMED="#0B7A2A", ST_UNTRACKED="#1F5FBF",
    ST_CONFLICT="#C00000", ST_IGNORED="#A0A0A0", ST_CHANGED_INSIDE="#B35C00",
    WRITABLE_FG="#0B6623", SYSTEM_FG="#8A8A8A", NULL_FG="#9A9A9A",
    INLINE_CODE_BG="#ECECEC", CODE_BLOCK_BG="#F5F5F5", CODE_BORDER="#E0E0E0",
    HEX_DIM="#808080", HEX_ASCII="#0050A0", FOUND_BG="#FFE070", FOUND_TEXT="#000000",
    SORT_BG=(0, 0, 0, 34), SORT_SHADOW=(0, 0, 0, 120), SORT_LIGHT=(255, 255, 255, 200),   # колонка сортировки
    PIN="#8A8A8A",                             # полоска закреплённой вкладки
    FOLD_BG="#DDF3C4", FOLD_FG="#2E5A12",      # свёрнутые файлы (folds.py)
    ERROR="#B00020", HINT="#808080", DB_TEXT="#5B3A86",
    BANNER_BG="#EAF4EA", BANNER_BORDER="#9CC79C",
    PYGMENTS="default",
)

DARK = dict(
    BG="#1E1F22", TEXT="#DCDCDC", ALT_BASE="#26282B", CHECK_BORDER="#8A8D93",
    FG_FILE="#DCDCDC", FG_DIR="#E8E8E8", FG_MARKED="#FF6B6B", FG_HIDDEN="#7D8085",
    ACTIVE_HDR="#2F5FA8", INACTIVE_HDR="#4A4D52",
    CURSOR_ACTIVE="#2F5FA8", CURSOR_ACTIVE_TEXT="#FFFFFF",
    CURSOR_INACTIVE="#3A3D42", CURSOR_INACTIVE_TEXT="#DCDCDC",
    MARKED_ON_CURSOR="#FFD24A",
    REMOTE_ACTIVE_HDR="#2E7D4A", REMOTE_INACTIVE_HDR="#3F5A48", REMOTE_TAB_BG=(80, 170, 100, 70),
    DB_ACTIVE_HDR="#7550A8", DB_INACTIVE_HDR="#54496A", DB_TAB_BG=(150, 110, 210, 70),
    ARC_ACTIVE_HDR="#9A6A10", ARC_INACTIVE_HDR="#5E5040", ARC_TAB_BG=(200, 150, 60, 70),
    LIST_ACTIVE_HDR="#1F8A80", LIST_INACTIVE_HDR="#3E5C59", LIST_TAB_BG=(60, 170, 160, 70),
    ST_MODIFIED="#E6A045", ST_ADDED="#5FD47A", ST_RENAMED="#5FD47A", ST_UNTRACKED="#7FB2F0",
    ST_CONFLICT="#FF6B6B", ST_IGNORED="#6E7176", ST_CHANGED_INSIDE="#E6A045",
    WRITABLE_FG="#5FD47A", SYSTEM_FG="#7D8085", NULL_FG="#6E7176",
    INLINE_CODE_BG="#33363B", CODE_BLOCK_BG="#26282C", CODE_BORDER="#3A3D42",
    HEX_DIM="#7D8085", HEX_ASCII="#7FB2F0", FOUND_BG="#8A6D00", FOUND_TEXT="#FFFFFF",
    SORT_BG=(0, 0, 0, 50), SORT_SHADOW=(0, 0, 0, 200), SORT_LIGHT=(255, 255, 255, 40),
    PIN="#C4C7CC",
    FOLD_BG="#34481F", FOLD_FG="#C9EBA6",
    ERROR="#FF6B6B", HINT="#9A9DA3", DB_TEXT="#B79BE0",
    BANNER_BG="#23382A", BANNER_BORDER="#3F6B4C",
    PYGMENTS="monokai",
)

C = SimpleNamespace()
_state = {"mode": "system", "kind": None, "native_style": None}


def _fill(table):
    for k, v in table.items():
        if k == "PYGMENTS":
            setattr(C, k, v)
        elif isinstance(v, tuple):
            setattr(C, k, QColor(*v))
        else:
            setattr(C, k, QColor(v))
    C.dark = table is DARK


_fill(LIGHT)                      # до QApplication тоже есть рабочие цвета (тесты, импорт)


def system_is_dark() -> bool:
    try:                          # Qt 6.5+
        return QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
    except AttributeError:
        app = QGuiApplication.instance()
        return bool(app) and app.palette().window().color().lightness() < 128


def resolve(mode: str) -> str:
    if mode == "dark" or (mode == "system" and system_is_dark()):
        return "dark"
    return "light"


class AltNavStyle(QProxyStyle):
    """Обычный стиль, но Alt (нажать и отпустить) — в меню, как в Windows/TC."""

    def styleHint(self, hint, option=None, widget=None, data=None):
        if hint == QStyle.SH_MenuBar_AltKeyNavigation:
            return 1
        return super().styleHint(hint, option, widget, data)

    def drawPrimitive(self, element, option, painter, widget=None):
        super().drawPrimitive(element, option, painter, widget)
        # в тёмной теме Fusion рисует рамку флажка почти цветом фона — пустой флажок не виден
        if C.dark and element in (QStyle.PE_IndicatorCheckBox, QStyle.PE_IndicatorItemViewItemCheck):
            painter.save()
            painter.setRenderHint(QPainter.Antialiasing, False)
            painter.setPen(QPen(C.CHECK_BORDER, 1))
            painter.setBrush(Qt.NoBrush)
            painter.drawRect(option.rect.adjusted(0, 0, -1, -1))
            painter.restore()


def _dark_palette():
    t = C
    pal = QPalette()
    win, btn = QColor("#2B2D30"), QColor("#35373B")
    for g in (QPalette.Active, QPalette.Inactive):
        for role, col in ((QPalette.Window, win), (QPalette.WindowText, t.TEXT), (QPalette.Base, t.BG),
                          (QPalette.AlternateBase, t.ALT_BASE), (QPalette.Text, t.TEXT),
                          (QPalette.Button, btn), (QPalette.ButtonText, t.TEXT),
                          (QPalette.ToolTipBase, QColor("#3C3F41")), (QPalette.ToolTipText, t.TEXT),
                          (QPalette.PlaceholderText, QColor("#7D8085")),
                          (QPalette.Highlight, t.CURSOR_ACTIVE), (QPalette.HighlightedText, QColor("#FFFFFF")),
                          (QPalette.Link, QColor("#6EA8FE")), (QPalette.LinkVisited, QColor("#B79BE0")),
                          (QPalette.BrightText, QColor("#FF6B6B")), (QPalette.Light, QColor("#4A4D52")),
                          (QPalette.Midlight, QColor("#3F4246")), (QPalette.Mid, QColor("#2A2C2F")),
                          (QPalette.Dark, QColor("#1A1B1D")), (QPalette.Shadow, QColor("#000000"))):
            pal.setColor(g, role, col)
    dis = QColor("#6E7176")
    pal.setColor(QPalette.Disabled, QPalette.Window, win)
    pal.setColor(QPalette.Disabled, QPalette.Base, QColor("#26282B"))
    pal.setColor(QPalette.Disabled, QPalette.Button, btn)
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText, QPalette.HighlightedText):
        pal.setColor(QPalette.Disabled, role, dis)
    return pal


def apply(app, mode: str) -> str:
    """Применить тему к приложению; вернуть фактическую: 'light' | 'dark'."""
    if _state["native_style"] is None:
        _state["native_style"] = app.style().name()     # что было до нас — вернём при «светлой»
        _state["native_palette"] = QPalette(app.palette())
    _state["mode"] = mode
    kind = resolve(mode)
    _fill(DARK if kind == "dark" else LIGHT)
    base = QStyleFactory.create("Fusion" if kind == "dark" else _state["native_style"]) \
        or QStyleFactory.create("Fusion")
    app.setStyle(AltNavStyle(base))
    if kind == "dark":
        app.setPalette(_dark_palette())
    else:                         # системная палитра, но поля ввода и списки белые (тема рисует их
        # серыми — выглядят заблокированными); Disabled не трогаем — такие поля должны остаться серыми
        pal = QPalette(_state["native_palette"])
        for g in (QPalette.Active, QPalette.Inactive):
            pal.setColor(g, QPalette.Base, C.BG)
            pal.setColor(g, QPalette.AlternateBase, C.ALT_BASE)
            pal.setColor(g, QPalette.Text, C.TEXT)
        app.setPalette(pal)
    _state["kind"] = kind
    return kind


@contextmanager
def light_colors():
    """Временно светлые цвета (печать в PDF из тёмной темы: подложки кода, подсветка — для бумаги)."""
    was_dark = C.dark
    _fill(LIGHT)
    try:
        yield
    finally:
        if was_dark:
            _fill(DARK)


def current_mode() -> str:
    return _state["mode"]


def css(color: QColor) -> str:
    return color.name()
