"""Окно «Групповое переименование» (Ctrl+M): маски, найти/заменить, регистр, счётчик, предпросмотр.
Правила и выполнение — renamer.py; здесь только ввод и показ."""
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QGridLayout, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QMenu, QSpinBox, QToolButton, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout)

import renamer
from theme import C

INSERTS = [("[N] имя без расширения", "[N]"), ("[N1-3] символы имени 1…3", "[N1-3]"),
           ("[N-3-] три последних символа", "[N-3-]"), ("[E] расширение", "[E]"), ("[C] счётчик", "[C]"),
           ("[P] имя папки", "[P]"), ("[Y]-[M]-[D] дата изменения", "[Y]-[M]-[D]"),
           ("[h]-[m]-[s] время изменения", "[h]-[m]-[s]")]


class RenameDialog(QDialog):
    def __init__(self, parent, items, taken, saved, can_undo=False, where=""):
        """items — [renamer.Item]; taken — имена в папке (занятые); saved — прошлые настройки (dict)."""
        super().__init__(parent)
        self.items, self.taken = items, taken
        self.want_undo = False
        self.setWindowTitle(f"Групповое переименование — {len(items)}" + (f" — {where}" if where else ""))
        self.resize(940, 620)
        lay = QVBoxLayout(self)
        g = QGridLayout()
        self.name_mask = QLineEdit(saved.get("name_mask", "[N]"))
        self.ext_mask = QLineEdit(saved.get("ext_mask", "[E]"))
        g.addWidget(QLabel("&Имя:"), 0, 0)
        g.itemAtPosition(0, 0).widget().setBuddy(self.name_mask)
        g.addWidget(self.name_mask, 0, 1)
        g.addWidget(self._insert_button(self.name_mask), 0, 2)
        g.addWidget(QLabel("&Расширение:"), 0, 3)
        g.itemAtPosition(0, 3).widget().setBuddy(self.ext_mask)
        g.addWidget(self.ext_mask, 0, 4)
        g.addWidget(self._insert_button(self.ext_mask), 0, 5)

        self.search = QLineEdit(saved.get("search", ""))
        self.replace = QLineEdit(saved.get("replace", ""))
        g.addWidget(QLabel("&Найти:"), 1, 0)
        g.itemAtPosition(1, 0).widget().setBuddy(self.search)
        g.addWidget(self.search, 1, 1, 1, 2)
        g.addWidget(QLabel("&Заменить:"), 1, 3)
        g.itemAtPosition(1, 3).widget().setBuddy(self.replace)
        g.addWidget(self.replace, 1, 4, 1, 2)
        row = QHBoxLayout()
        self.regex = QCheckBox("Ре&гулярное выражение")
        self.regex.setChecked(bool(saved.get("regex")))
        self.case_sens = QCheckBox("Учитывать р&егистр")
        self.case_sens.setChecked(bool(saved.get("case_sensitive")))
        self.case = QComboBox()
        for key in renamer.CASES:
            self.case.addItem(renamer.CASE_TITLES[key], key)
        self.case.setCurrentIndex(max(0, self.case.findData(saved.get("case", "keep"))))
        row.addWidget(self.regex)
        row.addWidget(self.case_sens)
        row.addSpacing(16)
        lc = QLabel("Регистр &букв:")
        lc.setBuddy(self.case)
        row.addWidget(lc)
        row.addWidget(self.case)
        row.addSpacing(16)
        row.addWidget(QLabel("Счётчик [C]: с"))
        self.start = self._spin(saved.get("start", 1), -10 ** 6, 10 ** 9)
        row.addWidget(self.start)
        row.addWidget(QLabel("шаг"))
        self.step = self._spin(saved.get("step", 1), -10 ** 6, 10 ** 6)
        row.addWidget(self.step)
        row.addWidget(QLabel("цифр"))
        self.digits = self._spin(saved.get("digits", 1), 1, 12)
        row.addWidget(self.digits)
        row.addStretch(1)
        g.addLayout(row, 2, 0, 1, 6)
        g.setColumnStretch(1, 1)
        g.setColumnStretch(4, 1)
        lay.addLayout(g)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Сейчас", "Станет", ""])
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        hdr = self.tree.header()
        hdr.setSectionResizeMode(0, QHeaderView.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        hdr.setStretchLastSection(False)
        lay.addWidget(self.tree, 1)
        self.note = QLabel()
        self.note.setWordWrap(True)
        lay.addWidget(self.note)

        bb = QDialogButtonBox()
        self.ok = bb.addButton("&Переименовать  (Ctrl+Enter)", QDialogButtonBox.AcceptRole)
        self.ok.setDefault(True)
        reset = bb.addButton("&Сбросить", QDialogButtonBox.ResetRole)
        self.undo_btn = bb.addButton("&Откатить последнее", QDialogButtonBox.ActionRole)
        self.undo_btn.setEnabled(can_undo)
        self.undo_btn.setToolTip("Вернуть имена, которые дало прошлое групповое переименование")
        close = bb.addButton("Закрыть", QDialogButtonBox.RejectRole)
        for b in (reset, self.undo_btn):
            b.setAutoDefault(False)
        self.ok.clicked.connect(self._accept)
        reset.clicked.connect(self._reset)
        self.undo_btn.clicked.connect(self._undo)
        close.clicked.connect(self.reject)
        lay.addWidget(bb)
        for key in ("Ctrl+Return", "Ctrl+Enter"):
            QShortcut(QKeySequence(key), self, activated=self._accept)

        self._timer = QTimer(self, singleShot=True, interval=120)
        self._timer.timeout.connect(self.refresh)
        for w in (self.name_mask, self.ext_mask, self.search, self.replace):
            w.textChanged.connect(lambda _t: self._timer.start())
        for w in (self.regex, self.case_sens):
            w.toggled.connect(lambda _v: self._timer.start())
        self.case.currentIndexChanged.connect(lambda _i: self._timer.start())
        for w in (self.start, self.step, self.digits):
            w.valueChanged.connect(lambda _v: self._timer.start())
        tip = ("[N] имя, [E] расширение, [N2-5] символы 2…5, [N-3-] три последних, [C] счётчик,\n"
               "[P] папка, [Y] [M] [D] [h] [m] [s] — дата и время изменения, [[ ]] — сами скобки. «+» — вставить.")
        self.name_mask.setToolTip(tip)
        self.ext_mask.setToolTip(tip)
        self.name_mask.setFocus()
        self.name_mask.selectAll()
        self.refresh()

    def _spin(self, value, lo, hi):
        sp = QSpinBox()
        sp.setRange(lo, hi)
        sp.setValue(int(value))
        return sp

    def _insert_button(self, edit):
        b = QToolButton()
        b.setText("+")
        b.setToolTip("Вставить в маску")
        b.setPopupMode(QToolButton.InstantPopup)
        m = QMenu(b)
        for title, token in INSERTS:
            m.addAction(title, lambda t=token: (edit.insert(t), edit.setFocus()))
        b.setMenu(m)
        return b

    def options(self):
        return renamer.Options(self.name_mask.text(), self.ext_mask.text(), self.search.text(),
                               self.replace.text(), self.regex.isChecked(), self.case_sens.isChecked(),
                               self.case.currentData(), self.start.value(), self.step.value(),
                               self.digits.value())

    def saved(self):
        o = self.options()
        return {"name_mask": o.name_mask, "ext_mask": o.ext_mask, "search": o.search, "replace": o.replace,
                "regex": o.regex, "case_sensitive": o.case_sensitive, "case": o.case, "start": o.start,
                "step": o.step, "digits": o.digits}

    def refresh(self):
        self._timer.stop()
        try:
            renamer.preview(self.items, self.options(), exists=self._taken)
            regex_error = ""
        except ValueError as e:
            regex_error = str(e)
            for it in self.items:
                it.name = it.old.rsplit("/", 1)[-1]
                it.error = ""
        self.tree.setUpdatesEnabled(False)
        self.tree.clear()
        err_color, dim = QBrush(QColor(C.ERROR)), QBrush(QColor(C.HINT))
        bold = QFont()
        bold.setBold(True)
        for it in self.items:
            row = QTreeWidgetItem([it.old.rsplit("/", 1)[-1] + ("/" if it.is_dir else ""), it.name, it.error])
            if it.error:
                for c in range(3):
                    row.setForeground(c, err_color)
            elif not it.changed:
                row.setForeground(1, dim)
            else:
                row.setFont(1, bold)
            self.tree.addTopLevelItem(row)
        self.tree.setUpdatesEnabled(True)
        n = sum(1 for it in self.items if it.changed and not it.error)
        bad = sum(1 for it in self.items if it.error)
        if regex_error:
            self._say(regex_error, True)
        elif bad:
            self._say(f"Ошибок: {bad} — исправь маску (ничего не переименуется, пока есть ошибки)", True)
        else:
            self._say(f"Будет переименовано: {n} из {len(self.items)}" + ("" if n else " — имена не меняются"))
        self.ok.setEnabled(bool(n) and not bad and not regex_error)

    def _taken(self, path):
        return path.rsplit("/", 1)[-1] in self.taken

    def _say(self, text, error=False):
        self.note.setStyleSheet(f"color:{QColor(C.ERROR).name()};" if error else "")
        self.note.setText(text)

    def _reset(self):
        self.name_mask.setText("[N]")
        self.ext_mask.setText("[E]")
        self.search.clear()
        self.replace.clear()
        self.regex.setChecked(False)
        self.case_sens.setChecked(False)
        self.case.setCurrentIndex(0)
        self.start.setValue(1)
        self.step.setValue(1)
        self.digits.setValue(1)
        self.refresh()

    def _accept(self):
        self.refresh()
        if self.ok.isEnabled():
            self.accept()

    def _undo(self):
        self.want_undo = True
        self.accept()
