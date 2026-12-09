"""Окно поиска (Alt+F7). Логика — search.py, здесь только показ.

Окно не модальное: можно искать и параллельно работать в панелях. Поиск идёт в рабочем потоке,
находки забираются в список таймером (раз в 100 мс) — интерфейс не тормозит и на десятках тысяч
файлов. Enter / двойной щелчок — перейти к файлу в активной панели; F3 / F4 — просмотр / правка.
"""
import os
import threading
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QMessageBox, QPushButton, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout, QWidget)

import listfs
import search
from search import Query, Search

HISTORY = 15


def _human(n):
    for unit in ("Б", "К", "М", "Г"):
        if n < 1024 or unit == "Г":
            return f"{n:.0f} {unit}" if unit == "Б" else f"{n:.1f} {unit}"
        n /= 1024


class SearchWindow(QWidget):
    def __init__(self, main):
        super().__init__(main, Qt.Window)
        self.main = main
        self.setWindowTitle("Поиск файлов")
        self.resize(860, 600)
        self.thread = None
        self.cancel = threading.Event()
        self.pending, self.lock = [], threading.Lock()
        self.hits = []                                  # всё найденное — для «В панель» и «Сохранить список»
        self.job = None
        self.fs, self.root = None, "/"
        st = main.settings.setdefault("search", {})

        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.where = QLineEdit()
        form.addRow("Искать &в:", self.where)
        self.masks = self._combo(st.get("masks_history", []), "*.php;*.js  — пусто или * — все файлы; "
                                 "без * — часть имени")
        form.addRow("&Имя файла:", self.masks)
        self.text = self._combo(st.get("text_history", []), "текст внутри файлов — пусто: искать только по имени")
        form.addRow("Содержит &текст:", self.text)
        self.exclude = QLineEdit(st.get("exclude", search.DEFAULT_EXCLUDE))
        self.exclude.setToolTip("Имена каталогов, куда не заходить, через «;»")
        form.addRow("&Не заходить в:", self.exclude)
        lay.addLayout(form)

        opts = QHBoxLayout()
        self.subdirs = self._check("&Подкаталоги", st.get("subdirs", True), opts)
        self.case = self._check("&Регистр", st.get("case", False), opts)
        self.regex = self._check("Регулярное в&ыражение", st.get("regex", False), opts)
        self.hidden = self._check("&Скрытые .файлы", st.get("hidden", True), opts)
        self.binary = self._check("&Двоичные", st.get("binary", False), opts)
        self.binary.setToolTip("Искать текст и в двоичных файлах (картинки, архивы, .so…)")
        opts.addStretch(1)
        self.go = QPushButton("Ис&кать")
        self.go.setDefault(True)
        self.go.clicked.connect(self.toggle)
        opts.addWidget(self.go)
        lay.addLayout(opts)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(4)
        self.tree.setHeaderLabels(["Файл", "Найдено", "Размер", "Дата"])
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setSortingEnabled(False)
        h = self.tree.header()
        h.setSectionResizeMode(0, QHeaderView.Interactive)
        h.setSectionResizeMode(1, QHeaderView.Stretch)
        h.resizeSection(0, 380)
        h.setStretchLastSection(False)
        self.tree.itemActivated.connect(lambda it, _c: self.reveal(it))
        lay.addWidget(self.tree, 1)

        bottom = QHBoxLayout()
        self.status = QLabel("")
        self.status.setWordWrap(True)
        bottom.addWidget(self.status, 1)
        self.result_buttons = []
        for text, fn, tip in (
                ("В &панель", self.to_panel, "Показать найденное в активной панели списком: F3, F4, F5 — "
                                            "копировать, Enter — к файлу"),
                ("Сохранить с&писок…", self.export, "Сохранить найденное в .list.csv — потом открыть, "
                                                   "как папку (Enter или правая кнопка → Открыть список)"),
                ("Перейти к &файлу", lambda: self.reveal(), ""), ("Просмотр F3", self.view, ""),
                ("Правка F4", self.edit, "")):
            b = QPushButton(text)
            b.clicked.connect(fn)
            b.setAutoDefault(False)
            b.setToolTip(tip)
            bottom.addWidget(b)
            self.result_buttons.append(b)
        lay.addLayout(bottom)

        QShortcut(QKeySequence("F3"), self.tree, self.view, context=Qt.WidgetShortcut)
        QShortcut(QKeySequence("F4"), self.tree, self.edit, context=Qt.WidgetShortcut)
        QShortcut(QKeySequence("Escape"), self, self._escape)
        # окно — не QDialog, кнопки «по умолчанию» нет: Enter в любом поле — искать
        for edit in (self.where, self.masks.lineEdit(), self.text.lineEdit(), self.exclude):
            edit.returnPressed.connect(self._enter)
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self._drain)

    @staticmethod
    def _combo(history, hint):
        c = QComboBox()
        c.setEditable(True)
        c.setInsertPolicy(QComboBox.NoInsert)
        c.addItems(history)
        c.setCurrentIndex(-1)
        c.lineEdit().setPlaceholderText(hint)
        return c

    @staticmethod
    def _check(text, on, lay):
        cb = QCheckBox(text)
        cb.setChecked(bool(on))
        lay.addWidget(cb)
        return cb

    # ---------- открыть для панели ----------
    def open_for(self, panel):
        if not self.running():
            self.where.setText(panel.uri())
        self.show()
        self.raise_()
        self.activateWindow()
        self.masks.setFocus()
        self.masks.lineEdit().selectAll()

    def _enter(self):
        if not self.running():
            self.start()

    def running(self):
        return self.thread is not None and self.thread.is_alive()

    # ---------- запуск / стоп ----------
    def toggle(self):
        if self.running():
            self.cancel.set()
            return
        self.start()

    def start(self):
        got = self.main.resolve(self.where.text().strip() or "/")
        if not got:
            return
        fs, root = got
        if getattr(fs, "scheme", "") == "db":
            self.status.setText("В базе данных файлов нет — поиск только по файловым панелям.")
            return
        if not fs.isdir(root):
            self.status.setText(f"Нет такого каталога: {fs.uri(root)}")
            return
        q = Query(root=root, masks=self.masks.currentText().strip() or "*", text=self.text.currentText(),
                  case=self.case.isChecked(), regex=self.regex.isChecked(), subdirs=self.subdirs.isChecked(),
                  hidden=self.hidden.isChecked(), binary=self.binary.isChecked(), exclude=self.exclude.text())
        try:
            job = Search(fs, q, on_hit=self._on_hit, cancel=self.cancel.is_set)
        except ValueError as e:                          # неверное регулярное выражение
            self.status.setText(str(e))
            return
        self._remember(q)
        self.fs, self.root, self.job = fs, root, job
        self.tree.clear()
        self.pending.clear()
        self.hits = []
        self.cancel.clear()
        self.started = time.monotonic()
        self.thread = threading.Thread(target=self._run, args=(job,), daemon=True, name="search")
        self.thread.start()
        self.go.setText("С&топ")
        self.timer.start()

    def _run(self, job):
        try:
            job.run()
        except Exception as e:                           # noqa: BLE001 — покажем, а не уроним окно
            job.stats.errors.append(str(e))

    def _on_hit(self, hit):                              # рабочий поток
        with self.lock:
            self.pending.append(hit)

    def _drain(self):
        with self.lock:
            batch, self.pending = self.pending, []
        self.hits.extend(batch)
        for h in batch:
            rel = search.relpath(self.root, h.path) + ("/" if h.is_dir else "")
            found = f"{h.line}: {h.snippet}" + (f"   (строк: {h.count})" if h.count > 1 else "") if h.line else ""
            it = QTreeWidgetItem([rel, found, "" if h.is_dir else _human(h.size),
                                  time.strftime("%d.%m.%Y %H:%M", time.localtime(h.mtime))])
            it.setData(0, Qt.UserRole, h.path)
            it.setData(1, Qt.UserRole, h.line)
            it.setToolTip(0, self.fs.uri(h.path))
            it.setTextAlignment(2, Qt.AlignRight | Qt.AlignVCenter)
            self.tree.addTopLevelItem(it)
        if batch and self.tree.currentItem() is None:
            self.tree.setCurrentItem(self.tree.topLevelItem(0))
        s = self.job.stats if self.job else None
        if s is None:
            return
        if self.running():
            self.status.setText(f"Найдено: {s.found} · файлов просмотрено: {s.files} · {s.current}")
            return
        self.timer.stop()
        self.go.setText("Ис&кать")
        parts = [f"Найдено: {s.found}", f"файлов: {s.files}, каталогов: {s.dirs}", f"{s.seconds:.1f} с"]
        if self.cancel.is_set():
            parts.insert(0, "Остановлено")
        if s.truncated:
            parts.append(f"показаны первые {search.MAX_RESULTS}")
        if s.skipped_binary:
            parts.append(f"двоичных пропущено: {s.skipped_binary}")
        if s.skipped_big:
            parts.append(f"больших (> {search.MAX_TEXT_SIZE >> 20} МБ) пропущено: {s.skipped_big}")
        if s.errors:
            parts.append(f"нет доступа: {len(s.errors)}")
            self.status.setToolTip("\n".join(s.errors[:30]))
        self.status.setText(" · ".join(parts))
        if s.found:
            self.tree.setFocus()

    def _remember(self, q):
        st = self.main.settings.setdefault("search", {})

        def push(key, value, combo):
            hist = [v for v in st.get(key, []) if v != value]
            if value:
                hist.insert(0, value)
            st[key] = hist[:HISTORY]
            combo.blockSignals(True)
            combo.clear()
            combo.addItems(st[key])
            combo.setCurrentText(value)
            combo.blockSignals(False)
        push("masks_history", "" if q.masks == "*" else q.masks, self.masks)
        push("text_history", q.text, self.text)
        st.update(exclude=q.exclude, subdirs=q.subdirs, case=q.case, regex=q.regex, hidden=q.hidden,
                  binary=q.binary)
        self.main.save_settings()

    # ---------- результаты ----------
    def _current(self, item=None):
        it = item or self.tree.currentItem()
        return it.data(0, Qt.UserRole) if it is not None else None

    def reveal(self, item=None):
        """Перейти к файлу: активная панель — в его каталог, курсор на нём; главное окно — вперёд."""
        path = self._current(item)
        if not path:
            return False
        self.main.reveal(self.fs, path)
        return True

    def view(self):
        if self.reveal():
            self.main.op_view()

    def edit(self):
        if self.reveal():
            self.main.op_edit()

    # ---------- найденное — в панель / в файл ----------
    def _ready(self):
        if self.running():
            self.status.setText("Дождись конца поиска (или нажми «Стоп»)")
            return False
        if not self.hits:
            self.status.setText("Ничего не найдено — сохранять нечего")
            return False
        return True

    def to_panel(self):
        if not self._ready():
            return
        if not self.fs.local:
            self.status.setText("«В панель» — для локальных файлов (на SFTP и в архиве — «Перейти к файлу»)")
            return
        self.main.show_list([h.path for h in self.hits], self.fs, self.root, "Результаты поиска")
        self.main.raise_()
        self.main.activateWindow()

    def export(self):
        if not self._ready():
            return
        st = self.main.settings.setdefault("search", {})
        dlg = ExportDialog(self, st.get("list_dir") or os.path.expanduser("~"),
                           time.strftime("найдено-%Y-%m-%d-%H%M") + listfs.SUFFIX)
        if dlg.exec() != QDialog.Accepted:
            return
        folder, name = dlg.folder.text().strip(), dlg.name.text().strip()
        path = os.path.join(folder, name)
        if os.path.exists(path) and QMessageBox.question(
                self, "Сохранить список", f"Файл уже есть:\n{path}\n\nЗаменить?") != QMessageBox.Yes:
            return
        try:
            listfs.write_list(path, self.fs, self.hits)
        except OSError as e:
            QMessageBox.warning(self, "Сохранить список", f"Не удалось записать:\n{path}\n\n{e.strerror or e}")
            return
        st["list_dir"] = folder                          # в следующий раз — туда же
        self.main.save_settings()
        self.status.setText(f"Сохранено: {path} ({len(self.hits)})")
        self.main.statusBar().showMessage(f"Список сохранён: {path}", 8000)
        for p in self.main.all_panels():                 # если папка открыта — файл сразу виден
            if p.fs.local and p.path == folder:
                p.reload()

    def _escape(self):
        if self.running():
            self.cancel.set()
        else:
            self.close()

    def closeEvent(self, e):
        self.cancel.set()                                # поток сам закончится на ближайшей проверке
        super().closeEvent(e)


