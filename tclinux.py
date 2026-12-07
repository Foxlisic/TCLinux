#!/usr/bin/env python3
"""TCLinux — минимальный мокап Total Commander под Linux (PySide6).

Что умеет сейчас:
  * две панели, активная подсвечивается;
  * навигация мышкой: двойной клик по папке / [..], клик по заголовку — сортировка;
  * клавиатура: Enter, Backspace (вверх), Tab (сменить панель), Insert/пробел (пометка);
  * файлы по двойному клику открываются через xdg-open;
  * строка пути, статус выделения, командная строка, кнопки F3..F8 (пока заглушки);
  * окно обычное — распахивается/сворачивается штатно.
"""
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from datetime import datetime

import fileops
from bg import run_bg
import bg
import posixpath
from vfs import FS, LOCAL, REGISTRY, LocationError
from bookmarks_dialog import BookmarksDialog
from icons import Icons
from settings import Settings, clean_bookmarks, clean_tabs, editor_command
from settings_dialog import SettingsDialog
from viewer import ViewerWindow

from PySide6.QtCore import QEvent, QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (QAction, QBrush, QColor, QFont, QFontDatabase, QFontMetrics, QIcon, QKeySequence,
                           QPainter, QPalette)
from PySide6.QtWidgets import (
    QApplication, QDialog, QFrame, QMenu, QSystemTrayIcon, QStackedWidget, QTabBar, QHBoxLayout, QHeaderView, QInputDialog, QLabel,
    QLineEdit, QMainWindow, QMessageBox, QSplitterHandle, QPushButton, QSplitter, QStyle, QToolBar,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget, QAbstractItemView, QStyledItemDelegate,
)

# Цвета в духе классического TC
BG = QColor("#FFFFFF")
FG_FILE = QColor("#000000")
FG_DIR = QColor("#000000")
FG_MARKED = QColor("#E00000")
FG_HIDDEN = QColor("#8A8A8A")     # .dotfiles — серым
ACTIVE_HDR = "#0A246A"     # синий заголовок активной панели
CURSOR_ACTIVE = QColor("#0A246A")     # синий курсор — только в активной панели
CURSOR_INACTIVE = QColor("#DCDCDC")   # в неактивной — светло-серый, чтобы видеть, где стоял
MARKED_ON_CURSOR = QColor("#FFD24A")  # помеченный файл под синим курсором — жёлтым, красный там не читается
INACTIVE_HDR = "#808080"
REMOTE_ACTIVE_HDR = "#1E6B3A"     # заголовок панели на сервере — зелёный, а не синий
REMOTE_INACTIVE_HDR = "#7A9A84"
REMOTE_TAB_BG = QColor(150, 220, 160, 90)   # бледно-зелёная подложка вкладки с SSH

