"""Картинки в просмотрщике F3 (вид «4»): PNG, JPEG, GIF (с анимацией), WebP, SVG, BMP, ICO, TIFF…
— всё, что умеет сам Qt (его плагины форматов), без внешних программ.

- По умолчанию «вписать»: большая — уменьшается до окна, маленькая — как есть (не растягиваем в мыло).
- Масштаб: Ctrl+колесо / Ctrl+= / Ctrl+- (к точке под мышью — колесом), Ctrl+0 — вписать,
  «*» или F — вписать ↔ 100%; перетаскивание мышью — сдвиг.
- R / L — повернуть (только показ, файл не меняется). Прозрачность — на шахматке.
- EXIF-поворот фото учитывается; огромные картинки (бомбы распаковки) Qt не грузит — лимит памяти.
"""
from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QImage, QImageReader, QMovie, QPainter, QPixmap
from PySide6.QtWidgets import QAbstractScrollArea

SKIP = {"pdf"}                   # PDF Qt рисует картинкой только первую страницу — это не наш случай
ALLOC_MB = 1024                  # больше — отказ (Qt по умолчанию 256 МБ — мало для фото 100+ Мп)
_formats = None


def formats():
    global _formats
    if _formats is None:
        _formats = {bytes(f).decode().lower() for f in QImageReader.supportedImageFormats()} - SKIP
    return _formats


def is_image(path, sample=b""):
    """По расширению или по содержимому (сигнатура) — файл картинка, которую Qt покажет."""
    ext = path.rsplit(".", 1)[-1].lower() if "." in path.rsplit("/", 1)[-1] else ""
    if ext in formats():
        return True
    fmt = bytes(QImageReader.imageFormat(path)).decode().lower()
    return bool(fmt) and fmt in formats() and fmt not in ("svg", "svgz", "xpm", "xbm", "pbm", "pgm", "ppm")


