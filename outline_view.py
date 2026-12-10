"""Панель «Структура» в просмотрщике F3: дерево символов справа, фильтр, переход к строке,
подсветка символа, где сейчас текст. Откуда символы — решает viewer.py (плагины, заголовки md)."""
from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (QDockWidget, QHeaderView, QLineEdit, QTreeWidget, QTreeWidgetItem,
                               QTreeWidgetItemIterator, QVBoxLayout, QWidget)

import outline
from theme import C

ROLE = Qt.UserRole + 1

# буква значка и «семейство» цвета
BADGE = {
    "namespace": ("N", "space"), "module": ("M", "space"), "package": ("P", "space"),
    "class": ("C", "type"), "interface": ("I", "type"), "trait": ("T", "type"), "enum": ("E", "type"),
    "struct": ("S", "type"), "union": ("U", "type"), "typedef": ("≡", "type"),
    "function": ("ƒ", "func"), "method": ("m", "func"), "prototype": ("ƒ", "proto"), "task": ("t", "func"),
    "property": ("p", "data"), "constant": ("c", "data"), "macro": ("#", "data"), "variable": ("v", "data"),
    "instance": ("i", "inst"), "label": ("L", "func"), "heading": ("H", "head"), "other": ("•", "proto"),
}
COLORS = {   # светлая / тёмная
    "space": ("#7B3FA0", "#C38FE0"), "type": ("#B86A00", "#E5A050"), "func": ("#1565C0", "#6CB4FF"),
    "proto": ("#78909C", "#90A4AE"), "data": ("#00796B", "#4DD0C0"), "inst": ("#2E7D32", "#81C784"),
    "head": ("#455A64", "#B0BEC5"),
}
KIND_RU = {
    "namespace": "пространство имён", "module": "модуль", "package": "пакет", "class": "класс",
    "interface": "интерфейс", "trait": "трейт", "enum": "перечисление", "struct": "структура",
    "union": "объединение", "typedef": "тип", "function": "функция", "method": "метод",
    "prototype": "объявление", "task": "задача (task)", "property": "свойство", "constant": "константа",
    "macro": "макрос", "variable": "переменная", "instance": "экземпляр", "label": "метка", "heading": "заголовок",
    "other": "символ",
}
_icons: dict = {}


def icon(kind: str) -> QIcon:
    key = (kind, C.dark)
    if key not in _icons:
        letter, fam = BADGE.get(kind, BADGE["other"])
        color = QColor(COLORS[fam][1 if C.dark else 0])
        pm = QPixmap(32, 32)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        p.drawRoundedRect(QRectF(2, 2, 28, 28), 7, 7)
        f = QFont()
        f.setPixelSize(20)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor("#FFFFFF") if not C.dark else QColor("#1E1E1E"))
        p.drawText(QRectF(2, 1, 28, 28), Qt.AlignCenter, letter)
        p.end()
        _icons[key] = QIcon(pm)
    return _icons[key]


