"""Окно «Синхронизация каталогов»: две папки (по умолчанию — панели), «Сравнить», список различий
со стрелками, фильтры, смена действия у строк, «Синхронизировать» с подтверждением.
Сравнение и выполнение — syncdirs.py; фон — bg.run_bg."""
import posixpath
from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QBrush, QColor, QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QGridLayout,
                               QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMenu, QMessageBox, QPushButton,
                               QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout)

import syncdirs as sd
from theme import C

ARROW = {sd.TO_RIGHT: "→", sd.TO_LEFT: "←", sd.NONE: "", sd.DELETE_RIGHT: "✕ справа", sd.DELETE_LEFT: "✕ слева"}
STATE = {sd.EQUAL: "=", sd.DIFFER: "≠", sd.CONFLICT: "⚠ файл/папка", sd.LEFT_NEWER: "", sd.RIGHT_NEWER: "",
         sd.LEFT_ONLY: "", sd.RIGHT_ONLY: ""}
DIRECTIONS = [("⇄ в обе стороны", "both"), ("→ слева направо", "right"), ("← справа налево", "left")]
ROW = Qt.UserRole + 1


def _human(n):
    for unit in ("Б", "К", "М", "Г", "Т"):
        if n < 1024 or unit == "Т":
            return f"{n:.0f} {unit}" if unit == "Б" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


