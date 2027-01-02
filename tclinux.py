#!/usr/bin/env python3
"""TCLinux — двухпанельный файловый менеджер для Linux в духе Total Commander (Python + PySide6).

Локальные файлы и SFTP-серверы в одних панелях с вкладками и закладками; просмотр (F3) с
markdown и подсветкой кода; базы данных MySQL/PostgreSQL — только чтение по умолчанию,
запись и изменение структуры — вручную по таблице, с подтверждением.
Подробности — README.md, история версий — CHANGELOG.md.
"""
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import traceback
import time
from datetime import datetime

import disks
import fileops
import folds
from console import Console
from msgbar import MessageBar
from version import APP_NAME, __version__
from bg import run_bg
import bg
import posixpath
from vfs import FS, LOCAL, REGISTRY, LocationError
from bookmarks_dialog import BookmarksDialog
import dbconf
import dbdrv
import dataclasses
from dbfs import DbFS, FileDbFS
from db_viewer import DbTableWindow
from db_schema import SchemaWindow
import db_struct
from db_dialog import DbConnectionsDialog
from tunnel import Tunnel
from icons import Icons
import arcfs
import arcwrite
import dirsize
import listfs
import search
import plugin_api
import menukeys
from arcfs import ArchiveFS
import plugins
import theme
from theme import C
from settings import (Settings, clean_bookmarks, clean_tabs, editor_command, ssh_shell_command,
                      terminal_command)
from settings_dialog import SettingsDialog
from viewer import ViewerWindow

from PySide6.QtCore import QEvent, QEventLoop, QMimeData, QObject, QPoint, QRect, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (QAction, QBrush, QColor, QFont, QFontDatabase, QFontMetrics, QIcon, QKeySequence,
                           QPainter, QPalette, QPen, QPixmap)
from PySide6.QtWidgets import (
    QApplication, QDialog, QFrame, QMenu, QSystemTrayIcon, QStackedWidget, QTabBar, QHBoxLayout, QHeaderView, QInputDialog, QLabel,
    QLineEdit, QMainWindow, QMessageBox, QSplitterHandle, QPushButton, QSplitter, QStyle, QToolBar,
    QTreeWidget, QTreeWidgetItem, QTreeWidgetItemIterator, QVBoxLayout, QWidget, QAbstractItemView, QStyledItemDelegate,
)

# Цвета в духе классического TC — в theme.C (светлая/тёмная, меняются на лету)


def scheme(fs):
    return getattr(fs, "scheme", "")


def server_of(fs):
    """SFTP-сервер, с которого открыта панель (в том числе через архив или файл базы), или None."""
    while getattr(fs, "outer_fs", None) is not None:
        fs = fs.outer_fs
    return fs if scheme(fs) == "sftp" else None


_DB_ICONS = {}


def db_icons():
    """Иконки базы/таблицы/представления из темы (или стандартные). Без привязки к окну:
    панель базы читает список ещё в конструкторе, когда главного окна у неё нет."""
    if not _DB_ICONS:
        st = QApplication.style()
        pick = lambda names, fb: next((QIcon.fromTheme(n) for n in names if QIcon.hasThemeIcon(n)),
                                      st.standardIcon(fb))
        _DB_ICONS.update(
            db=pick(("server-database", "network-server-database", "folder-database", "drive-harddisk"),
                    QStyle.SP_DriveHDIcon),
            table=pick(("x-office-spreadsheet", "table", "view-form-table"), QStyle.SP_FileIcon),
            view=pick(("view-filter", "view-list-details", "document-preview"), QStyle.SP_FileDialogContentsView),
            pk=_key_icon("#D4A017"), idx=_key_icon("#8A8A8A"), field=_field_icon("#6C8EBF"))
    return _DB_ICONS


def _key_icon(color):
    """Ключ: кольцо + стержень + бородка. Золотой — первичный ключ, серый — входит в индекс."""
    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    pen = QPen(QColor(color), 9)
    pen.setCapStyle(Qt.RoundCap)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    p.drawEllipse(6, 18, 26, 26)
    p.drawLine(32, 31, 58, 31)
    p.drawLine(50, 31, 50, 44)
    p.drawLine(41, 31, 41, 41)
    p.end()
    return QIcon(pm)


def _field_icon(color):
    """Обычное поле: столбец таблицы — рамка с закрашенной шапкой. Спокойный цвет, чтобы ключи выделялись."""
    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    c = QColor(color)
    p.setPen(QPen(c, 5))
    p.setBrush(Qt.NoBrush)
    p.drawRoundedRect(20, 8, 24, 48, 4, 4)
    p.setPen(Qt.NoPen)
    p.setBrush(c)
    p.drawRect(20, 8, 24, 13)
    p.setPen(QPen(c, 3))
    p.drawLine(20, 35, 44, 35)
    p.end()
    return QIcon(pm)


