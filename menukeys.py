"""Меню с клавиатуры в любой раскладке.

Qt сам умеет: Alt (нажать-отпустить) — в меню (включено стилем theme.AltNavStyle), стрелки, Enter, Esc
и подчёркнутые буквы (&Файлы). Но буква сравнивается с символом *текущей* раскладки: в английской
Alt+A не откроет «Спр&авка», а внутри меню «к» не нажмётся как «r». Здесь — фильтр на всё
приложение: буква ищется и как есть, и как та же клавиша в другой раскладке (QWERTY ↔ ЙЦУКЕН).

- Alt+буква где угодно в окне с меню — открыть пункт верхнего меню. Перехватываем ShortcutOverride:
  тогда родная мнемоника Qt не срабатывает параллельно (в русской раскладке Qt ещё и сам
  подставляет латинскую клавишу — две совпавшие клавиши дали бы «неоднозначно» и ничего).
- Буква в открытом меню или в меню-строке после Alt — выбрать пункт (как Enter на нём).
"""
from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication, QMainWindow, QMenu, QMenuBar

EN = "qwertyuiop[]asdfghjkl;'zxcvbnm,.`"
RU = "йцукенгшщзхъфывапролджэячсмитьбюё"
_SWAP = {**dict(zip(EN, RU)), **dict(zip(RU, EN))}


def mnemonic(text: str) -> str | None:
    """Буква после одиночного & ('&&' — просто амперсанд)."""
    i = 0
    while True:
        i = text.find("&", i)
        if i < 0 or i + 1 >= len(text):
            return None
        if text[i + 1] != "&":
            return text[i + 1].lower()
        i += 2


def key_chars(ev) -> list:
    """Какие буквы может значить нажатая клавиша: сначала сама, потом та же физическая клавиша
    в другой раскладке (A ↔ Ф: в английской Alt+A откроет «&Файлы»)."""
    chars = []
    t = ev.text()
    if t and len(t) == 1 and t.isprintable():
        chars.append(t.lower())
    k = ev.key()
    if 0x20 < k < 0x110000 and k not in (Qt.Key_Alt, Qt.Key_Meta):
        chars.append(chr(k).lower())
    chars += [_SWAP[c] for c in chars if c in _SWAP]
    return list(dict.fromkeys(chars))


def find_action(actions, chars):
    live = [a for a in actions if a.isVisible() and a.isEnabled() and not a.isSeparator()]
    for c in chars:                       # точное совпадение важнее двойника из другой раскладки
        for a in live:
            if mnemonic(a.text()) == c:
                return a
    return None


class LayoutMnemonics(QObject):
    _inst = None

    @classmethod
    def install(cls, app=None):
        app = app or QApplication.instance()
        if cls._inst is None:
            cls._inst = cls(app)
            app.installEventFilter(cls._inst)
        return cls._inst

    def __init__(self, parent):
        super().__init__(parent)
        self._eat = None                  # клавиша, чей KeyPress/KeyRelease уже обработан через Override

    def eventFilter(self, obj, ev):
        et = ev.type()
        if et in (QEvent.KeyPress, QEvent.KeyRelease) and self._eat is not None:
            if ev.key() == self._eat:
                if et == QEvent.KeyRelease:
                    self._eat = None
                return True
        if et == QEvent.ShortcutOverride and ev.modifiers() == Qt.AltModifier:
            return self._alt_letter(obj, ev)
        if et == QEvent.KeyPress and isinstance(obj, (QMenu, QMenuBar)) \
                and not ev.modifiers() & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier):
            return self._in_menu(obj, ev)
        return False

    def _alt_letter(self, obj, ev):
        if not hasattr(obj, "window"):
            return False
        if getattr(obj, "raw_keys", False):
            return False                  # консоль: Alt+буква — программе в ней (Alt+. в bash, Alt+F в mc)
        win = obj.window()
        if isinstance(obj, QMenu) or not isinstance(win, QMainWindow) or win.menuWidget() is None:
            return False
        mb = win.menuBar()
        a = find_action(mb.actions(), key_chars(ev))
        if a is None:
            return False
        ev.accept()                       # родную мнемонику и прочие шорткаты — не запускать
        self._eat = ev.key()              # следом придёт KeyPress этой клавиши — проглотить
        QTimer.singleShot(0, lambda: mb.setActiveAction(a))
        return True

    def _in_menu(self, obj, ev):
        if ev.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Escape, Qt.Key_Space, Qt.Key_Tab,
                        Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down, Qt.Key_Home, Qt.Key_End):
            return False
        a = find_action(obj.actions(), key_chars(ev))
        if a is None:
            return False
        if isinstance(obj, QMenuBar):
            obj.setActiveAction(a)        # открывает его выпадающее меню
        else:
            obj.setActiveAction(a)
            # Enter — Qt сам: пункт сработает, цепочка меню закроется, подменю откроется
            QApplication.sendEvent(obj, QKeyEvent(QEvent.KeyPress, Qt.Key_Return, Qt.NoModifier))
        return True
