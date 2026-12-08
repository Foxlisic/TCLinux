"""Меню с клавиатуры в любой раскладке: мнемоники, Alt+буква, буква в открытом меню. Нужен PySide6."""
import os, sys
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
try:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QLineEdit, QMainWindow
except ImportError:
    print("menukeys skip (нет PySide6)")
    sys.exit(0)
import menukeys, theme

M = menukeys
assert M.mnemonic("&Файлы") == "ф" and M.mnemonic("Спр&авка") == "а" and M.mnemonic("A && B") is None
assert M.mnemonic("Tom && &Jerry") == "j" and M.mnemonic("без") is None

app = QApplication.instance() or QApplication([])
theme.apply(app, "light")
M.LayoutMnemonics.install(app)
w = QMainWindow(); ed = QLineEdit(); w.setCentralWidget(ed)
hits = []
files = w.menuBar().addMenu("&Файлы"); files.addAction("&Копировать", lambda: hits.append("copy"))
helpm = w.menuBar().addMenu("Спр&авка"); helpm.addAction("&О программе", lambda: hits.append("about"))
w.show(); ed.setFocus()


def pump():
    for _ in range(5):
        app.processEvents(); QTest.qWait(10)


def popup():
    p = app.activePopupWidget()
    return p.title() if p else None


pump()
QTest.keyClick(ed, Qt.Key_F, Qt.AltModifier); pump()          # английская раскладка: F = «а»
assert popup() == "Спр&авка", popup()
QTest.keyClick(app.activePopupWidget(), Qt.Key_J); pump()     # J = «о»
assert hits == ["about"] and popup() is None and app.focusWidget() is ed
QTest.keyClick(ed, Qt.Key_A, Qt.AltModifier); pump()          # A = «ф»
assert popup() == "&Файлы", popup()
QTest.keyClick(app.activePopupWidget(), Qt.Key_Escape); pump()
QTest.keyClick(app.activePopupWidget() or w.menuBar(), Qt.Key_Escape); pump()
assert isinstance(app.style(), theme.AltNavStyle)   # стиль-обёртка на месте
QTest.keyPress(ed, Qt.Key_Alt); QTest.keyRelease(ed, Qt.Key_Alt); pump()   # одиночный Alt — в меню
assert w.menuBar().activeAction() is not None
QTest.keyClick(w.menuBar(), Qt.Key_Escape); pump()
print("menukeys ok")
