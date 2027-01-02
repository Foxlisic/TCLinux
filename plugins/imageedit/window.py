"""Окно редактора: кнопки, буфер обмена, чтение и сохранение файла."""
import os

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QRect, QSaveFile, Qt, Signal
from PySide6.QtGui import (QAction, QActionGroup, QColor, QIcon, QImage, QImageReader, QImageWriter, QKeySequence,
                           QPainter, QPixmap)
from PySide6.QtWidgets import (QApplication, QColorDialog, QComboBox, QFileDialog, QLabel, QMainWindow, QMenu,
                               QMessageBox, QToolButton)

from . import exif
from .canvas import Canvas

ALLOC_MB = 1024                              # как в просмотре F3: больше — не картинка, а бомба
QUALITY = {"jpeg": 95, "webp": 95}
COLORS = (("Красный", "#E53935"), ("Оранжевый", "#FB8C00"), ("Жёлтый", "#FDD835"), ("Зелёный", "#43A047"),
          ("Синий", "#1E88E5"), ("Чёрный", "#000000"), ("Белый", "#FFFFFF"))
WIDTHS = (("Тонкая", 1.0), ("Средняя", 2.0), ("Толстая", 3.5))
BY_SUFFIX = {"jpg": "jpeg", "jpeg": "jpeg", "jfif": "jpeg", "tif": "tiff", "tiff": "tiff",
             "png": "png", "webp": "webp", "bmp": "bmp"}


class Unreadable(Exception):
    pass


def suffix_format(path):
    return BY_SUFFIX.get(os.path.splitext(path)[1].lower().lstrip("."), "")


def read_image(path):
    """-> (картинка, формат, кадров). Формат — по содержимому: PNG с именем .jpg останется PNG."""
    QImageReader.setAllocationLimit(ALLOC_MB)
    r = QImageReader(path)
    r.setDecideFormatFromContent(True)
    r.setAutoTransform(True)                 # снимок с телефона — как его видно, а не как лежит в файле
    fmt, frames = bytes(r.format()).decode().lower(), r.imageCount()
    img = r.read()
    if img.isNull():
        raise Unreadable(r.errorString() or "неизвестный формат")
    return img, {"jpg": "jpeg", "tif": "tiff"}.get(fmt, fmt), frames


def encode(img, fmt, meta=None) -> bytes:
    """Картинка -> содержимое файла; meta — EXIF исходного JPEG."""
    if fmt in ("jpeg", "bmp") and img.hasAlphaChannel():       # прозрачности там нет: без этого она станет чёрной
        flat = QImage(img.size(), QImage.Format_RGB32)
        flat.setColorSpace(img.colorSpace())
        flat.fill(Qt.white)
        p = QPainter(flat)
        p.drawImage(QRect(0, 0, img.width(), img.height()), img)
        p.end()
        img = flat
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.WriteOnly)
    w = QImageWriter(buf, fmt.encode())
    if fmt in QUALITY:
        w.setQuality(QUALITY[fmt])
    if fmt == "jpeg":
        w.setOptimizedWrite(True)
    if fmt == "tiff":
        w.setCompression(1)                  # LZW, без потерь
    if not w.write(img):
        raise OSError(w.errorString())
    buf.close()
    data = bytes(data)
    if fmt == "jpeg" and meta:
        block = exif.clean(meta, img.width(), img.height())
        if block:
            data = exif.put(data, block)
    return data


def write_file(path, data):
    """Через временный файл рядом: сбой посреди записи не испортит снимок. Права и ссылка сохраняются."""
    f = QSaveFile(path)
    f.setDirectWriteFallback(True)           # каталог только для чтения, а сам файл — нет
    if not f.open(QIODevice.WriteOnly) or f.write(data) != len(data) or not f.commit():
        raise OSError(f.errorString())


def stamp(path):
    try:
        st = os.stat(path)
        return st.st_mtime_ns, st.st_size
    except OSError:
        return None