class ImageView(QAbstractScrollArea):
    """Рисует QImage (или кадры QMovie) с масштабом и сдвигом. changed — масштаб/кадр поменялся."""
    changed = Signal()
    navigate = Signal(int)       # +1 / -1 — следующая/предыдущая картинка в папке

    def __init__(self, parent=None):
        super().__init__(parent)
        self.image = QImage()
        self.movie = None
        self.fmt = ""
        self.error = ""
        self.fit = True
        self.scale = 1.0
        self.angle = 0
        self._drag = None
        self.viewport().setCursor(Qt.OpenHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self._checker = None

    # ---------- загрузка ----------
    def load(self, path):
        """-> True, если показали. Причина отказа — в self.error."""
        self.clear()
        QImageReader.setAllocationLimit(ALLOC_MB)
        r = QImageReader(path)
        r.setAutoTransform(True)                 # EXIF: фото с телефона — как снято
        self.fmt = bytes(r.format()).decode().upper()
        if r.supportsAnimation() and r.imageCount() != 1:
            mv = QMovie(path)
            if mv.isValid():
                self.movie = mv
                mv.frameChanged.connect(self._frame)
                mv.start()
                self._frame()
                if not self.image.isNull():
                    self.fit, self.angle = True, 0
                    self._relayout()
                    return True
                self.clear()
        img = r.read()
        if img.isNull():
            self.error = r.errorString() or "не картинка"
            return False
        self.image = img
        self.fit, self.angle = True, 0
        self._relayout()
        return True

    def clear(self):
        if self.movie is not None:
            self.movie.stop()
            self.movie.deleteLater()
            self.movie = None
        self.image = QImage()
        self.error = ""
        self.viewport().update()

    def _frame(self, *_):
        if self.movie is not None:
            self.image = self.movie.currentImage()
            self.viewport().update()

    # ---------- масштаб ----------
    def img_size(self):
        s = self.image.size()
        return QSize(s.height(), s.width()) if self.angle % 180 else s

    def fit_scale(self):
        s = self.img_size()
        if s.isEmpty():
            return 1.0
        vw, vh = self.viewport().width(), self.viewport().height()
        return min(1.0, vw / s.width(), vh / s.height())   # больше 100% не растягиваем

    def current_scale(self):
        return self.fit_scale() if self.fit else self.scale

    def zoom(self, factor, anchor=None):
        """factor: >1 — крупнее; 0 — вписать; 1 — 100%."""
        old = self.current_scale()
        if factor == 0:
            self.fit = True
        elif factor == 1:
            self.fit, self.scale = False, 1.0
        else:
            self.fit, self.scale = False, max(0.02, min(32.0, old * factor))
        new = self.current_scale()
        # точка под мышью (или центр) остаётся на месте
        vp = self.viewport().rect()
        a = anchor if anchor is not None else QPointF(vp.width() / 2, vp.height() / 2)
        hx, vy = self.horizontalScrollBar().value(), self.verticalScrollBar().value()
        img_x, img_y = (a.x() + hx - self._offset().x()) / old, (a.y() + vy - self._offset().y()) / old
        self._relayout()
        self.horizontalScrollBar().setValue(int(img_x * new + self._offset().x() - a.x()))
        self.verticalScrollBar().setValue(int(img_y * new + self._offset().y() - a.y()))
        self.changed.emit()

    def toggle_fit(self):
        self.zoom(1 if self.fit else 0)

    def rotate(self, deg):
        self.angle = (self.angle + deg) % 360
        self._relayout()
        self.changed.emit()

    def _shown(self):
        s = self.img_size()
        k = self.current_scale()
        return int(round(s.width() * k)), int(round(s.height() * k))

    def _offset(self):
        """Где начинается картинка в координатах прокрутки (по центру, если меньше окна)."""
        w, h = self._shown()
        vp = self.viewport()
        return QPointF(max(0, (vp.width() - w) / 2), max(0, (vp.height() - h) / 2))

    def _relayout(self):
        w, h = self._shown()
        vp = self.viewport()
        for bar, total, page in ((self.horizontalScrollBar(), w, vp.width()),
                                 (self.verticalScrollBar(), h, vp.height())):
            bar.setRange(0, max(0, total - page))
            bar.setPageStep(page)
            bar.setSingleStep(max(16, page // 20))
        self.viewport().update()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._relayout()
        if self.fit:
            self.changed.emit()

    # ---------- рисование ----------
    def paintEvent(self, _e):
        p = QPainter(self.viewport())
        if self.image.isNull():
            p.end()
            return
        w, h = self._shown()
        off = self._offset()
        x = off.x() - self.horizontalScrollBar().value()
        y = off.y() - self.verticalScrollBar().value()
        target = QRectF(x, y, w, h)
        if self.image.hasAlphaChannel():
            p.fillRect(target, self._checker_brush())
        p.setRenderHint(QPainter.SmoothPixmapTransform, self.current_scale() < 4)  # крупно — видны пиксели
        if self.angle:
            p.save()
            p.translate(target.center())
            p.rotate(self.angle)
            iw, ih = (h, w) if self.angle % 180 else (w, h)
            p.drawImage(QRectF(-iw / 2, -ih / 2, iw, ih), self.image)
            p.restore()
        else:
            p.drawImage(target, self.image)
        p.end()

    def _checker_brush(self):
        if self._checker is None:
            pm = QPixmap(16, 16)
            pm.fill(QColor("#CCCCCC"))
            q = QPainter(pm)
            q.fillRect(0, 0, 8, 8, QColor("#FFFFFF"))
            q.fillRect(8, 8, 8, 8, QColor("#FFFFFF"))
            q.end()
            self._checker = pm
        return QBrush(self._checker)

    # ---------- мышь / клавиши ----------
    def wheelEvent(self, e):
        if e.modifiers() & Qt.ControlModifier:
            self.zoom(1.25 if e.angleDelta().y() > 0 else 0.8, e.position())
            e.accept()
            return
        super().wheelEvent(e)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._drag = (e.position(), self.horizontalScrollBar().value(), self.verticalScrollBar().value())
            self.viewport().setCursor(Qt.ClosedHandCursor)
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._drag:
            start, hx, vy = self._drag
            d = e.position() - start
            self.horizontalScrollBar().setValue(int(hx - d.x()))
            self.verticalScrollBar().setValue(int(vy - d.y()))
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        self._drag = None
        self.viewport().setCursor(Qt.OpenHandCursor)
        super().mouseReleaseEvent(e)

    def mouseDoubleClickEvent(self, e):
        self.toggle_fit()

    def keyPressEvent(self, e):
        k, mods = e.key(), e.modifiers() & ~Qt.KeypadModifier
        if mods == Qt.NoModifier:
            if k in (Qt.Key_Space, Qt.Key_N, Qt.Key_PageDown) and self._no_scroll(k):
                self.navigate.emit(1)
                return
            if k in (Qt.Key_Backspace, Qt.Key_P, Qt.Key_PageUp) and self._no_scroll(k):
                self.navigate.emit(-1)
                return
            if k in (Qt.Key_F, Qt.Key_Asterisk):
                self.toggle_fit()
                return
            if k == Qt.Key_R:
                self.rotate(90)
                return
            if k == Qt.Key_L:
                self.rotate(-90)
                return
            if k in (Qt.Key_Plus, Qt.Key_Equal):
                self.zoom(1.25)
                return
            if k == Qt.Key_Minus:
                self.zoom(0.8)
                return
        super().keyPressEvent(e)

    def _no_scroll(self, k):
        """PgDn/PgUp — листают картинку, если её есть куда прокрутить; иначе — следующая/предыдущая."""
        if k not in (Qt.Key_PageDown, Qt.Key_PageUp):
            return True
        bar = self.verticalScrollBar()
        return bar.maximum() == 0 or (k == Qt.Key_PageDown and bar.value() >= bar.maximum()) or (
            k == Qt.Key_PageUp and bar.value() <= 0)
