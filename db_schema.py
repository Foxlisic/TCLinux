"""F1 по таблице: схема — поля, индексы, CREATE TABLE. Только просмотр."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QFont, QFontDatabase, QGuiApplication, QKeySequence
from PySide6.QtWidgets import (QAbstractItemView, QHeaderView, QMainWindow, QPlainTextEdit, QTableWidget,
                               QTableWidgetItem, QTabWidget)

import syntax
from viewer import TokenHighlighter


def _table(headers, rows, bold_rows=(), font=None):
    t = QTableWidget(len(rows), len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)       # только просмотр
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setAlternatingRowColors(True)
    t.verticalHeader().setVisible(False)
    if font:
        t.setFont(font)
    for r, row in enumerate(rows):
        for c, v in enumerate(row):
            it = QTableWidgetItem("" if v is None else str(v))
            if r in bold_rows:
                f = QFont(t.font())
                f.setBold(True)
                it.setFont(f)
            if v is not None and len(str(v)) > 40:
                it.setToolTip(str(v))
            t.setItem(r, c, it)
    t.resizeColumnsToContents()
    t.horizontalHeader().setStretchLastSection(True)
    for c in range(len(headers) - 1):
        t.setColumnWidth(c, min(320, t.columnWidth(c) + 14))
    return t


class SchemaWindow(QMainWindow):
    def __init__(self, parent, title, info, font_size=12):
        super().__init__(parent)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle(f"Схема — {title}")
        mono = QFontDatabase.systemFont(QFontDatabase.FixedFont)
        mono.setPointSize(font_size)

        pk = set(info["pk"])
        cols = info["columns"]
        fields = _table(["Поле", "Тип", "NULL", "По умолчанию", "Ключ", "Extra", "Комментарий"],
                        [(c["name"], c["type"], "да" if c["null"] else "", c["default"], c["key"], c["extra"],
                          c["comment"]) for c in cols],
                        bold_rows={i for i, c in enumerate(cols) if c["name"] in pk}, font=mono)
        idx = _table(["Индекс", "Колонки", "Уникальный", "Тип"],
                     [(("🔑 " if ix["primary"] else "") + ix["name"], ", ".join(ix["columns"]),
                       "да" if ix["unique"] else "", ix["type"]) for ix in info["indexes"]], font=mono)
        tabs = QTabWidget()
        tabs.addTab(fields, f"Поля ({len(cols)})")
        tabs.addTab(idx, f"Индексы ({len(info['indexes'])})")
        if info.get("ddl"):
            ddl = QPlainTextEdit(readOnly=True)
            ddl.setFont(mono)
            ddl.setPlainText(info["ddl"])
            lx = syntax.lexer_for("schema.sql", "")
            if lx:
                self._hl = TokenHighlighter(ddl.document(), syntax.token_spans(syntax.normalize(info["ddl"]), lx),
                                            syntax.style_table())
            tabs.addTab(ddl, "SQL")
        self.setCentralWidget(tabs)
        if not pk:
            self.statusBar().showMessage("⚠ У таблицы нет первичного ключа — правка строк из окна F3 невозможна")

        esc = QAction(self)
        esc.setShortcut(QKeySequence("Esc"))
        esc.triggered.connect(self.close)
        self.addAction(esc)

        a = (parent.screen() if parent else QGuiApplication.primaryScreen()).availableGeometry()
        w, h = int(a.width() * 0.7), int(a.height() * 0.7)
        self.setGeometry(a.x() + (a.width() - w) // 2, a.y() + (a.height() - h) // 2, w, h)