COL_NAME, COL_EXT, COL_SIZE, COL_DATE, COL_ATTR = range(5)
ROLE_PATH = Qt.UserRole
ROLE_ISDIR = Qt.UserRole + 1
ROLE_SORT = Qt.UserRole + 2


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
        if fg is not None and QBrush(fg).color() == FG_MARKED:
            opt.palette.setColor(QPalette.HighlightedText,
                                 MARKED_ON_CURSOR if self.panel.is_active else FG_MARKED)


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

        self.header = QLabel()
        self.header.setContentsMargins(4, 2, 4, 2)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(5)
        self.tree.setHeaderLabels(["Имя", "Тип", "Размер", "Дата", "Атрибуты"])
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(False)
        self.tree.setSelectionMode(QAbstractItemView.SingleSelection)
        self.tree.setSortingEnabled(True)
        self.tree.sortByColumn(COL_NAME, Qt.AscendingOrder)
        self._apply_font(font)
        h = self.tree.header()
        h.setStretchLastSection(False)
        h.setSectionResizeMode(COL_NAME, QHeaderView.Stretch)
        for c in (COL_EXT, COL_SIZE, COL_DATE, COL_ATTR):
            h.setSectionResizeMode(c, QHeaderView.ResizeToContents)

        self.is_active = False
        self.tree.setItemDelegate(CursorDelegate(self))
        self.tree.itemDoubleClicked.connect(lambda it, _c: self.enter(it))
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
             fs: FS | None = None):
        """Открыть каталог. fs — сменить файловую систему (например, с сервера домой)."""
        fs = fs or self.fs
        path = posixpath.normpath(path)
        try:
            if fs.local:
                entries = fs.listdir(path)        # локально — мгновенно, без потока
            else:                                 # сервер — в фоне; «Отмена» просто перестаёт ждать
                entries = run_bg(self.window(), f"Чтение {fs.uri(path)}",
                                 lambda ui: fs.listdir(path), delay=0.3, abandon=True)
        except fileops.Cancelled:
            return
        except OSError as e:
            QMessageBox.warning(self, "TCLinux", f"Не могу открыть:\n{fs.uri(path)}\n\n{e.strerror or e}")
            return
        old_marks = self.marked if keep_marks and path == self.path and fs is self.fs else set()
        self.fs, self.path = fs, path
        self.marked = set()
        self.tree.setSortingEnabled(False)
        self.tree.clear()

        if path != "/":
            up = FileItem(["[..]", "", "<DIR>", "", ""])
            up.setIcon(COL_NAME, self.icon_up)
            up.setData(0, ROLE_PATH, posixpath.dirname(path))
            up.setData(0, ROLE_ISDIR, True)
            for c in range(5):
                up.setData(c, ROLE_SORT, "..")
            self.tree.addTopLevelItem(up)

        for e in entries:
            if e.name.startswith(".") and not self.show_hidden:
                continue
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
            it.setData(COL_NAME, ROLE_SORT, name.lower())
            it.setData(COL_EXT, ROLE_SORT, ext.lower())
            it.setData(COL_SIZE, ROLE_SORT, size_key)
            it.setData(COL_DATE, ROLE_SORT, e.mtime)
            it.setData(COL_ATTR, ROLE_SORT, attr_string(e.mode))
            it.setTextAlignment(COL_SIZE, Qt.AlignRight | Qt.AlignVCenter)
            if is_dir:
                f = QFont(self.tree.font())
                f.setBold(True)
                it.setFont(COL_NAME, f)
            if e.path in old_marks:
                self.marked.add(e.path)
            self._paint(it)
            self.tree.addTopLevelItem(it)

        self.tree.setSortingEnabled(True)
        self._select_name(select, row)
        self.header.setText(self.uri())
        self._update_header()                 # могли перейти с диска на сервер и обратно
        self.update_status()
        self.path_changed.emit(self.uri())

    def reload(self):
        """Перечитать каталог, сохранив курсор (по имени, а если файл исчез — по номеру строки)."""
        it = self.tree.currentItem()
        row = self.tree.indexOfTopLevelItem(it) if it else 0
        name = None
        if it and it.data(0, ROLE_SORT) != "..":
            name = posixpath.basename(it.data(0, ROLE_PATH))
        path = self.fs.existing_dir(self.path)   # каталог удалили/переместили — поднимаемся
        self.load(path, select=name, row=row, keep_marks=True)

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

    def selected_paths(self) -> list[str]:
        """Помеченные (в порядке на экране), а если пометок нет — файл под курсором."""
        res = []
        for i in range(self.tree.topLevelItemCount()):
            it = self.tree.topLevelItem(i)
            if it.data(0, ROLE_PATH) in self.marked:
                res.append(it.data(0, ROLE_PATH))
        if res:
            return res
        it = self.tree.currentItem()
        if it and it.data(0, ROLE_SORT) != "..":
            return [it.data(0, ROLE_PATH)]
        return []

    # ---------- действия ----------
    def enter(self, item=None):
        item = item or self.tree.currentItem()
        if not item:
            return
        p = item.data(0, ROLE_PATH)
        if item.data(0, ROLE_SORT) == "..":
            self.go_up()
        elif item.data(0, ROLE_ISDIR):
            self.load(p)
        elif not self.fs.local:
            self.window().open_remote(self.fs, p, editor=False)
        else:
            try:
                subprocess.Popen(["xdg-open", p], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except FileNotFoundError:
                QMessageBox.information(self, "TCLinux", "xdg-open не найден")

    def go_up(self):
        if self.path != "/":
            old = posixpath.basename(self.path)
            self.load(posixpath.dirname(self.path), select=old)

    def toggle_mark(self):
        it = self.tree.currentItem()
        if not it or it.data(0, ROLE_SORT) == "..":
            return
        p = it.data(0, ROLE_PATH)
        if p in self.marked:
            self.marked.discard(p)
        else:
            self.marked.add(p)
        self._paint(it)
        below = self.tree.itemBelow(it)
        if below:
            self.tree.setCurrentItem(below)
        self.update_status()

    def _apply_font(self, font: QFont):
        self.tree.setFont(font)
        h = QFontMetrics(font).height()
        self.tree.setIconSize(QSize(h, h))    # иконки растут вместе со шрифтом

    def set_font(self, font: QFont):
        self._apply_font(font)
        self.reload()                      # пересоздать строки: у папок свой жирный шрифт

    def _paint(self, it):
        p = it.data(0, ROLE_PATH)
        if p in self.marked:
            color = FG_MARKED
        elif os.path.basename(p).startswith("."):
            color = FG_HIDDEN
        else:
            color = FG_FILE
        for c in range(5):
            it.setForeground(c, QBrush(color))

    def update_status(self):
        files = dirs = total = msize = mfiles = mdirs = 0
        for i in range(self.tree.topLevelItemCount()):
            it = self.tree.topLevelItem(i)
            if it.data(0, ROLE_SORT) == "..":
                continue
            p = it.data(0, ROLE_PATH)
            if it.data(0, ROLE_ISDIR):
                dirs += 1
                mdirs += p in self.marked
            else:
                files += 1
                sz = it.data(COL_SIZE, ROLE_SORT)
                total += sz
                if p in self.marked:
                    mfiles += 1
                    msize += sz
        self.status.setText(
            f"{msize // 1024:,} K из {total // 1024:,} K, файлов: {mfiles} из {files}, "
            f"папок: {mdirs} из {dirs}".replace(",", " ")
        )

    def current_path(self) -> str | None:
        it = self.tree.currentItem()
        return it.data(0, ROLE_PATH) if it else None

    # ---------- активность ----------
    def _update_header(self):
        if self.fs.local:
            color = ACTIVE_HDR if self.is_active else INACTIVE_HDR
        else:
            color = REMOTE_ACTIVE_HDR if self.is_active else REMOTE_INACTIVE_HDR
        self.header.setStyleSheet(f"background:{color}; color:white; font-weight:bold;")

    def set_active(self, active: bool):
        self.is_active = active
        self._update_header()
        # Цвет курсора задаём для обеих групп палитры: Active (фокус в панели) и Inactive
        # (фокус ушёл, например, в командную строку) — активная панель остаётся синей в любом случае.
        pal = self.tree.palette()
        hl = CURSOR_ACTIVE if active else CURSOR_INACTIVE
        txt = QColor("white") if active else QColor("black")
        for group in (QPalette.Active, QPalette.Inactive):
            pal.setColor(group, QPalette.Highlight, hl)
            pal.setColor(group, QPalette.HighlightedText, txt)
        for group in (QPalette.Active, QPalette.Inactive, QPalette.Disabled):
            pal.setColor(group, QPalette.Base, QColor("white"))      # белый фон, как в TC, а не серый темы
            pal.setColor(group, QPalette.AlternateBase, QColor("white"))
            pal.setColor(group, QPalette.Text, QColor("black"))
        self.tree.setPalette(pal)
        self.tree.viewport().update()

    def eventFilter(self, obj, ev):
        t = ev.type()
        if t in (QEvent.FocusIn, QEvent.MouseButtonPress):
            self.activated.emit(self)
        if obj is self.tree and t == QEvent.KeyPress:
            k = ev.key()
            ctrl = bool(ev.modifiers() & Qt.ControlModifier)
            if k == Qt.Key_Tab and ctrl:         # следующая вкладка
                self.side.step(1)
                return True
            if k == Qt.Key_Backtab and ctrl:     # Ctrl+Shift+Tab — предыдущая
                self.side.step(-1)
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
            if k in (Qt.Key_Return, Qt.Key_Enter):
                self.enter()
                return True
            if k == Qt.Key_Backspace:
                self.go_up()
                return True
            if k in (Qt.Key_Insert, Qt.Key_Space):
                self.toggle_mark()
                return True
            if k == Qt.Key_Delete:
                self.window().op_delete(permanent=bool(ev.modifiers() & Qt.ShiftModifier))
                return True
        return super().eventFilter(obj, ev)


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
            if panel is not None and not panel.fs.local:
                p.fillRect(self.tabRect(i).adjusted(1, 2, -1, 0), REMOTE_TAB_BG)
        p.end()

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
    def add_tab(self, location, name="", index=None, activate=True, fs=None):
        """location — адрес (путь или sftp://…); fs задан — location уже путь внутри fs."""
        m = self.main
        if fs is None:
            got = m.resolve(location, quiet_fail=True)
            fs, location = got if got else (LOCAL, os.path.expanduser("~"))   # сервер недоступен — домой
        p = FilePanel(fs.existing_dir(location), m.panel_font(), m.icons, m.settings["show_hidden"], fs)
        p.tab_name, p.side = name, self
        p.activated.connect(m.set_active)
        p.path_changed.connect(lambda _path, p=p: self._on_path(p))
        self.stack.addWidget(p)
        i = self.bar.insertTab(self.bar.count() if index is None else index, "")
        self.bar.setTabData(i, p)
        self._label(p)
        if activate or self.bar.count() == 1:
            self.bar.setCurrentIndex(i)
            if self.stack.currentWidget() is not p:   # первая вкладка: сигнал пришёл до setTabData
                self._on_current(i)
        self.bar.setVisible(self.bar.count() > 1)       # как в TC: одна вкладка — полосы нет
        return p

    def close_tab(self, i):
        if self.bar.count() <= 1 or i < 0:
            return
        p = self.bar.tabData(i)
        self.bar.removeTab(i)                           # сам переключит на соседнюю
        self.stack.removeWidget(p)
        p.deleteLater()
        self.bar.setVisible(self.bar.count() > 1)

    def close_others(self, i):
        keep = self.bar.tabData(i)
        for j in reversed(range(self.bar.count())):
            if self.bar.tabData(j) is not keep:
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
        return [{"path": p.uri(), "name": p.tab_name} for p in self.panels()], self.bar.currentIndex()

    # ---------- внутреннее ----------
    def _label(self, p):
        i = self.index_of(p)
        self.bar.setTabText(i, (p.tab_name or posixpath.basename(p.path) or "/").replace("&", "&&"))
        self.bar.setTabToolTip(i, p.uri())
        self.bar.setTabIcon(i, QIcon() if p.fs.local else self.main.remote_icon())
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
        if i < 0:
            return
        menu = QMenu(self)
        menu.addAction("Переименовать…", lambda: self.rename_tab(i))
        menu.addSeparator()
        menu.addAction("Закрыть", lambda: self.close_tab(i)).setEnabled(self.bar.count() > 1)
        menu.addAction("Закрыть остальные", lambda: self.close_others(i)).setEnabled(self.bar.count() > 1)
        menu.exec(self.bar.mapToGlobal(pos))

    def eventFilter(self, obj, ev):
        # средняя кнопка мыши закрывает вкладку, как в браузере
        if obj is self.bar and ev.type() == QEvent.MouseButtonRelease and ev.button() == Qt.MiddleButton:
            self.close_tab(self.bar.tabAt(ev.position().toPoint()))
            return True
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


class MainWindow(QMainWindow):
    def __init__(self, left: str | None, right: str | None, settings: Settings):
        super().__init__()
        self.settings = settings
        self.tray, self.tray_was_max = None, False   # до любых событий окна (changeEvent)
        self.icons = Icons(settings["icons"])
        self.setWindowTitle("TCLinux")

        self._build_menu()
        self._build_toolbar()

        self.active = None
        self.a_hidden.blockSignals(True)   # панели загрузятся сразу с нужным режимом
        self.a_hidden.setChecked(settings["show_hidden"])
        self.a_hidden.blockSignals(False)

        self.lside, self.rside = PanelSide(self), PanelSide(self)
        tabs = settings["tabs"]
        for side, key, cli, default in ((self.lside, "left", left, "~"), (self.rside, "right", right, "/")):
            cli = cli and (cli if "://" in cli else os.path.abspath(os.path.expanduser(cli)))
            saved = [{"path": cli, "name": ""}] if cli else clean_tabs(tabs.get(key))
            for t in saved or [{"path": default, "name": ""}]:
                side.add_tab(t["path"], t["name"], activate=False)
            cur = tabs.get(f"{key}_current", 0) if not cli else 0
            side.bar.setCurrentIndex(min(max(cur, 0), side.bar.count() - 1))

        self.split = split = PanelSplitter(Qt.Horizontal)
        split.addWidget(self.lside)
        split.addWidget(self.rside)
        r = min(max(settings["splitter"], 0.1), 0.9)
        split.setSizes([round(r * 10000), round((1 - r) * 10000)])   # Qt разложит пропорционально
        split.setChildrenCollapsible(False)

        # командная строка
        self.cmd_label = QLabel()
        self.cmd = QLineEdit()
        self.cmd.returnPressed.connect(self.run_command)
        cmd_row = QHBoxLayout()
        cmd_row.addWidget(self.cmd_label)
        cmd_row.addWidget(self.cmd, 1)

        # кнопки F3..F8
        fkeys = QHBoxLayout()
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
        self._shortcut("Shift+F8", lambda: self.op_delete(permanent=True))
        self._shortcut("Ctrl+W", lambda: self.active.side.close_tab(self.active.side.bar.currentIndex()))
        self._shortcut("Ctrl+U", self.op_swap)
        # Ctrl+R — как в TC: перечитать активную панель (на сервере — в фоне, курсор и пометки сохраняются)
        self._shortcut("Ctrl+R", lambda: self.active.reload())

        central = QWidget()
        lay = QVBoxLayout(central)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(2)
        lay.addWidget(split, 1)
        lay.addLayout(cmd_row)
        lay.addLayout(fkeys)
        self.setCentralWidget(central)


        self.set_active(self.lside.current())
        self.active.tree.setFocus()
        self._setup_tray()
        # удалённые файлы, открытые в редакторе: (prefix, путь) -> сведения
        self.tmpdir, self.watches = None, {}
        self.watch_timer = QTimer(self)
        self.watch_timer.timeout.connect(self.check_watches)
        self.watch_timer.start(1500)

    def _build_menu(self):
        mb = self.menuBar()
        for name in ["Файлы", "Выделение", "Команды"]:
            mb.addMenu(name)
        m = mb.addMenu("Сеть")
        a = m.addAction("Подключиться по SFTP…", self.op_connect)
        a.setShortcut(QKeySequence("Ctrl+F"))
        a = m.addAction("Отключиться", self.op_disconnect)
        a.setShortcut(QKeySequence("Ctrl+Shift+F"))
        mb.addMenu("Вид")
        m = mb.addMenu("Конфигурация")
        m.addAction("Настройки…", self.op_settings)
        mb.addMenu("Запуск")
        m = mb.addMenu("Справка")
        m.addAction("О программе", lambda: QMessageBox.about(self, "TCLinux", "TCLinux — мокап, v0.1"))

    def _build_toolbar(self):
        tb = QToolBar()
        tb.setMovable(False)
        st = self.style()
        tb.addAction(st.standardIcon(QStyle.SP_BrowserReload), "Обновить", self.refresh).setToolTip(
            "Перечитать обе панели (активную — Ctrl+R)")
        tb.addAction(st.standardIcon(QStyle.SP_FileDialogToParent), "Вверх", lambda: self.active.go_up())
        tb.addAction(st.standardIcon(QStyle.SP_DirHomeIcon), "Домой",
                     lambda: self.active.load(os.path.expanduser("~"), fs=LOCAL))
        tb.addAction(st.standardIcon(QStyle.SP_DriveHDIcon), "Корень", lambda: self.active.load("/"))
        tb.addSeparator()
        self.a_hidden = QAction("Скрытые .файлы", self, checkable=True)
        self.a_hidden.setShortcut(QKeySequence("Ctrl+H"))
        self.a_hidden.setToolTip("Показать/скрыть .файлы (Ctrl+H, Ctrl+Enter)")
        self.a_hidden.toggled.connect(self.set_hidden)
        tb.addAction(self.a_hidden)
        tb.addSeparator()
        a = tb.addAction("Новая вкладка", self.op_new_tab)
        a.setShortcut(QKeySequence("Ctrl+T"))
        a.setToolTip("Новая вкладка (Ctrl+T). Закрыть — Ctrl+W или средней кнопкой, "
                     "переключать — Ctrl+Tab, переименовать — двойной клик")
        a = tb.addAction("★ Закладки", self.op_bookmarks)
        a.setShortcut(QKeySequence("Ctrl+D"))
        a.setToolTip("Закладки (Ctrl+D)")
        self.addToolBar(tb)

    # ---------- логика ----------
    def set_active(self, panel):
        if panel is self.active:
            return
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
            self.cmd_label.setText(self.active.uri() + ">")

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
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            if self.isVisible() and not self.isMinimized():
                self.hide_to_tray()
            else:
                self.show_from_tray()

    def hide_to_tray(self):
        self.tray_was_max = self.isMaximized()
        self.hide()

    def show_from_tray(self):
        if self.tray_was_max:
            self.showMaximized()
        else:
            self.showNormal()
        self.raise_()
        self.activateWindow()

    def changeEvent(self, e):
        # «Свернуть» → вместо панели задач уходим в трей
        if e.type() == QEvent.WindowStateChange and self.isMinimized() and self.tray_enabled():
            self.tray_was_max = bool(e.oldState() & Qt.WindowMaximized)
            QTimer.singleShot(0, self.hide)   # прятать прямо внутри события смены состояния нельзя
        super().changeEvent(e)

    def closeEvent(self, e):
        if not self.finish_remote_edits():
            e.ignore()
            return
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
        if self.tray:
            self.tray.hide()
        super().closeEvent(e)
        QApplication.quit()                # окно могло быть спрятано в трее — выходим явно

    # ---------- F4 ----------
    def op_edit(self):
        it = self.active.tree.currentItem()
        if it and not it.data(0, ROLE_ISDIR):
            self.open_in_editor(self.active.fs, it.data(0, ROLE_PATH))

    def op_new_file(self):
        """Shift+F4: спросить имя, создать пустой файл (если его ещё нет) и открыть в редакторе."""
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
        self.other().reload()
        self.active.load(self.active.path, select=first)
        self.open_in_editor(a.fs, path)

    def open_in_editor(self, fs, path):
        if not fs.local:
            self.open_remote(fs, path, editor=True)
            return
        try:
            cmd = editor_command(self.settings, path)
            subprocess.Popen(cmd, cwd=os.path.dirname(path), start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, ValueError) as e:
            QMessageBox.warning(self, "TCLinux",
                                f"Не удалось запустить редактор:\n{getattr(e, 'strerror', None) or e}\n\n"
                                "Проверь Конфигурация → Настройки.")

    # ---------- F3 ----------
    def op_view(self):
        it = self.active.tree.currentItem()
        if not it or it.data(0, ROLE_ISDIR):
            return
        path, title = it.data(0, ROLE_PATH), None
        fs = self.active.fs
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

    def remote_icon(self):
        if not hasattr(self, "_remote_icon"):
            self._remote_icon = next((QIcon.fromTheme(n) for n in ("network-server", "network-wired", "folder-remote")
                                      if QIcon.hasThemeIcon(n)), self.style().standardIcon(QStyle.SP_DriveNetIcon))
        return self._remote_icon

    def op_open_in_tab(self, other_side=False):
        """Ctrl+Up — каталог под курсором в новой вкладке (на файле — текущий каталог).
        Ctrl+Shift+Up — то же, но в соседней панели."""
        it = self.active.tree.currentItem()
        path = it.data(0, ROLE_PATH) if it and it.data(0, ROLE_ISDIR) else self.active.path
        side = (self.rside if self.active.side is self.lside else self.lside) if other_side else self.active.side
        side.add_tab(path, "", index=side.bar.currentIndex() + 1, activate=True, fs=self.active.fs)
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
            return w["local"]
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
        return local

    def open_remote(self, fs, remote, editor: bool):
        """F4 (editor=True) или двойной клик: скачать, открыть, а сохранения — заливать обратно."""
        local = self.fetch_remote(fs, remote, watch=True)
        if not local:
            return
        if editor:
            self.open_in_editor(LOCAL, local)
        else:
            subprocess.Popen(["xdg-open", local], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        self.statusBar().showMessage(
            f"{fs.uri(remote)} открыт из временной копии — сохранения будут загружены на сервер", 6000)

    def check_watches(self, force=False):
        """Раз в 1,5 с: изменилась ли временная копия. Заливаем, только когда mtime
        не меняется два опроса подряд — чтобы не схватить файл, который редактор ещё пишет."""
        if bg.busy:
            return
        for w in list(self.watches.values()):
            try:
                m = os.stat(w["local"]).st_mtime_ns
            except OSError:
                continue
            if m == w["lmtime"]:
                continue
            if not force and w["pending"] != m:
                w["pending"] = m
                continue
            w["lmtime"], w["pending"] = m, None
            self.upload_watch(w)

    def upload_watch(self, w):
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
        names = "\n".join(sorted(w["fs"].uri(w["remote"]) for w in self.watches.values())[:10])
        if QMessageBox.question(
                self, "Открытые файлы с сервера",
                f"Эти файлы открыты из временных копий:\n{names}\n\n"
                "Всё сохранённое уже загружено. После выхода новые правки на сервер не попадут. Выйти?"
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

    def op_disconnect(self):
        fs = self.active.fs
        if fs.local:
            return
        home = os.path.expanduser("~")
        for p in self.all_panels():        # все вкладки на этом сервере — домой
            if p.fs is fs:
                p.load(home, fs=LOCAL)
        self.check_watches(force=True)       # успеть залить последние правки
        gone = [k for k, w in self.watches.items() if w["fs"] is fs]
        for k in gone:
            del self.watches[k]
        REGISTRY.remove(fs)
        fs.close()
        msg = f"Отключено: {fs.alias}"
        if gone:
            msg += f" — правки в {len(gone)} открытых файл(ах) больше не будут загружаться на сервер"
        self.statusBar().showMessage(msg, 8000)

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

    def after_op(self, errors):
        self.active.marked.clear()          # как в TC: обработанное разотмечается
        self.refresh()
        if errors:
            more = f"\n… и ещё {len(errors) - 20}" if len(errors) > 20 else ""
            QMessageBox.warning(self, "TCLinux", "\n".join(errors[:20]) + more)

    @staticmethod
    def describe(paths):
        return f"«{os.path.basename(paths[0])}»" if len(paths) == 1 else f"{len(paths)} объект(ов)"

    # ---------- F5 / F6 / Shift+F6 ----------
    def op_transfer(self, move: bool, target: str | None = None):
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
        errors = self.bg("Перемещение" if move else "Копирование",
                         lambda ui: fileops.Transfer(ui, move, a.fs, dst_fs).run(pairs))
        self.after_op(errors)
        if len(pairs) == 1 and dst_fs is a.fs and posixpath.dirname(pairs[0][1]) == a.path:
            # переименовали на месте — курсор на новое имя
            self.active.load(self.active.path, select=os.path.basename(pairs[0][1]))

    def op_rename(self):
        it = self.active.current_path()
        if not it or it == posixpath.dirname(self.active.path):   # [..]
            return
        old = os.path.basename(it)
        new = self.ask_text("Переименование", f"Новое имя для «{old}»:", old)
        if new and new != old:
            self.active.marked.clear()          # переименовываем только файл под курсором
            self.op_transfer(move=True, target=new)

    # ---------- F7 ----------
    def op_mkdir(self):
        name = self.ask_text("Новый каталог", "Имя каталога (можно a/b/c):")
        if not name:
            return
        a = self.active
        path = posixpath.normpath(posixpath.join(a.path, name))
        try:
            a.fs.makedirs(path)
        except FileExistsError:
            QMessageBox.warning(self, "TCLinux", f"Уже существует:\n{a.uri(path)}")
            return
        except OSError as e:
            QMessageBox.warning(self, "TCLinux", f"Не удалось создать:\n{a.uri(path)}\n\n{e.strerror or e}")
            return
        first = posixpath.relpath(path, a.path).split("/")[0]
        self.other().reload()
        self.active.load(self.active.path, select=first)

    # ---------- F8 / Shift+F8 / Del ----------
    def op_delete(self, permanent: bool = False):
        src = self.active.selected_paths()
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
            self.after_op(self.bg("Удаление", lambda ui: fileops.Remover(ui, fs).run(src)))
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
        self.after_op(errors)

    def run_command(self):
        cmd = self.cmd.text().strip()
        if not cmd:
            return
        if cmd == "cd" or cmd.startswith("cd "):
            self.go_to(cmd[3:].strip() or "~")
        elif not self.active.fs.local:
            QMessageBox.information(self, "TCLinux", "Команды запускаются локально — перейди в локальную панель.")
            return
        else:
            subprocess.Popen(cmd, shell=True, cwd=self.active.path)
        self.cmd.clear()
        self.active.tree.setFocus()

    def stub(self, key):
        QMessageBox.information(self, "TCLinux", f"{key}: пока не реализовано\n\n{self.active.current_path()}")


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("TCLinux")
    app.setDesktopFileName("tclinux")    # Wayland связывает окно с tclinux.desktop (иконка в доке)
    app.setWindowIcon(QIcon(os.path.join(os.path.dirname(os.path.abspath(__file__)), "tclinux.svg")))
    app.setQuitOnLastWindowClosed(False)   # иначе закрытие F3-окна при спрятанном главном завершит программу
    # пути из командной строки открываются вместо сохранённых вкладок этой стороны
    left = sys.argv[1] if len(sys.argv) > 1 else None
    right = sys.argv[2] if len(sys.argv) > 2 else None
    w = MainWindow(left, right, Settings())
    w.restore_window()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
