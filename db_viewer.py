"""F3 по таблице: результат запроса с подгрузкой порциями и поле для SQL сверху.

Запись — только в таблицы, разрешённые вручную (Insert в панели): в транзакции, с вопросом
«изменено N строк — применить или откатить?» и автооткатом через COMMIT_TIMEOUT секунд.
Каждый запрос проходит три рубежа:
  1) sqlguard.check — белый список (SELECT/WITH/SHOW/DESCRIBE/EXPLAIN), без пишущих слов и опасных функций;
  2) сеанс открыт в режиме «только чтение» самой базой;
  3) после запроса режим проверяется заново (Session.run_user) — снят: сеанс закрывается.
"""
import datetime
import decimal
import time

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QFont, QFontDatabase, QGuiApplication, QKeySequence
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QDialog, QGridLayout, QHBoxLayout, QLabel,
                               QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea,
                               QSplitter, QTableView, QVBoxLayout, QWidget)

import dbdrv
import fileops
import sqlguard
from bg import run_bg
from db_schema import SchemaWindow
from dbfs import build_row_update
from sqlguard import quote_ident
from theme import C

PAGE = 500                 # строк за одну порцию
MAX_ROWS = 100_000         # потолок для запросов, которые не режутся на порции (свой LIMIT, SHOW…)
CELL_CHARS = 300           # в ячейке — начало значения, целиком — во всплывающей подсказке

COMMIT_TIMEOUT = 60        # с: пока вопрос открыт, изменённые строки заблокированы для других — не держим долго


def show_value(v):
    if v is None:
        return "NULL"
    if isinstance(v, (bytes, bytearray, memoryview)):
        b = bytes(v)
        return "0x" + b[:32].hex() + ("…" if len(b) > 32 else "") + f"  ({len(b)} байт)"
    if isinstance(v, datetime.datetime):
        return v.isoformat(" ")
    if isinstance(v, str):
        return v.replace("\r\n", " ⏎ ").replace("\n", " ⏎ ")
    return str(v)


class ResultModel(QAbstractTableModel):
    def __init__(self, on_more):
        super().__init__()
        self.cols, self.rows, self.more, self.loading = [], [], False, False
        self.on_more = on_more

    def reset(self, cols, rows, more):
        self.beginResetModel()
        self.cols, self.rows, self.more, self.loading = list(cols), list(rows), more, False
        self.endResetModel()

    def append(self, rows, more):
        if rows:
            n = len(self.rows)
            self.beginInsertRows(QModelIndex(), n, n + len(rows) - 1)
            self.rows.extend(rows)
            self.endInsertRows()
        self.more, self.loading = more, False

    def set_row(self, i, row):
        self.rows[i] = tuple(row)
        self.dataChanged.emit(self.index(i, 0), self.index(i, len(self.cols) - 1))

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.cols)

    def data(self, idx, role=Qt.DisplayRole):
        v = self.rows[idx.row()][idx.column()]
        if role == Qt.DisplayRole:
            s = show_value(v)
            return s if len(s) <= CELL_CHARS else s[:CELL_CHARS] + "…"
        if role == Qt.ToolTipRole:
            s = show_value(v)
            return s[:5000] if len(s) > 60 else None
        if role == Qt.ForegroundRole and v is None:
            return C.NULL_FG
        if role == Qt.TextAlignmentRole and isinstance(v, (int, float, decimal.Decimal)) and not isinstance(v, bool):
            return int(Qt.AlignRight | Qt.AlignVCenter)
        return None

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role != Qt.DisplayRole:
            return None
        if orientation == Qt.Horizontal:
            return self.cols[section] if section < len(self.cols) else None
        return section + 1

    # подгрузка при прокрутке к концу: Qt сам спрашивает canFetchMore/fetchMore
    def canFetchMore(self, parent=QModelIndex()):
        return not parent.isValid() and self.more and not self.loading

    def fetchMore(self, parent=QModelIndex()):
        self.loading = True
        QTimer.singleShot(0, self.on_more)   # не изнутри отрисовки таблицы


