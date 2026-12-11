"""Окно «Экспорт изменений веток»: с какой веткой сравнить, как, откуда брать, куда выгрузить.

Решения (список файлов, проверки папки, сама выгрузка) — в gitcore.export_*; здесь только показ.
Qt импортируется только этим модулем. Выгрузку запускает __init__.py (в фоне, с прогрессом).
"""
import os

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPushButton, QRadioButton,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout)

from . import gitcore as gc


class ExportDialog(QDialog):
    """После «Выгрузить» (accept): items, target, worktree, base — что и куда выгружать."""

    def __init__(self, ctx, root, current, names, base, target, since_fork=True, worktree=False):
        super().__init__(ctx.window)
        self.ctx, self.root = ctx, root
        self.items, self.base, self.target, self.worktree, self.since_fork = [], base, target, worktree, since_fork
        self.setWindowTitle("Git — экспорт изменений веток")
        self.resize(760, 560)
        lay = QVBoxLayout(self)

        form = QFormLayout()
        form.addRow("Текущая ветка:", QLabel(f"<b>{current}</b> — файлы берутся с неё"))
        self.base_cb = QComboBox()
        self.base_cb.setEditable(True)                    # можно вписать тег или коммит
        self.base_cb.addItems(names)
        self.base_cb.setCurrentText(base)
        form.addRow("Сравнить с:", self.base_cb)

        self.fork_rb = QRadioButton("Только изменения ветки — от точки ответвления (base...HEAD)")
        self.snap_rb = QRadioButton("Разница снимков веток (base..HEAD) — правки, сделанные потом в base, тоже")
        (self.fork_rb if since_fork else self.snap_rb).setChecked(True)
        form.addRow("Как:", self.fork_rb)
        form.addRow("", self.snap_rb)
        self.wt_cb = QCheckBox("Брать файлы из рабочей копии (с незакоммиченными правками)")
        self.wt_cb.setChecked(worktree)
        form.addRow("Откуда:", self.wt_cb)

        row = QHBoxLayout()
        self.dir_le = QLineEdit(target)
        self.dir_le.setPlaceholderText("Папка, куда выгрузить (создастся, если нет)")
        pick = QPushButton("…")
        pick.setFixedWidth(32)
        pick.clicked.connect(self._pick)
        row.addWidget(self.dir_le, 1)
        row.addWidget(pick)
        dir_label = QLabel("&Папка:")
        dir_label.setBuddy(self.dir_le)                   # Alt+П — в поле папки
        form.addRow(dir_label, row)
        lay.addLayout(form)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(2)
        self.tree.setHeaderLabels(["Файл", "Что"])
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        hdr = self.tree.header()
        hdr.setSectionResizeMode(0, QHeaderView.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hdr.setStretchLastSection(False)
        lay.addWidget(self.tree, 1)
        self.note = QLabel()
        self.note.setWordWrap(True)
        lay.addWidget(self.note)

        bb = QDialogButtonBox()
        self.ok = bb.addButton("&Выгрузить", QDialogButtonBox.AcceptRole)
        self.ok.setDefault(True)
        bb.addButton("Закрыть", QDialogButtonBox.RejectRole)
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

        self.base_cb.currentTextChanged.connect(self.refresh)
        self.fork_rb.toggled.connect(self.refresh)
        self.wt_cb.toggled.connect(self.refresh)
        self.dir_le.textChanged.connect(self._check)
        self.refresh()

    def _pick(self):
        start = self.dir_le.text().strip() or os.path.dirname(self.root)
        d = QFileDialog.getExistingDirectory(self, "Куда выгрузить", start)
        if d:
            self.dir_le.setText(d)

    def refresh(self, *_):
        self.tree.clear()
        self.items = []
        base = self.base_cb.currentText().strip()
        try:
            self.items, what = gc.export_plan(self.root, base, self.fork_rb.isChecked(), self.wt_cb.isChecked())
        except ValueError as e:
            self.note.setText(f"<span style='color:{self.ctx.color('error')}'>{e}</span>")
            self._check()
            return
        hint = QBrush(QColor(self.ctx.color("hint")))
        colors = {"A": "added", "M": "modified", "T": "modified", "R": "renamed", "C": "added"}
        for e in self.items:
            it = QTreeWidgetItem([e.path, e.state])
            brush = QBrush(QColor(self.ctx.color(colors[e.letter]))) if e.take else hint
            for col in (0, 1):
                it.setForeground(col, brush)
            self.tree.addTopLevelItem(it)
        take = sum(1 for e in self.items if e.take)
        gone = sum(1 for e in self.items if e.letter == "D")
        text = f"Сравнение: {what}. Выгрузить: {take}"
        if gone:
            text += f", удалено на ветке: {gone} (не выгружаются — список покажу после выгрузки)"
        if not self.items:
            text = f"Сравнение: {what}. Изменений нет."
        self.note.setText(text)
        self._check()

    def _check(self, *_):
        target = self.dir_le.text().strip()
        err = gc.export_target_error(self.root, os.path.expanduser(target)) if target else "Не указана папка"
        self.ok.setEnabled(any(e.take for e in self.items) and not err)
        self.ok.setToolTip(err)

    def _accept(self):
        if not self.ok.isEnabled():
            return
        self.base = self.base_cb.currentText().strip()
        self.target = os.path.expanduser(self.dir_le.text().strip())
        self.worktree = self.wt_cb.isChecked()
        self.since_fork = self.fork_rb.isChecked()
        self.accept()
