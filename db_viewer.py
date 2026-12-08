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
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QHBoxLayout, QLabel, QMainWindow, QMessageBox,
                               QPlainTextEdit, QPushButton, QSplitter, QTableView, QVBoxLayout, QWidget)

import dbdrv
import fileops
import sqlguard
from bg import run_bg

PAGE = 500                 # строк за одну порцию
MAX_ROWS = 100_000         # потолок для запросов, которые не режутся на порции (свой LIMIT, SHOW…)
CELL_CHARS = 300           # в ячейке — начало значения, целиком — во всплывающей подсказке
NULL_FG = QColor("#9A9A9A")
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
            return NULL_FG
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
        self.text.setText(self.msg + f"<br><br><span style='color:#B00020'>Автоматический откат через {self.left} с</span>")
        self.left -= 1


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
        lock.setStyleSheet("color:#5B3A86;")
        self.err = QLabel()
        self.err.setWordWrap(True)
        self.err.setStyleSheet("color:#B00020;")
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

        self._place()
        if table:
            QTimer.singleShot(0, self.run)   # таблица открывается сразу с данными
        else:
            self.edit.setFocus()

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