class CommitDialog(QDialog):
    """«Изменено N строк — применить или откатить?» По умолчанию — откат; молчание — тоже откат."""

    def __init__(self, parent, what, target, n):
        super().__init__(parent)
        self.setWindowTitle("Применить изменения?")
        self.left = COMMIT_TIMEOUT
        self.text = QLabel()
        self.text.setWordWrap(True)
        self.msg = (f"<b>{what}</b> в <b>{target}</b><br><br>Изменено строк: <b>{n:,}</b>".replace(",", " ")
                    + "<br><br>Пока это окно открыто, изменённые строки заблокированы для других запросов.")
        commit = QPushButton("Применить (COMMIT)")
        rollback = QPushButton("Откатить (ROLLBACK)")
        commit.clicked.connect(self.accept)
        rollback.clicked.connect(self.reject)
        rollback.setDefault(True)
        rollback.setFocus()
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(rollback)
        row.addWidget(commit)
        lay = QVBoxLayout(self)
        lay.addWidget(self.text)
        lay.addLayout(row)
        self.resize(480, 0)
        self._tick()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(1000)

    def _tick(self):
        if self.left <= 0:
            self.reject()                     # никто не ответил — откат
            return
        self.text.setText(self.msg + f"<br><br><span style='color:{C.ERROR.name()}'>Автоматический откат через {self.left} с</span>")
        self.left -= 1


def is_blob(v):
    return isinstance(v, (bytes, bytearray, memoryview))


def edit_text(v):
    """Значение -> текст для правки (обратимо для чисел, строк, дат)."""
    if v is None:
        return ""
    if isinstance(v, datetime.datetime):
        return v.isoformat(" ")
    if isinstance(v, bool):
        return "1" if v else "0"
    return str(v)