class SyncDialog(QDialog):
    def __init__(self, main, lfs, lpath, rfs, rpath, saved):
        super().__init__(main)
        self.main = main
        self.lfs, self.lpath, self.rfs, self.rpath = lfs, lpath, rfs, rpath
        self.rows = []
        self.setWindowTitle("Синхронизация каталогов")
        self.resize(1100, 680)
        lay = QVBoxLayout(self)
        g = QGridLayout()
        self.left = QLineEdit(lfs.uri(lpath))
        self.right = QLineEdit(rfs.uri(rpath))
        swap = QToolButton()
        swap.setText("⇄")
        swap.setToolTip("Поменять местами")
        swap.clicked.connect(self._swap)
        g.addWidget(QLabel("&Слева:"), 0, 0)
        g.itemAtPosition(0, 0).widget().setBuddy(self.left)
        g.addWidget(self.left, 0, 1)
        g.addWidget(swap, 0, 2)
        g.addWidget(QLabel("С&права:"), 0, 3)
        g.itemAtPosition(0, 3).widget().setBuddy(self.right)
        g.addWidget(self.right, 0, 4)
        self.exclude = QLineEdit(saved.get("exclude", sd.DEFAULT_EXCLUDE))
        self.exclude.setToolTip("Имена файлов и папок через «;» — на любой глубине (маски: *.log)")
        self.include = QLineEdit(saved.get("include", "*"))
        self.include.setToolTip("Какие файлы сравнивать: *.php;*.js (папки — все)")
        g.addWidget(QLabel("&Исключить:"), 1, 0)
        g.itemAtPosition(1, 0).widget().setBuddy(self.exclude)
        g.addWidget(self.exclude, 1, 1, 1, 2)
        g.addWidget(QLabel("&Только файлы:"), 1, 3)
        g.itemAtPosition(1, 3).widget().setBuddy(self.include)
        g.addWidget(self.include, 1, 4)
        g.setColumnStretch(1, 1)
        g.setColumnStretch(4, 1)
        lay.addLayout(g)

        row = QHBoxLayout()
        self.subdirs = QCheckBox("Под&каталоги")
        self.subdirs.setChecked(saved.get("subdirs", True))
        self.ignore_date = QCheckBox("Без учёта &даты")
        self.ignore_date.setChecked(saved.get("ignore_date", False))
        self.ignore_date.setToolTip("Равны, если совпал размер (после клонирования, где даты другие)")
        self.by_content = QCheckBox("По со&держимому")
        self.by_content.setChecked(saved.get("by_content", False))
        self.by_content.setToolTip("Размер тот же, а дата другая — сравнить байты (на сервере — медленно: "
                                   "файл читается целиком)")
        self.direction = QComboBox()
        for title, key in DIRECTIONS:
            self.direction.addItem(title, key)
        self.direction.setCurrentIndex(max(0, self.direction.findData(saved.get("direction", "both"))))
        self.mirror = QCheckBox("&Зеркало: удалять лишнее на стороне, куда копируем")
        self.mirror.setChecked(False)                # удаление — всегда включать заново, осознанно
        for w in (self.subdirs, self.ignore_date, self.by_content):
            row.addWidget(w)
        row.addSpacing(12)
        row.addWidget(QLabel("&Направление:"))
        row.itemAt(row.count() - 1).widget().setBuddy(self.direction)
        row.addWidget(self.direction)
        row.addWidget(self.mirror)
        row.addStretch(1)
        self.compare_btn = QPushButton("С&равнить")
        self.compare_btn.setDefault(True)
        self.compare_btn.clicked.connect(self.compare)
        row.addWidget(self.compare_btn)
        lay.addLayout(row)
        self.direction.currentIndexChanged.connect(self._direction_changed)
        self.mirror.toggled.connect(lambda _v: self._reapply_defaults())

        frow = QHBoxLayout()
        frow.addWidget(QLabel("Показать:"))
        self.filters = {}
        for key, title, tip, on in (("right", "→", "копировать направо", True),
                                    ("left", "←", "копировать налево", True),
                                    ("equal", "=", "одинаковые", False),
                                    ("differ", "≠", "разные, направление не ясно / конфликты", True),
                                    ("del", "✕", "удаление (зеркало)", True)):
            b = QToolButton()
            b.setText(title)
            b.setToolTip(tip)
            b.setCheckable(True)
            b.setChecked(on)
            b.toggled.connect(lambda _v: self.fill())
            frow.addWidget(b)
            self.filters[key] = b
        frow.addStretch(1)
        frow.addWidget(QLabel("Действие у выделенных: → / ← / Пробел — ничего (или правая кнопка)"))
        lay.addLayout(frow)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Файл", "Размер", "Дата", "", "Дата", "Размер"])
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        hdr = self.tree.header()
        hdr.setSectionResizeMode(0, QHeaderView.Stretch)
        for c in range(1, 6):
            hdr.setSectionResizeMode(c, QHeaderView.ResizeToContents)
        hdr.setStretchLastSection(False)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._menu)
        self.tree.installEventFilter(self)
        lay.addWidget(self.tree, 1)
        self.note = QLabel("Нажми «Сравнить»")
        self.note.setWordWrap(True)
        lay.addWidget(self.note)
        bb = QDialogButtonBox()
        self.sync_btn = bb.addButton("&Синхронизировать…", QDialogButtonBox.AcceptRole)
        self.sync_btn.setEnabled(False)
        close = bb.addButton("Закрыть", QDialogButtonBox.RejectRole)
        self.sync_btn.clicked.connect(self.synchronize)
        close.clicked.connect(self.reject)
        lay.addWidget(bb)
        self._direction_changed()

    # ---------- параметры ----------
    def options(self):
        return sd.Options(self.exclude.text(), self.include.text(), self.ignore_date.isChecked(),
                          self.by_content.isChecked(), 2.0, self.direction.currentData(),
                          self.mirror.isChecked(), self.subdirs.isChecked())

    def saved(self):
        return {"exclude": self.exclude.text(), "include": self.include.text(), "subdirs": self.subdirs.isChecked(),
                "ignore_date": self.ignore_date.isChecked(), "by_content": self.by_content.isChecked(),
                "direction": self.direction.currentData()}

    def _direction_changed(self, *_):
        one_way = self.direction.currentData() != "both"
        self.mirror.setEnabled(one_way)
        if not one_way:
            self.mirror.setChecked(False)
        self._reapply_defaults()

    def _reapply_defaults(self):
        opt = self.options()
        for r in self.rows:
            r.action = sd.default_action(r, opt)
        self.fill()

    def _swap(self):
        a, b = self.left.text(), self.right.text()
        self.left.setText(b)
        self.right.setText(a)
        self.rows = []
        self.fill()
        self.note.setText("Стороны поменяны — нажми «Сравнить»")

    def _resolve(self):
        from vfs import REGISTRY, LocationError
        out = []
        for edit, fs, path in ((self.left, self.lfs, self.lpath), (self.right, self.rfs, self.rpath)):
            try:
                f, p = REGISTRY.parse(edit.text().strip(), fs, path)
            except LocationError as e:
                raise ValueError(str(e)) from None
            if getattr(f, "scheme", "") == "db":
                raise ValueError("База данных — не папка")
            if not f.isdir(p):
                raise ValueError(f"Нет такой папки: {f.uri(p)}")
            out.append((f, p))
        if out[0][0] is out[1][0] and out[0][1] == out[1][1]:
            raise ValueError("Слева и справа — одна и та же папка")
        return out

    # ---------- сравнение ----------
    def compare(self):
        try:
            (lfs, lp), (rfs, rp) = self._resolve()
        except (ValueError, OSError) as e:
            QMessageBox.warning(self, "Синхронизация", str(e))
            return
        self.lfs, self.lpath, self.rfs, self.rpath = lfs, lp, rfs, rp
        opt = self.options()
        from bg import run_bg
        import fileops
        try:
            self.rows = run_bg(self, "Сравнение папок", lambda ui: sd.compare(lfs, lp, rfs, rp, opt, ui), delay=0.2)
        except fileops.Cancelled:
            self.note.setText("Сравнение прервано")
            return
        except OSError as e:
            QMessageBox.warning(self, "Синхронизация", f"Не удалось прочитать:\n{e.strerror or e}")
            return
        self.fill()

    def _visible(self, r):
        f = self.filters
        if r.action == sd.TO_RIGHT:
            return f["right"].isChecked()
        if r.action == sd.TO_LEFT:
            return f["left"].isChecked()
        if r.action in (sd.DELETE_RIGHT, sd.DELETE_LEFT):
            return f["del"].isChecked()
        if r.state == sd.EQUAL:
            return f["equal"].isChecked()
        return f["differ"].isChecked()

    def fill(self):
        self.tree.setUpdatesEnabled(False)
        self.tree.clear()
        green, blue, red, dim = (QBrush(QColor(x)) for x in ("#2E7D32" if not C.dark else "#81C784",
                                                            "#1565C0" if not C.dark else "#6CB4FF",
                                                            QColor(C.ERROR).name(), QColor(C.HINT).name()))
        bold = QFont()
        bold.setBold(True)
        for r in self.rows:
            if not self._visible(r):
                continue
            le, re_ = r.left, r.right
            arrow = ARROW.get(r.action, "") or STATE.get(r.state, "")
            it = QTreeWidgetItem([r.rel + ("/" if r.is_dir else ""), self._size(le, r), self._date(le), arrow,
                                  self._date(re_), self._size(re_, r)])
            it.setData(0, ROW, r)
            it.setTextAlignment(1, Qt.AlignRight | Qt.AlignVCenter)
            it.setTextAlignment(5, Qt.AlignRight | Qt.AlignVCenter)
            it.setTextAlignment(3, Qt.AlignCenter)
            it.setFont(3, bold)
            color = {sd.TO_RIGHT: green, sd.TO_LEFT: blue, sd.DELETE_RIGHT: red, sd.DELETE_LEFT: red}.get(r.action)
            if color is None:
                color = red if r.state in (sd.CONFLICT, sd.DIFFER) else dim
            it.setForeground(3, color)
            if r.state == sd.EQUAL:
                for c in range(6):
                    it.setForeground(c, dim)
            elif r.state == sd.LEFT_NEWER:
                it.setFont(2, bold)
            elif r.state == sd.RIGHT_NEWER:
                it.setFont(4, bold)
            self.tree.addTopLevelItem(it)
        self.tree.setUpdatesEnabled(True)
        self._summary()

    @staticmethod
    def _size(e, r):
        if e is None:
            return ""
        return "<DIR>" if r.is_dir or (e.is_dir and not e.is_link) else _human(e.size)

    @staticmethod
    def _date(e):
        if e is None:
            return ""
        return datetime.fromtimestamp(e.mtime or 0).strftime("%d.%m.%Y %H:%M:%S")

    def _summary(self):
        if not self.rows:
            self.sync_btn.setEnabled(False)
            return
        s = sd.summary(self.rows)
        parts = []
        for key, title in ((sd.TO_RIGHT, "→ направо"), (sd.TO_LEFT, "← налево"), (sd.DELETE_RIGHT, "✕ удалить справа"),
                           (sd.DELETE_LEFT, "✕ удалить слева")):
            if key in s:
                c, b = s[key]
                parts.append(f"{title}: {c}" + (f" ({_human(b)})" if b and key in (sd.TO_RIGHT, sd.TO_LEFT) else ""))
        eq = sum(1 for r in self.rows if r.state == sd.EQUAL)
        diff = sum(1 for r in self.rows if r.state in (sd.DIFFER, sd.CONFLICT) and not r.action)
        tail = f"одинаковых: {eq}" + (f", не решено (≠, ⚠): {diff}" if diff else "")
        self.note.setText(("; ".join(parts) + "; " if parts else "Нечего делать; ") + tail)
        self.sync_btn.setEnabled(bool(parts))

    # ---------- смена действия ----------
    def set_action(self, action):
        for it in self.tree.selectedItems():
            r = it.data(0, ROW)
            if r is not None and sd.allowed(r, action):
                if action in (sd.DELETE_LEFT, sd.DELETE_RIGHT) and not self.mirror.isChecked():
                    continue                       # удалять — только в режиме «зеркало»
                r.action = action
                it.setText(3, ARROW.get(action, "") or STATE.get(r.state, ""))
        self._summary()

    def _menu(self, pos):
        m = QMenu(self)
        m.addAction("→ Копировать направо", lambda: self.set_action(sd.TO_RIGHT))
        m.addAction("← Копировать налево", lambda: self.set_action(sd.TO_LEFT))
        m.addAction("Ничего не делать", lambda: self.set_action(sd.NONE))
        if self.mirror.isChecked():
            m.addSeparator()
            m.addAction("✕ Удалить справа", lambda: self.set_action(sd.DELETE_RIGHT))
            m.addAction("✕ Удалить слева", lambda: self.set_action(sd.DELETE_LEFT))
        m.addSeparator()
        m.addAction("По умолчанию", self._default_selected)
        m.exec(self.tree.viewport().mapToGlobal(pos))
        m.deleteLater()

    def _default_selected(self):
        opt = self.options()
        for it in self.tree.selectedItems():
            r = it.data(0, ROW)
            if r is not None:
                r.action = sd.default_action(r, opt)
                it.setText(3, ARROW.get(r.action, "") or STATE.get(r.state, ""))
        self._summary()

    def eventFilter(self, obj, ev):
        if obj is self.tree and ev.type() == ev.Type.KeyPress and not ev.modifiers() & (
                Qt.ControlModifier | Qt.AltModifier):
            k = ev.key()
            if k == Qt.Key_Right:
                self.set_action(sd.TO_RIGHT)
                return True
            if k == Qt.Key_Left:
                self.set_action(sd.TO_LEFT)
                return True
            if k == Qt.Key_Space:
                self.set_action(sd.NONE)
                return True
        return super().eventFilter(obj, ev)

    # ---------- выполнение ----------
    def synchronize(self):
        s = sd.summary(self.rows)
        if not s:
            return
        lines = []
        for key, title, side in ((sd.TO_RIGHT, "Скопировать направо", self.rfs.uri(self.rpath)),
                                 (sd.TO_LEFT, "Скопировать налево", self.lfs.uri(self.lpath)),
                                 (sd.DELETE_RIGHT, "УДАЛИТЬ справа", self.rfs.uri(self.rpath)),
                                 (sd.DELETE_LEFT, "УДАЛИТЬ слева", self.lfs.uri(self.lpath))):
            if key in s:
                c, b = s[key]
                lines.append(f"{title}: {c}" + (f" ({_human(b)})" if b and "Скопировать" in title else "") +
                             f"\n    в {side}")
        replace = sum(1 for r in self.rows if r.action in (sd.TO_RIGHT, sd.TO_LEFT) and r.left and r.right)
        if replace:
            lines.append(f"Из них заменят существующие файлы: {replace}")
        if QMessageBox.question(self, "Синхронизация", "\n".join(lines) + "\n\nВыполнить?") != QMessageBox.Yes:
            return
        import fileops
        from bg import run_bg

        def remover(fs, paths, ui):
            if fs.local and fileops.trash_available():
                bad = fileops.trash(paths)
                return [f"{p}: {err}" for p, err in bad]
            return fileops.Remover(ui, fs).run(paths)
        try:
            errors = run_bg(self, "Синхронизация", lambda ui: sd.run(self.rows, self.lfs, self.lpath, self.rfs,
                                                                     self.rpath, ui, fileops.Transfer, remover),
                            ask_overwrite=lambda *a: fileops.OVERWRITE_ALL)
        except fileops.Cancelled:
            errors = ["Операция прервана"]
        self.main.sizer.forget()
        for p in self.main.all_panels():
            if p.fs in (self.lfs, self.rfs):
                p.reload()
        if errors:
            more = f"\n… и ещё {len(errors) - 20}" if len(errors) > 20 else ""
            QMessageBox.warning(self, "Синхронизация", "\n".join(errors[:20]) + more)
        self.compare()                              # показать, что стало