def _toolbar_icon(theme_name: str, kind: str) -> QIcon:
    """Иконка из темы рабочего стола; нет в теме — своя простая: терминал «>_» или вкладка с «+»."""
    icon = QIcon.fromTheme(theme_name)
    if not icon.isNull():
        return icon
    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    ink = QColor("#3C4650")
    if kind == "terminal":
        p.setPen(Qt.NoPen)
        p.setBrush(ink)
        p.drawRoundedRect(4, 8, 56, 48, 7, 7)
        p.setPen(QPen(QColor("#FFFFFF"), 5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPolyline([QPoint(14, 20), QPoint(24, 30), QPoint(14, 40)])
        p.drawLine(30, 42, 46, 42)
    else:                                         # вкладка: ярлычок сверху, «+» внутри
        p.setPen(QPen(ink, 4))
        p.setBrush(QColor("#FFFFFF"))
        p.drawRoundedRect(6, 18, 52, 38, 5, 5)
        p.drawRoundedRect(6, 8, 24, 14, 4, 4)
        p.setPen(QPen(QColor("#2E7D32"), 6, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(32, 27, 32, 47)
        p.drawLine(22, 37, 42, 37)
    p.end()
    return QIcon(pm)


def fmt_bytes(n):
    if n is None:
        return ""
    for unit in ("Б", "КБ", "МБ", "ГБ", "ТБ"):
        if n < 1024 or unit == "ТБ":
            return f"{n:.0f} {unit}" if unit == "Б" else f"{n:.1f} {unit}".replace(".", ",")
        n /= 1024

COL_NAME, COL_EXT, COL_SIZE, COL_DATE, COL_ATTR = range(5)
ROLE_PATH = Qt.UserRole
ROLE_ISDIR = Qt.UserRole + 1
ROLE_SORT = Qt.UserRole + 2
ROLE_WRITABLE = Qt.UserRole + 3
ROLE_LINK = Qt.UserRole + 5            # это символическая ссылка (на папку — Alt+Shift+Enter её не считает)
ROLE_DIRSIZE = Qt.UserRole + 4         # посчитанный размер папки (Space) — для итогов в строке состояния
ROLE_FOLD = Qt.UserRole + 6             # имя группы свёрнутых файлов: строка — псевдопапка (folds.py)
ROLE_STATUS = Qt.UserRole + 20          # пометка от плагина (panel_status): "modified", "untracked"…


def human_size(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def attr_string(mode: int) -> str:
    return stat.filemode(mode)


class FileItem(QTreeWidgetItem):
    """Элемент списка с собственной сортировкой: [..] всегда сверху, папки над файлами."""

    def __lt__(self, other):
        tree = self.treeWidget()
        col = tree.sortColumn() if tree else COL_NAME
        asc = (tree.header().sortIndicatorOrder() == Qt.AscendingOrder) if tree else True

        a_up, b_up = self.data(0, ROLE_SORT) == "..", other.data(0, ROLE_SORT) == ".."
        if a_up or b_up:
            # Qt при убывающей сортировке инвертирует результат — компенсируем
            return a_up if asc else b_up

        a_fold, b_fold = bool(self.data(0, ROLE_FOLD)), bool(other.data(0, ROLE_FOLD))
        if a_fold != b_fold:                            # свёрнутые — сразу под [..], над папками
            return a_fold if asc else b_fold

        a_dir, b_dir = self.data(0, ROLE_ISDIR), other.data(0, ROLE_ISDIR)
        if a_dir != b_dir:
            return a_dir if asc else b_dir

        a, b = self.data(col, ROLE_SORT), other.data(col, ROLE_SORT)
        if a == b:
            return (self.data(COL_NAME, ROLE_SORT) or "") < (other.data(COL_NAME, ROLE_SORT) or "")
        return a < b


class CursorDelegate(QStyledItemDelegate):
    """Qt рисует текст выделенной строки цветом HighlightedText и забывает про цвет пометки.
    Подменяем его для помеченных: под синим курсором — жёлтый, под серым — красный."""

    def __init__(self, panel):
        super().__init__(panel.tree)
        self.panel = panel

    def initStyleOption(self, opt, index):
        super().initStyleOption(opt, index)
        fg = index.data(Qt.ForegroundRole)
        if fg is not None and QBrush(fg).color() == C.FG_MARKED:
            opt.palette.setColor(QPalette.HighlightedText,
                                 C.MARKED_ON_CURSOR if self.panel.is_active else C.FG_MARKED)


_disk_icon = None


def disk_icon():
    """Диск для строки пути: белый контур — строка всегда цветная."""
    global _disk_icon
    if _disk_icon is None:
        pm = QPixmap(64, 64)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(QColor("#FFFFFF"), 5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPolyline([QPoint(6, 36), QPoint(16, 12), QPoint(48, 12), QPoint(58, 36)])
        p.drawRoundedRect(6, 36, 52, 18, 4, 4)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(QPoint(46, 45), 4, 4)
        p.end()
        _disk_icon = QIcon(pm)
    return _disk_icon


def disk_menu_icon(kind):
    name, std = {"removable": ("drive-removable-media", QStyle.SP_DriveFDIcon),
                 "network": ("folder-remote", QStyle.SP_DriveNetIcon)}.get(kind, ("drive-harddisk", QStyle.SP_DriveHDIcon))
    return QIcon.fromTheme(name, QApplication.style().standardIcon(std))


class PathEdit(QLineEdit):
    """Заголовок панели с путём. Выглядит как надпись; клик (или Ctrl+L) — становится полем:
    путь выделен, его можно скопировать (Ctrl+C — в поле ввода это текст) или поправить и нажать Enter. Esc — отмена."""

    def __init__(self, panel):
        super().__init__()
        self.panel = panel
        self.editing = False
        self.setReadOnly(True)
        self.setFrame(False)
        self.setFocusPolicy(Qt.ClickFocus)
        self.returnPressed.connect(self._commit)
        self.a_disks = self.addAction(disk_icon(), QLineEdit.TrailingPosition)
        self.a_disks.setToolTip("Примонтированные диски")
        self.a_disks.triggered.connect(self.show_disks)

    def show_disks(self):
        self.panel.activated.emit(self.panel)
        menu = self.disks_menu()
        menu.exec(self.mapToGlobal(QPoint(self.width() - menu.sizeHint().width(), self.height())))   # правым краем под значком

    def disks_menu(self):
        menu, found = QMenu(self), disks.mounted()
        here = disks.holding(found, self.panel.path) if self.panel.fs is LOCAL else None

        def text(s):                               # имя и метка — чужие: табуляция или «&» не должны испортить меню
            return re.sub(r"[\x00-\x1f]", " ", s).replace("&", "&&")
        for i, d in enumerate(found):
            where = "" if d.path.rsplit("/", 1)[-1] == d.name else f"   {text(d.path)}"
            size = f"\t{fmt_bytes(d.free)} свободно из {fmt_bytes(d.total)}" if d.total else "\tсеть" if d.kind == "network" else ""
            a = menu.addAction(disk_menu_icon(d.kind), (f"&{i + 1}  " if i < 9 else "    ") + text(d.name) + where + size)
            a.setToolTip(d.path)
            a.triggered.connect(lambda _=False, p=d.path: self._go_disk(p))
            if d is here:                          # диск, на котором стоим, — жирным
                menu.setDefaultAction(a)
        return menu

    def _go_disk(self, path):
        self.panel.load(path, fs=LOCAL)            # и с сервера, и из архива — на свой диск
        if self.panel.isVisible():
            self.panel.tree.setFocus()

    def show_path(self):
        """Путь панели + заметка плагина («main ↑2») — только для показа, не для правки."""
        note = getattr(self.panel, "status_note", "")
        fold = self.panel.fold
        self.setText(self.panel.uri() + (f"   ▸ {fold}" if fold else "") + (f"   ⎇ {note}" if note else ""))
        self.setCursorPosition(0)

    def start_edit(self):
        self.editing = True
        self.a_disks.setVisible(False)             # значок белый, а поле в правке — нет
        self.setText(self.panel.uri())             # править — только путь, без заметки
        self.setReadOnly(False)
        self.panel._update_header()
        self.setFocus()
        self.selectAll()

    def stop_edit(self, back_to_list=True):
        if not self.editing:
            return
        self.editing = False
        self.a_disks.setVisible(True)
        self.setReadOnly(True)
        self.show_path()
        self.panel._update_header()
        if back_to_list:
            self.panel.tree.setFocus()

    def _commit(self):
        text = self.text().strip()
        self.stop_edit()
        if text and text != self.panel.uri():
            self.panel.go_location(text)

    def mousePressEvent(self, e):
        if not self.editing:
            self.panel.activated.emit(self.panel)
            self.start_edit()
            return
        super().mousePressEvent(e)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.stop_edit()
            return
        super().keyPressEvent(e)

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        self.stop_edit(back_to_list=False)     # ушли мышкой куда-то ещё — просто вернуть путь


class SortHeader(QHeaderView):
    """Заголовки колонок; та, по которой отсортировано, слегка утоплена."""

    def __init__(self, parent):
        super().__init__(Qt.Horizontal, parent)
        self.setSectionsMovable(True)                       # как у заголовка QTreeView по умолчанию
        self.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)

    def paintSection(self, painter, rect, index):
        painter.save()
        super().paintSection(painter, rect, index)
        painter.restore()
        if not self.isSortIndicatorShown() or index != self.sortIndicatorSection():
            return
        r = rect.adjusted(0, 0, -1, -1)
        painter.fillRect(rect, C.SORT_BG)
        painter.setPen(C.SORT_SHADOW)
        painter.drawLine(r.topLeft(), r.topRight())
        painter.drawLine(r.topLeft(), r.bottomLeft())
        painter.setPen(C.SORT_LIGHT)
        painter.drawLine(r.bottomLeft(), r.bottomRight())
        painter.drawLine(r.topRight(), r.bottomRight())


class FilePanel(QFrame):
    activated = Signal(object)       # панель получила фокус
    path_changed = Signal(str)

    def __init__(self, path: str, font: QFont, icons: Icons, show_hidden: bool = False,
                 fs: FS = LOCAL, parent=None):
        super().__init__(parent)
        self.fs = fs                       # в какой файловой системе живёт панель
        self.path = posixpath.normpath(path)
        self.marked: set[str] = set()
        self.show_hidden = show_hidden
        self.icons = icons
        self.tab_name = ""                 # "" — имя вкладки по каталогу
        self.side = None                   # PanelSide, в которой живёт панель
        self.pinned = False                # вкладка закреплена: случайно не закрыть
        self.folds = []                    # свёрнутое в этом каталоге: [(имя, [файлы])]
        self.fold = ""                     # показываем только эту группу ("" — каталог целиком)

        self.header = PathEdit(self)

        self.tree = QTreeWidget()
        self.tree.setHeader(SortHeader(self.tree))
        self.tree.setColumnCount(5)
        self.tree.setHeaderLabels(["Имя", "Тип", "Размер", "Дата", "Атрибуты"])
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(False)
        self.tree.setSelectionMode(QAbstractItemView.SingleSelection)
        self.tree.setSortingEnabled(True)
        self.tree.sortByColumn(self.DEFAULT_SORT, Qt.AscendingOrder)
        self._apply_font(font)
        h = self.tree.header()
        h.setStretchLastSection(False)
        h.setSectionResizeMode(COL_NAME, QHeaderView.Stretch)
        for c in (COL_EXT, COL_SIZE, COL_DATE, COL_ATTR):
            h.setSectionResizeMode(c, QHeaderView.ResizeToContents)

        self.is_active = False
        self.tree.setItemDelegate(CursorDelegate(self))
        self.tree.itemDoubleClicked.connect(lambda it, _c: self.enter(it))
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)          # правая кнопка — меню файла
        self.tree.customContextMenuRequested.connect(self._context_menu)
        self.tree.installEventFilter(self)
        self.tree.viewport().installEventFilter(self)

        self.status = QLabel()
        self.status.setContentsMargins(4, 2, 4, 2)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(1)
        lay.addWidget(self.header)
        lay.addWidget(self.tree, 1)
        lay.addWidget(self.status)
        self.setFrameShape(QFrame.StyledPanel)

        self.icon_up = self.style().standardIcon(QStyle.SP_FileDialogToParent)

        self.set_active(False)
        self.load(self.path)

    # ---------- загрузка каталога ----------
    def uri(self, path: str | None = None) -> str:
        return self.fs.uri(self.path if path is None else path)

    def load(self, path: str, select: str | None = None, row: int = 0, keep_marks: bool = False,
             fs: FS | None = None, marks: set | None = None, fold: str | None = None):
        """Открыть каталог. fs — сменить файловую систему (например, с сервера домой). fold — группа свёрнутых
        файлов ("" — весь каталог); не указана — какая была, а если select свёрнут — та, где он."""
        fs = fs or self.fs
        path = posixpath.normpath(path)
        if self._wrong_kind(fs) and self.side is not None:
            # файловая панель не умеет показывать базу и наоборот — открываем рядом новую вкладку
            self.side.add_tab(path, "", index=self.side.index_of(self) + 1, fs=fs)
            return
        entries = self._fetch(fs, path)
        if entries is None:
            return
        self.folds = self._read_folds(fs, path, entries)
        if fold is None:
            fold = self.fold if path == self.path and fs is self.fs else ""
            if select and not select.startswith(folds.MARK) and any(e.name == select for e in entries):
                fold = folds.group_of(self.folds, select) or ""
        self.fold = fold if any(g == fold for g, _ in self.folds) else ""
        old_marks = self.marked if keep_marks and path == self.path and fs is self.fs else set()
        if marks:                                 # тот же каталог в переоткрытом архиве
            old_marks = marks
        left_archive = (scheme(self.fs) in ("arc", "list") or getattr(self.fs, "file_db", False)) and fs is not self.fs
        self.fs, self.path = fs, path
        if left_archive:                          # ушли из архива — может, его пора закрыть
            w = self.window()
            if hasattr(w, "gc_archives"):
                QTimer.singleShot(0, w.gc_archives)
        self.marked = set()
        self.tree.setSortingEnabled(False)
        self.tree.clear()
        self.tree.setHeaderLabels(self._headers(path))

        if path != "/" or scheme(fs) in ("arc", "list") or getattr(fs, "file_db", False):   # из корня архива/списка/файла базы «..» — туда, где он лежит
            up = FileItem(["[..]", "", "<DIR>", "", ""])
            up.setIcon(COL_NAME, self.icon_up)
            up.setData(0, ROLE_PATH, posixpath.dirname(path))
            up.setData(0, ROLE_ISDIR, True)
            for c in range(5):
                up.setData(c, ROLE_SORT, "..")
            self.tree.addTopLevelItem(up)

        hide = {f for _, files in self.folds for f in files}
        inside = set(dict(self.folds)[self.fold]) if self.fold else None
        if not self.fold:
            here = {e.name for e in entries if self.show_hidden or not self._is_hidden(e)}
            for g, files in self.folds:
                it = self._fold_item(g, sum(f in here for f in files))
                if it.data(0, ROLE_PATH) in old_marks:
                    self.marked.add(it.data(0, ROLE_PATH))
                self._paint(it)
                self.tree.addTopLevelItem(it)
        for e in entries:
            if self._is_hidden(e) and not self.show_hidden:
                continue
            if e.name not in inside if inside is not None else e.name in hide:
                continue
            it = self._make_item(e)
            if e.path in old_marks:
                self.marked.add(e.path)
            self._paint(it)
            self.tree.addTopLevelItem(it)

        self.tree.setSortingEnabled(True)
        self._select_name(select, row)
        self.status_note = ""
        if not self.header.editing:
            self.header.show_path()
        self._update_header()                 # могли перейти с диска на сервер и обратно
        self._fit_columns()
        self.update_status()
        self.path_changed.emit(self.uri())
        w = self.window()
        if getattr(w, "plugins", None) is not None and scheme(self.fs) != "db":
            w.plugins.request_status(self)    # пометки плагинов (git…) — в фоне, придут позже

    def can_fold(self):
        """Здесь можно сворачивать: обычный каталог на диске или на сервере."""
        return (self.fs is LOCAL or scheme(self.fs) == "sftp") and not isinstance(self, ConsolePanel)

    def _read_folds(self, fs, path, entries):
        if not (fs is LOCAL or scheme(fs) == "sftp") or not any(e.name == folds.CONF for e in entries):
            return []
        try:
            if fs.local:
                if not os.path.isfile(os.path.join(path, folds.CONF)):     # канал и т. п. — не читать: зависнем
                    return []
                return folds.read(fs, path)[1]
            return run_bg(self.window(), f"Чтение {fs.uri(path)}", lambda ui: folds.read(fs, path)[1], delay=0.3)
        except (folds.Broken, OSError, fileops.Cancelled):
            return []                                   # показываем каталог как есть; причину скажем при изменении

    def _fold_item(self, name, n):
        it = FileItem([f"[{name}]", "", f"{n} шт.", "", ""])
        it.setIcon(COL_NAME, self.icons.folder)
        it.setData(0, ROLE_FOLD, name)
        it.setData(0, ROLE_PATH, posixpath.join(self.path, folds.MARK + name))    # заведомо не настоящий путь
        it.setData(0, ROLE_ISDIR, True)
        it.setData(0, ROLE_LINK, False)
        for c, v in ((COL_NAME, name.lower()), (COL_EXT, ""), (COL_SIZE, n), (COL_DATE, 0), (COL_ATTR, "")):
            it.setData(c, ROLE_SORT, v)
        it.setTextAlignment(COL_SIZE, Qt.AlignRight | Qt.AlignVCenter)
        it.setToolTip(COL_NAME, "Свёрнутые файлы: Enter — показать, Shift+F6 — переименовать, F8 — развернуть\n"
                                "Сами файлы лежат в этой же папке")
        f = QFont(self.tree.font())
        f.setBold(True)
        it.setFont(COL_NAME, f)
        return it

    # --- части load(), которые панель базы переопределяет ---
    HEADERS = ["Имя", "Тип", "Размер", "Дата", "Атрибуты"]
    DEFAULT_SORT = COL_EXT                    # файлы: по типу (внутри — по имени), папки сверху

    def _fit_columns(self):
        pass

    def _key_hook(self, ev):
        """Свои клавиши наследника (панель базы). True — нажатие обработано."""
        return False

    def _headers(self, path):
        return self.HEADERS

    def _wrong_kind(self, fs):
        return scheme(fs) == "db"

    def _is_hidden(self, e):
        return e.name.startswith(".")

    def _fetch(self, fs, path):
        """Записи каталога или None (ошибку уже показали / пользователь отменил)."""
        try:
            if fs.local or scheme(fs) in ("arc", "list"):
                return fs.listdir(path)           # локально и в архиве (индекс в памяти) — мгновенно
            # сервер — в фоне; «Отмена» просто перестаёт ждать
            return run_bg(self.window(), f"Чтение {fs.uri(path)}",
                          lambda ui: fs.listdir(path), delay=0.3, abandon=True)
        except fileops.Cancelled:
            return None
        except OSError as e:
            QMessageBox.warning(self, "TCLinux", f"Не могу открыть:\n{fs.uri(path)}\n\n{e.strerror or e}")
            return None

    def _make_item(self, e):
        name, is_dir = e.name, e.is_dir
        if is_dir:
            base, ext = name, ""
            shown = f"[{name}]"
            size_txt, size_key = "<DIR>", -1
        else:
            base, ext = os.path.splitext(name)
            if not base:              # .bashrc — это имя, а не расширение
                base, ext = name, ""
            ext = ext.lstrip(".")
            shown = base
            size_txt, size_key = human_size(e.size), e.size
        dt = datetime.fromtimestamp(e.mtime)
        it = FileItem([shown, ext, size_txt, dt.strftime("%d.%m.%Y %H:%M"), attr_string(e.mode)])
        it.setIcon(COL_NAME, self.icons.folder if is_dir else self.icons.for_file(name, e.mode))
        it.setData(0, ROLE_PATH, e.path)
        it.setData(0, ROLE_ISDIR, is_dir)
        it.setData(0, ROLE_LINK, bool(e.is_link))
        it.setData(COL_NAME, ROLE_SORT, name.lower())
        it.setData(COL_EXT, ROLE_SORT, ext.lower())
        it.setData(COL_SIZE, ROLE_SORT, size_key)
        it.setData(COL_DATE, ROLE_SORT, e.mtime)
        it.setData(COL_ATTR, ROLE_SORT, attr_string(e.mode))
        it.setTextAlignment(COL_SIZE, Qt.AlignRight | Qt.AlignVCenter)
        sizer = getattr(self.window(), "sizer", None)
        if is_dir and sizer is not None:
            res = sizer.get(self.size_fs(), e.path)
            if res is not None:
                self._apply_size(it, res, queued=not res.done)
        if is_dir:
            f = QFont(self.tree.font())
            f.setBold(True)
            it.setFont(COL_NAME, f)
        return it

    def reload(self):
        """Перечитать каталог, сохранив курсор (по имени, а если файл исчез — по номеру строки)."""
        it = self.tree.currentItem()
        row = self.tree.indexOfTopLevelItem(it) if it else 0
        name = None
        if it and it.data(0, ROLE_SORT) != "..":
            name = posixpath.basename(it.data(0, ROLE_PATH))
        path = self.fs.existing_dir(self.path)   # каталог удалили/переместили — поднимаемся
        self.load(path, select=name, row=row, keep_marks=True, fold=self.fold if path == self.path else None)

    def _select_name(self, name: str | None, row: int = 0):
        n = self.tree.topLevelItemCount()
        if not n:
            return
        target = min(row, n - 1)
        if name:
            for i in range(n):
                if posixpath.basename(self.tree.topLevelItem(i).data(0, ROLE_PATH)) == name:
                    target = i
                    break
        self.tree.setCurrentItem(self.tree.topLevelItem(target))

    def _selected_items(self):
        res = [it for it in self._items() if it.data(0, ROLE_PATH) in self.marked]
        it = self.tree.currentItem()
        return res or ([it] if it and it.data(0, ROLE_SORT) != ".." else [])

    def selected_paths(self, inside=True) -> list[str]:
        """Помеченные (в порядке на экране), а если пометок нет — файл под курсором. Свёрнутая группа — это её
        файлы (inside=False — группы пропустить)."""
        res = []
        for it in self._selected_items():
            g = it.data(0, ROLE_FOLD)
            if not g:
                res.append(it.data(0, ROLE_PATH))
            elif inside:
                paths = (posixpath.join(self.path, f) for f in dict(self.folds).get(g, []))
                res += [p for p in paths if self.fs.lexists(p)]
        return res

    def selected_folds(self) -> list[str]:
        """Имена выбранных групп свёрнутых файлов."""
        return [it.data(0, ROLE_FOLD) for it in self._selected_items() if it.data(0, ROLE_FOLD)]

    # ---------- действия ----------
    def enter(self, item=None):
        item = item or self.tree.currentItem()
        if not item:
            return
        p = item.data(0, ROLE_PATH)
        if item.data(0, ROLE_SORT) == "..":
            self.go_up()
        elif item.data(0, ROLE_FOLD):
            self.load(self.path, fold=item.data(0, ROLE_FOLD))
        elif scheme(self.fs) == "list" and self.path == "/":
            self.window().reveal(LOCAL, p, enter_dir=bool(item.data(0, ROLE_ISDIR)))   # список -> к самому файлу
        elif item.data(0, ROLE_ISDIR):
            self.load(p)
        else:
            self.window().open_file(self, p)     # плагины → список → архив как папка → приложение системы

    def go_up(self):
        if self.fold:                            # из свёрнутых — в тот же каталог, курсор на группе
            self.load(self.path, select=folds.MARK + self.fold, fold="")
            return
        if getattr(self.fs, "file_db", False) and self.path in ("/", self.fs.home):
            w = self.window()                     # файл базы (SQLite): из main — к файлу, курсор на нём
            if hasattr(w, "leave_db_file"):
                w.leave_db_file(self)
            return
        if self.path == "/" and isinstance(self.fs, ArchiveFS):
            a = self.fs                           # из корня архива — в каталог, где он лежит, курсор на нём
            self.load(posixpath.dirname(a.outer_path), select=posixpath.basename(a.outer_path), fs=a.outer_fs)
            return
        if self.path != "/":
            old = posixpath.basename(self.path)
            self.load(posixpath.dirname(self.path), select=old)

    def toggle_mark(self, size=False):
        it = self.tree.currentItem()
        if not it or it.data(0, ROLE_SORT) == "..":
            return
        p = it.data(0, ROLE_PATH)
        if size and it.data(0, ROLE_ISDIR) and not it.data(0, ROLE_FOLD):
            self.request_size(p)
        if p in self.marked:
            self.marked.discard(p)
        else:
            self.marked.add(p)
        self._paint(it)
        below = self.tree.itemBelow(it)
        if below:
            self.tree.setCurrentItem(below)
        self.update_status()

    # ---------- размер папок (Space, Alt+Shift+Enter) ----------
    def size_fs(self):
        """В какой ФС считать: в списке файлов — это настоящие файлы на диске."""
        return LOCAL if scheme(self.fs) == "list" else self.fs

    def request_size(self, path):
        w = self.window()
        if getattr(w, "sizer", None) is None or scheme(self.fs) == "db":
            return
        if w.sizer.request(self.size_fs(), path):
            self.show_dir_size(path, None)
        w.size_status()

    def size_all(self):
        n = 0
        for it in self._items():
            # ссылки на папки — только явно (Space): за ними бывает /usr или весь диск
            if it.data(0, ROLE_ISDIR) and not it.data(0, ROLE_LINK) and not it.data(0, ROLE_FOLD):
                self.request_size(it.data(0, ROLE_PATH))
                n += 1
        if not n:
            self.window().statusBar().showMessage("Папок здесь нет", 3000)

    def show_dir_size(self, path, res):
        """res: None — в очереди; Result — промежуточный или итог."""
        for it in self._items():
            if it.data(0, ROLE_PATH) != path:
                continue
            self._apply_size(it, res, queued=res is None)
            self.update_status()
            return

    def _apply_size(self, it, res, queued=False):
        if queued:
            it.setText(COL_SIZE, "…")
            it.setToolTip(COL_SIZE, "В очереди на подсчёт (Esc — остановить)")
            return
        if res is None:
            return
        info = f"файлов: {res.files:,}, папок: {res.dirs:,}".replace(",", " ")
        if res.errors:
            info += f"\nне прочитано (нет прав): {res.errors}"
        if res.skipped_mounts:
            info += f"\nдругие файловые системы не считались: {res.skipped_mounts}"
        if res.error:
            it.setText(COL_SIZE, "<DIR>")
            it.setToolTip(COL_SIZE, f"Не посчитать: {res.error}")
            it.setData(0, ROLE_DIRSIZE, None)
        elif res.cancelled:
            it.setText(COL_SIZE, "<DIR>")
            it.setToolTip(COL_SIZE, "Подсчёт остановлен")
            it.setData(0, ROLE_DIRSIZE, None)
        elif not res.done:
            it.setText(COL_SIZE, "≈" + human_size(res.size) + "…")
            it.setToolTip(COL_SIZE, "Считаю… " + info)
        else:
            it.setText(COL_SIZE, human_size(res.size) + (" !" if res.errors else ""))
            it.setToolTip(COL_SIZE, info)
            it.setData(0, ROLE_DIRSIZE, res.size)
            it.setData(COL_SIZE, ROLE_SORT, res.size)

    # ---------- выделение группами (как в TC: Num+ / Num- / Num* / Ctrl+A) ----------
    def _items(self):
        for i in range(self.tree.topLevelItemCount()):
            it = self.tree.topLevelItem(i)
            if it.data(0, ROLE_SORT) != "..":
                yield it

    def _click_mark(self, ev):
        """Ctrl+щелчок — пометить или снять пометку, Shift+щелчок — пометить от курсора до этой строки."""
        it = self.tree.itemAt(ev.position().toPoint())
        if it is None:
            return False
        self.tree.setFocus()
        rows = [self.tree.indexOfTopLevelItem(x or it) for x in (self.tree.currentItem(), it)]
        if ev.modifiers() == Qt.ControlModifier:
            rows = rows[1:] * 2
        on = ev.modifiers() == Qt.ShiftModifier or it.data(0, ROLE_PATH) not in self.marked
        for i in range(min(rows), max(rows) + 1):
            x = self.tree.topLevelItem(i)
            if x.data(0, ROLE_SORT) != "..":
                (self.marked.add if on else self.marked.discard)(x.data(0, ROLE_PATH))
                self._paint(x)
        self.tree.setCurrentItem(it)
        self.update_status()
        return True

    def _set_marks(self, fn):
        """fn(item, is_dir, marked) -> True/False — новая пометка элемента."""
        for it in self._items():
            p = it.data(0, ROLE_PATH)
            on = bool(fn(it, bool(it.data(0, ROLE_ISDIR)), p in self.marked))
            if on != (p in self.marked):
                (self.marked.add if on else self.marked.discard)(p)
                self._paint(it)
        self.update_status()

    def mark_all(self, on=True):
        """Ctrl+A / Ctrl+Num+ — всё (и папки); Ctrl+Num- — снять всё."""
        self._set_marks(lambda it, d, m: on)

    def invert_marks(self):
        """Num* — как в TC: файлы инвертируются, папки — нет (пометки на папках остаются как были).
        Ничего не помечено — значит, выделить все файлы."""
        self._set_marks(lambda it, d, m: m if d else not m)

    def mark_mask(self, mask: str, on: bool):
        """Num+ / Num-: маски через «;» — файлы; маска с «/» на конце — папки («src/», «*/» — все)."""
        parts = [x.strip() for x in re.split(r"[;,]", mask or "") if x.strip()]
        files = [x for x in parts if not x.endswith("/")]
        dirs = [x.rstrip("/") or "*" for x in parts if x.endswith("/")]
        fmatch = search.compile_masks(";".join("*" if x == "*.*" else x for x in files), False) if files else None
        dmatch = search.compile_masks(";".join(dirs), False) if dirs else None

        def fn(it, is_dir, marked):
            name = posixpath.basename(it.data(0, ROLE_PATH))
            m = None if it.data(0, ROLE_FOLD) else dmatch if is_dir else fmatch
            return on if m is not None and m(name) else marked
        self._set_marks(fn)

    def _apply_font(self, font: QFont):
        self.tree.setFont(font)
        h = QFontMetrics(font).height()
        self.tree.setIconSize(QSize(h, h))    # иконки растут вместе со шрифтом

    def may_close(self):
        """Вкладку закрывают: False — пользователь передумал."""
        return True

    def dispose(self):
        """Вкладка закрыта — отпустить своё."""

    def set_font(self, font: QFont):
        self._apply_font(font)
        self.reload()                      # пересоздать строки: у папок свой жирный шрифт

    def go_location(self, text):
        """Путь, набранный в заголовке: каталог — перейти; файл — перейти в его каталог и встать на него."""
        got = self.window().resolve(text, self.fs, self.path)
        if not got:
            return
        fs, path = got
        if fs.isdir(path):
            self.load(path, fs=fs)
        elif fs.lexists(path):
            self.load(posixpath.dirname(path), select=posixpath.basename(path), fs=fs)
        else:
            QMessageBox.warning(self, "TCLinux", f"Не существует:\n{fs.uri(path)}")
        self.tree.setFocus()

    def _paint(self, it):
        p = it.data(0, ROLE_PATH)
        tag = it.data(0, ROLE_STATUS)
        if it.data(0, ROLE_FOLD):
            for c in range(5):
                it.setBackground(c, QBrush(C.FOLD_BG))
        if p in self.marked:
            color = C.FG_MARKED
        elif it.data(0, ROLE_FOLD):
            color = C.FOLD_FG
        elif tag:
            color = getattr(C, "ST_" + tag.upper(), C.FG_FILE)
        elif os.path.basename(p).startswith("."):
            color = C.FG_HIDDEN
        else:
            color = C.FG_FILE
        for c in range(5):
            it.setForeground(c, QBrush(color))

    def _context_menu(self, pos):
        """Правая кнопка: курсор — на элемент под мышью (выделение не трогаем), панель — активной."""
        w = self.window()
        if not hasattr(w, "show_context_menu"):
            return
        item = self.tree.itemAt(pos)
        if item is not None and item.data(0, ROLE_PATH) not in self.marked:
            self.tree.setCurrentItem(item)
        w.set_active(self)
        w.show_context_menu(self, item, self.tree.viewport().mapToGlobal(pos))

    def apply_status(self, marks: dict, note: str):
        """Пометки плагинов пришли из фона: цвет имени + подсказка; заметка — в заголовок."""
        import plugin_api
        for i in range(self.tree.topLevelItemCount()):
            it = self.tree.topLevelItem(i)
            if it.data(0, ROLE_SORT) == "..":
                continue
            tag = marks.get(posixpath.basename(it.data(0, ROLE_PATH)))
            if tag != it.data(0, ROLE_STATUS):
                it.setData(0, ROLE_STATUS, tag)
                it.setToolTip(COL_NAME, plugin_api.STATUS_TAGS.get(tag, "") if tag else "")
                self._paint(it)
        self.status_note = note
        self.status_marked = bool(marks)
        if not self.header.editing:
            self.header.show_path()

    def update_status(self):
        files = dirs = total = msize = mfiles = mdirs = folded = 0
        for i in range(self.tree.topLevelItemCount()):
            it = self.tree.topLevelItem(i)
            if it.data(0, ROLE_SORT) == "..":
                continue
            p = it.data(0, ROLE_PATH)
            if it.data(0, ROLE_FOLD):
                folded += it.data(COL_SIZE, ROLE_SORT)
            elif it.data(0, ROLE_ISDIR):
                dirs += 1
                mdirs += p in self.marked
                ds = it.data(0, ROLE_DIRSIZE)
                if ds:
                    total += ds
                    msize += ds if p in self.marked else 0
            else:
                files += 1
                sz = it.data(COL_SIZE, ROLE_SORT)
                total += sz
                if p in self.marked:
                    mfiles += 1
                    msize += sz
        self.status.setText(
            f"{msize // 1024:,} K из {total // 1024:,} K, файлов: {mfiles} из {files}, "
            f"папок: {mdirs} из {dirs}".replace(",", " ") + (f"  свёрнуто: {folded}" if folded else "")
        )

    def current_path(self) -> str | None:
        """Под курсором (для [..] — каталог выше); на свёрнутой группе — None: это не файл."""
        it = self.tree.currentItem()
        return it.data(0, ROLE_PATH) if it and not it.data(0, ROLE_FOLD) else None

    def current_fold(self) -> str:
        it = self.tree.currentItem()
        return it.data(0, ROLE_FOLD) or "" if it else ""

    # ---------- активность ----------
    def _update_header(self):
        if self.fs.local:
            color = C.ACTIVE_HDR if self.is_active else C.INACTIVE_HDR
        elif scheme(self.fs) == "db":
            color = C.DB_ACTIVE_HDR if self.is_active else C.DB_INACTIVE_HDR
        elif scheme(self.fs) == "arc":
            color = C.ARC_ACTIVE_HDR if self.is_active else C.ARC_INACTIVE_HDR
        elif scheme(self.fs) == "list":
            color = C.LIST_ACTIVE_HDR if self.is_active else C.LIST_INACTIVE_HDR
        else:
            color = C.REMOTE_ACTIVE_HDR if self.is_active else C.REMOTE_INACTIVE_HDR
        color = color.name()
        if self.header.editing:              # режим правки — обычное поле ввода
            self.header.setStyleSheet(f"QLineEdit {{ background:{C.BG.name()}; color:{C.TEXT.name()};"
                                      f" font-weight:bold; border:2px solid {color}; padding:1px 3px; }}")
        else:
            self.header.setStyleSheet(f"QLineEdit {{ background:{color}; color:white; font-weight:bold;"
                                      f" border:none; padding:3px 5px; }}")

    def set_active(self, active: bool):
        self.is_active = active
        self._update_header()
        # Цвет курсора задаём для обеих групп палитры: Active (фокус в панели) и Inactive
        # (фокус ушёл, например, в заголовок пути) — активная панель остаётся синей в любом случае.
        pal = self.tree.palette()
        hl = C.CURSOR_ACTIVE if active else C.CURSOR_INACTIVE
        txt = C.CURSOR_ACTIVE_TEXT if active else C.CURSOR_INACTIVE_TEXT
        for group in (QPalette.Active, QPalette.Inactive):
            pal.setColor(group, QPalette.Highlight, hl)
            pal.setColor(group, QPalette.HighlightedText, txt)
        for group in (QPalette.Active, QPalette.Inactive, QPalette.Disabled):
            pal.setColor(group, QPalette.Base, C.BG)       # белый (в тёмной — тёмный) фон, а не серый темы
            pal.setColor(group, QPalette.AlternateBase, C.BG)
            pal.setColor(group, QPalette.Text, C.TEXT)
        self.tree.setPalette(pal)
        self.tree.viewport().update()

    def eventFilter(self, obj, ev):
        t = ev.type()
        if t in (QEvent.FocusIn, QEvent.MouseButtonPress):
            self.activated.emit(self)
        if t == QEvent.MouseButtonPress and obj is self.tree.viewport() and ev.button() == Qt.LeftButton \
                and ev.modifiers() in (Qt.ControlModifier, Qt.ShiftModifier) and self._click_mark(ev):
            return True
        if obj is self.tree and t == QEvent.KeyPress:
            if self._key_hook(ev):
                return True
            k = ev.key()
            ctrl = bool(ev.modifiers() & Qt.ControlModifier)
            if k in (Qt.Key_Left, Qt.Key_Right) and ev.modifiers() & ~Qt.KeypadModifier == Qt.AltModifier:
                self.side.step(1 if k == Qt.Key_Right else -1)   # Alt+←/→ — по вкладкам
                return True
            if k == Qt.Key_Tab and ctrl:         # следующая вкладка
                self.side.step(1)
                return True
            if k == Qt.Key_Backtab and ctrl:     # Ctrl+Shift+Tab — предыдущая
                self.side.step(-1)
                return True
            if ctrl and k in (Qt.Key_C, Qt.Key_X, Qt.Key_V) and not ev.modifiers() & (Qt.ShiftModifier | Qt.AltModifier):
                # буфер файлов — только в списке: в полях ввода Ctrl+C/X/V — как обычно, с текстом
                w = self.window()
                if scheme(self.fs) == "db":
                    w.statusBar().showMessage("В панели базы данных копирования файлов нет", 4000)
                elif k == Qt.Key_V:
                    w.clip_paste(self)
                elif k == Qt.Key_X and getattr(self.fs, "readonly", False):
                    w.statusBar().showMessage("Архив открыт только для чтения — можно только копировать (Ctrl+C)", 5000)
                else:
                    w.clip_put(self, cut=k == Qt.Key_X)
                return True
            if k == Qt.Key_Up and ctrl:          # каталог под курсором — в новую вкладку
                self.window().op_open_in_tab(other_side=bool(ev.modifiers() & Qt.ShiftModifier))
                return True
            if k in (Qt.Key_Tab, Qt.Key_Backtab):  # перехватываем до штатного перехода фокуса
                self.window().switch_panel()
                return True
            if k in (Qt.Key_Return, Qt.Key_Enter) and ev.modifiers() & Qt.ControlModifier:
                self.window().a_hidden.trigger()
                return True
            mods = ev.modifiers()
            if k in (Qt.Key_Return, Qt.Key_Enter) and mods & Qt.AltModifier and mods & Qt.ShiftModifier:
                self.size_all()                            # Alt+Shift+Enter — размеры всех папок (как в TC)
                return True
            if k in (Qt.Key_Return, Qt.Key_Enter):
                self.enter()
                return True
            if k == Qt.Key_Backspace:
                self.go_up()
                return True
            if k == Qt.Key_Insert:
                self.toggle_mark()
                return True
            if k == Qt.Key_Space:
                self.toggle_mark(size=True)                # на папке — ещё и посчитать размер (в фоне)
                return True
            if k == Qt.Key_Escape and not mods and getattr(self.window(), "sizer", None) is not None \
                    and self.window().sizer.busy():
                self.window().stop_sizes()
                return True
            keypad = bool(ev.modifiers() & Qt.KeypadModifier)
            if keypad and k == Qt.Key_Asterisk and not ctrl:
                self.invert_marks()
                return True
            if keypad and k in (Qt.Key_Plus, Qt.Key_Minus):
                if ctrl:
                    self.mark_all(k == Qt.Key_Plus)
                else:
                    self.window().op_mark_mask(k == Qt.Key_Plus)
                return True
            if ctrl and k == Qt.Key_A and not ev.modifiers() & (Qt.ShiftModifier | Qt.AltModifier):
                self.mark_all(True)
                return True
            if not ev.modifiers() & (Qt.ControlModifier | Qt.AltModifier) and (
                    k in (Qt.Key_QuoteLeft, Qt.Key_AsciiTilde) or ev.text() in ("`", "~", "ё", "Ё")):
                self.load(os.path.expanduser("~"), fs=LOCAL)   # ` (в русской раскладке — ё) — домой
                return True
            if k == Qt.Key_Delete:
                self.window().op_delete(permanent=bool(ev.modifiers() & Qt.ShiftModifier))
                return True
        return super().eventFilter(obj, ev)


def _depth(path):
    return len([p for p in (path or "").split("/") if p])


class DbPanel(FilePanel):
    """Панель базы данных. Вкладки, курсор, сортировка, пометки, Ctrl+R — от FilePanel;
    свои только колонки и откуда берутся записи. Уровни: базы -> таблицы -> структура таблицы.
    Изменения (запись, структура) — только для таблиц, разрешённых вручную клавишей Insert."""

    DEFAULT_SORT = COL_NAME

    @property
    def level(self):
        return _depth(self.path)               # 0 — базы, 1 — таблицы, 2 — поля таблицы

    def _fit_columns(self):
        """Имя — главное: тянется на всё свободное место. Комментарий — по содержимому,
        но 100…300 px (иначе длинные комментарии съедают имя); дальше — мышкой."""
        h = self.tree.header()
        h.setSectionResizeMode(COL_ATTR, QHeaderView.Interactive)
        w = self.tree.sizeHintForColumn(COL_ATTR)
        h.resizeSection(COL_ATTR, max(100, min(300, w)))

    def _wrong_kind(self, fs):
        return scheme(fs) != "db"

    def _key_hook(self, ev):
        # В списке таблиц Insert — разрешить/запретить запись в таблицу.
        # В структуре таблицы: Insert — новое поле, Del — удалить поле (F4 и Enter — в главном окне/enter).
        # Помечать здесь — пробелом.
        if ev.modifiers():
            return False
        main = self.window()
        if ev.key() == Qt.Key_Insert:
            if self.level == 1:
                self.toggle_writable()
            elif self.level == 2:
                db_struct.add_field(main, self)
            return True
        if ev.key() == Qt.Key_Delete and self.level == 2:
            db_struct.drop_field(main, self)
            return True
        return False

    def toggle_writable(self):
        """Запись — вручную, по одной таблице, только до конца сеанса (на диск не сохраняется)."""
        it = self.tree.currentItem()
        main = self.window()
        if not it or it.data(0, ROLE_SORT) == ".." or _depth(it.data(0, ROLE_PATH)) != 2:
            main.statusBar().showMessage("Запись разрешается для отдельной таблицы — встань на неё", 4000)
            return
        if it.data(COL_DATE, ROLE_SORT) == "view":
            main.statusBar().showMessage("Представления (view) только для чтения", 4000)
            return
        if getattr(self.fs, "copy_only", False):
            main.statusBar().showMessage("Это временная копия файла (с сервера или из архива) или нет прав на "
                                         "запись — изменения сохранить некуда, только чтение", 7000)
            return
        db, name = it.data(0, ROLE_PATH).strip("/").split("/", 1)
        key, uri = f"{db}.{name}", self.uri(it.data(0, ROLE_PATH))
        if key in self.fs.writable:
            self.fs.writable.discard(key)
            main.statusBar().showMessage(f"🔒 Запись в {uri} выключена", 4000)
        else:
            self.fs.writable.add(key)
            main.statusBar().showMessage(f"✎ Запись в {uri} разрешена до конца сеанса "
                                         "(каждый запрос — в транзакции, с подтверждением). Выключить — Insert", 8000)
        on = key in self.fs.writable
        it.setData(0, ROLE_WRITABLE, on)
        f = QFont(self.tree.font())
        f.setBold(on)
        it.setFont(COL_NAME, f)
        it.setToolTip(COL_NAME, "Запись разрешена на этот сеанс" if on else "")
        self._paint(it)

    def _headers(self, path):
        d = _depth(path)
        if d == 0:
            return ["База", "Таблиц", "Размер", "Кодировка", "Комментарий"]
        if d == 1:
            return ["Таблица", "≈ Строк", "Размер", "Тип", "Комментарий"]
        return ["Поле", "Тип", "Размер", "NULL", "Комментарий"]

    def _is_hidden(self, e):
        return e.system                         # mysql, sys… — как .файлы: видны по Ctrl+H

    def _fetch(self, fs, path):
        self._col_order = 1                     # поля структуры — в порядке таблицы (с 1: 0 ломает сравнение «or ""»)
        try:
            if not fs.ensure(path):             # сеанс открываем в GUI-потоке: может спросить пароль
                return None
            return run_bg(self.window(), f"Чтение {fs.uri(path)}",
                          lambda ui: fs.listdir(path), delay=0.3, abandon=True)
        except fileops.Cancelled:
            return None
        except Exception as e:                  # ошибки драйверов БД — не OSError
            QMessageBox.warning(self, "TCLinux", f"Не могу открыть:\n{fs.uri(path)}\n\n{e}")
            return None

    def _make_item(self, e):
        if _depth(e.path) == 3:
            return self._make_column_item(e)
        icons = db_icons()
        if _depth(e.path) == 1:
            rows_txt = "" if e.rows is None else f"{e.rows:,}".replace(",", " ")
            shown = f"[{e.name}]"
        else:
            rows_txt = "—" if e.rows is None else ("" if e.exact else "≈ ") + f"{e.rows:,}".replace(",", " ")
            shown = e.name
        it = FileItem([shown, rows_txt, fmt_bytes(e.size), e.kind, e.comment])
        it.setIcon(COL_NAME, icons["db"] if _depth(e.path) == 1 else icons["view" if e.kind == "view" else "table"])
        it.setData(0, ROLE_PATH, e.path)
        it.setData(0, ROLE_ISDIR, e.is_dir)
        it.setData(0, ROLE_WRITABLE, e.writable)
        it.setData(COL_NAME, ROLE_SORT, e.name.lower())
        it.setData(COL_EXT, ROLE_SORT, -1 if e.rows is None else e.rows)
        it.setData(COL_SIZE, ROLE_SORT, -1 if e.size is None else e.size)
        it.setData(COL_DATE, ROLE_SORT, e.kind.lower())
        it.setData(COL_ATTR, ROLE_SORT, e.comment.lower())
        it.setData(COL_EXT, Qt.UserRole + 4, e.size)     # для итогов в строке статуса
        for c in (COL_EXT, COL_SIZE):
            it.setTextAlignment(c, Qt.AlignRight | Qt.AlignVCenter)
        if e.comment:
            it.setToolTip(COL_ATTR, e.comment)
        if e.writable:
            it.setToolTip(COL_NAME, "Запись разрешена на этот сеанс")
        if _depth(e.path) == 1 or e.writable:   # базы и таблицы с разрешённой записью — жирным
            f = QFont(self.tree.font())
            f.setBold(True)
            it.setFont(COL_NAME, f)
        it.setData(0, Qt.UserRole + 5, e.system)
        return it

    def _make_column_item(self, e):
        """Поле таблицы: имя (ключ — значком), тип, размер, NULL, комментарий."""
        it = FileItem([e.name, e.kind, e.length, "да" if e.nullable else "", e.comment])
        icons = db_icons()
        if e.keys == "PRI":
            it.setIcon(COL_NAME, icons["pk"])
            it.setToolTip(COL_NAME, "первичный ключ")
            f = QFont(self.tree.font())
            f.setBold(True)
            it.setFont(COL_NAME, f)
        elif e.keys == "IDX":
            it.setIcon(COL_NAME, icons["idx"])
            it.setToolTip(COL_NAME, "входит в индекс")
        else:
            it.setIcon(COL_NAME, icons["field"])     # без значка имена съезжают относительно ключей
        it.setData(0, ROLE_PATH, e.path)
        it.setData(0, ROLE_ISDIR, False)
        it.setData(0, ROLE_WRITABLE, False)
        it.setData(0, Qt.UserRole + 5, False)
        # порядок полей как в таблице — сортировка «по имени» ставит их по номеру
        it.setData(COL_NAME, ROLE_SORT, self._col_order)
        self._col_order += 1
        it.setData(COL_EXT, ROLE_SORT, e.kind.lower())
        it.setData(COL_SIZE, ROLE_SORT, e.length)
        it.setData(COL_DATE, ROLE_SORT, 0 if e.nullable else 1)
        it.setData(COL_ATTR, ROLE_SORT, e.comment.lower())
        if e.comment:
            it.setToolTip(COL_ATTR, e.comment)
        return it

    _col_order = 1

    def _paint(self, it):
        if it.data(0, ROLE_PATH) in self.marked:
            color = C.FG_MARKED
        elif it.data(0, ROLE_WRITABLE):
            color = C.WRITABLE_FG
        elif it.data(0, Qt.UserRole + 5):
            color = C.SYSTEM_FG
        else:
            color = C.FG_FILE
        for c in range(5):
            it.setForeground(c, QBrush(color))

    def enter(self, item=None):
        item = item or self.tree.currentItem()
        if not item:
            return
        if item.data(0, ROLE_SORT) == "..":
            self.go_up()
        elif item.data(0, ROLE_ISDIR):
            self.load(item.data(0, ROLE_PATH))     # база -> таблицы, таблица -> её структура
        else:
            db_struct.edit_field(self.window(), self)

    def update_status(self):
        if self.level == 2:
            n = sum(1 for i in range(self.tree.topLevelItemCount())
                    if self.tree.topLevelItem(i).data(0, ROLE_SORT) != "..")
            db, table = [p for p in self.path.split("/") if p]
            if f"{db}.{table}" in self.fs.writable:
                mode = "✎ изменение разрешено: Insert — поле, Enter — правка, Del — удалить, пробел+F4 — составной ключ"
            else:
                mode = "🔒 только просмотр (Insert на таблице в списке — разрешить изменения); F3 — данные, F1 — схема"
            self.status.setText(f"полей: {n} — {mode}")
            return
        self._status_tables()

    def _status_tables(self):
        n = size = rows = 0
        approx = False
        for i in range(self.tree.topLevelItemCount()):
            it = self.tree.topLevelItem(i)
            if it.data(0, ROLE_SORT) == "..":
                continue
            n += 1
            size += it.data(COL_SIZE, ROLE_SORT) if (it.data(COL_SIZE, ROLE_SORT) or -1) > 0 else 0
            r = it.data(COL_EXT, ROLE_SORT)
            if self.level == 1 and r is not None and r > 0:
                rows += r
                approx = approx or it.text(COL_EXT).startswith("≈")
        what = "баз" if self.path == "/" else "таблиц"
        extra = "" if self.path == "/" else f", {'≈ ' if approx else ''}{rows:,} строк".replace(",", " ")
        self.status.setText(f"🔒 только чтение — {what}: {n}, {fmt_bytes(size) or '0 Б'}{extra}")


class ConsolePanel(FilePanel):
    """Вкладка-консоль: «каталог», в котором вместо списка файлов — оболочка. Снаружи это обычная локальная
    панель: path — текущий каталог оболочки (F5 из соседней панели копирует туда), load() — cd, фокус списка
    уходит консоли. Сам список пуст, поэтому F8, F5 и прочее здесь ничего не трогают.
    fs — SFTP-сервер: оболочка там же, через ssh; каталог она сообщает сама (console.RemoteShell)."""

    def __init__(self, path, font, icons, show_hidden=False, fs=LOCAL, parent=None):
        self.console = None
        super().__init__(path, font, icons, show_hidden, fs, parent)
        self.tree.hide()
        self.main = None

    def attach(self, main):
        """Консоль появляется, когда известны вкладка и настройки; оболочка — когда вкладку показали."""
        self.main = main
        c = self.console = Console(main.console_font(), main.settings["console_lines"], self)
        c.tabbed = True
        c.boot = self._boot
        c.alone = lambda: self.side.bar.count() < 2
        self.layout().insertWidget(1, c, 1)
        self.tree.setFocusProxy(c)
        c.installEventFilter(self)                      # фокус и щелчок делают панель активной
        c.viewport().installEventFilter(self)
        c.leave.connect(main.toggle_console)
        c.closed.connect(self._exited)
        c.zoomed.connect(main.console_zoomed)
        c.command.connect(self._command)
        c.moved.connect(self._moved)
        c.started.connect(self.update_status)
        c.done.connect(self._done)
        c.refused.connect(lambda why: main.statusBar().showMessage(why, 8000))
        self.update_status()

    def showEvent(self, e):
        super().showEvent(e)
        QTimer.singleShot(0, self, self._start)         # после раскладки: оболочке нужен настоящий размер

    def _start(self):
        c = self.console
        if c is None or c.shell is not None or not self.isVisible():
            return
        if not c.ended:
            self._boot()

    def _boot(self):
        c, home = self.console, os.path.expanduser("~")
        try:
            if self.fs is LOCAL:
                c.start(self.path if os.path.isdir(self.path) else home)
            else:
                token = secrets.token_hex(8)
                c.start(home, ssh_shell_command(self.fs.alias, self.path, token), token)
        except OSError as e:
            self.status.setText(f"Не удалось запустить оболочку: {e.strerror or e}")
            return
        self.update_status()

    # ---------- как обычная панель ----------
    def load(self, path, select=None, row=0, keep_marks=False, fs=None, marks=None, fold=None):
        fs, path = fs or self.fs, posixpath.normpath(path)
        if self.console is None:                        # ещё создаёмся
            self.path = path
            self.header.show_path()
            return
        if fs is not self.fs:                           # другое место — рядом обычной вкладкой
            self.side.add_tab(path, "", index=self.side.index_of(self) + 1, fs=fs)
            return
        same = path == self.path or fs is LOCAL and os.path.realpath(path) == os.path.realpath(self.path)
        if same or not fs.isdir(path):
            return
        if self.console.shell is None:
            self._moved(path)
        elif not self.console.change_dir(path):
            self.main.statusBar().showMessage("Консоль занята или в строке недописанная команда — каталог прежний", 5000)

    def reload(self):
        self.update_status()

    def set_font(self, font):
        if self.console is not None:
            self.console.set_font(self.main.console_font())

    def update_status(self):
        c = self.console
        sh = c.shell if c is not None else None
        name = sh.running() if sh is not None else ""
        where = "" if self.fs is LOCAL else f" на {self.fs.alias}"
        self.status.setText(f"выполняется: {name}" if name else "консоль" + where)

    def _update_header(self):
        bg, fg = ("#000000", "#FFFFFF") if self.is_active else ("#5A5A5A", "#DDDDDD")
        self.header.setStyleSheet(f"QLineEdit {{ background:{bg}; color:{fg}; font-weight:bold; " +
                                  ("border:2px solid #FFFFFF; padding:1px 3px; }" if self.header.editing else
                                   "border:none; padding:3px 5px; }"))

    def may_close(self):
        sh = self.console.shell
        return sh is None or not sh.busy() or QMessageBox.question(
            self.window(), "Консоль", f"Выполняется «{sh.running()}». Прервать и закрыть консоль?") == QMessageBox.Yes

    def dispose(self):
        self.console.stop()

    # ---------- от консоли ----------
    def _moved(self, path):
        self.path = path
        if not self.header.editing:
            self.header.show_path()
        self.path_changed.emit(self.uri())
        if getattr(self.main, "plugins", None) is not None:
            self.main.plugins.request_status(self)      # ветка git — в заголовок

    def _done(self, name):
        self.update_status()
        self.main.console_done(name, self.console, self.isVisible(), self.fs)

    def _exited(self):
        """exit или Ctrl+D — вкладка закрывается; единственная — превращается в свой каталог."""
        side = self.side
        if side.bar.count() == 1:
            side.add_tab(self.path, "", fs=self.fs)
        side.close_tab(side.index_of(self), ask=False)

    def _command(self, what):
        m = self.main
        m.set_active(self)
        if what in ("next", "prev"):
            self.side.step(1 if what == "next" else -1)
        elif what == "close":
            m.op_close_tab()
        elif what == "again":
            self._boot()
        elif what in ("left", "right"):
            m.focus_side(m.lside if what == "left" else m.rside)
        elif what == "plugin":                          # F9: каталог — тот, где оболочка сейчас
            cwd = self.console.shell.cwd() if self.console.shell is not None else ""
            if cwd and cwd != self.path:
                self._moved(cwd)


_console_icon = None


def console_icon():
    """«>» — белым: вкладка чёрная."""
    global _console_icon
    if _console_icon is None:
        pm = QPixmap(64, 64)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(QColor("#FFFFFF"), 7, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPolyline([QPoint(22, 12), QPoint(44, 32), QPoint(22, 52)])
        p.end()
        _console_icon = QIcon(pm)
    return _console_icon


class PanelSplitter(QSplitter):
    """Двойной клик по границе между панелями — снова 50/50."""

    def createHandle(self):
        h = QSplitterHandle(self.orientation(), self)
        h.mouseDoubleClickEvent = lambda _e: self.setSizes([1, 1])
        return h


class TabBar(QTabBar):
    """QTabBar не умеет фон у отдельной вкладки ни через стили, ни через API —
    поэтому поверх стандартной отрисовки кладём полупрозрачную зелёную подложку
    на вкладки, открытые на сервере. Пока вкладку тащат мышкой, подложку не рисуем:
    во время анимации Qt сдвигает вкладки на смещения, которых нам не видно."""

    dropped = Signal()                   # вкладку перетащили и отпустили

    def __init__(self):
        super().__init__()
        self.dragging = False

    def paintEvent(self, e):
        super().paintEvent(e)
        if self.dragging:
            return
        p = QPainter(self)
        for i in range(self.count()):
            panel = self.tabData(i)
            if isinstance(panel, ConsolePanel):
                self._paint_console(p, i)
            elif panel is not None and not panel.fs.local:
                bg = {"db": C.DB_TAB_BG, "arc": C.ARC_TAB_BG, "list": C.LIST_TAB_BG}.get(scheme(panel.fs), C.REMOTE_TAB_BG)
                p.fillRect(self.tabRect(i).adjusted(1, 2, -1, 0), bg)
            if panel is not None and panel.pinned:
                r = self.tabRect(i)
                p.fillRect(QRect(r.x() + 3, r.y() + 5, 3, r.height() - 8), C.PIN)
        p.end()

    def _paint_console(self, p, i):
        """Вкладка-консоль — чёрная с белыми буквами, как и сама консоль."""
        r, on = self.tabRect(i).adjusted(1, 2, -1, 0), i == self.currentIndex()
        p.fillRect(r, QColor("#000000" if on else "#3C3C3C"))
        k = self.iconSize().width()
        self.tabIcon(i).paint(p, r.x() + 8, r.center().y() - k // 2, k, k)
        box = r.adjusted(8 + k + 4, 0, -6, 0)
        p.setPen(QColor("#FFFFFF" if on else "#C8C8C8"))
        p.drawText(box, Qt.AlignLeft | Qt.AlignVCenter,
                   self.fontMetrics().elidedText(self.tabText(i).replace("&&", "&"), Qt.ElideRight, box.width()))

    def mouseMoveEvent(self, e):
        if e.buttons() & Qt.LeftButton and not self.dragging:
            self.dragging = True
            self.update()
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        super().mouseReleaseEvent(e)
        if self.dragging:
            self.dragging = False
            self.update()
            self.dropped.emit()


class PanelSide(QWidget):
    """Одна сторона окна: полоса вкладок + стопка панелей (по FilePanel на вкладку).
    Каждая вкладка — живая панель со своим курсором и пометками; в QTabBar
    в tabData лежит сама панель, поэтому вкладки можно таскать мышкой."""

    def __init__(self, main):
        super().__init__()
        self.main = main
        self.bar = TabBar()
        self.bar.setMovable(True)
        self.bar.setExpanding(False)
        self.bar.setDocumentMode(True)
        self.bar.setUsesScrollButtons(True)
        self.bar.currentChanged.connect(self._on_current)
        self.bar.dropped.connect(self._pinned_first, Qt.QueuedConnection)   # когда Qt сам закончит с перетаскиванием
        self.bar.tabBarDoubleClicked.connect(self.rename_tab)
        self.bar.setContextMenuPolicy(Qt.CustomContextMenu)
        self.bar.customContextMenuRequested.connect(self._menu)
        self.bar.installEventFilter(self)
        self.stack = QStackedWidget()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.bar)
        lay.addWidget(self.stack, 1)
        self.bar.hide()

    # ---------- доступ ----------
    def panels(self):
        return [self.bar.tabData(i) for i in range(self.bar.count())]

    def current(self):
        return self.bar.tabData(self.bar.currentIndex())

    def index_of(self, panel):
        return self.panels().index(panel)

    # ---------- вкладки ----------
    def add_tab(self, location, name="", index=None, activate=True, fs=None, console=False):
        """location — адрес (путь или sftp://…); fs задан — location уже путь внутри fs."""
        m = self.main
        if fs is None:
            got = m.resolve(location, quiet_fail=True)
            console = console and got is not None       # сервер недоступен — дома обычная вкладка
            fs, location = got if got else (LOCAL, os.path.expanduser("~"))   # сервер недоступен — домой
        cls = DbPanel if scheme(fs) == "db" else ConsolePanel if console and (fs is LOCAL or scheme(fs) == "sftp") else FilePanel
        p = cls(fs.existing_dir(location), m.panel_font(), m.icons, m.settings["show_hidden"], fs)
        p.tab_name, p.side = name, self
        if isinstance(p, ConsolePanel):
            p.attach(m)
        p.activated.connect(m.set_active)
        p.path_changed.connect(lambda _path, p=p: self._on_path(p))
        self.stack.addWidget(p)
        n = self.bar.count()                            # новая — не раньше закреплённых
        i = self.bar.insertTab(n if index is None else max(index, sum(q.pinned for q in self.panels())), "")
        self.bar.setTabData(i, p)
        self._label(p)
        if activate or self.bar.count() == 1:
            self.bar.setCurrentIndex(i)
            if self.stack.currentWidget() is not p:   # первая вкладка: сигнал пришёл до setTabData
                self._on_current(i)
        self._show_bar()
        return p

    def close_tab(self, i, ask=True):
        if self.bar.count() <= 1 or i < 0:
            return
        p = self.bar.tabData(i)
        if ask and not p.may_close():
            return
        self.bar.removeTab(i)                           # сам переключит на соседнюю
        self.stack.removeWidget(p)
        p.dispose()
        p.deleteLater()
        self._show_bar()
        if scheme(p.fs) in ("arc", "list") or getattr(p.fs, "file_db", False):
            QTimer.singleShot(0, self.main.gc_archives)
        root = server_of(p.fs)
        if root is not None:                            # последняя вкладка сервера — отключиться
            QTimer.singleShot(0, lambda: self.main.release_server(root))

    def _show_bar(self):
        """Как в TC: одна вкладка — полосы нет. Закреплённой полоса нужна и одной: иначе её не открепить."""
        self.bar.setVisible(self.bar.count() > 1 or any(p is not None and p.pinned for p in self.panels()))

    def pin(self, i, on):
        p = self.bar.tabData(i)
        if p.pinned == on:
            return
        edge = sum(q.pinned for q in self.panels())    # граница: закрепить — последней из закреплённых,
        p.pinned = on
        self.bar.moveTab(i, edge if on else edge - 1)   # открепить — первой из обычных
        self._show_bar()
        self.bar.update()

    def _pinned_first(self):
        """Закреплённые — всегда в начале: перетащенную через границу вернуть к своим. Порядок среди своих не меняем."""
        if self.bar.dragging:
            return
        for to, p in enumerate(sorted(self.panels(), key=lambda q: not q.pinned)):
            if self.index_of(p) != to:
                self.bar.moveTab(self.index_of(p), to)

    def held(self, i) -> bool:
        """Закреплённую вкладку закрывает только сама программа (сервер отключён, оболочка вышла)."""
        if i < 0 or not self.bar.tabData(i).pinned:
            return False
        self.main.statusBar().showMessage("Вкладка закреплена. Открепить — правой кнопкой по ней", 5000)
        return True

    def close_others(self, i):
        keep = self.bar.tabData(i)
        for j in reversed(range(self.bar.count())):
            p = self.bar.tabData(j)
            if p is not keep and not p.pinned:
                self.close_tab(j)

    def step(self, delta):
        n = self.bar.count()
        if n > 1:
            self.bar.setCurrentIndex((self.bar.currentIndex() + delta) % n)

    def rename_tab(self, i):
        if i < 0:
            return
        p = self.bar.tabData(i)
        auto = posixpath.basename(p.path) or "/"
        name = self.main.ask_text("Имя вкладки", "Имя вкладки (пусто — по имени каталога):",
                                  p.tab_name or auto, allow_empty=True)
        if name is None:
            return
        p.tab_name = "" if name == auto else name
        self._label(p)

    def state(self):
        def where(p):
            if isinstance(p.fs, ArchiveFS):       # внутрь архива при запуске не лезем — каталог, где он лежит
                outer = p.fs.chain()[1]
                return outer.outer_fs.uri(posixpath.dirname(outer.outer_path))
            if getattr(p.fs, "file_db", False):   # и в файл базы — тоже: каталог файла (или архива с ним)
                ofs, opath = p.fs.outer_fs, p.fs.outer_path
                if isinstance(ofs, ArchiveFS):
                    outer = ofs.chain()[1]
                    ofs, opath = outer.outer_fs, outer.outer_path
                return ofs.uri(posixpath.dirname(opath))
            return p.uri()
        return [{"path": where(p), "name": p.tab_name, **({"console": True} if isinstance(p, ConsolePanel) else {}),
                 **({"fold": p.fold} if p.fold else {}), **({"pinned": True} if p.pinned else {})}
                for p in self.panels()], self.bar.currentIndex()

    # ---------- внутреннее ----------
    def _label(self, p):
        i = self.index_of(p)
        auto = p.fold or posixpath.basename(p.path) or "/"
        if getattr(p.fs, "file_db", False) and p.path in ("/", p.fs.home):
            auto = p.fs.alias                     # «main» ничего не скажет — имя файла
        self.bar.setTabText(i, (p.tab_name or auto).replace("&", "&&"))
        self.bar.setTabToolTip(i, p.uri())
        self.bar.setTabIcon(i, console_icon() if isinstance(p, ConsolePanel) else QIcon() if p.fs.local else
                            self.main.db_icons()["db"] if scheme(p.fs) == "db" else
                            self.main.icons.for_file(p.fs.outer_path, 0o100644) if scheme(p.fs) in ("arc", "list") else
                            self.main.remote_icon())
        self.bar.update()                         # перерисовать подложку

    def _on_path(self, p):
        self._label(p)
        self.main._on_path_changed()

    def _on_current(self, i):
        p = self.bar.tabData(i)
        if p is None:
            return
        self.stack.setCurrentWidget(p)
        p.reload()                                      # пока вкладка спала, каталог мог измениться
        m = self.main
        if m.active is not None and m.active.side is self:
            m.set_active(p)
            p.tree.setFocus()

    def _menu(self, pos):
        i = self.bar.tabAt(pos)
        if i >= 0:
            self.tab_menu(i).exec(self.bar.mapToGlobal(pos))

    def tab_menu(self, i):
        menu, pinned = QMenu(self), self.bar.tabData(i).pinned
        menu.addAction("Открепить" if pinned else "Закрепить", lambda: self.pin(i, not pinned))
        menu.addAction("Переименовать…", lambda: self.rename_tab(i))
        menu.addSeparator()
        menu.addAction("Закрыть", lambda: self.close_tab(i)).setEnabled(self.bar.count() > 1 and not pinned)
        menu.addAction("Закрыть остальные", lambda: self.close_others(i)).setEnabled(
            any(j != i and not p.pinned for j, p in enumerate(self.panels())))
        return menu

    def eventFilter(self, obj, ev):
        # средняя кнопка мыши закрывает вкладку, как в браузере
        if obj is self.bar and ev.type() == QEvent.MouseButtonRelease and ev.button() == Qt.MiddleButton:
            i = self.bar.tabAt(ev.position().toPoint())
            if not self.held(i):
                self.close_tab(i)
            return True
        # Клик по вкладке активирует эту сторону. Делаем это по нажатию, до переключения: дальше
        # _on_current увидит, что сторона активна, и переведёт фокус на новую вкладку. В самом
        # _on_current нельзя — он срабатывает и на программное переключение (Ctrl+Shift+Up).
        if obj is self.bar and ev.type() == QEvent.MouseButtonPress and ev.button() == Qt.LeftButton \
                and self.bar.tabAt(ev.position().toPoint()) >= 0:
            p = self.current()
            self.main.set_active(p)
            p.tree.setFocus()
        return super().eventFilter(obj, ev)


def ask_overwrite_dialog(parent, src, dst, s, d):
    """Вопрос о замене файла. Вызывается в GUI-потоке (из run_bg), даже если спросил рабочий поток."""
    def info(e):
        return f"{human_size(e.size)} байт, {datetime.fromtimestamp(e.mtime):%d.%m.%Y %H:%M:%S}"

    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Warning)
    box.setWindowTitle("Файл существует")
    box.setText(f"Заменить файл\n{dst}\n{info(d)}\n\nфайлом\n{src}\n{info(s)}\n?")
    buttons = [
        (box.addButton("Заменить", QMessageBox.AcceptRole), fileops.OVERWRITE),
        (box.addButton("Заменить все", QMessageBox.AcceptRole), fileops.OVERWRITE_ALL),
        (box.addButton("Пропустить", QMessageBox.RejectRole), fileops.SKIP),
        (box.addButton("Пропустить все", QMessageBox.RejectRole), fileops.SKIP_ALL),
        (box.addButton("Отмена", QMessageBox.DestructiveRole), fileops.CANCEL),
    ]
    box.setDefaultButton(buttons[2][0])
    box.exec()
    for btn, ans in buttons:
        if box.clickedButton() is btn:
            return ans
    return fileops.CANCEL               # закрыли крестиком


class _SizeBridge(QObject):
    """Рабочий поток подсчёта -> окно (Qt сам доставит сигнал в поток окна)."""
    updated = Signal(object, str, object)


class MainWindow(QMainWindow):
    def __init__(self, left: str | None, right: str | None, settings: Settings):
        super().__init__()
        self.settings = settings
        self.tray, self.tray_was_max = None, False   # до любых событий окна (changeEvent)
        self.tray_last_click = self.tray_restoring_until = 0.0
        # Всё, что нужно для восстановления вкладок (sftp://, db://), — ДО создания панелей:
        # вкладки при запуске сразу переподключаются и обращаются к этим полям.
        # удалённые файлы, открытые в редакторе: (prefix, путь) -> сведения
        self.tmpdir, self.watches = None, {}
        # базы данных: подключения (без паролей), пароли, SSH-туннели (sftp-префикс, хост, порт) -> Tunnel
        self.db_conns = dbconf.load()
        self.secrets = dbconf.Secrets()
        self.tunnels = {}
        self.icons = Icons(settings["icons"])
        self.setWindowTitle("TCLinux")
        # размер папок (Space): очередь в фоне, итоги — сигналом в поток окна
        self._size_bridge = _SizeBridge()
        self._size_bridge.updated.connect(self._size_updated)
        self.sizer = dirsize.Sizer(lambda fs, path, res: self._size_bridge.updated.emit(fs, path, res))

        self._build_menu()
        self._build_toolbar()
        self.plugins = plugins.PluginManager(self, self.plugins_menu)
        self.plugins.load_all()
        ViewerWindow.host = self                   # F3: куда сохраняли PDF, пункты плагинов в «Файл»

        self.active = None
        self.a_hidden.blockSignals(True)   # панели загрузятся сразу с нужным режимом
        self.a_hidden.setChecked(settings["show_hidden"])
        self.a_hidden.blockSignals(False)

        self.lside, self.rside = PanelSide(self), PanelSide(self)
        tabs = settings["tabs"]
        for side, key, cli, default in ((self.lside, "left", left, "~"), (self.rside, "right", right, "/")):
            cli = cli and (cli if "://" in cli else os.path.abspath(os.path.expanduser(cli)))
            saved = [{"path": cli, "name": ""}] if cli else clean_tabs(tabs.get(key))
            opened = []
            for t in saved or [{"path": default, "name": ""}]:
                p = side.add_tab(t["path"], t["name"], activate=False, console=t.get("console", False))
                if t.get("fold"):
                    p.load(p.path, fold=t["fold"])
                opened.append(p)
                if t.get("pinned"):
                    side.pin(side.index_of(p), True)
            cur = tabs.get(f"{key}_current", 0) if not cli else 0
            # по самой вкладке, а не по номеру: закреплённые могли встать вперёд
            side.bar.setCurrentIndex(side.index_of(opened[min(max(cur, 0), len(opened) - 1)]))

        self.split = split = PanelSplitter(Qt.Horizontal)
        split.addWidget(self.lside)
        split.addWidget(self.rside)
        r = min(max(settings["splitter"], 0.1), 0.9)
        split.setSizes([round(r * 10000), round((1 - r) * 10000)])   # Qt разложит пропорционально
        split.setChildrenCollapsible(False)
        for p in self.all_panels():           # панели открылись до того, как попали в окно, — пометки плагинов
            if scheme(p.fs) != "db":
                self.plugins.request_status(p)

        # кнопки F3..F8
        self.fkeys = QWidget()
        fkeys = QHBoxLayout(self.fkeys)
        fkeys.setContentsMargins(0, 0, 0, 0)
        fkeys.setSpacing(2)
        for key, title, fn in [
            ("F3", "Просмотр", self.op_view),
            ("F4", "Правка", self.op_edit),
            ("F5", "Копировать", lambda: self.op_transfer(move=False)),
            ("F6", "Перемещение", lambda: self.op_transfer(move=True)),
            ("F7", "Каталог", self.op_mkdir),
            ("F8", "Удалить", self.op_delete),
            ("Alt+F4", "Выход", self.close),
        ]:
            b = QPushButton(f"{key} {title}")
            b.setFocusPolicy(Qt.NoFocus)
            # clicked/triggered передают bool checked — глотаем его, чтобы не попал в аргументы
            b.clicked.connect(lambda _=False, f=fn: f())
            fkeys.addWidget(b)
            if key != "Alt+F4":
                self._shortcut(key, fn)
        self._shortcut("Shift+F4", self.op_new_file)
        self._shortcut("Shift+F6", self.op_rename)
        self._shortcut("Ctrl+M", self.op_multirename)
        self._shortcut("Shift+F8", lambda: self.op_delete(permanent=True))
        self._shortcut("Ctrl+W", self.op_close_tab)
        self._shortcut("Ctrl+U", self.op_swap)
        self._shortcut("Ctrl+Shift+Left", lambda: self.focus_side(self.lside))
        self._shortcut("Ctrl+Shift+Right", lambda: self.focus_side(self.rside))
        self._shortcut("F1", self.op_db_schema)
        # Ctrl+R — как в TC: перечитать активную панель (на сервере — в фоне, курсор и пометки сохраняются)
        self._shortcut("Ctrl+R", lambda: self.active.reload())
        self._shortcut("Alt+F7", self.op_search)
        self._shortcut("Ctrl+F7", self.op_search)   # Alt+F7 часто занят рабочим столом («переместить окно»)
        self._shortcut("Alt+F5", self.op_pack)
        self._shortcut("Ctrl+F5", self.op_pack)     # Alt+F5 в GNOME — «восстановить размер окна»
        self._shortcut("Shift+Return", self.op_open_external)
        self._shortcut("Shift+Enter", self.op_open_external)

        central = QWidget()
        lay = QVBoxLayout(central)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(2)
        self.stack = QStackedWidget()           # панели или (Ctrl+Shift+O) консоль вместо них
        self.stack.addWidget(split)
        self.console = self.wide_side = None
        lay.addWidget(self.stack, 1)
        lay.addWidget(self.fkeys)
        self.setCentralWidget(central)


        self.set_active(self.lside.current())
        self.active.tree.setFocus()
        self._setup_tray()
        self.watch_timer = QTimer(self)
        self.watch_timer.timeout.connect(self.check_watches)
        self.watch_timer.start(1500)

    def _build_menu(self):
        """Главное меню. Alt (нажать и отпустить) — фокус в меню (стиль theme.AltNavStyle),
        дальше стрелки/Enter/Esc или подчёркнутая буква — в любой раскладке (LayoutMnemonics).
        Клавиши у пунктов в основном подписи: сами F5, Ctrl+R… ловятся окном, а здесь контекст
        WidgetShortcut (срабатывает, лишь пока открыто само меню) — чтобы не было двойного срабатывания.
        F2, Ctrl+L/F/B, Ctrl+Shift+F есть только в меню — у них own=True."""
        mb = self.menuBar()

        def add(menu, title, fn, key=None, own=False):
            """own=True — клавиша живёт только здесь (окно её больше нигде не ловит)."""
            a = menu.addAction(title, lambda _=False: fn())
            if key:
                a.setShortcut(QKeySequence(key))
                if not own:
                    a.setShortcutContext(Qt.WidgetShortcut)
            return a

        m = mb.addMenu("&Файлы")
        add(m, "&Просмотр", self.op_view, "F3")
        add(m, "П&равка", self.op_edit, "F4")
        add(m, "&Новый файл…", self.op_new_file, "Shift+F4")
        m.addSeparator()
        add(m, "Копировать в &буфер", lambda: self.clip_put(self.active, cut=False), "Ctrl+C")
        add(m, "&Вырезать в буфер", lambda: self.clip_put(self.active, cut=True), "Ctrl+X")
        add(m, "Вс&тавить из буфера", lambda: self.clip_paste(self.active), "Ctrl+V")
        m.addSeparator()
        add(m, "&Копировать…", lambda: self.op_transfer(move=False), "F5")
        add(m, "П&еремещение…", lambda: self.op_transfer(move=True), "F6")
        add(m, "У&паковать…", self.op_pack, "Alt+F5")
        add(m, "Переименов&ать…", self.op_rename, "Shift+F6")
        add(m, "&Групповое переименование…", self.op_multirename, "Ctrl+M")
        add(m, "Создать &каталог…", self.op_mkdir, "F7")
        add(m, "&Удалить в корзину…", self.op_delete, "F8")
        add(m, "Удалить &навсегда…", lambda: self.op_delete(permanent=True), "Shift+F8")
        m.addSeparator()
        add(m, "В&ыход", self.close, "Alt+F4")
        m = mb.addMenu("&Выделение")
        add(m, "&Выделить группу…\tNum +", lambda: self.op_mark_mask(True))
        add(m, "&Снять выделение с группы…\tNum −", lambda: self.op_mark_mask(False))
        add(m, "Выделить &всё\tCtrl+A", lambda: self.active.mark_all(True))
        add(m, "Сн&ять всё\tCtrl+Num −", lambda: self.active.mark_all(False))
        add(m, "&Инвертировать (файлы)\tNum *", lambda: self.active.invert_marks())
        m.addSeparator()
        add(m, "Свернуть в&ыделенное", self.op_fold)
        m = mb.addMenu("&Команды")
        add(m, "&Консоль в панели", self.op_console_tab, "Ctrl+O", own=True)
        add(m, "Консоль на всё &окно", self.toggle_console, "Ctrl+Shift+O", own=True)
        add(m, "&Терминал", self.op_terminal, "F2", own=True)
        add(m, "Редактировать &путь", lambda: self.active.header.start_edit(), "Ctrl+L", own=True)
        add(m, "&Поиск файлов…", self.op_search, "Ctrl+F7")
        add(m, "Размеры &всех папок", self.op_size_all, "Alt+Shift+Enter")
        add(m, "Син&хронизировать каталоги…", self.op_sync)
        add(m, "&Остановить подсчёт размеров", self.stop_sizes, "Esc")
        add(m, "&Закладки…", self.op_bookmarks, "Ctrl+D")
        add(m, "П&оменять панели местами", self.op_swap, "Ctrl+U")
        m = mb.addMenu("&Сеть")
        add(m, "&Подключиться по SFTP…", self.op_connect, "Ctrl+F", own=True)
        add(m, "&Отключиться", self.op_disconnect, "Ctrl+Shift+F", own=True)
        m.addSeparator()
        add(m, "Открыть &базу данных…", self.op_db_open, "Ctrl+B", own=True)
        add(m, "Базы &данных…", self.op_db_conns)
        add(m, "&Схема базы", self.op_db_schema, "F1")
        m = mb.addMenu("В&ид")
        add(m, "&Перечитать панель", lambda: self.active.reload(), "Ctrl+R")
        add(m, "&Скрытые .файлы", lambda: self.a_hidden.toggle(), "Ctrl+H")
        m.addSeparator()
        add(m, "&Новая вкладка", self.op_new_tab, "Ctrl+T")
        add(m, "&Закрыть вкладку", self.op_close_tab, "Ctrl+W")
        m = mb.addMenu("К&онфигурация")
        add(m, "&Настройки…", self.op_settings)
        mb.addMenu("&Запуск").setEnabled(False)
        self.plugins_menu = mb.addMenu("&Плагины")     # наполняет PluginManager
        m = mb.addMenu("Спр&авка")
        add(m, "&О программе", lambda: QMessageBox.about(
            self, f"О программе {APP_NAME}",
            f"<b>{APP_NAME} {__version__}</b><br><br>Двухпанельный файловый менеджер для Linux "
            "в духе Total Commander: локальные файлы, SFTP, базы данных MySQL/PostgreSQL.<br><br>"
            "История версий — CHANGELOG.md."))

    def _build_toolbar(self):
        tb = QToolBar()
        tb.setMovable(False)
        st = self.style()
        tb.addAction(st.standardIcon(QStyle.SP_BrowserReload), "Обновить", self.refresh).setToolTip(
            "Перечитать обе панели (активную — Ctrl+R)")
        tb.addAction(st.standardIcon(QStyle.SP_FileDialogToParent), "Вверх", lambda: self.active.go_up())
        tb.addAction(st.standardIcon(QStyle.SP_DirHomeIcon), "Домой",
                     lambda: self.active.load(os.path.expanduser("~"), fs=LOCAL)).setToolTip(
            "Домашний каталог (` — клавиша слева от 1)")
        tb.addAction(st.standardIcon(QStyle.SP_DriveHDIcon), "Корень", lambda: self.active.load("/"))
        tb.addAction(_toolbar_icon("utilities-terminal", "terminal"), "Терминал", self.op_terminal).setToolTip(
            "Терминал в каталоге активной панели (F2; на SFTP — ssh туда же)")
        tb.addSeparator()
        self.a_hidden = QAction(".H", self, checkable=True)
        self.a_hidden.setShortcut(QKeySequence("Ctrl+H"))
        self.a_hidden.setToolTip("Скрытые .файлы: показать/скрыть (Ctrl+H, Ctrl+Enter)")
        self.a_hidden.toggled.connect(self.set_hidden)
        tb.addAction(self.a_hidden)
        tb.addSeparator()
        f = QFont(self.font())
        f.setBold(True)
        f.setFamily(QFontDatabase.systemFont(QFontDatabase.FixedFont).family())
        self.a_hidden.setFont(f)
        a = tb.addAction(_toolbar_icon("tab-new", "tab"), "Новая вкладка", self.op_new_tab)
        a.setShortcut(QKeySequence("Ctrl+T"))
        a.setToolTip("Новая вкладка (Ctrl+T). Закрыть — Ctrl+W или средней кнопкой, "
                     "переключать — Ctrl+Tab, переименовать — двойной клик")
        btn = tb.widgetForAction(self.a_hidden)     # «.H» — моноширинным жирным, как значок
        if btn is not None:
            btn.setFont(f)
        a = tb.addAction("★ Закладки", self.op_bookmarks)
        a.setShortcut(QKeySequence("Ctrl+D"))
        a.setToolTip("Закладки (Ctrl+D)")
        self.toolbar = tb                       # сюда же — кнопки плагинов (git: pull, push, diff)
        self.toolbar_end = tb.addWidget(self.statusBar())   # сообщения — справа, после всех кнопок
        self.addToolBar(tb)

    def statusBar(self):
        """Сообщения показываем на панели инструментов, а не строкой внизу: та появлялась бы с первым
        сообщением и сдвигала окно. Звать можно как обычно: statusBar().showMessage(текст, мс)."""
        if not hasattr(self, "_messages"):
            self._messages = MessageBar(self)
        return self._messages

    # ---------- логика ----------
    def set_active(self, panel):
        if panel is self.active:
            return
        if getattr(self, "wide_side", None) is not None and panel.side is not self.wide_side:
            self.widen(None)
        self.active = panel
        for p in self.all_panels():
            p.set_active(p is panel)
        self._on_path_changed()

    def all_panels(self):
        return self.lside.panels() + self.rside.panels()

    def op_swap(self):
        """Ctrl+U — поменять стороны местами вместе со всеми вкладками.
        Как в TC, курсор (активность) уезжает вместе со своей панелью на другую сторону."""
        sizes = self.split.sizes()
        self.split.insertWidget(0, self.rside)    # виджет переезжает, а не копируется
        self.split.setSizes(sizes)                # ширины остаются за сторонами экрана
        self.lside, self.rside = self.rside, self.lside
        self.active.tree.setFocus()

    def switch_panel(self):
        other = self.other()
        self.set_active(other)
        other.tree.setFocus()

    def _on_path_changed(self, *_):
        if self.active:
            plugins_ = getattr(self, "plugins", None)
            if plugins_ is not None:
                plugins_.update_buttons()      # кнопки плагинов: доступны ли здесь

    def refresh(self):
        for side in (self.lside, self.rside):
            side.current().reload()

    def set_hidden(self, on: bool):
        for p in self.all_panels():
            p.show_hidden = on               # спящие вкладки перечитаются при переключении
        self.refresh()
        self.settings["show_hidden"] = on
        self.save_settings()

    # ---------- настройки ----------
    def panel_font(self) -> QFont:
        return QFont(self.settings["panel_font"], self.settings["panel_font_size"])

    def viewer_moved(self, path):
        """F3 листает картинки и музыку (N/P) — курсор в панели идёт следом, как в TC."""
        folder, name = posixpath.dirname(path), posixpath.basename(path)
        for p in self.all_panels():
            if p.fs is LOCAL and p.path == folder:
                p.load(folder, select=name, keep_marks=True)

    def audio_format(self, name):
        """Плагин музыки (API 9) для файла name или None."""
        return self.plugins.audio_format(name)

    def outline_providers(self, name):
        """Плагины структуры (API 7) для файла name — просмотрщик спросит их в фоне."""
        return self.plugins.outline_providers(name)

    def viewer_menu(self, viewer, menu):
        """Пункты плагинов (API 6) в меню «Файл» просмотрщика."""
        self.plugins.viewer_menu(viewer, menu)

    def viewer_font(self) -> QFont:
        s = self.settings
        f = QFont(s["viewer_font"]) if s["viewer_font"] else QFontDatabase.systemFont(QFontDatabase.FixedFont)
        f.setPointSize(s["viewer_font_size"])
        return f

    def set_viewer_size(self, size):
        """Масштаб из просмотрщика (Ctrl+колесо, Ctrl+=/-) запоминается как размер шрифта F3."""
        self.settings["viewer_font_size"] = size
        self.save_settings()

    def save_settings(self):
        try:
            self.settings.save()
        except OSError as e:
            self.statusBar().showMessage(f"Не удалось сохранить настройки: {e.strerror}", 5000)

    def op_settings(self):
        d = SettingsDialog(self.settings, self)
        if d.exec() != QDialog.Accepted:
            return
        self.settings.update(d.values())
        self.save_settings()
        self.icons.set_mode(self.settings["icons"])
        if self.tray:
            self.tray.setVisible(self.settings["minimize_to_tray"])
        for p in self.all_panels():
            p.set_font(self.panel_font())
        if self.console is not None:
            self.console.set_font(self.console_font())
        if self.settings["theme"] != theme.current_mode():
            self.retheme()

    def retheme(self):
        """Применить тему из настроек на лету: палитра, наши цвета, перекраска панелей и окон."""
        app = QApplication.instance()
        theme.apply(app, self.settings["theme"])
        for p in self.all_panels():
            p.set_active(p.is_active)           # курсор, фон, заголовок
            it = QTreeWidgetItemIterator(p.tree)
            while it.value():
                if it.value().data(0, ROLE_SORT) != "..":
                    p._paint(it.value())
                it += 1
        for side in (self.lside, self.rside):
            side.bar.update()
        for w in app.topLevelWidgets():         # открытые F3, таблицы БД, схемы
            fn = getattr(w, "retheme", None)
            if fn and w is not self:
                fn()

    # ---------- окно: запоминаем распахнутость и размер ----------
    def restore_window(self):
        w = self.settings["window"]
        avail = QApplication.primaryScreen().availableGeometry()
        self.resize(min(w["width"], avail.width()), min(w["height"], avail.height()))
        fg = self.frameGeometry()
        fg.moveCenter(avail.center())
        self.move(fg.topLeft())            # на Wayland композитор может проигнорировать
        if w["maximized"]:
            self.showMaximized()
        else:
            self.show()

    # ---------- системный трей ----------
    def _setup_tray(self):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return                         # GNOME без AppIndicator: прятать некуда — окно потеряется
        self.tray = QSystemTrayIcon(QApplication.windowIcon(), self)
        self.tray.setToolTip("TCLinux")
        menu = QMenu(self)
        menu.addAction("Показать", self.show_from_tray)
        menu.addSeparator()
        menu.addAction("Выход", self.close)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_tray)
        self.tray.setVisible(self.settings["minimize_to_tray"])

    def tray_enabled(self):
        return self.tray is not None and self.settings["minimize_to_tray"]

    def _on_tray(self, reason):
        if reason not in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick, QSystemTrayIcon.MiddleClick):
            return
        # Двойной клик Qt присылает как Trigger + DoubleClick — без этой паузы окно
        # показалось бы и тут же спряталось обратно
        now = time.monotonic()
        if now - self.tray_last_click < 0.5:
            return
        self.tray_last_click = now
        if self.isVisible() and not self.isMinimized():
            self.hide_to_tray()
        else:
            self.show_from_tray()

    def hide_to_tray(self):
        self.tray_was_max = self.isMaximized()
        self.hide()

    def show_from_tray(self):
        # Окно ушло в трей «свёрнутым», и оконный менеджер это помнит: если просто показать,
        # оно появится свёрнутым, Qt получит «свернулось» — и changeEvent спрячет его обратно.
        # Поэтому: на секунду глушим уход в трей, показываем и уже ПОКАЗАННОЕ разворачиваем.
        self.tray_restoring_until = time.monotonic() + 1.0
        self.show()
        self.setWindowState((self.windowState() & ~Qt.WindowMinimized)
                            | (Qt.WindowMaximized if self.tray_was_max else Qt.WindowNoState))
        self._to_front()
        QTimer.singleShot(150, self._to_front)   # некоторые WM применяют состояние с задержкой

    def _to_front(self):
        if self.isMinimized():
            self.setWindowState(self.windowState() & ~Qt.WindowMinimized)
        self.raise_()
        self.activateWindow()

    def changeEvent(self, e):
        # «Свернуть» → вместо панели задач уходим в трей
        if (e.type() == QEvent.WindowStateChange and self.isMinimized() and self.tray_enabled()
                and time.monotonic() > self.tray_restoring_until):
            self.tray_was_max = bool(e.oldState() & Qt.WindowMaximized)
            QTimer.singleShot(0, self.hide)   # прятать прямо внутри события смены состояния нельзя
        super().changeEvent(e)

    def closeEvent(self, e):
        if not self.finish_console() or not self.plugins.host.close_windows() or not self.finish_remote_edits():
            e.ignore()
            return
        self.widen(None)                        # иначе запомнили бы ширину спрятанной стороны
        for c in self.consoles():
            c.stop()
        for c in self.db_conns:
            dbfs = REGISTRY.find(f"db://{c.name}")
            if dbfs is not None:
                dbfs.close()
        self.close_tunnels()
        maxed = self.tray_was_max if self.isHidden() else self.isMaximized()
        # у распахнутого окна берём «обычный» размер — чтобы после «восстановить» он был прежним
        g = self.normalGeometry() if maxed else self.geometry()
        if g.width() > 0 and g.height() > 0:
            self.settings["window"].update(width=g.width(), height=g.height())
        self.settings["window"]["maximized"] = maxed
        a, b = self.split.sizes()
        if a + b > 0:
            self.settings["splitter"] = round(a / (a + b), 4)
        for side, key in ((self.lside, "left"), (self.rside, "right")):
            self.settings["tabs"][key], self.settings["tabs"][f"{key}_current"] = side.state()
        self.save_settings()
        for afs in [f for f in list(REGISTRY.mounts.values()) if isinstance(f, (ArchiveFS, FileDbFS))]:
            REGISTRY.remove(afs)
            afs.close()
        self.plugins.pool.shutdown(wait=False, cancel_futures=True)   # пометки плагинов больше не нужны
        if self.tray:
            self.tray.hide()
        super().closeEvent(e)
        QApplication.quit()                # окно могло быть спрятано в трее — выходим явно

    # ---------- F4 ----------
    def op_edit(self):
        if scheme(self.active.fs) == "db":
            if getattr(self.active, "level", 0) == 2:
                db_struct.composite_key(self, self.active)   # F4 в структуре — составной ключ из помеченных
            else:
                self.statusBar().showMessage("F4 в панели базы — составной ключ: зайди в таблицу, "
                                             "пометь поля пробелом и нажми F4", 5000)
            return
        it = self.active.tree.currentItem()
        if scheme(self.active.fs) == "list":   # список — это настоящие файлы: править их можно
            if it and not it.data(0, ROLE_ISDIR) and it.data(0, ROLE_SORT) != "..":
                self.open_in_editor(LOCAL, it.data(0, ROLE_PATH))
            return
        if self.in_archive():
            if it and not it.data(0, ROLE_ISDIR) and self.archive_target(self.active.fs, self.active.path):
                self.open_remote(self.active.fs, it.data(0, ROLE_PATH), editor=True)
            return
        if not self.files_only("Редактирование"):
            return
        if it and not it.data(0, ROLE_ISDIR):
            self.open_in_editor(self.active.fs, it.data(0, ROLE_PATH))

    def op_new_file(self):
        """Shift+F4: спросить имя, создать пустой файл (если его ещё нет) и открыть в редакторе."""
        in_arc = self.in_archive()
        if not in_arc and not self.files_only("Создание файла"):
            return
        t = self.archive_target(self.active.fs, self.active.path) if in_arc else None
        if in_arc and not t:
            return
        it = self.active.tree.currentItem()
        default = os.path.basename(it.data(0, ROLE_PATH)) if it and not it.data(0, ROLE_ISDIR) else ""
        name = self.ask_text("Новый файл", "Имя файла (можно dir/file.txt; если файл есть — просто откроется):",
                             default)
        if not name:
            return
        a = self.active
        path = posixpath.normpath(posixpath.join(a.path, name))
        if a.fs.isdir(path):
            QMessageBox.warning(self, "TCLinux", f"Это каталог:\n{a.uri(path)}")
            return
        if in_arc:
            if a.fs.lexists(path) or self.change_archive(
                    t, "Создание файла в архиве", path,
                    lambda ui, local, label: arcwrite.FileMaker(ui, local, path, label)):
                if self.in_archive():                  # архив переоткрыт — у панели уже новая ФС
                    self.open_remote(a.fs, path, editor=True)
            return
        if not a.fs.lexists(path):
            try:
                parent = posixpath.dirname(path)
                if not a.fs.isdir(parent):
                    a.fs.makedirs(parent)
                a.fs.open_write(path).close()
            except OSError as e:
                QMessageBox.warning(self, "TCLinux", f"Не удалось создать:\n{a.uri(path)}\n\n{e.strerror or e}")
                return
        first = posixpath.relpath(path, a.path).split("/")[0]
        if not any(posixpath.basename(it.data(0, ROLE_PATH)) == first for it in a._items()):
            self.into_fold(a.fs, a.path, [first])
        self.other().reload()
        self.active.load(self.active.path, select=first)
        self.open_in_editor(a.fs, path)

    def open_in_editor(self, fs, path):
        if not fs.local:
            self.open_remote(fs, path, editor=True)
            return
        if self.plugins.try_edit(self.active, path):        # картинка — в редакторе картинок
            return
        try:
            cmd = editor_command(self.settings, path)
            subprocess.Popen(cmd, cwd=os.path.dirname(path), start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, ValueError) as e:
            QMessageBox.warning(self, "TCLinux",
                                f"Не удалось запустить редактор:\n{getattr(e, 'strerror', None) or e}\n\n"
                                "Проверь Конфигурация → Настройки.")

    # ---------- терминал ----------
    def op_terminal(self):
        """Терминал в каталоге активной панели; для панели на сервере — ssh туда же."""
        if not self.files_only("Терминал"):
            return
        if scheme(self.active.fs) in ("arc", "list"):
            self.statusBar().showMessage("Здесь терминал не открыть (архив или список) — выйди из него («..»)", 5000)
            return
        a = self.active
        try:
            if a.fs.local:
                cmd, cwd = terminal_command(self.settings), a.path
            else:
                cmd, cwd = terminal_command(self.settings, ssh_shell_command(a.fs.alias, a.path)), \
                    os.path.expanduser("~")
            subprocess.Popen(cmd, cwd=cwd, start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, ValueError) as e:
            QMessageBox.warning(self, "TCLinux", f"Не удалось открыть терминал:\n{getattr(e, 'strerror', None) or e}\n\n"
                                "Укажи терминал в Конфигурация → Настройки.")

    # ---------- консоль: Ctrl+O — вкладкой соседней панели, Ctrl+Shift+O — вместо панелей ----------
    def console_shown(self):
        return self.console is not None and self.stack.currentWidget() is self.console

    def toggle_console(self):
        """Ctrl+Shift+O. В обычной панели — консоль вместо панелей и обратно; во вкладке-консоли — её на всё окно."""
        if self.console_shown():
            self.hide_console()
        elif self.wide_side is not None:
            self.widen(None)
            self.active.tree.setFocus()
        elif isinstance(self.active, ConsolePanel):
            self.widen(self.active.side)
            self.active.tree.setFocus()
        else:
            self.show_console()

    def widen(self, side):
        """Одна сторона на всё окно (None — снова обе)."""
        self.wide_side = side
        for s in (self.lside, self.rside):
            s.setVisible(side is None or s is side)
        self.fkeys.setVisible(side is None)

    def console_font(self):
        f = self.panel_font()
        if self.settings["console_font_size"]:
            f.setPointSize(self.settings["console_font_size"])
        return f

    def consoles(self):
        """Все консоли: вкладки и та, что на всё окно."""
        return [p.console for p in self.all_panels() if isinstance(p, ConsolePanel)] + \
            ([self.console] if self.console is not None else [])

    def _local_dir(self, panel):
        return panel.path if panel.fs.local and scheme(panel.fs) != "list" else None

    def _make_console(self):
        if self.console is None:
            c = self.console = Console(self.console_font(), self.settings["console_lines"], self)
            c.leave.connect(self.hide_console)
            c.closed.connect(self.hide_console)
            c.zoomed.connect(self.console_zoomed)
            c.done.connect(lambda name: self.console_done(name, c, self.console_shown()))
            c.refused.connect(lambda why: self.statusBar().showMessage(why, 8000))
            c.command.connect(lambda what: self._follow_console() if what == "plugin" else
                              self.close_console() if what == "close" else None)
            self.stack.addWidget(c)
        return self.console

    def show_console(self):
        a = self.active
        here = self._local_dir(a)
        c = self._make_console()
        self.fkeys.hide()                       # F3…F8 здесь уходят программе в консоли
        self.stack.setCurrentWidget(c)
        QApplication.processEvents(QEventLoop.ExcludeUserInputEvents)   # размер уже известен — оболочка стартует с ним
        if c.shell is None:
            c.lines = self.settings["console_lines"]
            try:
                c.start(here or os.path.expanduser("~"))
            except OSError as e:
                self.hide_console()
                QMessageBox.warning(self, "TCLinux", f"Не удалось запустить оболочку:\n{e.strerror or e}")
                return False
        elif here and c.shell.cwd() != here and not c.change_dir(here):
            why = f"выполняется «{c.shell.running()}»" if c.shell.busy() else "в строке недописанная команда"
            self.statusBar().showMessage(f"Консоль осталась в {c.shell.cwd()}: {why}", 6000)
            here = None
        if here is None and not a.fs.local:
            self.statusBar().showMessage("Эта консоль — на этом компьютере; на сервере — Ctrl+O", 6000)
        self._console_dir = here or c.shell.cwd()
        c.setFocus()
        return True

    def _follow_console(self):
        """Перешли в консоли в другой каталог — активная панель следом."""
        a, sh = self.active, self.console.shell
        cwd = sh.cwd() if sh is not None else ""
        if cwd and os.path.realpath(cwd) != os.path.realpath(self._console_dir or "") and self._local_dir(a) is not None:
            self._console_dir = cwd
            a.load(cwd)

    def hide_console(self):
        """К панелям. Оболочка живёт дальше."""
        if self.console is None or not self.console_shown():
            return
        a = self.active
        self.stack.setCurrentWidget(self.split)  # Qt вернёт фокус туда, где он был в панелях раньше…
        self.fkeys.show()
        self.set_active(a)                       # …а активной остаётся та же панель
        self._follow_console()
        self.sizer.forget()                     # команда могла что угодно создать и удалить
        self.refresh()
        self.active.tree.setFocus()

    def close_console(self):
        """Ctrl+W в консоли на всё окно: закрыть оболочку и вернуться к панелям."""
        sh = self.console.shell
        if sh is not None and sh.busy() and QMessageBox.question(
                self, "Консоль", f"Выполняется «{sh.running()}». Прервать и закрыть консоль?") != QMessageBox.Yes:
            return
        self._follow_console()
        self._console_dir = None
        self.console.stop()
        self.hide_console()

    def console_zoomed(self, size):
        self.settings["console_font_size"] = size
        self.save_settings()

    def console_done(self, name, console, visible, fs=LOCAL):
        """Команда в консоли закончилась: файлы могли измениться; консоль не видно — сказать."""
        self.sizer.forget()
        for side in (self.lside, self.rside):
            p = side.current()
            if p.fs is fs and not isinstance(p, ConsolePanel):
                p.reload()
        if name and not visible:
            self.statusBar().showMessage(f"Консоль: «{name}» завершилась" +
                                         (" — Ctrl+Shift+O" if console is self.console else ""), 15000)

    def op_console_tab(self):
        """Ctrl+O: консоль вкладкой соседней панели (файлы остаются видны), в каталоге активной; панель на
        сервере — там же, по ssh. Свободная вкладка-консоль того же места там уже есть — переходим в неё.
        Из самой консоли (через меню: Ctrl+O там — программе) — ещё одна рядом с ней: в соседней панели файлы."""
        if self.console_shown():
            self.hide_console()
        a = self.active
        side = self.rside if a.side is self.lside else self.lside
        fs, here = (a.fs, a.path) if scheme(a.fs) == "sftp" else (LOCAL, self._local_dir(a))
        if here is None:                                # архив, список, база — консоль там, где они лежат
            root = a.fs
            while getattr(root, "outer_fs", None) is not None:
                here, root = posixpath.dirname(root.outer_path), root.outer_fs
            fs = root if scheme(root) == "sftp" or root is LOCAL else LOCAL
            here = here or os.path.expanduser("~")
        p = None
        if isinstance(a, ConsolePanel):
            side = a.side
        else:
            p = next((p for p in (side.current(), *side.panels())
                      if isinstance(p, ConsolePanel) and p.fs is fs and p.console.available()), None)
        if p is not None:
            side.bar.setCurrentIndex(side.index_of(p))
            p.load(here, fs=fs)
        else:
            p = side.add_tab(here, "", index=side.bar.currentIndex() + 1, fs=fs, console=True)
        self.set_active(p)
        p.tree.setFocus()

    def run_in_console(self, fs, cwd, command) -> bool:
        """Команда плагина (make, git pull) — в консоли. Где: в той, что перед глазами; иначе в свободной вкладке
        соседней панели (файлы остаются видны); нет такой — в новой вкладке там же.
        На сервере — в консоли того же сервера."""
        if fs.local and self.console_shown() and self.console.available():
            self.console.run(command, cwd)
            return True
        a = self.active
        far = self.rside if a.side is self.lside else self.lside
        order = [a, far.current(), *far.panels()]
        p = next((p for p in order if isinstance(p, ConsolePanel) and p.fs is fs and p.console.available()), None)
        self.hide_console()
        if p is None:
            p = far.add_tab(cwd, "", fs=fs, console=True)
        if p.side is not a.side and self.wide_side is not None:
            self.widen(None)
        p.side.bar.setCurrentIndex(p.side.index_of(p))     # фокус остаётся, где был, если сторона чужая
        p.console.run(command, cwd)
        return True

    def focus_side(self, side):
        """Ctrl+Shift+←/→ — в левую или правую панель (из консоли Tab уходит оболочке)."""
        if self.console_shown():
            return
        self.set_active(side.current())
        side.current().tree.setFocus()

    def finish_console(self) -> bool:
        """При выходе: в консолях что-то выполняется — спросить. False — остаёмся."""
        names = [c.shell.running() for c in self.consoles() if c.shell is not None and c.shell.busy()]
        return not names or QMessageBox.question(
            self, "Консоль", "В консоли выполняется: " + ", ".join(f"«{n}»" for n in names) +
            ". Прервать и выйти?") == QMessageBox.Yes

    # ---------- F3 ----------
    def op_view(self):
        if scheme(self.active.fs) == "db":
            self.op_db_view()
            return
        it = self.active.tree.currentItem()
        if not it or it.data(0, ROLE_ISDIR):
            return
        path, title = it.data(0, ROLE_PATH), None
        fs = self.active.fs
        if scheme(fs) == "list":                # в списке — настоящие файлы на диске
            fs = LOCAL
        if not fs.local:                       # с сервера — смотрим временную копию
            size = it.data(COL_SIZE, ROLE_SORT) or 0
            if size > 200 << 20 and QMessageBox.question(
                    self, "Просмотр", f"Файл {human_size(size)} байт будет скачан целиком. Продолжить?"
            ) != QMessageBox.Yes:
                return
            title = fs.uri(path)
            path = self.fetch_remote(fs, path, watch=False)
            if not path:
                return
        try:
            w = ViewerWindow(path, self, font=self.viewer_font(), title=title,   # с родителем — иначе GC закроет окно
                             on_font_size=self.set_viewer_size)
        except (OSError, ValueError) as e:
            QMessageBox.warning(self, "TCLinux", f"Не могу открыть:\n{path}\n\n{getattr(e, 'strerror', None) or e}")
            return
        w.show()

    def _shortcut(self, key, fn):
        a = QAction(self)
        a.setShortcut(QKeySequence(key))
        a.triggered.connect(lambda _=False: fn())
        self.addAction(a)

    def other(self):
        side = self.rside if self.active.side is self.lside else self.lside
        return side.current()

    # ---------- вкладки ----------
    def op_new_tab(self):
        """Ctrl+T: копия текущего каталога в новой вкладке, без вопросов (переименовать — двойной клик).
        Со вкладки на сервере — локальный домашний каталог."""
        a, side = self.active, self.active.side
        fs, path = (a.fs, a.path) if a.fs.local else (LOCAL, os.path.expanduser("~"))
        side.add_tab(path, "", index=side.bar.currentIndex() + 1, fs=fs)

    def op_close_tab(self):
        """Ctrl+W. Последнюю вкладку стороны закрыть нельзя, но если она на сервере или в базе — выходим
        в домашний каталог, из архива, списка или файла базы — туда, где он лежит. На диске — ничего."""
        p, side = self.active, self.active.side
        if side.held(side.index_of(p)) or not p.may_close():
            return
        if side.bar.count() == 1 and isinstance(p, ConsolePanel):
            side.add_tab(p.path, "", fs=p.fs)               # последняя — на её месте её каталог
        elif side.bar.count() == 1:
            if p.fs.local and scheme(p.fs) != "list":
                return
            fs, path, name = LOCAL, os.path.expanduser("~"), None
            outer = getattr(p.fs, "outer_fs", None)
            if outer is not None and not getattr(outer, "closed", False):
                fs, path, name = outer, posixpath.dirname(p.fs.outer_path), posixpath.basename(p.fs.outer_path)
            new = side.add_tab(path, "", fs=fs)
            if name:
                new.load(new.path, select=name)
        side.close_tab(side.index_of(p), ask=False)

    def remote_icon(self):
        if not hasattr(self, "_remote_icon"):
            self._remote_icon = next((QIcon.fromTheme(n) for n in ("network-server", "network-wired", "folder-remote")
                                      if QIcon.hasThemeIcon(n)), self.style().standardIcon(QStyle.SP_DriveNetIcon))
        return self._remote_icon

    def op_open_in_tab(self, other_side=False):
        """Ctrl+Up — каталог под курсором в новой вкладке (на файле — текущий каталог).
        Ctrl+Shift+Up — то же, но в соседней панели."""
        it = self.active.tree.currentItem()
        fold = self.active.current_fold()
        path = it.data(0, ROLE_PATH) if it and it.data(0, ROLE_ISDIR) and not fold else self.active.path
        side = (self.rside if self.active.side is self.lside else self.lside) if other_side else self.active.side
        new = side.add_tab(path, "", index=side.bar.currentIndex() + 1, activate=True, fs=self.active.fs)
        if fold:
            new.load(new.path, fold=fold)
        if other_side:                    # фокус остаётся в нашей панели, как в TC
            self.active.tree.setFocus()

    # ---------- фон ----------
    def bg(self, title, fn, **kw):
        return run_bg(self, title, fn,
                      ask_overwrite=lambda *a: ask_overwrite_dialog(self, *a), **kw)

    # ---------- удалённые файлы: временная копия + обратная заливка ----------
    def temp_path(self, fs, remote):
        if not self.tmpdir:
            self.tmpdir = tempfile.mkdtemp(prefix="tclinux-")
        host = re.sub(r"[^\w.@-]", "_", fs.alias)
        return os.path.join(self.tmpdir, host, remote.lstrip("/"))

    def fetch_remote(self, fs, remote, watch):
        """Скачать во временный файл. Уже открыт на правку — отдаём тот же файл, чтобы не потерять правки."""
        key = (fs.prefix, remote)
        w = self.watches.get(key)
        if w and os.path.exists(w["local"]):
            if not w.get("inner") or not self.archive_copy_stale(fs, remote, w):
                return w["local"]
            watch = True                               # копию обновим — и слежение за ней тоже
        local = self.temp_path(fs, remote)
        try:
            e = self.bg(f"Скачивание {posixpath.basename(remote)}",
                        lambda ui: fileops.download(ui, fs, remote, local))
        except fileops.Cancelled:
            return None
        except OSError as ex:
            QMessageBox.warning(self, "TCLinux", f"Не удалось скачать:\n{fs.uri(remote)}\n\n{ex.strerror or ex}")
            return None
        if watch:
            self.watches[key] = dict(local=local, fs=fs, remote=remote, mode=e.mode,
                                     lmtime=os.stat(local).st_mtime_ns, pending=None,
                                     rmtime=e.mtime, rsize=e.size)
            if isinstance(fs, ArchiveFS):
                # следим не за открытым архивом (он закроется или переоткроется), а за местом, где он лежит
                self.watches[key].update(fs=fs.outer_fs, remote=fs.outer_path, inner=remote, failed=False,
                                         digest=arcwrite.file_digest(local))
        return local

    def archive_copy_stale(self, fs, path, w):
        """Открытая копия файла из архива без несохранённых правок, а в архиве уже другое содержимое?"""
        if w["failed"] or os.stat(w["local"]).st_mtime_ns != w["lmtime"]:
            return False

        def work(ui):
            with fs.open_read(path) as f:
                return arcwrite.digest(f)
        try:
            return self.bg("Чтение архива", work) != w["digest"]
        except OSError:
            return False                               # что не так с архивом, покажет сохранение

    @staticmethod
    def watch_uri(w):
        uri = w["fs"].uri(w["remote"])
        return f"arc:{uri}#{w['inner']}" if w.get("inner") else uri

    # ---------- Num+ / Num-: выделение по маске ----------
    def op_mark_mask(self, on: bool):
        last = getattr(self, "_mark_mask", "*.*")
        mask = self.ask_text("Выделить группу" if on else "Снять выделение с группы",
                             "Маска (через «;»; *.* — все файлы; с «/» на конце — папки: src/, */):", last)
        if not mask:
            return
        self._mark_mask = mask
        self.active.mark_mask(mask, on)

    # ---------- Alt+F7: поиск ----------
    def op_search(self):
        if scheme(self.active.fs) == "db":
            self.statusBar().showMessage("Поиск файлов — в файловой панели (в базе данных файлов нет)", 5000)
            return
        if getattr(self, "search_window", None) is None:
            from search_dialog import SearchWindow
            self.search_window = SearchWindow(self)
        self.search_window.open_for(self.active)

    def reveal(self, fs, path, enter_dir=False):
        """Показать файл в активной панели: перейти в его каталог, курсор на нём, окно — вперёд.
        enter_dir — для каталога: зайти в него самого."""
        if enter_dir:
            self.active.load(path, fs=fs)
        else:
            parent = posixpath.dirname(path.rstrip("/")) or "/"
            self.active.load(parent, select=posixpath.basename(path.rstrip("/")), fs=fs)
        self.raise_()
        self.activateWindow()
        self.active.tree.setFocus()

    # ---------- правая кнопка: меню файла ----------
    def show_context_menu(self, panel, item, global_pos):
        m = self.build_context_menu(panel, item)
        try:
            if not m.isEmpty():
                m.exec(global_pos)
        finally:
            m.deleteLater()                # меню — на один показ; иначе копились бы в окне

    def build_context_menu(self, panel, item):
        """Меню правой кнопки: открыть, копировать/вырезать/вставить, переименовать, удалить —
        и команды плагинов (context=True), сгруппированные по их меню."""
        m = QMenu(self)
        db = scheme(panel.fs) == "db"
        ro = bool(getattr(panel.fs, "readonly", False))
        on_file = item is not None and item.data(0, ROLE_SORT) != ".."
        if on_file and item.data(0, ROLE_FOLD) and not panel.marked:
            m.addAction("&Открыть\tEnter", lambda: panel.enter(item))
            m.addSeparator()
            m.addAction("&Копировать файлы", lambda: self.clip_put(panel, cut=False))
            m.addSeparator()
            m.addAction("&Переименовать…\tShift+F6", self.op_rename)
            m.addAction("&Развернуть: файлы вернутся в список\tF8", self.op_delete)
            return m
        if not db:
            if on_file:
                in_list = scheme(panel.fs) == "list" and panel.path == "/"
                m.addAction("Перейти к &файлу\tEnter" if in_list else "&Открыть\tEnter", lambda: panel.enter(item))
                if listfs.is_list_file(posixpath.basename(item.data(0, ROLE_PATH) or "")):
                    m.addAction("Открыть &список", lambda: self.open_list(panel, item.data(0, ROLE_PATH)))
                m.addSeparator()
                m.addAction("&Копировать", lambda: self.clip_put(panel, cut=False))
                a = m.addAction("&Вырезать", lambda: self.clip_put(panel, cut=True))
                a.setEnabled(not ro)
            a = m.addAction("Вст&авить", lambda: self.clip_paste(panel))
            a.setEnabled((not ro or self.archive_writable(panel.fs)) and self.clip_get() is not None)
            m.addSeparator()
            if on_file:
                m.addAction("У&паковать…\tAlt+F5", self.op_pack)
                a = m.addAction("&Переименовать…\tShift+F6", self.op_rename)
                a.setEnabled(not ro or self.archive_writable(panel.fs))
                m.addAction("&Групповое переименование…\tCtrl+M", self.op_multirename).setEnabled(not ro)
                a = m.addAction("&Удалить…\tF8", self.op_delete)
                a.setEnabled(not ro or self.archive_writable(panel.fs))
                if panel.can_fold():
                    m.addSeparator()
                    if panel.fold:
                        m.addAction("В&ернуть в общий список", self.op_unfold_files)
                    else:
                        m.addAction("Свер&нуть файлы", self.op_fold)
                    others = [g for g, _ in panel.folds if g != panel.fold]
                    if others:
                        sub = m.addMenu("Пере&нести в" if panel.fold else "&Добавить к свёрнутым")
                        for g in others:
                            sub.addAction(g.replace("&", "&&"), lambda g=g: self.op_fold(g))
            else:
                a = m.addAction("Создать &каталог…\tF7", self.op_mkdir)
                a.setEnabled(not ro or self.archive_writable(panel.fs))
        for title, cmds in self.plugins.context_commands(panel):
            m.addSeparator()
            sub = m.addMenu(title) if len(cmds) > 1 else m
            for text, fn in cmds:
                sub.addAction(text, fn)
        return m

    # ---------- буфер обмена файлов ----------
    CLIP_MIME = "application/x-tclinux-files"     # «это скопировали мы» — с FS (SFTP, архив) и путями

    def clip_put(self, panel, cut: bool):
        paths = panel.selected_paths()
        if not paths:
            return
        if cut and getattr(panel.fs, "readonly", False):   # архив, список — только чтение: вырезать = копировать
            cut = False
            self.statusBar().showMessage("Только чтение — в буфер положено как копия", 5000)
        fs = LOCAL if scheme(panel.fs) == "list" else panel.fs   # список — это настоящие файлы на диске
        self.file_clip = {"fs": fs, "paths": list(paths), "cut": cut}
        md = QMimeData()
        token = f"{id(self.file_clip)}"
        md.setData(self.CLIP_MIME, token.encode())
        self._clip_token = token
        if fs.local:                               # для Nautilus, Dolphin, Thunar и т.п.
            md.setUrls([QUrl.fromLocalFile(p) for p in paths])
            md.setData("x-special/gnome-copied-files",
                       (("cut" if cut else "copy") + "\n" +
                        "\n".join(QUrl.fromLocalFile(p).toString(QUrl.FullyEncoded) for p in paths)).encode())
        md.setText("\n".join(fs.uri(p) for p in paths))
        QApplication.clipboard().setMimeData(md)
        verb = "Вырезано" if cut else "Скопировано"
        self.statusBar().showMessage(f"{verb} в буфер: {self.describe(paths)} — «Вставить» в нужной папке", 5000)

    def clip_get(self):
        """Что вставлять: (fs, пути, вырезать?) — наше копирование (в т.ч. с SFTP / из архива)
        или файлы, скопированные в другом файловом менеджере. None — нечего."""
        md = QApplication.clipboard().mimeData()
        if md is None:
            return None
        clip = getattr(self, "file_clip", None)
        if clip and md.hasFormat(self.CLIP_MIME) and bytes(md.data(self.CLIP_MIME)).decode() == self._clip_token:
            if getattr(clip["fs"], "closed", False):
                return None
            return clip["fs"], clip["paths"], clip["cut"]
        if md.hasUrls():
            paths = [u.toLocalFile() for u in md.urls() if u.isLocalFile()]
            if paths:
                cut = bytes(md.data("x-special/gnome-copied-files")).startswith(b"cut")
                return LOCAL, paths, cut
        return None

    def clip_paste(self, panel):
        got = self.clip_get()
        if got is None:
            self.statusBar().showMessage("В буфере нет файлов", 4000)
            return
        if isinstance(panel.fs, ArchiveFS) and scheme(panel.fs) == "arc":
            src_fs, paths, _cut = got                  # в архив — всегда копия
            t = self.archive_target(panel.fs, panel.path)
            if t:
                self.after_op(self.pack_into(src_fs, paths, *t))
                self.set_active(panel)
            return
        if scheme(panel.fs) == "db" or getattr(panel.fs, "readonly", False):
            self.statusBar().showMessage("Сюда вставлять нельзя: только чтение", 5000)
            return
        src_fs, paths, cut = got
        if cut and getattr(src_fs, "readonly", False):
            cut = False                            # из архива можно только скопировать
        dst_fs, dst = panel.fs, panel.path
        same = src_fs.same(dst_fs)
        pairs = []
        for s in paths:
            d = posixpath.join(dst, posixpath.basename(s.rstrip("/")))
            if same and posixpath.dirname(s.rstrip("/")) == dst:
                if cut:
                    continue                       # вырезали и вставили туда же — ничего не делать
                d = self._copy_name(dst_fs, d)     # копия рядом: «имя (копия).ext»
            pairs.append((s, d))
        if not pairs:
            return
        errors = self.bg("Перемещение" if cut else "Копирование",
                         lambda ui: fileops.Transfer(ui, cut, src_fs, dst_fs).run(pairs))
        if cut and not errors:                     # перенесли — в буфере больше нечего вставлять
            self.file_clip = None
            QApplication.clipboard().clear()
        if cut:
            self.folds_gone(src_fs, paths)
        if panel.fold:
            self.into_fold(panel.fs, panel.path, [posixpath.basename(d) for _, d in pairs])
        self.after_op(errors)
        self.set_active(panel)
        panel.load(panel.path, select=posixpath.basename(pairs[0][1]))

    @staticmethod
    def _copy_name(fs, path):
        """Свободное имя для копии рядом: a.txt -> a (копия).txt, a (копия 2).txt, …"""
        folder, name = posixpath.split(path)
        stem, ext = posixpath.splitext(name)
        if name.startswith(".") and stem == name:
            stem, ext = name, ""
        n = 1
        while True:
            cand = posixpath.join(folder, f"{stem} (копия{'' if n == 1 else ' ' + str(n)}){ext}")
            if not fs.lexists(cand):
                return cand
            n += 1

    # ---------- открыть файл: плагины → архив как папка → приложение системы ----------
    def open_file(self, panel, path):
        """Enter / двойной клик по файлу."""
        if self.plugins.try_open(panel, path):
            return
        if listfs.is_list_file(posixpath.basename(path)):
            self.open_list(panel, path)
            return
        if self.open_db_file(panel, path):
            return
        fmt = self.plugins.archive_format(posixpath.basename(path))
        if fmt is not None:
            afs = self.mount_archive(panel.fs, path, fmt)
            if afs is not None:
                panel.load("/", fs=afs)
                self.archive_status(afs)
            return
        self.open_external(panel.fs, path)

    def open_external(self, fs, path):
        """Приложением системы (xdg-open). С сервера — копия с заливкой правок обратно,
        из архива — просто временная копия (обратно писать некуда)."""
        if getattr(fs, "readonly", False):
            local = self.fetch_remote(fs, path, watch=False)
            if local:
                subprocess.Popen(["xdg-open", local], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True)
                self.statusBar().showMessage(f"{posixpath.basename(path)} открыт из временной копии — правки "
                                             "в архив не попадут" + (" (для правки — F4)" if self.archive_writable(fs)
                                                                     else ""), 6000)
            return
        if not fs.local:
            self.open_remote(fs, path, editor=False)
            return
        try:
            subprocess.Popen(["xdg-open", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        except FileNotFoundError:
            QMessageBox.information(self, "TCLinux", "xdg-open не найден")

    def op_open_external(self):
        """Shift+Enter: файл — приложением системы, даже если это архив (Enter зайдёт внутрь)."""
        if scheme(self.active.fs) == "db":
            return
        it = self.active.tree.currentItem()
        if it and not it.data(0, ROLE_ISDIR):
            self.open_external(self.active.fs, it.data(0, ROLE_PATH))

    # ---------- файлы баз данных (SQLite…) — плагины api.database ----------
    def db_file_format(self, fs, path):
        """Формат базы для файла: по суффиксу, потом — по первым байтам (probe плагина). None — не база."""
        name = posixpath.basename(path)
        if self.plugins.database_format(name) is None:
            return None
        try:
            with fs.open_read(path) as f:
                head = f.read(512)
        except OSError:
            return None
        return self.plugins.database_format(name, head)

    def open_db_file(self, panel, path, fmt=None):
        """Enter по файлу базы: открыть его панелью базы в новой вкладке рядом. False — это не база."""
        fs = LOCAL if scheme(panel.fs) == "list" else panel.fs   # в списке — настоящие файлы на диске
        fmt = fmt or self.db_file_format(fs, path)
        if fmt is None:
            return False
        dfs = self.mount_db_file(fs, path, fmt)
        if dfs is not None:
            panel.load(dfs.home, fs=dfs)              # другая вкладка: панель файлов базу не показывает
            mode = ("только чтение (копия — изменения сохранить некуда)" if dfs.copy_only else
                    "только чтение; Insert на таблице — разрешить запись в неё")
            self.statusBar().showMessage(f"{dfs.title}: {fs.uri(path)} — {mode}; F3 — данные и SQL, "
                                         "F1 — схема, F5 — в CSV; «..» — назад к файлу", 10000)
        return True

    def mount_db_file(self, fs, path, fmt):
        """Открыть файл базы fs:path драйвером fmt -> FileDbFS (уже открытый — тот же) или None."""
        dfs = REGISTRY.find("dbf:" + fs.uri(path) + "#")
        if isinstance(dfs, FileDbFS) and not dfs.closed:
            return dfs
        name = posixpath.basename(path)
        local_copy = None
        if fs.local:
            local = path
            # запись: нужен сам файл и каталог (там SQLite создаёт журнал транзакции)
            writable = os.access(path, os.W_OK) and os.access(os.path.dirname(path) or "/", os.W_OK)
        else:                                       # с сервера или из архива — временная копия, только чтение
            local = local_copy = self.fetch_remote(fs, path, watch=False)
            if not local:
                return None
            writable = False

        def work(ui):
            ui.begin(f"Открытие {name}", 0)
            dfs = FileDbFS(fmt, local, fs, path, writable)
            dfs.attach(dfs._open(None))
            return dfs

        try:
            dfs = self.bg(f"Открытие {name}", work)
        except fileops.Cancelled:
            return None
        except Exception as e:                   # noqa: BLE001 — драйвер базы — код плагина
            traceback.print_exc()
            QMessageBox.warning(self, "TCLinux", f"Не удалось открыть базу {fs.uri(path)}\n\n"
                                f"{getattr(e, 'strerror', None) or plugin_api.format_error(e)}")
            if local_copy:
                try:
                    os.unlink(local_copy)
                except OSError:
                    pass
            return None
        dfs.local_copy = local_copy
        REGISTRY.add(dfs.prefix, dfs)
        return dfs

    def leave_db_file(self, panel):
        """«..» из базы в файле: во вкладку с каталогом файла (курсор на нём), вкладку базы — закрыть."""
        dfs, side = panel.fs, panel.side
        ofs, opath = dfs.outer_fs, dfs.outer_path
        folder, name = posixpath.dirname(opath), posixpath.basename(opath)
        if getattr(ofs, "closed", False):         # архив, откуда открыли, уже закрыт — домой
            ofs, folder, name = LOCAL, os.path.expanduser("~"), None
        if side is None:
            panel.load(folder, select=name, fs=ofs)
            return
        i = side.index_of(panel)
        target = None
        for j in (i - 1, i + 1):                  # вкладка, из которой открыли, обычно рядом
            if 0 <= j < side.bar.count():
                p = side.bar.tabData(j)
                if p.fs is ofs and p.path == folder:
                    target = p
                    break
        if target is None:
            target = side.add_tab(folder, "", index=i, fs=ofs)
        target.load(folder, select=name)
        side.close_tab(side.index_of(panel))
        side.bar.setCurrentIndex(side.index_of(target))
        self.set_active(target)
        target.tree.setFocus()

    def resolve_db_file(self, location):
        """dbf:<адрес файла>#/<путь> из закладки или Ctrl+L: открыть файл базы и вернуть (fs, путь)."""
        outer_loc, sep, inner = location[4:].rpartition("#/")
        if not sep:
            outer_loc, inner = location[4:].rstrip("#"), ""
        got = self.resolve(outer_loc)
        if not got:
            return None
        ofs, opath = got
        if scheme(ofs) == "list":
            ofs = LOCAL
        fmt = self.db_file_format(ofs, opath)
        if fmt is None:
            QMessageBox.warning(self, "TCLinux", f"Нет включённого плагина для баз такого типа "
                                f"(или это не файл базы):\n{opath}")
            return None
        dfs = self.mount_db_file(ofs, opath, fmt)
        if dfs is None:
            return None
        inner = posixpath.normpath("/" + inner)
        return dfs, (dfs.home if inner == "/" else inner)

    def mount_archive(self, fs, path, fmt):
        """Открыть архив fs:path форматом fmt -> ArchiveFS (уже открытый — тот же объект) или None."""
        prefix = "arc:" + fs.uri(path) + "#"
        afs = REGISTRY.find(prefix)
        if isinstance(afs, ArchiveFS) and not afs.closed:
            return afs
        name = posixpath.basename(path)
        local_copy = None
        if fs.local:
            local = path
        else:                                   # с сервера или из другого архива — сначала копия на диск
            local = local_copy = self.fetch_remote(fs, path, watch=False)
            if not local:
                return None

        def work(ui):
            ui.begin(f"Открытие {name}", 0)
            reader = fmt.open(local)
            afs = ArchiveFS(reader, fs, path, fmt.title)
            try:
                afs.build_index(cancel=ui.cancel.is_set,
                                progress=lambda n: ui.progress(f"{name}: прочитано элементов {n}", 0, 0))
            except BaseException:
                afs.close()
                raise
            return afs

        try:
            afs = self.bg(f"Открытие {name}", work)
        except fileops.Cancelled:
            return None
        except Exception as e:                   # noqa: BLE001 — читатель архива — код плагина
            traceback.print_exc()
            QMessageBox.warning(self, "TCLinux", f"Не удалось открыть архив {fs.uri(path)}\n\n"
                                f"{getattr(e, 'strerror', None) or plugin_api.format_error(e)}")
            return None
        afs.local_copy = local_copy
        REGISTRY.add(afs.prefix, afs)
        return afs

    # ---------- запись в архивы: Alt+F5 и F5 в открытый архив ----------
    def archive_target(self, fs, path):
        """Панель внутри архива -> (FS, где лежит архив, путь архива, каталог внутри) или None + сообщение."""
        if scheme(fs) == "list":
            self.statusBar().showMessage("В список файлов класть нельзя — это не папка, а перечень", 6000)
            return None
        outer_fs, outer = fs.outer_fs, fs.outer_path
        if isinstance(outer_fs, ArchiveFS):
            QMessageBox.warning(self, "TCLinux", "Это архив внутри другого архива — изменять его не умею.\n"
                                "Скопируй его наружу (F5), измени и положи обратно.")
            return None
        if not arcwrite.writable_format(posixpath.basename(outer)):
            QMessageBox.warning(self, "TCLinux", f"«{posixpath.basename(outer)}» — только для чтения: изменять "
                                "умею только zip и tar (.tar.gz, .tar.bz2, .tar.xz).")
            return None
        return outer_fs, outer, posixpath.normpath(path).strip("/")

    @staticmethod
    def archive_writable(fs):
        """Эту панель-архив можно менять: F4, Shift+F4, F5/F6 в неё, F7, F8, Shift+F6 (zip/tar, не вложенный)."""
        return (isinstance(fs, ArchiveFS) and scheme(fs) == "arc" and not isinstance(fs.outer_fs, ArchiveFS)
                and bool(arcwrite.writable_format(posixpath.basename(fs.outer_path))))

    def pack_into(self, src_fs, sources, arc_fs, arc_path, base="", move=False):
        """Упаковать sources (из src_fs) в архив arc_fs:arc_path (каталог base внутри). move — и убрать
        исходные, но только когда новый архив уже на своём месте.
        Архив на сервере — скачиваем, собираем рядом, заливаем атомарно. -> список ошибок."""
        if scheme(arc_fs) == "db" or isinstance(arc_fs, ArchiveFS):
            return ["Архив должен лежать на диске или на сервере (не внутри другого архива)."]
        srcs = [(src_fs if scheme(src_fs) != "list" else LOCAL, p) for p in sources]
        jobs = []

        def make(ui, local, label):
            jobs.append(arcwrite.Packer(ui, local, srcs, base, label))
            return jobs[-1]
        errors = self.rewrite_archive(arc_fs, arc_path, "Упаковка", make)
        if move and jobs and jobs[-1].saved:
            if isinstance(src_fs, ArchiveFS):
                job = jobs[-1]
                errors += self.drop_moved(src_fs, {it.path for it in job.packed} | self._emptied_folders(job))
            else:
                errors += self.bg("Удаление исходных файлов", lambda ui: fileops.remove_packed(ui, jobs[-1]))
        return errors

    @staticmethod
    def _emptied_folders(job):
        """Каталоги источника, из которых в архив ушло всё видимое."""
        gone = {it.path for it in job.packed}
        for it in sorted(job.folders, key=lambda it: it.path.count("/"), reverse=True):
            if all(e.path in gone for e in it.fs.listdir(it.path)):
                gone.add(it.path)
        return gone

    def rewrite_archive(self, arc_fs, arc_path, title, make):
        """Переписать архив: make(ui, локальный путь, подпись) -> Packer или наследник. -> список ошибок."""
        label = arc_fs.uri(arc_path)

        def work(ui):
            if arc_fs.local:
                packer = make(ui, arc_path, label)
                errs = packer.run()
                packer.saved = packer.written
                return errs
            # своё имя: не путать с копией, через которую архив открыт в панели
            t = self.temp_path(arc_fs, arc_path)
            local = os.path.join(os.path.dirname(t), "pack-" + os.path.basename(t))   # суффикс — формат
            os.makedirs(os.path.dirname(local), exist_ok=True)
            mode = None
            try:
                try:
                    mode = fileops.download(ui, arc_fs, arc_path, local).mode
                except FileNotFoundError:
                    pass                               # архива ещё нет — создадим
                packer = make(ui, local, label)
                errs = packer.run()
                if packer.written:
                    fileops.upload_replace(ui, local, arc_fs, arc_path, mode)
                    packer.saved = True
                return errs
            finally:
                try:
                    os.unlink(local)
                except OSError:
                    pass

        try:
            errors = self.bg(title, work)
        except fileops.Cancelled:
            errors = ["Операция прервана — архив не изменён"]
        except OSError as e:
            errors = [f"{label}: {e.strerror or e}"]
        self.remount_archive(arc_fs, arc_path)
        return errors

    def remount_archive(self, fs, path):
        """Архив переписан — открытые в панелях копии устарели: переоткрыть, панели вернуть на место."""
        old = REGISTRY.find("arc:" + fs.uri(path) + "#")
        if not isinstance(old, ArchiveFS):
            return
        affected = []                                  # (панель, каталог, имя под курсором, строка, пометки)
        for p in self.all_panels():
            if isinstance(p.fs, ArchiveFS) and old in p.fs.chain():
                cur = p.tree.currentItem()
                affected.append((p, p.path if p.fs is old else "/",
                                 posixpath.basename(cur.data(0, ROLE_PATH)) if cur and cur.data(0, ROLE_SORT) != ".." else None,
                                 p.tree.indexOfTopLevelItem(cur) if cur else 0,
                                 set(p.marked) if p.fs is old else set()))
        clip = getattr(self, "file_clip", None)
        if clip and isinstance(clip["fs"], ArchiveFS) and old in clip["fs"].chain():
            self.file_clip = None                      # в буфере — файлы из старой версии архива
        for f in [f for f in list(REGISTRY.mounts.values()) if isinstance(f, ArchiveFS) and old in f.chain()]:
            REGISTRY.remove(f)
            f.close()
            if f.local_copy:
                try:
                    os.unlink(f.local_copy)
                except OSError:
                    pass
        new = None
        fmt = self.plugins.archive_format(posixpath.basename(path))
        if affected and fmt and not (fs.local and not os.path.exists(path)):   # архива нет — просто в его каталог
            new = self.mount_archive(fs, path, fmt)
        for p, inner, name, row, marks in affected:
            if new is None:
                p.load(posixpath.dirname(path), fs=fs, select=posixpath.basename(path))
                continue
            folder = new.existing_dir(inner)           # каталог удалили — поднимаемся, как на диске
            if folder == inner:
                p.load(inner, select=name, row=row, fs=new, marks=marks)
            else:
                p.load(folder, fs=new)

    def op_pack(self):
        if not self.files_only("Упаковка", write=False):
            return
        a = self.active
        src = a.selected_paths()
        if not src:
            return
        o = self.other()
        if scheme(o.fs) == "db" or isinstance(o.fs, ArchiveFS):
            folder = a.fs.uri(a.path) if not isinstance(a.fs, ArchiveFS) else a.fs.root_fs().uri(
                posixpath.dirname(a.fs.chain()[1].outer_path))
        else:
            folder = o.uri()
        from pack_dialog import PackDialog, default_name
        dlg = PackDialog(self, self.describe(src), folder, default_name(src, a.path),
                         self.settings.get("pack_format", ".zip"))
        if dlg.exec() != QDialog.Accepted:
            return
        target = dlg.value()
        self.settings["pack_format"] = dlg.fmt.currentData()
        self.save_settings()
        if not target:
            return
        try:
            fs, path = REGISTRY.parse(target, a.fs, a.path)
        except LocationError as e:
            QMessageBox.warning(self, "Упаковать", str(e))
            return
        base = ""
        if isinstance(fs, ArchiveFS):                  # адрес внутри открытого архива — дописать туда
            t = self.archive_target(fs, path)
            if not t:
                return
            fs, path, base = t
        suffix = dlg.fmt.currentData()
        if fs.isdir(path):                             # указали каталог — архив с именем по умолчанию внутри
            path = posixpath.join(path, default_name(src, a.path) + suffix)
        elif not arcwrite.writable_format(posixpath.basename(path)):
            path += suffix                             # без расширения — допишем выбранное
        if not fs.isdir(posixpath.dirname(path)):
            QMessageBox.warning(self, "Упаковать", f"Каталог не существует:\n{fs.uri(posixpath.dirname(path))}")
            return
        errors = self.pack_into(a.fs, src, fs, path, base)
        self.after_op(errors)
        if not errors:
            self.statusBar().showMessage(f"Упаковано в {fs.uri(path)}", 6000)
        for p in self.all_panels():                    # курсор на архив, если его каталог открыт
            if p.fs is fs and p.path == posixpath.dirname(path):
                p.load(p.path, select=posixpath.basename(path))

    # ---------- списки файлов (.list.csv и «поиск — в панель») ----------
    def open_list(self, panel, path):
        """Открыть .list.csv как каталог (только локальные пути из списка)."""
        prefix = "list:" + panel.fs.uri(path) + "#"
        lfs = REGISTRY.find(prefix)
        if not (isinstance(lfs, listfs.ListFS) and not lfs.closed):
            try:
                with panel.fs.open_read(path) as f:
                    data = f.read(64 << 20)
                paths, skipped = listfs.read_list(data.decode("utf-8", errors="replace"))
                lfs = listfs.ListFS(paths, panel.fs, path, posixpath.basename(path))
            except (OSError, ValueError) as e:
                QMessageBox.warning(self, "Список файлов", f"Не открыть {panel.fs.uri(path)}:\n\n"
                                    f"{getattr(e, 'strerror', None) or e}")
                return False
            lfs.skipped["other"] = 0
            lfs.not_local = skipped
            REGISTRY.add(lfs.prefix, lfs)
        panel.load("/", fs=lfs)
        self.list_status(lfs)
        return True

    def show_list(self, paths, where_fs, where, title):
        """Результаты поиска — в активную панель как список (без файла)."""
        self._list_seq = getattr(self, "_list_seq", 0) + 1
        lfs = listfs.ListFS(paths, where_fs, posixpath.join(where, title), title,
                            key=f"{title} {self._list_seq}")
        lfs.not_local = 0
        REGISTRY.add(lfs.prefix, lfs)
        self.active.load("/", fs=lfs)
        self.list_status(lfs)

    def list_status(self, lfs):
        msg = (f"Список «{lfs.title}»: {lfs.count} — Enter: перейти к файлу, F3, F4, F5 — скопировать; "
               "удалять и перемещать отсюда нельзя")
        extra = [x for x in (lfs.skipped_text(), f"не локальных путей: {lfs.not_local}" if lfs.not_local else "") if x]
        if extra:
            msg += "; " + ", ".join(extra)
        self.statusBar().showMessage(msg, 10000)

    def archive_status(self, afs):
        msg = f"{afs.title}: {afs.count} файл(ов), только чтение — F5 скопирует наружу"
        skipped = afs.skipped_text()
        if skipped:
            msg += f"; не показаны: {skipped}"
        self.statusBar().showMessage(msg, 10000)

    def resolve_archive(self, location):
        """arc:<адрес архива>#/<путь> из закладки, Ctrl+L или F5: открыть архив и вернуть (fs, путь)."""
        try:
            outer_loc, inner = arcfs.split_uri(location)
        except ValueError as e:
            QMessageBox.warning(self, "TCLinux", str(e))
            return None
        got = self.resolve(outer_loc)
        if not got:
            return None
        ofs, opath = got
        fmt = self.plugins.archive_format(posixpath.basename(opath))
        if fmt is None:
            QMessageBox.warning(self, "TCLinux", f"Нет включённого плагина для архивов такого типа:\n{opath}")
            return None
        afs = self.mount_archive(ofs, opath, fmt)
        return (afs, posixpath.normpath(inner)) if afs else None

    def gc_archives(self):
        """Закрыть архивы, которые больше не открыты ни в одной вкладке (с вложенными — по цепочке)."""
        used = set()
        for p in self.all_panels():
            if isinstance(p.fs, ArchiveFS):
                used.update(id(x) for x in p.fs.chain())
        clip = getattr(self, "file_clip", None)
        if clip and isinstance(clip["fs"], ArchiveFS):   # скопировали из архива — он нужен до «Вставить»
            used.update(id(x) for x in clip["fs"].chain())
        for afs in [f for f in list(REGISTRY.mounts.values()) if isinstance(f, ArchiveFS)]:
            if id(afs) in used:
                continue
            REGISTRY.remove(afs)
            afs.close()
            for k in [k for k, w in self.watches.items() if w["fs"] is afs]:
                del self.watches[k]
            if afs.local_copy:
                try:
                    os.unlink(afs.local_copy)
                except OSError:
                    pass
        # файлы баз: нет ни вкладки, ни открытого окна данных (F3) — закрыть, отпустить файл
        busy = {id(w.fs) for w in QApplication.topLevelWidgets()
                if isinstance(w, DbTableWindow) and w.isVisible()}
        for dfs in [f for f in list(REGISTRY.mounts.values()) if isinstance(f, FileDbFS)]:
            if any(p.fs is dfs for p in self.all_panels()) or id(dfs) in busy:
                continue
            self.close_db_file(dfs)

    def close_db_file(self, dfs):
        REGISTRY.remove(dfs)
        dfs.close()
        if dfs.local_copy:
            try:
                os.unlink(dfs.local_copy)
            except OSError:
                pass

    def open_remote(self, fs, remote, editor: bool):
        """F4 (editor=True) или двойной клик: скачать, открыть, а сохранения — заливать обратно
        (на сервер или, если это файл из архива, в архив)."""
        local = self.fetch_remote(fs, remote, watch=True)
        if not local:
            return
        if editor:
            self.open_in_editor(LOCAL, local)
        else:
            subprocess.Popen(["xdg-open", local], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        self.statusBar().showMessage(
            f"{fs.uri(remote)} открыт из временной копии — сохранения будут "
            + ("записаны в архив" if isinstance(fs, ArchiveFS) else "загружены на сервер"), 6000)

    def check_watches(self, force=False):
        """Раз в 1,5 с: изменилась ли временная копия. Заливаем, только когда mtime
        не меняется два опроса подряд — чтобы не схватить файл, который редактор ещё пишет."""
        if bg.busy:
            return
        # сохранение в архив переоткрывает его в панелях — не под открытым вопросом или меню, которые на него смотрят
        modal = QApplication.activeModalWidget() or QApplication.activePopupWidget()
        for w in list(self.watches.values()):
            if w.get("inner") and not force and modal:
                continue
            try:
                m = os.stat(w["local"]).st_mtime_ns
            except OSError:
                continue
            if m == w["lmtime"] and not (force and w.get("failed")):
                continue
            if not force and w["pending"] != m:
                w["pending"] = m
                continue
            w["lmtime"], w["pending"] = m, None
            self.upload_watch(w)

    def save_to_archive(self, w):
        """Файл из архива сохранён в редакторе — переписать архив с новым содержимым."""
        fs, arc, inner = w["fs"], w["remote"], w["inner"]
        where = f"«{posixpath.basename(inner)}» в «{posixpath.basename(arc)}»"
        try:
            if arcwrite.file_digest(w["local"]) == w["digest"]:
                w["failed"] = False                    # сохранили без изменений — архив не трогаем
                return
        except OSError:
            pass                                       # причину назовёт сама запись
        base = w["digest"]
        while True:
            jobs = []

            def make(ui, local, label):
                jobs.append(arcwrite.Updater(ui, local, inner, w["local"], base, label))
                return jobs[-1]
            if not fs.local and REGISTRY.find(fs.prefix) is not fs:
                errors = ["нет подключения к серверу"]
            else:
                errors = self.rewrite_archive(fs, arc, "Сохранение в архив", make)
            job = jobs[-1] if jobs else None
            if not errors:
                w["digest"], w["failed"] = job.now, False
                self.sizer.forget()
                self.statusBar().showMessage(f"Сохранено в архив: {where}", 5000)
                return
            if job and job.conflict:
                if QMessageBox.question(self, "Файл в архиве изменился",
                                        f"{self.watch_uri(w)}\n\nизменился в архиве после того, как ты его открыл.\n"
                                        "Заменить своей версией?") == QMessageBox.Yes:
                    base = job.was
                    continue
                w["digest"], w["failed"] = job.was, False    # больше не спрашиваем про ту же версию
                return
            if job and job.missing:
                if QMessageBox.question(self, "Файла в архиве уже нет",
                                        f"{self.watch_uri(w)}\n\nудалён или переименован, пока ты его правил.\n"
                                        "Добавить его в архив снова?") == QMessageBox.Yes:
                    errors = self.pack_into(LOCAL, [w["local"]], fs, arc, posixpath.dirname(inner).strip("/"))
                    if not errors:
                        w["digest"], w["failed"] = arcwrite.file_digest(w["local"]), False
                        return
                else:
                    for k in [k for k, v in self.watches.items() if v is w]:
                        del self.watches[k]
                    self.statusBar().showMessage(f"{where}: правки в архив больше не записываются", 8000)
                    return
            w["failed"] = True                         # повторим при следующем сохранении и при выходе
            QMessageBox.warning(self, "TCLinux", f"Не удалось сохранить {where}:\n" + "\n".join(errors[:5]) +
                                f"\n\nПравка цела во временной копии (до выхода из программы):\n{w['local']}")
            return

    def upload_watch(self, w):
        if w.get("inner"):
            self.save_to_archive(w)
            return
        fs, remote = w["fs"], w["remote"]
        if REGISTRY.find(fs.prefix) is not fs:
            self.statusBar().showMessage(f"Нет подключения — {fs.uri(remote)} не загружен", 8000)
            return
        try:
            cur = fs.stat(remote)
            if (cur.mtime, cur.size) != (w["rmtime"], w["rsize"]):
                if QMessageBox.question(
                        self, "Файл изменился на сервере",
                        f"{fs.uri(remote)}\n\nизменился на сервере после того, как ты его открыл.\n"
                        "Перезаписать серверную версию своей?") != QMessageBox.Yes:
                    w["rmtime"], w["rsize"] = cur.mtime, cur.size   # больше не спрашиваем про ту же версию
                    return
        except FileNotFoundError:
            pass                                   # удалили на сервере — создадим заново
        except OSError as ex:
            self.statusBar().showMessage(f"{fs.uri(remote)}: {ex.strerror or ex}", 8000)
            return
        try:
            e = self.bg(f"Загрузка {posixpath.basename(remote)}",
                        lambda ui: fileops.upload_replace(ui, w["local"], fs, remote, w["mode"]))
        except (OSError, fileops.Cancelled) as ex:
            w["lmtime"] = None                     # попробуем ещё раз при следующем опросе
            self.statusBar().showMessage(f"Не удалось загрузить {fs.uri(remote)}: {ex}", 8000)
            return
        w["rmtime"], w["rsize"] = e.mtime, e.size
        self.statusBar().showMessage(f"Сохранено на сервер: {fs.uri(remote)}", 4000)
        d = posixpath.dirname(remote)
        for side in (self.lside, self.rside):
            p = side.current()
            if p.fs is fs and p.path == d:
                p.reload()

    def finish_remote_edits(self) -> bool:
        """При выходе: залить то, что уже сохранено, и предупредить, что дальше правки не дойдут."""
        if not self.watches:
            self._cleanup_tmp()
            return True
        self.check_watches(force=True)
        if self.watches:
            lost = sorted(self.watch_uri(w) for w in self.watches.values() if w.get("failed"))
            names = "\n".join(sorted(self.watch_uri(w) for w in self.watches.values())[:10])
            state = ("НЕ СОХРАНЕНЫ в архив и при выходе пропадут правки:\n" + "\n".join(lost[:10]) if lost else
                     "Всё сохранённое уже записано.")
            if QMessageBox.question(
                    self, "Файлы открыты на правку",
                    f"Эти файлы открыты из временных копий:\n{names}\n\n"
                    f"{state}\n\nПосле выхода новые правки на сервер и в архив не попадут. Выйти?"
            ) != QMessageBox.Yes:
                return False
        self._cleanup_tmp()
        return True

    def _cleanup_tmp(self):
        if self.tmpdir:
            shutil.rmtree(self.tmpdir, ignore_errors=True)
            self.tmpdir = None

    # ---------- сеть ----------
    def resolve(self, location, cwd_fs=LOCAL, cwd="/", quiet_fail=False):
        """Адрес -> (fs, путь). Для sftp:// без подключения — подключиться.
        Так закладки и вкладки на сервер работают как сохранённые подключения."""
        try:
            return REGISTRY.parse(location, cwd_fs, cwd)
        except LocationError as e:
            if location.strip().startswith("arc:"):
                return None if quiet_fail else self.resolve_archive(location.strip())
            if location.strip().startswith("dbf:"):
                return None if quiet_fail else self.resolve_db_file(location.strip())
            if location.startswith("db://"):
                name = location[len("db://"):].split("/", 1)[0]
                conf = next((c for c in self.db_conns if c.name == name), None)
                if conf is None:
                    if not quiet_fail:
                        QMessageBox.warning(self, "TCLinux", f"Нет подключения к базе с именем «{name}» (Сеть → Базы данных…)")
                    return None
                if quiet_fail and self.secrets.get(conf) is None:
                    return None             # при запуске не спрашиваем пароли — вкладка откроется дома
                self.db_fs(conf)
                return REGISTRY.parse(location, cwd_fs, cwd)
            if location.startswith("sftp://"):
                alias = location[len("sftp://"):].split("/", 1)[0]
                if self.connect(alias, quiet_fail):
                    return REGISTRY.parse(location, cwd_fs, cwd)
                return None
            if not quiet_fail:
                QMessageBox.warning(self, "TCLinux", str(e))
            return None

    def connect(self, alias, quiet_fail=False):
        fs = REGISTRY.find(f"sftp://{alias}")
        if fs:
            return fs
        try:
            import sftpfs
        except ImportError:
            QMessageBox.warning(self, "TCLinux", "Для SFTP нужен paramiko:\npip install paramiko")
            return None
        self.statusBar().showMessage(f"Подключение к {alias}…")
        try:
            fs = run_bg(self, f"Подключение к {alias}", lambda ui: sftpfs.connect(
                alias, lambda h, k, f: ui.call_gui(lambda: self.ask_hostkey(h, k, f))),
                delay=0.3, abandon=True)
        except fileops.Cancelled:
            self.statusBar().clearMessage()
            return None
        except Exception as e:             # paramiko кидает много разных типов — показываем любой
            self.statusBar().clearMessage()
            msg = f"Не удалось подключиться к {alias}:\n{e or type(e).__name__}"
            if quiet_fail:
                self.statusBar().showMessage(msg.replace("\n", " "), 10000)
            else:
                QMessageBox.warning(self, "TCLinux", msg)
            return None
        self.statusBar().showMessage(f"Подключено: {alias}", 3000)
        REGISTRY.add(fs.prefix, fs)
        return fs

    def ask_hostkey(self, host, keytype, fp):
        box = QMessageBox(QMessageBox.Warning, "Неизвестный сервер",
                          f"Сервер {host} подключается впервые.\n\n"
                          f"Ключ {keytype}:\n{fp}\n\n"
                          "Если отпечаток совпадает с ожидаемым — доверять и запомнить в ~/.ssh/known_hosts?",
                          QMessageBox.Yes | QMessageBox.No, self)
        box.setDefaultButton(QMessageBox.No)
        return box.exec() == QMessageBox.Yes

    def op_connect(self):
        try:
            import sftpfs
            hosts = sftpfs.config_hosts()
        except ImportError:
            QMessageBox.warning(self, "TCLinux", "Для SFTP нужен paramiko:\npip install paramiko")
            return
        except Exception:                  # кривой ~/.ssh/config — не повод не подключаться
            hosts = []
        last = self.settings.get("last_host", "")
        if last in hosts:
            hosts.remove(last)
        items = ([last] if last else []) + hosts
        alias, ok = QInputDialog.getItem(
            self, "Подключиться по SFTP",
            "Хост из ~/.ssh/config или user@host[:port]:", items, 0, True)
        alias = alias.strip()
        if not ok or not alias:
            return
        fs = self.connect(alias)
        if fs:
            self.settings["last_host"] = alias
            self.save_settings()
            self.active.load(fs.home, fs=fs)
            self.active.tree.setFocus()

    def release_server(self, fs):
        """Закрыли вкладку сервера: если она была последней — отключиться, чтобы соединение не висело."""
        if REGISTRY.find(fs.prefix) is not fs or any(server_of(p.fs) is fs for p in self.all_panels()):
            return
        why = ""
        clip = getattr(self, "file_clip", None)
        if clip and server_of(clip["fs"]) is fs:
            why = "в буфере — файлы с него"
        elif any(c.ssh == fs.alias and REGISTRY.find(f"db://{c.name}") is not None for c in self.db_conns):
            why = "через него открыта база данных"
        if why:
            self.statusBar().showMessage(f"{fs.alias} остаётся подключённым: {why} (отключиться — "
                                         "Ctrl+Shift+F на его панели)", 8000)
            return
        self.check_watches(force=True)                  # сохранённое — сначала на сервер
        files = sorted(self.watch_uri(w) for w in self.watches.values() if w["fs"] is fs)
        if files and QMessageBox.question(
                self, "Отключение от сервера",
                f"С {fs.alias} открыты на правку:\n" + "\n".join(files[:10]) +
                "\n\nВсё сохранённое уже на сервере, но новые сохранения туда не попадут. Отключиться?"
        ) != QMessageBox.Yes:
            return
        self.disconnect_server(fs)

    def op_disconnect(self):
        fs = self.active.fs
        if fs.local:
            return
        if scheme(fs) == "db":
            self.db_disconnect(fs)
            return
        self.disconnect_server(fs)

    def disconnect_server(self, fs):
        for c in self.db_conns:                # базы, открытые через этот сервер, без него не живут
            dbfs = REGISTRY.find(f"db://{c.name}")
            if dbfs is not None and c.ssh == fs.alias:
                self.db_disconnect(dbfs)
        home = os.path.expanduser("~")
        for p in self.all_panels():        # все вкладки на этом сервере (и в архивах с него) — домой, консоли — закрыть
            if isinstance(p, ConsolePanel):
                if p.fs is fs:
                    if p.side.bar.count() == 1:
                        p.side.add_tab(home, "", fs=LOCAL)
                    p.side.close_tab(p.side.index_of(p), ask=False)
            elif p.fs is fs or (isinstance(p.fs, ArchiveFS) and p.fs.root_fs() is fs):
                p.load(home, fs=LOCAL)
        self.gc_archives()
        self.check_watches(force=True)       # успеть залить последние правки
        gone = [k for k, w in self.watches.items() if w["fs"] is fs]
        for k in gone:
            del self.watches[k]
        self.close_tunnels(fs.prefix)       # туннели к базам через этот сервер — тоже закрыть
        REGISTRY.remove(fs)
        fs.close()
        msg = f"Отключено: {fs.alias}"
        if gone:
            msg += f" — правки в {len(gone)} открытых файл(ах) больше не будут загружаться на сервер"
        self.statusBar().showMessage(msg, 8000)

    # ---------- базы данных ----------
    def op_db_conns(self):
        try:
            import sftpfs
            hosts = sftpfs.config_hosts()
        except Exception:
            hosts = []
        d = DbConnectionsDialog(self.db_conns, self.secrets, hosts, self.db_test, self)
        if d.exec() != QDialog.Accepted:
            return                                   # отмена — введённые пароли тоже забыты
        by_id = {c.id: c for c in d.conns}
        for c in d.removed:
            self.secrets.forget(c)
        for cid in d.forget:                         # сняли «запомнить» — убрать из хранилища
            if cid in by_id:
                pw = self.secrets.mem.get(cid)
                self.secrets.forget(by_id[cid])
                if pw is not None:
                    self.secrets.mem[cid] = pw       # на этот сеанс в памяти оставим
        for cid, pw in d.passwords.items():
            if cid in by_id:
                self.secrets.put(by_id[cid], pw)
        self.db_conns = d.conns
        try:
            dbconf.save(self.db_conns)
        except OSError as e:
            QMessageBox.warning(self, "TCLinux", f"Не удалось сохранить подключения:\n{e.strerror or e}")

    def ask_db_password(self, conf):
        pw, ok = QInputDialog.getText(QApplication.activeWindow() or self, "Пароль к базе", f"{conf.where()}\n\nПароль:", QLineEdit.Password)
        return pw if ok else None

    def db_endpoint(self, conf):
        """Куда реально стучаться драйверу: напрямую или в локальный конец SSH-туннеля."""
        if not conf.ssh:
            return conf.host, conf.port, None
        fs = self.connect(conf.ssh)                  # то же SSH-подключение, что у SFTP-панелей
        if not fs:
            raise dbdrv.DbError(f"нет SSH-подключения к {conf.ssh}")
        transport = fs.client.get_transport()
        key = (fs.prefix, conf.host, conf.port)
        t = self.tunnels.get(key)
        if t is None or not t.alive or t.transport is not transport:
            if t:
                t.close()
            t = self.tunnels[key] = Tunnel(transport, conf.host, conf.port)
        return "127.0.0.1", t.port, t

    def db_open(self, conf, password, remember=False):
        """Открыть сеанс (только чтение, подтверждённое базой). None — пользователь отменил.
        remember — после успешного входа запомнить пароль (в памяти; в keyring — если так настроено)."""
        if password is None:
            password = self.ask_db_password(conf)
            if password is None:
                return None
        host, port, tun = self.db_endpoint(conf)
        try:
            # окно прогресса — поверх того окна, откуда спросили (например, диалога «Базы»)
            s = run_bg(QApplication.activeWindow() or self, f"Подключение к базе {conf.name}",
                       lambda ui: dbdrv.open_session(conf, password, host, port), delay=0.3, abandon=True)
            if s is not None and remember:
                self.secrets.put(conf, password)
            return s
        except fileops.Cancelled:
            return None
        except Exception as e:
            if tun and tun.last_error:               # настоящая причина часто на стороне SSH
                raise dbdrv.DbError(f"{e}\n\nSSH-туннель: {tun.last_error}") from e
            raise

    def db_test(self, conf, password):
        s = self.db_open(conf, password)          # проверка пароль не запоминает — это сделает OK
        if s is None:
            return None
        try:
            if s.can_write is True:
                rights = ("⚠ У пользователя ЕСТЬ права на запись. Сейчас данные защищает режим сеанса; "
                          "надёжнее завести отдельного пользователя только с SELECT.")
            elif s.can_write is False:
                rights = "✔ У пользователя нет прав на запись."
            else:
                rights = "Права пользователя на запись определить не удалось."
            return (f"{conf.where()}\n\nСервер: {s.version}\n"
                    f"✔ Режим сеанса: только чтение — подтверждён сервером.\n{rights}")
        finally:
            s.close()

    def db_fs(self, conf):
        """DbFS для подключения (одна на имя); сеансы откроет панель, когда понадобятся."""
        fs = REGISTRY.find(f"db://{conf.name}")
        if fs is None:
            def opener(dbname, conf=conf):
                # у PostgreSQL сеанс привязан к базе — подключаемся к ней тем же пользователем
                c = dataclasses.replace(conf, database=dbname) if conf.kind == "postgres" and dbname else conf
                return self.db_open(c, self.secrets.get(conf), remember=True)
            fs = DbFS(conf, opener)
            REGISTRY.add(fs.prefix, fs)
        return fs

    def op_db_open(self):
        """Ctrl+B: выбрать подключение и открыть базу в новой вкладке активной стороны.
        Из SSH-панели предлагаются подключения через этот же сервер."""
        if not self.db_conns:
            if QMessageBox.question(self, "Базы данных", "Подключений к базам пока нет. "
                                    "Открыть «Сеть → Базы данных…»?") == QMessageBox.Yes:
                self.op_db_conns()
            return
        a = self.active
        ssh = a.fs.alias if scheme(a.fs) == "sftp" else ""
        conns = [c for c in self.db_conns if c.ssh == ssh] if ssh else list(self.db_conns)
        label = f"Подключения через {ssh}:" if ssh else "Подключение:"
        if ssh and not conns:
            conns, label = list(self.db_conns), f"Через {ssh} подключений нет — все подключения:"
        items = [f"{c.name}   —   {c.where()}" for c in conns]
        choice, ok = QInputDialog.getItem(self, "Открыть базу данных (Ctrl+B)", label, items, 0, False)
        if not ok:
            return
        conf = conns[items.index(choice)]
        fs = self.db_fs(conf)
        try:
            if not fs.ensure("/"):          # пароль/подключение — до создания вкладки, чтобы не плодить пустые
                return
        except Exception as e:
            QMessageBox.warning(self, "TCLinux", f"Не удалось подключиться к {conf.where()}:\n\n{e}")
            return
        side = a.side
        side.add_tab("/", "", index=side.bar.currentIndex() + 1, fs=fs)

    def db_disconnect(self, fs):
        """Закрыть вкладки базы, её сеансы и забыть подключение до следующего Ctrl+B."""
        home, home_fs = os.path.expanduser("~"), LOCAL
        if getattr(fs, "file_db", False) and not getattr(fs.outer_fs, "closed", False):
            home, home_fs = posixpath.dirname(fs.outer_path), fs.outer_fs   # файл базы — к его каталогу
        for side in (self.lside, self.rside):
            for p in list(side.panels()):
                if p.fs is fs:
                    if side.bar.count() == 1:   # последняя вкладка стороны — сначала откроем домашний
                        side.add_tab(home, "", fs=home_fs)
                    side.close_tab(side.index_of(p))
        if getattr(fs, "file_db", False):
            self.close_db_file(fs)
            self.statusBar().showMessage(f"Закрыт файл базы: {fs.outer_fs.uri(fs.outer_path)}", 4000)
            return
        REGISTRY.remove(fs)
        fs.close()
        self.statusBar().showMessage(f"Отключено: db://{fs.alias}", 4000)

    def db_icons(self):
        return db_icons()

    def _db_target(self):
        """(база, таблица | None) для F3/F1: в структуре таблицы — сама таблица (на любом поле);
        в списке — то, что под курсором. None — курсор на [..] или пусто."""
        a = self.active
        if getattr(a, "level", 0) == 2:
            db, table = [p for p in a.path.split("/") if p]
            return db, table
        it = a.tree.currentItem()
        if not it or it.data(0, ROLE_SORT) == "..":
            return None
        parts = [p for p in it.data(0, ROLE_PATH).split("/") if p]
        return parts[0], (parts[1] if len(parts) > 1 else None)

    def _db_tables(self):
        """Выбранные в панели базы таблицы: (база, таблица, ≈строк) — помеченные или под курсором.
        В структуре таблицы — эта таблица."""
        a = self.active
        if getattr(a, "level", 0) == 2:
            db, table = [p for p in a.path.split("/") if p]
            return [(db, table, 0)]
        res = []
        for p in a.selected_paths():
            parts = [x for x in p.split("/") if x]
            if len(parts) == 2:
                rows = 0
                for i in range(a.tree.topLevelItemCount()):
                    it = a.tree.topLevelItem(i)
                    if it.data(0, ROLE_PATH) == p:
                        rows = max(0, it.data(COL_EXT, ROLE_SORT) or 0)
                res.append((parts[0], parts[1], rows))
        return res

    def op_db_schema(self):
        """F1 в панели базы — схема таблицы под курсором (поля, индексы, CREATE)."""
        a = self.active
        if scheme(a.fs) != "db":
            self.statusBar().showMessage("F1 — схема таблицы: встань на таблицу в панели базы (Ctrl+B)", 4000)
            return
        target = self._db_target()
        if not target or not target[1]:
            self.statusBar().showMessage("F1 — встань на таблицу", 3000)
            return
        db, table = target
        try:
            if not a.fs.ensure(f"/{db}"):
                return
            info = run_bg(self, "Схема таблицы", lambda ui: a.fs.describe(db, table), delay=0.3, abandon=True)
        except fileops.Cancelled:
            return
        except Exception as e:
            QMessageBox.warning(self, "TCLinux", f"Не удалось прочитать схему:\n\n{e}")
            return
        SchemaWindow(self, a.fs.uri(f"/{db}/{table}"), info, self.settings["viewer_font_size"]).show()

    def op_db_export(self):
        """F5 из панели базы: выбранные таблицы -> CSV в каталог соседней (файловой) панели."""
        a, other = self.active, self.other()
        tables = self._db_tables()
        if not tables:
            self.statusBar().showMessage("F5 — выгрузка в CSV: встань на таблицу или пометь несколько (пробел)", 5000)
            return
        if scheme(other.fs) == "db":
            QMessageBox.warning(self, "TCLinux", "Выгружать можно в файловую панель (локальную или SFTP).")
            return
        what = f"«{tables[0][1]}»" if len(tables) == 1 else f"{len(tables)} таблиц(ы)"
        target = self.ask_text("Выгрузка в CSV", f"Выгрузить {what} в CSV в каталог:", other.uri().rstrip("/") + "/")
        if not target:
            return
        got = self.resolve(target, other.fs, other.path)
        if not got:
            return
        dst_fs, dst_dir = got
        if scheme(dst_fs) == "db" or not dst_fs.isdir(dst_dir):
            QMessageBox.warning(self, "TCLinux", f"Это не каталог:\n{target}")
            return
        jobs = []
        for db, table, rows in tables:
            dst = posixpath.join(dst_dir, table.replace("/", "_") + ".csv")
            if dst_fs.lexists(dst):
                ans = QMessageBox.question(self, "Файл существует", f"{dst_fs.uri(dst)}\n\nПерезаписать?",
                                           QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel)
                if ans == QMessageBox.Cancel:
                    return
                if ans != QMessageBox.Yes:
                    continue
            jobs.append((db, table, rows, dst))
        try:
            for db in {j[0] for j in jobs}:
                if not a.fs.ensure(f"/{db}"):
                    return
        except Exception as e:
            QMessageBox.warning(self, "TCLinux", f"Не удалось подключиться:\n\n{e}")
            return

        def work(ui):
            errs, done = [], 0
            for db, table, rows, dst in jobs:
                try:
                    done += a.fs.export_csv(ui, db, table, dst_fs, dst, total=rows)
                except fileops.Cancelled:
                    errs.append("Выгрузка прервана")
                    break
                except Exception as e:
                    errs.append(f"{table}: {e}")
            return errs, done
        try:
            errs, done = self.bg("Выгрузка в CSV", work)
        except fileops.Cancelled:
            return
        other.reload()
        if errs:
            QMessageBox.warning(self, "TCLinux", "\n".join(errs[:20]))
        else:
            self.statusBar().showMessage(f"✔ Выгружено строк: {done:,} → {dst_fs.uri(dst_dir)}".replace(",", " "), 6000)

    def op_db_view(self):
        """F3 в панели базы: на таблице (или в её структуре) — её данные; на базе — пустая консоль SQL."""
        a = self.active
        target = self._db_target()
        if not target:
            return
        db, table = target
        try:
            if not a.fs.ensure(f"/{db}"):   # у PostgreSQL — сеанс к этой базе (может спросить пароль)
                return
        except Exception as e:
            QMessageBox.warning(self, "TCLinux", f"Не удалось подключиться:\n\n{e}")
            return
        DbTableWindow(self, a.fs, db, table, font_size=self.settings["viewer_font_size"]).show()

    def files_only(self, what="Это действие", write=True):
        """Файловые операции на панели базы — запрещены; в архиве — всё, что пишет (write=True)."""
        if scheme(self.active.fs) == "db":
            self.statusBar().showMessage(f"{what} недоступно в панели базы данных — там только чтение", 5000)
            return False
        if write and self.archive_writable(self.active.fs):
            self.statusBar().showMessage(f"{what} внутри архива не поддерживается — скопируй нужное наружу (F5)", 6000)
            return False
        if write and getattr(self.active.fs, "readonly", False):
            self.statusBar().showMessage(f"{what}: архив открыт только для чтения — скопируй нужное наружу (F5)", 6000)
            return False
        return True

    def close_tunnels(self, prefix=None):
        for key in [k for k in self.tunnels if prefix is None or k[0] == prefix]:
            self.tunnels.pop(key).close()

    # ---------- закладки ----------
    def bookmarks(self):
        return clean_bookmarks(self.settings["bookmarks"])

    def op_bookmarks(self):
        menu = QMenu(self)
        bms, cur = self.bookmarks(), self.active.uri()
        for i, b in enumerate(bms):
            key = f"&{i + 1}  " if i < 9 else "    "
            # текст после \t QMenu рисует справа, как подсказку о сочетании — туда кладём путь
            a = menu.addAction(f"{key}{b['name'].replace('&', '&&')}\t{b['path']}")
            a.setCheckable(True)
            a.setChecked(b["path"].rstrip("/") == cur.rstrip("/"))
            a.triggered.connect(lambda _=False, p=b["path"]: self.go_to(p))
        if bms:
            menu.addSeparator()
        menu.addAction("Добавить текущий каталог…", self.add_bookmark)
        menu.addAction("Управление закладками…", self.manage_bookmarks).setEnabled(bool(bms))
        menu.exec(self.active.tree.viewport().mapToGlobal(QPoint(0, 0)))

    def go_to(self, location):
        got = self.resolve(location, self.active.fs, self.active.path)
        if not got:
            return
        fs, path = got
        if not fs.isdir(path):
            QMessageBox.warning(self, "TCLinux", f"Каталог не существует:\n{fs.uri(path)}")
            return
        self.active.load(path, fs=fs)
        self.active.tree.setFocus()

    def add_bookmark(self):
        path = self.active.uri()
        name = self.ask_text("Новая закладка", f"{path}\n\nИмя закладки:",
                             posixpath.basename(self.active.path) or "/")
        if not name:
            return
        self.settings["bookmarks"] = self.bookmarks() + [{"name": name, "path": path}]
        self.save_settings()

    def manage_bookmarks(self):
        d = BookmarksDialog(self.bookmarks(), self)
        if d.exec() == QDialog.Accepted:
            self.settings["bookmarks"] = clean_bookmarks(d.values())
            self.save_settings()

    def ask_text(self, title, label, text="", allow_empty=False):
        d = QInputDialog(self)
        d.setWindowTitle(title)
        d.setLabelText(label)
        d.setTextValue(text)
        d.resize(650, d.sizeHint().height())
        if d.exec() != QDialog.Accepted:
            return None                    # отмена
        v = d.textValue().strip()
        return v if v or allow_empty else None

    # ---------- размер папок ----------
    def _size_updated(self, fs, path, res):
        parent = posixpath.dirname(path.rstrip("/")) or "/"
        for p in self.all_panels():
            if scheme(p.fs) != "db" and p.size_fs() is fs and p.path == parent:
                p.show_dir_size(path, res)
        if res.done:
            self.size_status(fs, path, res)

    def size_status(self, fs=None, path=None, res=None):
        left = self.sizer.busy()
        if res is not None and not left and not res.cancelled and not res.error:
            name = posixpath.basename(path.rstrip("/")) or path
            self.statusBar().showMessage(f"[{name}]: {human_size(res.size)} — файлов {res.files:,}, "
                                         f"папок {res.dirs:,}".replace(",", " "), 8000)
        elif left:
            self.statusBar().showMessage(f"Считаю размер папок: {left} (Esc — остановить)")
        elif res is not None and res.cancelled:
            self.statusBar().showMessage("Подсчёт размеров остановлен", 4000)

    def stop_sizes(self):
        self.sizer.stop()
        self.statusBar().showMessage("Останавливаю подсчёт размеров…", 3000)

    def op_sync(self):
        from sync_dialog import SyncDialog
        sides = []
        for panel in (self.lside.current(), self.rside.current()):
            if scheme(panel.fs) in ("db", "list"):
                QMessageBox.warning(self, "Синхронизация", "Синхронизировать можно папки на диске, на сервере "
                                    "или в архиве (как источник) — не базу и не список файлов.")
                return
            sides.append((panel.fs, panel.path))
        st = dict(self.settings.get("sync") or {})
        dlg = SyncDialog(self, sides[0][0], sides[0][1], sides[1][0], sides[1][1], st)
        dlg.exec()
        self.settings["sync"] = dlg.saved()
        self.save_settings()

    def op_size_all(self):
        self.active.size_all()

    def after_op(self, errors):
        self.sizer.forget()                 # что-то скопировали/удалили — посчитанные размеры устарели
        self.active.marked.clear()          # как в TC: обработанное разотмечается
        self.refresh()
        if errors:
            more = f"\n… и ещё {len(errors) - 20}" if len(errors) > 20 else ""
            QMessageBox.warning(self, "TCLinux", "\n".join(errors[:20]) + more)

    @staticmethod
    def describe(paths):
        return f"«{os.path.basename(paths[0])}»" if len(paths) == 1 else f"{len(paths)} объект(ов)"

    # ---------- свёрнутые файлы (folds.py) ----------
    def change_folds(self, fs, folder, fn) -> bool:
        """Прочитать .tclinux.conf каталога, изменить группы функцией fn и записать."""
        def work(_ui):
            doc, groups = folds.read(fs, folder)
            new = fn(groups)
            if new != groups:
                folds.write(fs, folder, doc, new)
        try:
            self.bg("Свёрнутые файлы", work)
        except fileops.Cancelled:
            return False
        except folds.Broken as e:
            QMessageBox.warning(self, "TCLinux", f"{e}\n\nФайл испорчен или не от TCLinux, поэтому не изменён:\n"
                                f"{fs.uri(posixpath.join(folder, folds.CONF))}")
            return False
        except OSError as e:
            QMessageBox.warning(self, "TCLinux", f"Не удалось записать {fs.uri(posixpath.join(folder, folds.CONF))}\n\n"
                                f"{e.strerror or e}")
            return False
        return True

    def _refold(self, a, **how):
        """Показать изменения: активная панель — как просили, соседняя — если там тот же каталог."""
        a.marked.clear()
        a.load(a.path, **how)
        o = self.other()
        if o.fs is a.fs and o.path == a.path and not isinstance(o, ConsolePanel):
            o.reload()

    def op_fold(self, group=None):
        """Свернуть выделенное: в новую группу или в group."""
        a = self.active
        if not a.can_fold():
            self.statusBar().showMessage("Сворачивать можно в обычной папке — на диске или на сервере", 5000)
            return
        names = [posixpath.basename(p) for p in a.selected_paths(inside=False)]
        names = [n for n in names if folds.good_item(n)]
        if not names:
            return
        name = group or folds.default_name(a.folds)
        if self.change_folds(a.fs, a.path, lambda g: folds.add(g, name, names)):
            self._refold(a, select=folds.MARK + name, fold="")
            self.statusBar().showMessage(f"Свёрнуто: {len(names)} — «{name}» (Shift+F6 — переименовать, F8 — развернуть)", 8000)

    def op_unfold_files(self):
        """Внутри группы: вернуть выделенное в общий список."""
        a = self.active
        names = [posixpath.basename(p) for p in a.selected_paths()]
        if a.fold and names and self.change_folds(a.fs, a.path, lambda g: folds.take(g, names)):
            self._refold(a, fold=a.fold)

    def _unfold_groups(self, a, names) -> bool:
        """F8 на группе: убрать её, файлы снова видны в каталоге. Сами файлы не трогаем."""
        n = sum(len(files) for g, files in a.folds if g in names)
        what = f"«{names[0]}»" if len(names) == 1 else f"групп: {len(names)}"
        if QMessageBox.question(self, "Развернуть", f"Развернуть {what}?\n\nФайлы ({n}) останутся на месте и снова "
                                "будут видны в папке.") != QMessageBox.Yes:
            return False
        first = next((files[0] for g, files in a.folds if g in names and files), None)
        if not self.change_folds(a.fs, a.path, lambda g: folds.drop(g, names)):
            return False
        keep = set(a.marked)
        self._refold(a, select=first, fold="")
        a.marked = {it.data(0, ROLE_PATH) for it in a._items()} & keep      # помеченные рядом файлы — остались
        for it in a._items():
            a._paint(it)
        a.update_status()
        return True

    def _rename_fold(self, a, old):
        new = self.ask_text("Переименование", f"Новое имя для свёрнутых «{old}»:", old)
        if not new or new == old:
            return
        new = new.strip()
        if not folds.good_name(new) or any(g == new for g, _ in a.folds):
            QMessageBox.warning(self, "TCLinux", f"Имя «{new}» уже есть у других свёрнутых файлов."
                                if any(g == new for g, _ in a.folds) else "Имя не годится: без «/» и не длиннее 200 знаков.")
            return
        if self.change_folds(a.fs, a.path, lambda g: folds.rename_group(g, old, new)):
            self._refold(a, select=folds.MARK + new, fold="")

    def folds_moved(self, fs, folder, moved):
        """Файлы каталога переименованы — в группах тоже. moved — {старое имя: новое}."""
        p = self.active
        if p.fs is fs and p.path == folder and any(folds.group_of(p.folds, n) for n in moved):
            self.change_folds(fs, folder, lambda g: folds.rename_items(g, moved))

    def into_fold(self, fs, folder, names):
        """Новые файлы появились в каталоге, у которого открыта группа, — туда их и положить, иначе их не видно."""
        p = next((p for p in (self.active, self.other()) if p.fs is fs and p.path == folder), None)
        if p is None or not p.fold:
            return
        group = p.fold
        self.change_folds(fs, folder, lambda g: folds.add(
            g, group, [n for n in names if fs.lexists(posixpath.join(folder, n))]))

    def folds_gone(self, fs, paths):
        """Файлы удалены или перенесены отсюда — из групп их тоже убрать (опустевшая группа исчезнет)."""
        for a in (self.active, self.other()):
            names = [posixpath.basename(p) for p in paths if posixpath.dirname(p) == a.path] if a.fs is fs else []
            if any(folds.group_of(a.folds, n) for n in names):
                self.change_folds(fs, a.path, lambda g: folds.take(
                    g, [n for n in names if not fs.lexists(posixpath.join(a.path, n))]))
                return

    # ---------- F5 / F6 / Shift+F6 ----------
    def op_transfer(self, move: bool, target: str | None = None):
        if scheme(self.active.fs) == "db" and not move:
            self.op_db_export()                # F5 из панели базы — выгрузка таблиц в CSV
            return
        out_of_arc = move and self.in_archive()
        if out_of_arc:
            if not self.archive_target(self.active.fs, self.active.path):
                return
        elif not self.files_only("Перемещение" if move else "Копирование", write=move):
            return
        src = self.active.selected_paths()
        if not src:
            return
        if target is None:
            verb = "Переместить" if move else "Копировать"
            target = self.ask_text("Перемещение" if move else "Копирование",
                                   f"{verb} {self.describe(src)} в:",
                                   self.other().uri().rstrip("/") + "/")
            if not target:
                return
        a = self.active
        try:
            dst_fs, pairs = fileops.resolve(src, target, a.path, a.fs)
        except fileops.OpError as e:
            QMessageBox.warning(self, "TCLinux", str(e))
            return
        if scheme(dst_fs) == "db":
            QMessageBox.warning(self, "TCLinux", "Копировать файлы в базу данных нельзя.")
            return
        if isinstance(dst_fs, ArchiveFS):
            if move and dst_fs is a.fs:            # внутри одного архива — просто другие имена
                self.change_archive((a.fs.outer_fs, a.fs.outer_path), "Перемещение в архиве", pairs[0][1],
                                    lambda ui, local, label: arcwrite.Renamer(ui, local, pairs, None, label))
                return
            if any(posixpath.basename(s.rstrip("/")) != posixpath.basename(d) for s, d in pairs):
                QMessageBox.warning(self, "TCLinux", "В архив — только в каталог, без переименования.")
                return
            t = self.archive_target(dst_fs, posixpath.dirname(pairs[0][1]))
            if t:
                errors = self.pack_into(a.fs, [s for s, _ in pairs], *t, move=move)
                if move:
                    self.folds_gone(a.fs, src)
                self.after_op(errors)
            return
        if getattr(dst_fs, "readonly", False):
            QMessageBox.warning(self, "TCLinux", "Только для чтения — класть сюда файлы нельзя.")
            return
        if out_of_arc:
            self.move_out(a.fs, dst_fs, pairs)
            return
        errors = self.bg("Перемещение" if move else "Копирование",
                         lambda ui: fileops.Transfer(ui, move, a.fs, dst_fs).run(pairs))
        where = posixpath.dirname(pairs[0][1])
        if move and dst_fs is a.fs and where == a.path:
            self.folds_moved(a.fs, a.path, {posixpath.basename(s): posixpath.basename(d) for s, d in pairs
                                            if not a.fs.lexists(s)})
        else:
            self.into_fold(dst_fs, where, [posixpath.basename(d) for _, d in pairs])
            if move:
                self.folds_gone(a.fs, src)
        self.after_op(errors)
        if len(pairs) == 1 and dst_fs is a.fs and posixpath.dirname(pairs[0][1]) == a.path:
            # переименовали на месте — курсор на новое имя
            self.active.load(self.active.path, select=os.path.basename(pairs[0][1]))

    def move_out(self, afs, dst_fs, pairs):
        """F6 из архива: скопировать наружу, затем разом убрать из архива то, что скопировалось."""
        if dst_fs.same(afs.outer_fs) and any(posixpath.normpath(d) == afs.outer_path for _, d in pairs):
            QMessageBox.warning(self, "TCLinux", "Файл из архива заменил бы сам этот архив — выбери другое имя.")
            return
        src = fileops.RemoveLater(afs)
        errors = self.bg("Перемещение", lambda ui: fileops.Transfer(ui, True, src, dst_fs).run(pairs))
        self.after_op(errors + self.drop_moved(afs, src.gone))

    def drop_moved(self, afs, paths):
        """Убрать из архива перемещённое. Не вышло — файлы останутся и там, и там: ничего не потеряно."""
        if not paths:
            return []
        return self.rewrite_archive(afs.outer_fs, afs.outer_path, "Удаление из архива",
                                    lambda ui, local, label: arcwrite.Deleter(ui, local, paths, label, exact=True))

    def op_rename(self):
        in_arc = self.in_archive()
        if not in_arc and not self.files_only("Переименование"):
            return
        t = self.archive_target(self.active.fs, self.active.path) if in_arc else None
        if in_arc and not t:
            return
        if self.active.current_fold():
            self._rename_fold(self.active, self.active.current_fold())
            return
        it = self.active.current_path()
        if not it or self.active.tree.currentItem().data(0, ROLE_SORT) == "..":
            return
        old = os.path.basename(it)
        new = self.ask_text("Переименование", f"Новое имя для «{old}»:", old)
        if in_arc:
            if new and new != old:
                dst = posixpath.normpath(posixpath.join(self.active.path, new))
                self.change_archive(t, "Переименование в архиве", dst,
                                    lambda ui, local, label: arcwrite.Renamer(ui, local, it, dst, label))
            return
        if new and new != old:
            self.active.marked.clear()          # переименовываем только файл под курсором
            self.op_transfer(move=True, target=new)

    # ---------- Ctrl+M: групповое переименование ----------
    def op_multirename(self):
        import renamer
        from rename_dialog import RenameDialog
        if not self.files_only("Групповое переименование"):
            return
        if scheme(self.active.fs) == "list":
            self.statusBar().showMessage("В списке файлов переименовывать нельзя — открой папку (Enter)", 6000)
            return
        a = self.active
        fs, folder = a.fs, a.path
        paths = a.selected_paths()
        last = getattr(self, "last_rename", None)
        can_undo = bool(last and last["fs"] is fs)           # откат — на той же ФС, где переименовали
        if not paths and not can_undo:
            return
        try:
            listing = {e.name: e for e in fs.listdir(folder)}
        except OSError as e:
            QMessageBox.warning(self, "TCLinux", f"Не удалось прочитать папку:\n{a.uri()}\n\n{e.strerror or e}")
            return
        items = []
        for p in paths:
            e = listing.get(posixpath.basename(p))
            items.append(renamer.Item(p, bool(e and e.is_dir and not e.is_link), e.mtime if e else 0))
        saved = dict(self.settings.get("multirename") or {})
        dlg = RenameDialog(self, items, set(listing), saved, can_undo, a.uri())
        if dlg.exec() != QDialog.Accepted:
            self.settings["multirename"] = dlg.saved()
            self.save_settings()
            return
        self.settings["multirename"] = dlg.saved()
        self.save_settings()
        if dlg.want_undo:
            n, err = self.bg("Откат переименования", lambda ui: renamer.undo(last["fs"], last["steps"]))
            if err:
                QMessageBox.warning(self, "Откат переименования", err)
            else:
                if "names" in last:
                    self.folds_moved(fs, *last["names"])
                self.last_rename = None
                self.statusBar().showMessage(f"Откатено: {n}", 6000)
            a.reload()
            self.other().reload()
            return

        def work(ui):
            ui.begin("Переименование", len(items))
            try:
                return renamer.apply(fs, items, lambda d, t: ui.progress("Переименование", d, t))
            finally:
                ui.end()
        n, err, undo_steps = self.bg("Переименование", work)
        if err:
            QMessageBox.warning(self, "Групповое переименование", err)
        else:
            self.last_rename = {"fs": fs, "steps": undo_steps}
            self.statusBar().showMessage(f"Переименовано: {n}. Передумал — Ctrl+M → «Откатить последнее»", 8000)
        # пометки и курсор — на те же файлы под новыми именами
        moved = {it.old: it.new for it in items if it.changed} if not err else {}
        if moved:
            names = {posixpath.basename(k): posixpath.basename(v) for k, v in moved.items()}
            self.folds_moved(fs, folder, names)
            self.last_rename["names"] = (folder, {v: k for k, v in names.items()})
        cur = a.current_path()
        a.marked = {moved.get(p, p) for p in paths} if len(paths) > 1 else set()
        a.load(folder, select=posixpath.basename(moved.get(cur, cur)) if cur else None, keep_marks=True)
        self.other().reload()

    # ---------- F7 ----------
    def op_mkdir(self):
        in_arc = self.in_archive()
        if not in_arc and not self.files_only("Создание каталога"):
            return
        t = self.archive_target(self.active.fs, self.active.path) if in_arc else None
        if in_arc and not t:
            return
        name = self.ask_text("Новый каталог", "Имя каталога (можно a/b/c):")
        if not name:
            return
        a = self.active
        path = posixpath.normpath(posixpath.join(a.path, name))
        if in_arc:
            self.change_archive(t, "Создание каталога в архиве", path,
                                lambda ui, local, label: arcwrite.DirMaker(ui, local, path, label))
            return
        try:
            a.fs.makedirs(path)
        except FileExistsError:
            QMessageBox.warning(self, "TCLinux", f"Уже существует:\n{a.uri(path)}")
            return
        except OSError as e:
            QMessageBox.warning(self, "TCLinux", f"Не удалось создать:\n{a.uri(path)}\n\n{e.strerror or e}")
            return
        first = posixpath.relpath(path, a.path).split("/")[0]
        self.into_fold(a.fs, a.path, [first])
        self.other().reload()
        self.active.load(self.active.path, select=first)

    # ---------- F8 / Shift+F8 / Del ----------
    def in_archive(self):
        """Активная панель — внутри архива (любого: можно ли его менять, скажет archive_target)."""
        return isinstance(self.active.fs, ArchiveFS) and scheme(self.active.fs) == "arc"

    def change_archive(self, target, title, path, make):
        """Переписать архив активной панели и поставить курсор на path (или на его каталог в текущем).
        -> True, если получилось."""
        a = self.active
        errors = self.rewrite_archive(target[0], target[1], title, make)
        self.after_op(errors)
        rel = posixpath.relpath(path, a.path)
        if not errors and not rel.startswith(".."):
            a.load(a.path, select=rel.split("/")[0])
        return not errors

    def delete_in_archive(self):
        """F8 в панели архива: пересобрать zip/tar без помеченного. Корзины здесь нет."""
        a = self.active
        src = a.selected_paths()
        if not src:
            return
        t = self.archive_target(a.fs, a.path)
        if not t:
            return
        arc_fs, arc, _ = t
        box = QMessageBox(QMessageBox.Question, "Удаление из архива",
                          f"Удалить БЕЗВОЗВРАТНО {self.describe(src)} из архива «{posixpath.basename(arc)}»?",
                          QMessageBox.Yes | QMessageBox.No, self)
        box.setDefaultButton(QMessageBox.No)
        if box.exec() != QMessageBox.Yes:
            return
        self.after_op(self.rewrite_archive(arc_fs, arc, "Удаление из архива",
                                           lambda ui, local, label: arcwrite.Deleter(ui, local, src, label)))

    def op_delete(self, permanent: bool = False):
        if self.in_archive():
            self.delete_in_archive()
            return
        if not self.files_only("Удаление"):
            return
        groups = self.active.selected_folds()
        src = self.active.selected_paths(inside=False)   # файлы внутри групп F8 на группе не удаляет
        if groups and not self._unfold_groups(self.active, groups):
            return
        if not src:
            return
        fs = self.active.fs
        use_trash = not permanent and fs.local and fileops.trash_available()
        if use_trash:
            q = f"Удалить в корзину {self.describe(src)}?"
        else:
            note = "" if permanent else (
                "Корзина недоступна (не найден gio).\n\n" if fs.local else "На сервере корзины нет.\n\n")
            q = f"{note}Удалить БЕЗВОЗВРАТНО {self.describe(src)}?"
        box = QMessageBox(QMessageBox.Question, "Удаление", q, QMessageBox.Yes | QMessageBox.No, self)
        box.setDefaultButton(QMessageBox.Yes if use_trash else QMessageBox.No)
        if box.exec() != QMessageBox.Yes:
            return

        if not use_trash:
            errors = self.bg("Удаление", lambda ui: fileops.Remover(ui, fs).run(src))
            self.folds_gone(fs, src)
            self.after_op(errors)
            return
        failed = self.bg("Удаление в корзину", lambda ui: fileops.trash(src))
        errors = []
        if failed:
            lst = "\n".join(f"{p}: {e}" for p, e in failed[:10])
            if QMessageBox.question(
                    self, "Удаление",
                    f"Не удалось переместить в корзину {len(failed)}:\n{lst}\n\nУдалить их безвозвратно?",
            ) == QMessageBox.Yes:
                left = [p for p, _ in failed]
                errors = self.bg("Удаление", lambda ui: fileops.Remover(ui, fs).run(left))
        self.folds_gone(fs, src)
        self.after_op(errors)

    def stub(self, key):
        QMessageBox.information(self, "TCLinux", f"{key}: пока не реализовано\n\n{self.active.current_path()}")


def main():
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)
    app.setDesktopFileName("tclinux")    # Wayland связывает окно с tclinux.desktop (иконка в доке)
    app.setWindowIcon(QIcon(os.path.join(os.path.dirname(os.path.abspath(__file__)), "tclinux.svg")))
    app.setQuitOnLastWindowClosed(False)   # иначе закрытие F3-окна при спрятанном главном завершит программу
    settings = Settings()
    # тема (светлая/тёмная/как в системе) и Alt → меню; до создания окон — чтобы сразу в нужных цветах
    theme.apply(app, settings.get("theme", "system"))
    menukeys.LayoutMnemonics.install(app)  # буквы в меню — в любой раскладке
    # пути из командной строки открываются вместо сохранённых вкладок этой стороны
    left = sys.argv[1] if len(sys.argv) > 1 else None
    right = sys.argv[2] if len(sys.argv) > 2 else None
    w = MainWindow(left, right, settings)
    try:                                   # Qt 6.5+: система сменила светлую/тёмную — следуем, если «как в системе»
        app.styleHints().colorSchemeChanged.connect(
            lambda _s: theme.current_mode() == "system" and w.retheme())
    except AttributeError:
        pass
    w.restore_window()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
