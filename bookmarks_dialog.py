"""Управление закладками: таблица «имя / путь», правится прямо в ячейках."""
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QDialogButtonBox, QHBoxLayout,
                               QHeaderView, QPushButton, QTableWidget, QTableWidgetItem,
                               QVBoxLayout)


class BookmarksDialog(QDialog):
    def __init__(self, bookmarks: list[dict], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Закладки")
        self.resize(700, 400)

        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["Имя", "Путь"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        for b in bookmarks:
            self._append(b["name"], b["path"])

        side = QVBoxLayout()
        for title, fn in [("Вверх", lambda: self._move(-1)), ("Вниз", lambda: self._move(1)),
                          ("Удалить", self._delete)]:
            btn = QPushButton(title)
            btn.clicked.connect(lambda _=False, f=fn: f())
            side.addWidget(btn)
        side.addStretch(1)

        row = QHBoxLayout()
        row.addWidget(self.table, 1)
        row.addLayout(side)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        lay = QVBoxLayout(self)
        lay.addLayout(row, 1)
        lay.addWidget(buttons)
        if bookmarks:
            self.table.selectRow(0)

    def _append(self, name, path):
        r = self.table.rowCount()
        self.table.insertRow(r)
        self.table.setItem(r, 0, QTableWidgetItem(name))
        self.table.setItem(r, 1, QTableWidgetItem(path))

    def _row(self):
        return self.table.currentRow()

    def _take(self, r):
        return [self.table.item(r, c).text() for c in (0, 1)]

    def _move(self, delta):
        r = self._row()
        t = r + delta
        if r < 0 or not 0 <= t < self.table.rowCount():
            return
        a, b = self._take(r), self._take(t)
        for c in (0, 1):
            self.table.item(r, c).setText(b[c])
            self.table.item(t, c).setText(a[c])
        self.table.selectRow(t)

    def _delete(self):
        r = self._row()
        if r >= 0:
            self.table.removeRow(r)

    def values(self) -> list[dict]:
        res = []
        for r in range(self.table.rowCount()):
            name, path = (s.strip() for s in self._take(r))
            if path:
                res.append({"name": name, "path": path})
        return res