class RowDialog(QDialog):
    """Строка таблицы: поля сверху вниз, слева имя, справа значение (высота по тексту, до 100 px).
    BLOB — только размер. Если editable — правка и «Сохранить» (on_save(изменения) -> True: закрыть)."""

    MAX_FIELD_H = 100

    def __init__(self, parent, title, cols, row, columns_info, editable, why_readonly, on_save, font):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.on_save = on_save
        self.fields = []                       # (имя, editor, null_box, исходный текст, исходный NULL)
        info = {c["name"]: c for c in columns_info}

        grid = QGridLayout()
        grid.setColumnStretch(1, 1)
        grid.setVerticalSpacing(6)
        fm = None
        for r, (name, v) in enumerate(zip(cols, row)):
            ci = info.get(name, {})
            lab = QLabel(f"<b>{name}</b>")
            lab.setToolTip(ci.get("type", ""))
            lab.setAlignment(Qt.AlignRight | Qt.AlignTop)
            grid.addWidget(lab, r, 0)
            if is_blob(v):
                ed = QLineEdit(f"{len(bytes(v)):,} байт".replace(",", " "))   # BLOB — только размер
                ed.setEnabled(False)
                grid.addWidget(ed, r, 1)
                continue
            ed = QPlainTextEdit()
            ed.setFont(font)
            ed.setTabChangesFocus(True)
            text = edit_text(v)
            ed.setPlainText(text)
            ed.setReadOnly(not editable)
            fm = fm or ed.fontMetrics()
            lines = max(1, text.count("\n") + 1 + len(text) // 120)          # грубо: переносы длинных строк
            ed.setFixedHeight(min(self.MAX_FIELD_H, fm.lineSpacing() * lines + 12))
            grid.addWidget(ed, r, 1)
            box = None
            if editable and (ci.get("null") or v is None):
                box = QCheckBox("NULL")
                box.setChecked(v is None)
                ed.setEnabled(v is not None)
                box.toggled.connect(lambda on, ed=ed: ed.setEnabled(not on))
                grid.addWidget(box, r, 2, Qt.AlignTop)
            elif v is None:
                ed.setPlaceholderText("NULL")
            self.fields.append((name, ed, box, text, v is None))

        inner = QWidget()
        inner.setLayout(grid)
        scroll = QScrollArea()
        scroll.setWidget(inner)
        scroll.setWidgetResizable(True)

        self.err = QLabel()
        self.err.setWordWrap(True)
        self.err.setStyleSheet(f"color:{C.ERROR.name()};")
        self.err.hide()
        buttons = QHBoxLayout()
        if not editable and why_readonly:
            note = QLabel(f"🔒 {why_readonly}")
            note.setStyleSheet("color:gray;")
            buttons.addWidget(note)
        buttons.addStretch(1)
        close = QPushButton("Закрыть")
        close.clicked.connect(self.reject)
        buttons.addWidget(close)
        if editable:
            save = QPushButton("Сохранить")
            save.setDefault(True)
            save.clicked.connect(self._save)
            buttons.addWidget(save)
        lay = QVBoxLayout(self)
        lay.addWidget(scroll, 1)
        lay.addWidget(self.err)
        lay.addLayout(buttons)

        a = (parent.screen() if parent else QGuiApplication.primaryScreen()).availableGeometry()
        self.resize(int(a.width() * 0.5), min(int(a.height() * 0.8), inner.sizeHint().height() + 90))

    def changes(self):
        res = {}
        for name, ed, box, text0, null0 in self.fields:
            null = box.isChecked() if box else null0
            text = ed.toPlainText()
            if null != null0 or (not null and text != text0):
                res[name] = None if null else text
        return res

    def _save(self):
        ch = self.changes()
        if not ch:
            self.accept()                      # ничего не меняли — просто закрыть
            return
        err = self.on_save(ch)
        if err:
            self.err.setText(err)
            self.err.show()
        else:
            self.accept()


class SqlEdit(QPlainTextEdit):
    def __init__(self, on_run):
        super().__init__()
        self.on_run = on_run

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Return, Qt.Key_Enter) and e.modifiers() & Qt.ControlModifier:
            self.on_run()
            return
        super().keyPressEvent(e)