class OutlineDock(QDockWidget):
    """jump(символ) — сигнал «перейти»; focus_text — Enter: перейти и вернуть фокус тексту."""
    jump = Signal(object, bool)

    def __init__(self, parent=None):
        super().__init__("Структура", parent)
        self.setObjectName("outline")
        self.setFeatures(QDockWidget.DockWidgetClosable | QDockWidget.DockWidgetMovable)
        self.setAllowedAreas(Qt.LeftDockWidgetArea | Qt.RightDockWidgetArea)
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        self.filter = QLineEdit()
        self.filter.setPlaceholderText("Фильтр…")
        self.filter.setClearButtonEnabled(True)
        self.filter.textChanged.connect(self.apply_filter)
        self.filter.installEventFilter(self)
        lay.addWidget(self.filter)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setColumnCount(2)                 # имя | (сколько внутри) — у свёрнутых
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.tree.itemExpanded.connect(self._count_label)
        self.tree.itemCollapsed.connect(self._count_label)
        self.tree.setUniformRowHeights(True)
        self.tree.setExpandsOnDoubleClick(False)
        self.tree.itemClicked.connect(lambda it, _c: self._go(it, False))
        self.tree.itemActivated.connect(lambda it, _c: self._go(it, True))
        self.tree.installEventFilter(self)
        lay.addWidget(self.tree, 1)
        self.setWidget(box)
        self.symbols = []
        self._by_id = {}

    # ---------- данные ----------
    def set_symbols(self, tree, note=""):
        self.symbols = tree
        self._by_id = {}
        self.tree.clear()

        def add(parent, items):
            for s in items:
                it = QTreeWidgetItem([s["name"]])
                it.setIcon(0, icon(s["kind"]))
                it.setData(0, ROLE, s)
                tip = f"{KIND_RU.get(s['kind'], s['kind'])}, строка {s['line']}"
                if s.get("detail"):
                    tip += f"\n{s['name']}{s['detail'] if s['detail'].startswith('(') else ' ' + s['detail']}"
                it.setToolTip(0, tip)
                it.setForeground(1, QColor(C.HINT))
                it.setTextAlignment(1, Qt.AlignRight | Qt.AlignVCenter)
                self._by_id[id(s)] = it
                (parent.addChild(it) if parent else self.tree.addTopLevelItem(it))
                add(it, s["children"])
        self.tree.setUpdatesEnabled(False)
        add(None, tree)
        self.tree.collapseAll()                     # по умолчанию свёрнуто, у свёрнутых — (число)
        it = QTreeWidgetItemIterator(self.tree)
        while it.value():
            self._count_label(it.value())
            it += 1
        self.tree.setUpdatesEnabled(True)
        self.setWindowTitle(f"Структура ({outline.count(tree)})" if tree else "Структура")
        if not tree:
            it = QTreeWidgetItem([note or "Символов нет"])
            it.setFlags(Qt.NoItemFlags)
            self.tree.addTopLevelItem(it)
        if self.filter.text():
            self.apply_filter(self.filter.text())

    @staticmethod
    def _count_label(item):
        """«(5)» — сколько внутри (только следующий уровень); у раскрытого — пусто."""
        n = item.childCount()
        item.setText(1, f"({n})" if n and not item.isExpanded() else "")

    def apply_filter(self, text):
        needle = text.strip().lower()
        it = QTreeWidgetItemIterator(self.tree, QTreeWidgetItemIterator.All)
        items = []
        while it.value():
            items.append(it.value())
            it += 1
        # снизу вверх: родитель виден, если виден кто-то из детей
        for item in reversed(items):
            s = item.data(0, ROLE)
            own = not needle or (s is not None and needle in s["name"].lower())
            kids = any(not item.child(i).isHidden() for i in range(item.childCount()))
            item.setHidden(not (own or kids))
            if needle and kids:
                item.setExpanded(True)

    # ---------- где сейчас текст ----------
    def mark_line(self, line: int):
        chain = outline.path_at(self.symbols, line)
        item = None
        for s in chain:                             # глубже свёрнутого не лезем: свёрнутое не раскрываем
            item = self._by_id.get(id(s))
            if item is None or not item.isExpanded():
                break
        if item is None or item is self.tree.currentItem():
            return
        self.tree.blockSignals(True)
        self.tree.setCurrentItem(item)
        self.tree.scrollToItem(item)
        self.tree.blockSignals(False)

    # ---------- клавиши / переход ----------
    def _go(self, item, focus_text):
        s = item.data(0, ROLE) if item else None
        if s is not None:
            self.jump.emit(s, focus_text)

    def eventFilter(self, obj, ev):
        if ev.type() == ev.Type.KeyPress:
            k = ev.key()
            if obj is self.filter:
                if k in (Qt.Key_Down, Qt.Key_Return, Qt.Key_Enter):
                    self.tree.setFocus()
                    first = next((self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())
                                  if not self.tree.topLevelItem(i).isHidden()), None)
                    if first and (self.tree.currentItem() is None or self.tree.currentItem().isHidden()):
                        self.tree.setCurrentItem(first)
                    if k != Qt.Key_Down:
                        self._go(self.tree.currentItem(), True)
                    return True
                if k == Qt.Key_Escape and self.filter.text():
                    self.filter.clear()
                    return True
        return super().eventFilter(obj, ev)