class ExportDialog(QDialog):
    """Куда сохранить список: имя файла (… .list.csv) и папка (запоминается)."""

    def __init__(self, parent, folder, name):
        super().__init__(parent)
        self.setWindowTitle("Сохранить список")
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.name = QLineEdit(name)
        form.addRow("&Имя файла:", self.name)
        row = QHBoxLayout()
        self.folder = QLineEdit(folder)
        pick = QPushButton("&Выбрать…")
        pick.setAutoDefault(False)
        pick.clicked.connect(self._pick)
        row.addWidget(self.folder, 1)
        row.addWidget(pick)
        form.addRow("&Папка:", row)
        lay.addLayout(form)
        hint = QLabel("CSV: путь, тип, размер, права, дата, найденная строка. Открыть потом — Enter на файле "
                      "или правая кнопка → «Открыть список»: покажется в панели, как папка.")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        self.err = QLabel("")
        lay.addWidget(self.err)
        bb = QDialogButtonBox(QDialogButtonBox.Cancel)
        ok = bb.addButton("&Экспорт", QDialogButtonBox.AcceptRole)
        ok.setDefault(True)
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.name.setFocus()
        self.name.setSelection(0, len(name) - len(listfs.SUFFIX))

    def _pick(self):
        d = QFileDialog.getExistingDirectory(self, "Папка для списка", self.folder.text())
        if d:
            self.folder.setText(d)

    def _accept(self):
        name = self.name.text().strip()
        if not name or "/" in name:
            self.err.setText("Имя файла — без «/»")
            return
        if not listfs.is_list_file(name):
            name = name + listfs.SUFFIX                  # чтобы открывался по Enter
            self.name.setText(name)
        if not os.path.isdir(self.folder.text().strip()):
            self.err.setText("Такой папки нет")
            return
        self.accept()
