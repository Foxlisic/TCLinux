"""Окно «Применить патч»: какие файлы он изменит (галочки впереди), в какой репозиторий, кнопка
«Применить патч». Решения и запуск git — в gitcore (patch_files / apply_patch); здесь только показ."""
import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView, QLabel,
                               QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout)

from . import gitcore as gc

KIND = {"modified": "изменён", "new": "новый", "deleted": "удалён", "renamed": "переименован",
        "mode": "права", "binary": "двоичный"}
TAG = {"modified": "modified", "new": "added", "deleted": "conflict", "renamed": "renamed",
       "mode": "modified", "binary": "modified"}


class PatchDialog(QDialog):
    def __init__(self, ctx, patch, roots):
        super().__init__(ctx.window)
        self.ctx, self.patch, self.roots = ctx, patch, roots
        self.files = []
        self.applied = 0
        self.setWindowTitle(f"Применить патч — {os.path.basename(patch)}")
        self.resize(760, 520)
        lay = QVBoxLayout(self)
        row = QHBoxLayout()
        row.addWidget(QLabel("&Репозиторий:"))
        self.repo = QComboBox()
        for r in roots:
            self.repo.addItem(r, r)
        row.itemAt(0).widget().setBuddy(self.repo)
        row.addWidget(self.repo, 1)
        lay.addLayout(row)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(3)
        self.tree.setHeaderLabels(["Файл", "Строк", "Что"])
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        hdr = self.tree.header()
        hdr.setSectionResizeMode(0, QHeaderView.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        hdr.setStretchLastSection(False)
        self.tree.itemDoubleClicked.connect(self._show)
        self.tree.itemChanged.connect(lambda *_: self._count())
        lay.addWidget(self.tree, 1)

        hint = QLabel("Галочка — файл будет изменён. Двойной щелчок — что именно поменяется. Перед "
                      "применением — проверка (git apply --check): не сходится хоть что-то — не меняется ничего.")
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color:{ctx.color('hint')};")
        lay.addWidget(hint)
        self.note = QLabel()
        self.note.setWordWrap(True)
        self.note.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(self.note)

        bb = QDialogButtonBox()
        self.apply_btn = bb.addButton("&Применить патч", QDialogButtonBox.AcceptRole)
        self.apply_btn.setDefault(True)
        self.all_btn = bb.addButton("&Все", QDialogButtonBox.ActionRole)
        self.none_btn = bb.addButton("&Ни одного", QDialogButtonBox.ActionRole)
        self.check_btn = bb.addButton("Про&верить", QDialogButtonBox.ActionRole)
        close = bb.addButton("Закрыть", QDialogButtonBox.RejectRole)
        for b in (self.all_btn, self.none_btn, self.check_btn):
            b.setAutoDefault(False)
        self.apply_btn.clicked.connect(self.apply)
        self.check_btn.clicked.connect(self.check)
        self.all_btn.clicked.connect(lambda: self._check_all(True))
        self.none_btn.clicked.connect(lambda: self._check_all(False))
        close.clicked.connect(self.reject)
        lay.addWidget(bb)
        self.repo.currentIndexChanged.connect(lambda _i: self.load())
        self.load()

    @property
    def root(self):
        return self.repo.currentData()

    def load(self):
        self.tree.blockSignals(True)
        self.tree.clear()
        try:
            self.files = gc.patch_files(self.root, self.patch)
        except (OSError, ValueError) as e:
            self.files = []
            self._say(f"Это не патч, который понимает git:\n{getattr(e, 'strerror', None) or e}", True)
        for f in self.files:
            name = f.path + (f"  ← {f.old}" if f.old else "")
            lines = "—" if f.added is None else f"+{f.added} −{f.deleted}"
            it = QTreeWidgetItem([name, lines, KIND.get(f.kind, f.kind)])
            it.setCheckState(0, Qt.Checked if f.checked else Qt.Unchecked)
            it.setData(0, Qt.UserRole, f)
            it.setForeground(2, _brush(self.ctx.color(TAG.get(f.kind, "modified"))))
            self.tree.addTopLevelItem(it)
        self.tree.blockSignals(False)
        if self.files:
            self._count()

    def _items(self):
        return [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())]

    def _sync(self):
        for it in self._items():
            it.data(0, Qt.UserRole).checked = it.checkState(0) == Qt.Checked

    def _check_all(self, on):
        for it in self._items():
            it.setCheckState(0, Qt.Checked if on else Qt.Unchecked)

    def _count(self):
        self._sync()
        n = sum(f.checked for f in self.files)
        self.apply_btn.setEnabled(n > 0)
        self._say(f"Файлов в патче: {len(self.files)}, отмечено: {n}")

    def _say(self, text, error=False):
        self.note.setStyleSheet(f"color:{self.ctx.color('error')};" if error else "")
        self.note.setText(text)

    def _show(self, it, _col=0):
        f = it.data(0, Qt.UserRole)
        if f and f.text:
            self.ctx.view_text(f"Патч: {f.path}", f.text, "diff")

    def check(self):
        self._sync()
        args = gc.patch_args(self.patch, self.files, check=True)
        res = gc.run_git(self.root, *args, timeout=gc.WRITE_TIMEOUT)
        if res is not None and res.returncode == 0:
            self._say("Проверка пройдена: патч ляжет чисто.")
        else:
            self._say("Проверка не прошла:\n" + gc.err_text(res), True)

    def apply(self):
        self._sync()
        ok, err = gc.apply_patch(self.root, self.patch, self.files)
        if not ok:
            self._say(err, True)
            return
        self.applied = sum(f.checked for f in self.files)
        self.accept()


def _brush(color):
    from PySide6.QtGui import QBrush, QColor
    return QBrush(QColor(color))