class EditorWindow(QMainWindow):
    closed = Signal()

    def __init__(self, ctx, path):
        super().__init__()
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.ctx, self.path = ctx, path
        self.folder = ctx.path if ctx.is_local else os.path.expanduser("~")      # для «Сохранить как»
        self.meta, self.only_copy = None, ""
        self.stamp = stamp(path)
        if self.stamp and self.stamp[1] == 0:                # Shift+F4: новый пустой файл
            img, self.fmt = QImage(), suffix_format(path)
        else:
            img, self.fmt, frames = read_image(path)
            if frames > 1:
                self.only_copy = "В файле несколько кадров или страниц, а открыт только первый."
            if self.fmt == "jpeg":
                with open(path, "rb") as f:
                    self.meta = exif.take(f.read(4 << 20))
        if self.fmt not in BY_SUFFIX.values():
            self.only_copy = self.only_copy or f"Записывать {(self.fmt or 'этот формат').upper()} редактор не умеет."
        self.canvas = c = Canvas(img)
        self.saved = c.state
        self.setCentralWidget(c)
        c.color = QColor(str(ctx.get("color", COLORS[0][1])))
        if not c.color.isValid():
            c.color = QColor(COLORS[0][1])
        self.info = QLabel()
        self.statusBar().addPermanentWidget(self.info)
        self._toolbar()
        c.changed.connect(self.sync)
        size = ctx.get("size", [1000, 700])
        try:
            self.resize(max(400, int(size[0])), max(300, int(size[1])))
        except (TypeError, ValueError, IndexError):
            self.resize(1000, 700)
        self.sync()
        c.setFocus()

    # ---------- кнопки ----------
    def _act(self, text, fn, keys, tip, bar=None):
        a = QAction(text, self)
        a.setShortcuts([QKeySequence(k) for k in keys])
        a.setToolTip(f"{tip} ({' / '.join(keys)})")
        a.triggered.connect(lambda _=False: fn())
        (bar or self).addAction(a)
        return a

    def _toolbar(self):
        b, c = self.addToolBar("Инструменты"), self.canvas
        b.setMovable(False)
        b.setContextMenuPolicy(Qt.PreventContextMenu)
        self.a_save = self._act("Сохранить", self.save, ["Ctrl+S"], "Записать в тот же файл", b)
        self._act("Сохранить как…", self.save_as, ["Ctrl+Shift+S"], "Записать в другой файл", b)
        b.addSeparator()
        group = QActionGroup(self)
        self.a_select = self._act("Выделить", lambda: c.set_tool("select"), ["1"], "Выделить область мышью", b)
        self.a_arrow = self._act("Стрелка", lambda: c.set_tool("arrow"), ["2"],
                                 "Тянуть от хвоста к острию; с Shift — ровно", b)
        self.a_text = self._act("Надпись", lambda: c.set_tool("text"), ["3"],
                                "Щёлкнуть по месту и печатать; готовую — подвинуть мышью или щёлкнуть и исправить", b)
        for a in (self.a_select, self.a_arrow, self.a_text):
            a.setCheckable(True)
            group.addAction(a)
        self.a_select.setChecked(True)
        self.b_color = QToolButton()
        self.b_color.setPopupMode(QToolButton.InstantPopup)
        self.b_color.setToolTip("Цвет стрелки и надписи")
        m = QMenu(self)
        for name, color in COLORS:
            m.addAction(self._swatch(QColor(color)), name, lambda color=color: self.set_color(QColor(color)))
        m.addAction("Другой…", self._other_color)
        self.b_color.setMenu(m)
        b.addWidget(self.b_color)
        self.set_color(c.color)
        self.w_width = QComboBox()
        self.w_width.setToolTip("Толщина стрелки и размер надписи — относительно размера картинки")
        self.w_width.setFocusPolicy(Qt.NoFocus)
        for name, k in WIDTHS:
            self.w_width.addItem(name, k)
        self.w_width.currentIndexChanged.connect(self._set_width)
        self.w_width.setCurrentIndex(max(0, self.w_width.findText(str(self.ctx.get("width", "Средняя")))))
        self._set_width()
        b.addWidget(self.w_width)
        b.addSeparator()
        self.a_crop = self._act("Обрезать", self.crop, ["Return", "Enter"], "Оставить только выделенное", b)
        self.a_copy = self._act("Копировать", self.copy, ["Ctrl+C"], "В буфер обмена: выделенное или всю картинку", b)
        self._act("Вставить", self.paste, ["Ctrl+V"], "Картинку из буфера обмена; потом её можно подвинуть", b)
        b.addSeparator()
        self.a_undo = self._act("Отменить", c.undo, ["Ctrl+Z"], "Отменить", b)
        self.a_redo = self._act("Вернуть", lambda: c.undo(1), ["Ctrl+Shift+Z", "Ctrl+Y"], "Вернуть отменённое", b)
        self._act("Выделить всё", self._select_all, ["Ctrl+A"], "Выделить всё")
        self._act("Закрыть", self._escape, ["Esc"], "Отменить выделение или закрыть")
        self._act("Крупнее", lambda: c.zoom(1.25), ["Ctrl+=", "Ctrl++"], "Крупнее")
        self._act("Мельче", lambda: c.zoom(0.8), ["Ctrl+-"], "Мельче")
        self._act("Вписать", lambda: c.zoom(0), ["Ctrl+0"], "Вписать в окно")
        self._act("100%", lambda: c.zoom(1), ["Ctrl+1"], "Один к одному")

    @staticmethod
    def _swatch(color):
        pm = QPixmap(16, 16)
        pm.fill(QColor("#808080"))
        p = QPainter(pm)
        p.fillRect(1, 1, 14, 14, color)
        p.end()
        return QIcon(pm)

    def set_color(self, color):
        self.canvas.color = color
        self.b_color.setIcon(self._swatch(color))
        self.canvas.restyle()
        self.ctx.set("color", color.name())

    def _other_color(self):
        color = QColorDialog.getColor(self.canvas.color, self, "Цвет стрелки и надписи")
        if color.isValid():
            self.set_color(color)

    def _set_width(self, *_):
        self.canvas.thickness = self.w_width.currentData()
        self.canvas.restyle()
        self.ctx.set("width", self.w_width.currentText())

    def _select_all(self):
        self.a_select.setChecked(True)
        self.canvas.set_tool("select")
        self.canvas.select(self.canvas.state.image.rect())

    def _escape(self):
        if not self.canvas.cancel():
            self.close()

    # ---------- состояние ----------
    def dirty(self):
        return self.canvas.state is not self.saved or self.canvas.text_changed()

    def sync(self):
        c = self.canvas
        img, sel = c.state.image, c.sel
        self.setWindowTitle(f"{os.path.basename(self.path)}[*] — Редактор картинок")
        self.setWindowModified(self.dirty())
        self.a_save.setEnabled(self.dirty())
        self.a_crop.setEnabled(c.active or not sel.isEmpty())
        self.a_copy.setEnabled(not img.isNull())
        self.a_undo.setEnabled(c.at > 0 or c.input is not None)
        self.a_redo.setEnabled(c.at + 1 < len(c.states))
        text = "" if img.isNull() else f"{img.width()} × {img.height()}   {round(c.current_scale() * 100)}%"
        if not sel.isEmpty():
            text = f"выделено {sel.width()} × {sel.height()} из {text}"
        self.info.setText(text)

    def say(self, text, ms=5000):
        self.statusBar().showMessage(text, ms)

    # ---------- правка ----------
    def crop(self):
        if self.canvas.active:               # Enter после вставки — оставить её здесь
            self.canvas.active = False
            self.canvas._update()
        else:
            self.canvas.crop()

    def copy(self):
        self.canvas.finish_text()
        img = self.canvas.copied()
        if not img.isNull():
            QApplication.clipboard().setImage(img)
            self.say(f"В буфере обмена: {img.width()} × {img.height()}")

    def paste(self):
        md = QApplication.clipboard().mimeData()
        img = QImage()
        if md is not None and md.hasImage():
            img = QApplication.clipboard().image()
        if img.isNull() and md is not None and md.hasUrls():   # файл картинки, скопированный в панели
            for u in md.urls():
                if u.isLocalFile():
                    try:
                        img = read_image(u.toLocalFile())[0]
                        break
                    except Unreadable:
                        pass
        if img.isNull():
            self.say("В буфере обмена нет картинки")
            return
        first = self.canvas.state.image.isNull()
        self.a_select.setChecked(True)
        self.canvas.set_tool("select")
        self.canvas.paste(img)
        if not first:
            self.say("Подвинь мышью; Enter — оставить, Esc — убрать", 10000)

    # ---------- сохранение ----------
    def save(self) -> bool:
        self.canvas.finish_text()
        if not self.dirty():
            return True
        if self.canvas.state.image.isNull():
            self.say("Картинка пустая — сохранять нечего")
            return False
        if self.only_copy:
            QMessageBox.information(self, "Сохранение", f"{self.only_copy}\n\nИсходный файл останется как есть, "
                                                        "сохрани картинку в новый.")
            return self.save_as()
        now = stamp(self.path)
        if now != self.stamp and QMessageBox.question(
                self, "Сохранение", f"«{os.path.basename(self.path)}» "
                + ("изменён другой программой. Заменить?" if now else "удалён. Записать заново?")) != QMessageBox.Yes:
            return False
        return self._write(self.path, self.fmt)

    def ask_path(self):
        name = os.path.splitext(os.path.basename(self.path))[0] + (os.path.splitext(self.path)[1] if not self.only_copy
                                                                    else " (копия).png")
        d = QFileDialog(self, "Сохранить как", self.folder,
                        "Картинки (*.png *.jpg *.jpeg *.webp *.bmp *.tif *.tiff);;Все файлы (*)")
        d.setAcceptMode(QFileDialog.AcceptSave)
        d.setDefaultSuffix("png")
        d.selectFile(name)
        return d.selectedFiles()[0] if d.exec() and d.selectedFiles() else None

    def save_as(self) -> bool:
        self.canvas.finish_text()
        if self.canvas.state.image.isNull():
            self.say("Картинка пустая — сохранять нечего")
            return False
        path = self.ask_path()
        if not path:
            return False
        fmt = suffix_format(path)
        if not fmt:
            QMessageBox.warning(self, "Сохранение", "Такое расширение редактор не запишет. Подойдут: "
                                "png, jpg, webp, bmp, tif.")
            return False
        if not self._write(path, fmt):
            return False
        self.path, self.fmt, self.only_copy = path, fmt, ""
        self.folder = os.path.dirname(path)
        self.sync()
        return True

    def _write(self, path, fmt):
        state = self.canvas.state
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            from .canvas import render
            write_file(path, encode(render(state), fmt, self.meta))
        except OSError as e:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "Сохранение", f"Не удалось записать:\n{path}\n\n{e.strerror or e}")
            return False
        QApplication.restoreOverrideCursor()
        self.saved, self.stamp = state, stamp(path)
        self.canvas.active = False           # сохранённую вставку уже не двигаем: было бы незаметное изменение
        self.canvas._update()
        self.say(f"Сохранено: {os.path.basename(path)}")
        self.ctx.reload(both=True)
        return True

    def closeEvent(self, e):
        self.canvas.finish_text()
        if self.dirty() and not self.canvas.state.image.isNull():
            b = QMessageBox.question(self, "Редактор картинок", f"Сохранить изменения в «{os.path.basename(self.path)}»?",
                                     QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel, QMessageBox.Save)
            if b == QMessageBox.Cancel or b == QMessageBox.Save and not self.save():
                e.ignore()
                return
        self.ctx.set("size", [self.width(), self.height()])
        super().closeEvent(e)
        self.closed.emit()