class DbTableWindow(QMainWindow):
    def __init__(self, main, fs, db, table=None, font_size=12):
        super().__init__(main)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.main, self.fs, self.db, self.table = main, fs, db, table
        self.dialect = fs.conf.kind
        self.verdict, self.offset = None, 0
        self.info = None                       # схема таблицы (describe) — по требованию
        self.cell_font = None
        where = fs.uri(f"/{db}" + (f"/{table}" if table else ""))
        self.setWindowTitle(f"{'Таблица' if table else 'SQL'} — {where}")

        mono = QFontDatabase.systemFont(QFontDatabase.FixedFont)
        mono.setPointSize(font_size)

        self.edit = SqlEdit(self.run)
        self.edit.setFont(mono)
        self.edit.setPlaceholderText("SELECT … — Ctrl+Enter выполнить")
        if table:
            self.edit.setPlainText(f"SELECT * FROM {sqlguard.table_ref(self.dialect, table)}")
        run = QPushButton("Выполнить  (Ctrl+Enter)")
        run.clicked.connect(self.run)
        lock = QLabel("🔒 чтение; запись — только в разрешённые (Insert) таблицы, с подтверждением")
        lock.setStyleSheet(f"color:{C.DB_TEXT.name()};")
        self.err = QLabel()
        self.err.setWordWrap(True)
        self.err.setStyleSheet(f"color:{C.ERROR.name()};")
        self.err.hide()
        top = QWidget()
        tl = QVBoxLayout(top)
        tl.setContentsMargins(4, 4, 4, 0)
        tl.addWidget(self.edit, 1)
        row = QHBoxLayout()
        row.addWidget(lock)
        row.addStretch(1)
        row.addWidget(run)
        tl.addLayout(row)
        tl.addWidget(self.err)

        self.model = ResultModel(self.load_more)
        self.view = QTableView()
        self.view.setModel(self.model)
        self.view.setAlternatingRowColors(True)
        self.view.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.view.setWordWrap(False)
        cell = QFont(mono)
        self.view.setFont(cell)
        self.cell_font = cell
        self.view.doubleClicked.connect(lambda idx: self.open_row(idx.row()))
        self.view.verticalHeader().setDefaultSectionSize(self.view.fontMetrics().height() + 6)
        copy = QAction(self.view)
        copy.setShortcut(QKeySequence.Copy)
        copy.setShortcutContext(Qt.WidgetShortcut)
        copy.triggered.connect(self.copy_cells)
        self.view.addAction(copy)

        split = QSplitter(Qt.Vertical)
        split.addWidget(top)
        split.addWidget(self.view)
        split.setSizes([140, 600])
        self.setCentralWidget(split)

        esc = QAction(self)
        esc.setShortcut(QKeySequence("Esc"))
        esc.triggered.connect(self.close)
        self.addAction(esc)
        if table:
            f1 = QAction(self)
            f1.setShortcut(QKeySequence("F1"))
            f1.triggered.connect(self.show_schema)
            self.addAction(f1)

        self._place()
        if table:
            QTimer.singleShot(0, self.run)   # таблица открывается сразу с данными
        else:
            self.edit.setFocus()

    def closeEvent(self, e):
        super().closeEvent(e)
        if getattr(self.fs, "file_db", False) and hasattr(self.main, "gc_archives"):
            QTimer.singleShot(0, self.main.gc_archives)   # файл базы без вкладок — закрыть, когда окно ушло

    def _place(self):
        a = (self.parent().screen() if self.parent() else QGuiApplication.primaryScreen()).availableGeometry()
        w, h = int(a.width() * 0.8), int(a.height() * 0.8)
        self.setGeometry(a.x() + (a.width() - w) // 2, a.y() + (a.height() - h) // 2, w, h)

    # ---------- выполнение ----------
    def _error(self, text):
        self.err.setText(text)
        self.err.setVisible(bool(text))

    def run(self):
        v = sqlguard.check(self.edit.toPlainText(), self.dialect, self.fs.writable, self.db)
        if not v.ok:
            self._error(f"Не выполнено: {v.reason}")
            return
        self._error("")
        if v.write:
            self.run_write(v)
            return
        self.verdict, self.offset = v, 0
        res = self._fetch()
        if res is None:
            return
        cols, rows, secs = res
        more = v.pageable and len(rows) == PAGE
        self.model.reset(cols, rows, more)
        self.view.resizeColumnsToContents()
        for c in range(len(cols)):
            # Qt подгоняет впритык — последний символ упирается в границу; +отступ, но не шире 400
            self.view.setColumnWidth(c, min(400, self.view.columnWidth(c) + 14))
        self.offset = len(rows)
        self._status(secs)

    def run_write(self, v):
        if v.write in ("UPDATE", "DELETE") and not v.has_where:
            box = QMessageBox(QMessageBox.Warning, "Без WHERE",
                              f"{v.write} без WHERE затронет ВСЕ строки таблицы {v.target}.\n\n"
                              "Выполнить? (В транзакции — перед применением ещё будет вопрос.)",
                              QMessageBox.Yes | QMessageBox.No, self)
            box.setDefaultButton(QMessageBox.No)
            if box.exec() != QMessageBox.Yes:
                return
        try:
            s = self.fs.session(self.db)
        except Exception as e:
            self._error(f"Нет сеанса: {e}. Обнови панель базы (Ctrl+R)")
            return

        def ask(ui, n):
            return ui.call_gui(lambda: CommitDialog(self, v.write, v.target, n).exec() == QDialog.Accepted)

        t0 = time.monotonic()
        try:
            n, committed = run_bg(self, f"{v.write} в {v.target}",
                                  lambda ui: s.run_write(v.sql, self.db, lambda k: ask(ui, k)),
                                  delay=0.3, abandon=True)
        except fileops.Cancelled:
            s.cancel()                                    # прервать на сервере; транзакция откатится
            self._error("Запрос прерван — изменения откачены")
            return
        except dbdrv.ReadOnlyLost as e:
            self.fs.drop_session(self.db)
            QMessageBox.critical(self, "Защита базы", str(e))
            self._error("Сеанс закрыт из соображений безопасности")
            return
        except Exception as e:
            self._error(f"Ошибка — изменения откачены: {e}")
            return
        secs = time.monotonic() - t0
        if n is None or n <= 0:
            msg = "Запрос не изменил ни одной строки — откат"
        elif committed:
            msg = f"✔ Применено: изменено строк {n:,}".replace(",", " ")
        else:
            msg = f"↩ Откачено: {n:,} строк не изменены".replace(",", " ")
        self.statusBar().showMessage(f"{msg}   ·   {secs:.2f} с")

    def load_more(self):
        if not self.verdict or not self.model.more:
            self.model.loading = False
            return
        res = self._fetch()
        if res is None:
            self.model.append([], False)                  # ошибка/отмена — дальше не грузим
            return
        _cols, rows, secs = res
        self.model.append(rows, len(rows) == PAGE)
        self.offset += len(rows)
        self._status(secs)

    def _fetch(self):
        v = self.verdict
        q = sqlguard.paged(v, PAGE, self.offset)
        limit = PAGE if v.pageable else MAX_ROWS
        try:
            s = self.fs.session(self.db)
        except Exception as e:
            self._error(f"Нет сеанса: {e}. Обнови панель базы (Ctrl+R)")
            return None
        t0 = time.monotonic()
        try:
            cols, rows, _ = run_bg(self, "Запрос к базе",
                                   lambda ui: s.run_user(q, use_db=self.db, max_rows=limit),
                                   delay=0.3, abandon=True)
        except fileops.Cancelled:
            s.cancel()                                    # прервать на сервере, а не только перестать ждать
            self._error("Запрос прерван")
            return None
        except dbdrv.ReadOnlyLost as e:
            self.fs.drop_session(self.db)
            QMessageBox.critical(self, "Защита базы", str(e))
            self._error("Сеанс закрыт из соображений безопасности")
            return None
        except Exception as e:
            self._error(f"Ошибка: {e}")
            return None
        return cols, rows, time.monotonic() - t0

    def _status(self, secs):
        n = len(self.model.rows)
        tail = " — прокрути вниз, чтобы загрузить ещё" if self.model.more else ""
        cap = ""
        if not self.verdict.pageable and n >= MAX_ROWS:
            cap = f" (показаны первые {MAX_ROWS:,})".replace(",", " ")
        self.statusBar().showMessage(f"Строк: {n:,}{cap}{tail}   ·   {secs:.2f} с".replace(",", " "))

    # ---------- схема и правка строки ----------
    def table_info(self):
        if self.info is None and self.table:
            try:
                self.info = run_bg(self, "Схема таблицы", lambda ui: self.fs.describe(self.db, self.table),
                                   delay=0.3, abandon=True)
            except Exception as e:
                self._error(f"Не удалось прочитать схему: {e}")
        return self.info

    def show_schema(self):
        info = self.table_info()
        if info:
            SchemaWindow(self, self.fs.uri(f"/{self.db}/{self.table}"), info,
                         self.cell_font.pointSize() if self.cell_font else 12).show()

    def _editable(self):
        """(можно ли править, почему нельзя). Правка — только если всё совпало."""
        if not self.table or f"{self.db}.{self.table}" not in self.fs.writable:
            return False, "только просмотр — запись в таблицу не разрешена (Insert в панели)"
        v = self.verdict
        name = sqlguard.single_table_select(v.sql, self.dialect, self.db) if v and v.first == "SELECT" else None
        if name != self.table:
            return False, "правка — только для результата «SELECT * FROM таблица …»"
        info = self.table_info()
        if not info or not info["pk"]:
            return False, "у таблицы нет первичного ключа — правка невозможна"
        if not all(c in self.model.cols for c in info["pk"]):
            return False, "в результате нет колонок первичного ключа"
        return True, ""

    def open_row(self, i):
        if not (0 <= i < len(self.model.rows)):
            return
        editable, why = self._editable()
        info = self.info or {"columns": []}
        title = f"Строка {i + 1} — {self.fs.uri('/' + self.db + ('/' + self.table if self.table else ''))}"
        dlg = RowDialog(self, title, self.model.cols, self.model.rows[i], info["columns"], editable, why,
                        lambda ch: self.save_row(i, ch), self.cell_font or QFont())
        dlg.exec()

    def save_row(self, i, changes):
        """UPDATE ровно одной строки: по первичному ключу И по старым значениям изменённых полей —
        если строку успели изменить, обновится 0 строк и ничего не перезапишется.
        Применяется, только если изменилась ровно 1 строка; иначе — откат. Возвращает текст ошибки или None."""
        if f"{self.db}.{self.table}" not in self.fs.writable:
            return "Запись в таблицу уже выключена"
        info, cols, row = self.info, self.model.cols, self.model.rows[i]
        types = {c["name"]: c["type"] for c in info["columns"]}
        q = lambda c: quote_ident(self.dialect, c)
        ref = self.fs.ref(self.db, self.table)
        try:
            sql, args = build_row_update(self.dialect, ref, types, info["pk"], cols, row, changes)
        except ValueError as e:
            return str(e)
        try:
            s = self.fs.session(self.db)
            n, committed = run_bg(self, "Сохранение строки",
                                  lambda ui: s.run_write(sql, self.db, lambda k: k == 1, args=args),
                                  delay=0.3, abandon=True)
        except fileops.Cancelled:
            s.cancel()
            return "Прервано — ничего не сохранено"
        except dbdrv.ReadOnlyLost as e:
            self.fs.drop_session(self.db)
            QMessageBox.critical(self, "Защита базы", str(e))
            return "Сеанс закрыт из соображений безопасности"
        except Exception as e:
            return f"Ошибка — ничего не сохранено: {e}"
        if not committed:
            if not n or n <= 0:
                return ("Строка не сохранена: её не нашли или её уже изменил кто-то другой "
                        "(обнови результат — Ctrl+Enter)")
            return f"Изменилось бы {n} строк вместо одной — откат, ничего не сохранено"
        # перечитать строку из базы, чтобы показать то, что там теперь на самом деле
        try:
            pk_where = " AND ".join(f"{q(c)} = %s" for c in info["pk"])
            pk_args = tuple(row[cols.index(c)] for c in info["pk"])
            _c, fresh = run_bg(self, "Чтение строки",
                               lambda ui: s.query(f"SELECT * FROM {ref} WHERE {pk_where}", pk_args),
                               delay=0.3, abandon=True)
            if fresh and len(fresh[0]) == len(cols):
                self.model.set_row(i, fresh[0])
        except Exception:
            pass
        self.statusBar().showMessage(f"✔ Строка {i + 1} сохранена")
        return None

    def copy_cells(self):
        """Ctrl+C — выделенные ячейки как TSV (вставляются в таблицу как таблица)."""
        idx = self.view.selectedIndexes()
        if not idx:
            return
        rows = sorted({i.row() for i in idx})
        cols = sorted({i.column() for i in idx})
        sel = {(i.row(), i.column()) for i in idx}
        lines = []
        for r in rows:
            vals = []
            for c in cols:
                v = self.model.rows[r][c] if (r, c) in sel else ""
                vals.append("" if v is None and (r, c) not in sel else show_value(v).replace("\t", " "))
            lines.append("\t".join(vals))
        QGuiApplication.clipboard().setText("\n".join(lines))
