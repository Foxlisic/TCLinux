"""Окно «Состояние» (git status по-человечески): три группы, галочка — «пойдёт в коммит».

Решения (что в какой группе, что сделать по галочкам) — в gitcore.state_rows / apply_rows;
здесь только показ. Qt импортируется только этим модулем.
"""
import os

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor, QFont
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QHeaderView, QLabel, QPushButton, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout)

from . import gitcore as gc

ROW = Qt.UserRole + 1


class StateDialog(QDialog):
    """После «Коммит…» окно закрывается с go_commit = True — окно коммита открывает __init__.py."""

    def __init__(self, ctx, root):
        super().__init__(ctx.window)
        self.ctx, self.root = ctx, root
        self.status = None
        self.go_commit = False
        self.setWindowTitle("Git — состояние")
        self.resize(720, 520)
        lay = QVBoxLayout(self)
        self.head = QLabel()
        self.head.setWordWrap(True)
        lay.addWidget(self.head)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(2)
        self.tree.setHeaderLabels(["Файл", "Состояние"])
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        hdr = self.tree.header()
        hdr.setSectionResizeMode(0, QHeaderView.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hdr.setStretchLastSection(False)
        self.tree.itemDoubleClicked.connect(self._show_diff)
        lay.addWidget(self.tree, 1)
        hint = QLabel("Галочка — файл пойдёт в следующий коммит. Снятая галочка в «Добавлено» — убрать "
                      "из коммита (файл на диске не меняется). Двойной щелчок — изменения файла. Ctrl+Enter — коммит.")
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color:{ctx.color('hint')};")
        lay.addWidget(hint)
        self.note = QLabel()
        lay.addWidget(self.note)

        bb = QDialogButtonBox()
        self.apply_btn = bb.addButton("&Добавить в коммит", QDialogButtonBox.AcceptRole)
        self.apply_btn.setDefault(True)
        self.commit_btn = bb.addButton("&Коммит…", QDialogButtonBox.ActionRole)
        self.commit_btn.setToolTip("Ctrl+Enter")
        refresh = bb.addButton("&Обновить", QDialogButtonBox.ActionRole)
        close = bb.addButton("Закрыть", QDialogButtonBox.RejectRole)
        self.apply_btn.clicked.connect(self.apply)
        self.commit_btn.clicked.connect(self.commit)
        refresh.clicked.connect(self.reload)
        close.clicked.connect(self.reject)
        lay.addWidget(bb)
        from . import ctrl_enter
        ctrl_enter(self, lambda: self.commit_btn.isEnabled() and self.commit())
        self.tree.itemChanged.connect(self._changed)
        self.reload()

    # ---------- данные ----------
    def reload(self):
        self.status = gc.read_status(self.root)
        self.tree.blockSignals(True)
        self.tree.clear()
        if self.status is None:
            self.head.setText("Не удалось прочитать состояние репозитория.")
            self.tree.blockSignals(False)
            return
        rows = gc.state_rows(self.status)
        branch = gc.header_text(self.status) or "?"
        self.head.setText(f"<b>{os.path.basename(self.root) or self.root}</b> &nbsp; ⎇ {branch}")
        bold = QFont(self.tree.font())
        bold.setBold(True)
        for key, title in gc.GROUPS:
            group_rows = [r for r in rows if r.group == key]
            if not group_rows:
                continue
            g = QTreeWidgetItem([f"{title} ({len(group_rows)})", ""])
            g.setFont(0, bold)
            g.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable | Qt.ItemIsAutoTristate)
            g.setData(0, ROW, None)
            self.tree.addTopLevelItem(g)
            for r in group_rows:
                it = QTreeWidgetItem([r.path, r.state])
                it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
                it.setCheckState(0, Qt.Checked if r.checked else Qt.Unchecked)
                it.setForeground(1, QBrush(QColor(self.ctx.color(r.tag))))
                it.setToolTip(0, r.path)
                it.setData(0, ROW, r)
                g.addChild(it)
            g.setExpanded(True)
        self.tree.setRootIsDecorated(True)
        self.tree.blockSignals(False)
        empty = not rows
        if empty:
            self.tree.addTopLevelItem(QTreeWidgetItem(["Изменений нет — рабочая копия чистая", ""]))
        self.apply_btn.setEnabled(not empty)
        self._changed()

    def rows(self):
        out = []
        for i in range(self.tree.topLevelItemCount()):
            g = self.tree.topLevelItem(i)
            for j in range(g.childCount()):
                it = g.child(j)
                r = it.data(0, ROW)
                if r is not None:
                    r.checked = it.checkState(0) == Qt.Checked
                    out.append(r)
        return out

    def _changed(self, *_):
        rows = self.rows()
        add = sum(1 for r in rows if r.group != "staged" and r.checked)
        drop = sum(1 for r in rows if r.group == "staged" and not r.checked)
        keep = sum(1 for r in rows if r.group == "staged" and r.checked)
        parts = []
        if add:
            parts.append(f"добавить: {add}")
        if drop:
            parts.append(f"убрать из коммита: {drop}")
        if keep:
            parts.append(f"уже в коммите: {keep}")
        self.note.setText("; ".join(parts) or "Ничего не отмечено")
        self.apply_btn.setEnabled(bool(add or drop))
        self.commit_btn.setEnabled(bool(add or keep))

    # ---------- действия ----------
    def apply(self):
        rows = self.rows()
        added, dropped, errors = gc.apply_rows(self.root, rows, initial=self.status.initial)
        if errors:
            self.ctx.warn("git:\n\n" + "\n\n".join(errors))
        self.ctx.status(f"Добавлено в коммит: {added}" + (f", убрано: {dropped}" if dropped else ""))
        self.reload()
        return not errors

    def commit(self):
        """Сначала привести индекс к галочкам, потом — окно коммита."""
        rows = self.rows()
        if any((r.group != "staged" and r.checked) or (r.group == "staged" and not r.checked) for r in rows):
            if not self.apply():
                return
        self.go_commit = True
        self.accept()

    def _show_diff(self, item, _col):
        r = item.data(0, ROW)
        if r is None:
            return
        if r.group == "untracked":
            path = os.path.join(self.root, r.path)
            if os.path.isfile(path):
                try:
                    self.ctx.view_text(f"Новый файл — {r.path}", self.ctx.read_text(path, limit=1 << 20))
                except Exception as e:             # noqa: BLE001 — бинарный, огромный…
                    self.ctx.status(f"{r.path}: {e}")
            return
        args = ["diff", "--no-ext-diff", "--no-textconv"] + (["--cached"] if r.group == "staged" else [])
        res = gc.run_git(self.root, *args, "--", r.path, *([r.old] if r.old else []))
        text = gc.decode(res.stdout) if res is not None and res.returncode == 0 else ""
        if text.strip():
            self.ctx.view_text(f"git diff — {r.path}", text, "diff")
        else:
            self.ctx.status(f"{r.path}: изменений в тексте нет (права, удаление или двоичный файл)")
