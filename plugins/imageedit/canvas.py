"""Холст: картинка, поверх неё стрелки, надписи и вставленные куски, выделение; отмена, масштаб, мышь.

Состояние — неизменяемая пара (картинка, предметы): «отменить» просто возвращает прежнюю. Предметы впечатываются
в картинку только при сохранении и копировании, поэтому стрелка не стоит копии фотографии.
"""
import math
from typing import NamedTuple

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import (QBrush, QColor, QFont, QFontMetricsF, QImage, QPainter, QPainterPath, QPalette, QPen, QPixmap,
                           QPolygonF)
from PySide6.QtWidgets import QAbstractScrollArea, QFrame, QPlainTextEdit

UNDO_BYTES = 1 << 30                         # картинки в истории отмены — не больше 1 ГБ
UNDO_STEPS = 200
NEAR = 7                                     # за край выделения берёмся с такого расстояния, пикселей экрана


class Arrow(NamedTuple):
    a: QPointF                               # откуда
    b: QPointF                               # остриё
    color: QColor
    width: float

    def moved(self, dx, dy):
        d = QPointF(dx, dy)
        return self._replace(a=self.a + d, b=self.b + d)

    def polygon(self):
        dx, dy = self.b.x() - self.a.x(), self.b.y() - self.a.y()
        n = math.hypot(dx, dy) or 1.0
        ux, uy = dx / n, dy / n
        head = min(self.width * 4.5, n * 0.7)            # короткая стрелка — и наконечник меньше
        k = head / (self.width * 4.5)
        w, wing = self.width / 2 * k, self.width * 1.8 * k
        neck = n - head * 0.85

        def at(along, side):
            return QPointF(self.a.x() + ux * along - uy * side, self.a.y() + uy * along + ux * side)
        return QPolygonF([at(0, w * 0.5), at(neck, w), at(n - head, wing), at(n, 0),
                          at(n - head, -wing), at(neck, -w), at(0, -w * 0.5)])

    def paint(self, p):
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(self.color)
        p.drawPolygon(self.polygon())


class Piece(NamedTuple):
    """Вставленная из буфера картинка."""
    image: QImage
    pos: QPoint

    def moved(self, dx, dy):
        return self._replace(pos=self.pos + QPoint(dx, dy))

    def rect(self):
        return QRect(self.pos, self.image.size())

    def paint(self, p):
        p.drawImage(QRect(self.pos, self.image.size()), self.image)


def contrast(color):
    """Белый или чёрный — что виднее рядом с color."""
    r, g, b = color.red(), color.green(), color.blue()
    return QColor("#FFFFFF" if 0.299 * r + 0.587 * g + 0.114 * b < 150 else "#000000")


def text_font(size):
    f = QFont()
    f.setBold(True)
    f.setPixelSize(max(1, round(size)))
    return f


class Text(NamedTuple):
    """Надпись: цветная, с тонкой обводкой — читается на любом фоне."""
    text: str
    pos: QPointF                             # левый верхний угол
    color: QColor
    size: int                                # высота шрифта в пикселях картинки

    def moved(self, dx, dy):
        return self._replace(pos=self.pos + QPointF(dx, dy))

    def rect(self):
        m, lines = QFontMetricsF(text_font(self.size)), self.text.split("\n")
        return QRectF(self.pos.x(), self.pos.y(), max(m.horizontalAdvance(x) for x in lines), m.lineSpacing() * len(lines))

    def inside(self, area):
        """Та же надпись, сдвинутая так, чтобы не вылезать за картинку (не помещается — от левого верхнего края)."""
        r = self.rect()
        return self._replace(pos=QPointF(max(0.0, min(r.x(), area.width() - r.width())),
                                         max(0.0, min(r.y(), area.height() - r.height()))))

    def paint(self, p):
        font = text_font(self.size)
        m, path = QFontMetricsF(font), QPainterPath()
        path.setFillRule(Qt.WindingFill)
        for i, line in enumerate(self.text.split("\n")):
            path.addText(self.pos.x(), self.pos.y() + m.ascent() + i * m.lineSpacing(), font, line)
        p.setRenderHint(QPainter.Antialiasing)
        p.strokePath(path, QPen(contrast(self.color), max(1.5, self.size / 7), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.fillPath(path, self.color)


class TextInput(QPlainTextEdit):
    """Поле прямо на картинке, пока надпись набирают. Enter — готово, Shift+Enter — новая строка, Esc — бросить."""
    done = Signal(bool)                      # True — оставить

    def __init__(self, parent):
        super().__init__(parent)
        self.setFrameShape(QFrame.NoFrame)
        self.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.document().setDocumentMargin(0)
        self.setTabChangesFocus(True)

    def event(self, e):
        if e.type() == e.Type.ShortcutOverride and e.key() == Qt.Key_Escape:
            e.accept()                       # иначе Esc закрыл бы окно
            return True
        return super().event(e)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.done.emit(False)
        elif e.key() in (Qt.Key_Return, Qt.Key_Enter) and not e.modifiers() & Qt.ShiftModifier:
            self.done.emit(True)
        else:
            super().keyPressEvent(e)

    def wheelEvent(self, e):
        e.ignore()                           # прокрутка и масштаб — картинке


class State(NamedTuple):
    image: QImage
    items: tuple = ()


def paintable(img: QImage) -> QImage:
    """На палитровой, серой и CMYK-картинке цветную стрелку не нарисовать — переводим в обычный формат."""
    if img.depth() > 32 and img.pixelFormat().colorModel() == img.pixelFormat().ColorModel.RGB:
        return img.copy()
    return img.convertToFormat(QImage.Format_ARGB32 if img.hasAlphaChannel() else QImage.Format_RGB32).copy()


def render(state: State, rect: QRect | None = None) -> QImage:
    """Готовая картинка (или её часть). Предметов нет — исходный формат не меняется."""
    img = state.image if rect is None else state.image.copy(rect)
    if not state.items:
        return img
    img = paintable(img)
    p = QPainter(img)
    if rect is not None:
        p.translate(-rect.topLeft())
    for it in state.items:
        it.paint(p)
    p.end()
    return img


class Canvas(QAbstractScrollArea):
    changed = Signal()                       # картинка, выделение или масштаб — обновить кнопки и строку состояния

    def __init__(self, image: QImage, parent=None):
        super().__init__(parent)
        self.states, self.at = [State(image)], 0
        self.sel = QRect()
        self.tool = "select"                 # или "arrow", "text"
        self.color, self.thickness = QColor("#E53935"), 2.0
        self.active = False                  # последний предмет — вставка, её можно двигать
        self.fit, self.scale = True, 1.0
        self._drag = None                    # (что делаем, точка начала, что было)
        self._preview = None                 # стрелка, которую сейчас тянут
        self.input = None                    # TextInput, пока набирают надпись
        self._typed = None                   # какой она будет: Text
        self._hit = None                     # номер надписи, которую правят или двигают; None — новая
        self._small = (None, None)           # уменьшенная картинка под нынешний масштаб
        self.setFocusPolicy(Qt.StrongFocus)
        self.viewport().setMouseTracking(True)
        self.viewport().setBackgroundRole(QPalette.Mid)      # край белой картинки должен быть виден

    # ---------- состояние ----------
    @property
    def state(self):
        return self.states[self.at]

    def push(self, state, active=False):
        self.states[self.at + 1:] = [state]
        while len(self.states) > 2 and (len(self.states) > UNDO_STEPS or self._bytes() > UNDO_BYTES):
            del self.states[0]
        self.at = len(self.states) - 1
        self.active = active
        self._update()

    def _bytes(self):
        seen = {}
        for s in self.states:
            for img in (s.image, *(i.image for i in s.items if isinstance(i, Piece))):
                seen[img.cacheKey()] = img.sizeInBytes()
        return sum(seen.values())

    def undo(self, step=-1):
        if self.input is not None:           # набираемое — ещё не шаг истории
            self.finish_text(False)
            return
        if self._drag is None and 0 <= self.at + step < len(self.states):
            self.at += step
            self.active = False
            self.sel = self.sel & self.state.image.rect()
            self._update()

    def _update(self):
        self._relayout()
        self.changed.emit()

    # ---------- действия ----------
    def set_tool(self, tool):
        self.finish_text()
        self.tool, self.active = tool, False
        if tool != "select":
            self.sel = QRect()
        self._update()

    def select(self, rect):
        self.sel = rect & self.state.image.rect()
        self.viewport().update()
        self.changed.emit()

    def crop(self):
        r = self.sel
        if r.isEmpty() or r == self.state.image.rect():
            return False
        s = self.state
        self.sel = QRect()
        self.push(State(s.image.copy(r), tuple(i.moved(-r.x(), -r.y()) for i in s.items)))
        return True

    def copied(self):
        return render(self.state, None if self.sel.isEmpty() else self.sel)

    def paste(self, img):
        """Пустой холст становится этой картинкой; иначе она ложится сверху и её можно двигать."""
        self.sel = QRect()
        s = self.state
        if s.image.isNull():
            self.push(State(img))
            return
        base, size = s.image, s.image.size().expandedTo(img.size())
        if size != base.size():              # вставка больше холста — холст растёт
            big = QImage(size, QImage.Format_ARGB32 if base.hasAlphaChannel() else QImage.Format_RGB32)
            big.setColorSpace(base.colorSpace())
            big.setDotsPerMeterX(base.dotsPerMeterX())
            big.setDotsPerMeterY(base.dotsPerMeterY())
            big.fill(Qt.transparent if base.hasAlphaChannel() else Qt.white)
            p = QPainter(big)
            p.drawImage(0, 0, base)
            p.end()
            base = big
        tl = self.to_image(QPointF(0, 0))    # в видимый угол, но целиком на холсте
        pos = QPoint(max(0, min(int(tl.x()), size.width() - img.width())),
                     max(0, min(int(tl.y()), size.height() - img.height())))
        self.push(State(base, (*s.items, Piece(img, pos))), active=True)

    def cancel(self):
        """Esc: бросить начатое, убрать вставку или выделение. False — убирать было нечего."""
        if self.input is not None:
            self.finish_text(False)
            return True
        if self._drag is not None:
            kind, _start, was = self._drag
            self._drag = self._preview = None
            if kind in ("new", "edge"):
                self.sel = was
            elif kind == "piece":
                self.states[self.at] = was
            elif kind == "text" and self.state is not was:       # сдвиг уже записан шагом — убрать его
                self.undo()
                del self.states[self.at + 1:]
        elif self.active:
            self.undo()
        elif not self.sel.isEmpty():
            self.sel = QRect()
        else:
            return False
        self._update()
        return True

    def arrow_width(self):
        """Толщина — от размера картинки: на снимке с телефона и на скриншоте стрелка выглядит одинаково."""
        s = self.state.image.size()
        return max(1.5, max(s.width(), s.height()) / 400) * self.thickness

    # ---------- надпись ----------
    def text_size(self):
        return max(11, round(self.arrow_width() * 5))

    def _text_at(self, pos):
        """Номер верхней надписи под мышью или None."""
        for i in range(len(self.state.items) - 1, -1, -1):
            it = self.state.items[i]
            if isinstance(it, Text) and self.to_view(it.rect()).adjusted(-3, -3, 3, 3).contains(pos):
                return i
        return None

    def edit_text(self, item, index=None):
        """Открыть поле ввода: index — номер готовой надписи, None — новая."""
        self._typed, self._hit = item, index
        self.input = f = TextInput(self.viewport())
        f.setPlainText(item.text)
        f.selectAll()
        f.textChanged.connect(self._typing)
        f.done.connect(self.finish_text)
        self._place_input()
        f.show()
        f.setFocus()
        self._update()

    def _typing(self):
        self._typed = self._typed._replace(text=self.input.toPlainText())
        self._place_input()
        self.changed.emit()

    def _place_input(self):
        if self.input is None:
            return
        t, k = self._typed.inside(self.state.image.rect()), self.current_scale()
        c, back = t.color, contrast(t.color)
        self.input.setFont(text_font(t.size * k))
        self.input.setStyleSheet(f"QPlainTextEdit {{ color: {c.name()}; background: rgba({back.red()}, {back.green()}, "
                                 f"{back.blue()}, 200); }}")
        r, m = self.to_view(t.rect()), QFontMetricsF(self.input.font())
        width = max(m.horizontalAdvance(x) for x in t.text.split("\n"))
        self.input.setGeometry(round(r.x()), round(r.y()), math.ceil(width + m.averageCharWidth() + 4),
                               math.ceil(m.lineSpacing() * (t.text.count("\n") + 1) + 3))

    def restyle(self):
        """Сменили цвет или размер — у набираемой надписи тоже."""
        if self.input is not None:
            self._typed = self._typed._replace(color=self.color, size=self.text_size())
            self._place_input()

    def text_changed(self):
        """Набрано то, чего ещё нет в картинке?"""
        if self.input is None:
            return False
        if self._hit is None:
            return bool(self._typed.text.strip())
        return self._typed != self.state.items[self._hit]

    def finish_text(self, keep=True):
        if self.input is None:
            return
        keep = keep and self.text_changed()
        f, self.input = self.input, None
        f.hide()
        f.deleteLater()
        items = list(self.state.items)
        if keep:
            new = [self._typed.inside(self.state.image.rect())] if self._typed.text.strip() else []    # стёрли весь текст — убрать
            at = len(items) if self._hit is None else self._hit
            items[at:at + 1] = new
            self.push(self.state._replace(items=tuple(items)))
        self._typed = self._hit = None
        self.setFocus()
        self._update()

    # ---------- координаты и масштаб ----------
    def current_scale(self):
        s = self.state.image.size()
        if not self.fit or s.isEmpty():
            return self.scale
        return min(1.0, self.viewport().width() / s.width(), self.viewport().height() / s.height())

    def _origin(self):
        """Левый верхний угол картинки в окне."""
        k, s, vp = self.current_scale(), self.state.image.size(), self.viewport()
        return QPointF(round(max(0, (vp.width() - s.width() * k) / 2)) - self.horizontalScrollBar().value(),
                       round(max(0, (vp.height() - s.height() * k) / 2)) - self.verticalScrollBar().value())

    def to_image(self, pos):
        return (QPointF(pos) - self._origin()) / self.current_scale()

    def to_view(self, r):
        k, o = self.current_scale(), self._origin()
        return QRectF(o.x() + r.x() * k, o.y() + r.y() * k, r.width() * k, r.height() * k)

    def zoom(self, factor, anchor=None):
        """0 — вписать, 1 — 100 %, иначе — во столько раз к точке anchor."""
        a = anchor if anchor is not None else QPointF(self.viewport().rect().center())
        at = self.to_image(a)
        scale = 1.0 if factor == 1 else max(0.02, min(32.0, self.current_scale() * factor))
        self.fit = factor == 0
        if not self.fit:
            self.scale = scale
        self._relayout()
        o = self._origin() + at * self.current_scale() - a
        self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() + round(o.x()))
        self.verticalScrollBar().setValue(self.verticalScrollBar().value() + round(o.y()))
        self._update()

    def _relayout(self):
        s, k, vp = self.state.image.size(), self.current_scale(), self.viewport()
        for bar, total, page in ((self.horizontalScrollBar(), s.width() * k, vp.width()),
                                 (self.verticalScrollBar(), s.height() * k, vp.height())):
            bar.setRange(0, max(0, math.ceil(total - page - 0.01)))
            bar.setPageStep(page)
            bar.setSingleStep(max(16, page // 20))
        self._place_input()
        vp.update()

    def scrollContentsBy(self, dx, dy):
        super().scrollContentsBy(dx, dy)
        self._place_input()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._update()

    # ---------- рисование ----------
    def paintEvent(self, _e):
        p = QPainter(self.viewport())
        img = self.state.image
        if img.isNull():
            p.setPen(self.palette().color(QPalette.WindowText))
            p.drawText(self.viewport().rect(), Qt.AlignCenter, "Пустая картинка\n\nCtrl+V — вставить из буфера обмена")
            p.end()
            return
        k, o = self.current_scale(), self._origin()
        target = self.to_view(img.rect())
        if img.hasAlphaChannel():
            p.fillRect(target, self._checker())
        if k < 1:                            # уменьшаем один раз и хорошо, а не на каждое движение мыши
            dpr = self.devicePixelRatioF()
            key = (img.cacheKey(), round(target.width() * dpr), round(target.height() * dpr))
            if self._small[0] != key:
                self._small = key, QPixmap.fromImage(img.scaled(max(1, key[1]), max(1, key[2]), Qt.IgnoreAspectRatio,
                                                                Qt.SmoothTransformation))
            p.drawPixmap(target, self._small[1], QRectF(self._small[1].rect()))
        else:
            p.setRenderHint(QPainter.SmoothPixmapTransform, k < 4)      # крупно — видны сами пиксели
            p.drawImage(target, img)
        p.save()
        p.setClipRect(target)
        p.translate(o)
        p.scale(k, k)
        p.setRenderHint(QPainter.SmoothPixmapTransform, k < 4)
        for i, it in enumerate((*self.state.items, *([self._preview] if self._preview else []))):
            if self.input is None or i != self._hit:         # правимую надпись показывает поле ввода
                it.paint(p)
        p.restore()
        if self.active:
            self._frame(p, self.to_view(self.state.items[-1].rect()))
        if not self.sel.isEmpty():
            r = self.to_view(self.sel)
            for x in (QRectF(target.left(), target.top(), target.width(), r.top() - target.top()),
                      QRectF(target.left(), r.bottom(), target.width(), target.bottom() - r.bottom()),
                      QRectF(target.left(), r.top(), r.left() - target.left(), r.height()),
                      QRectF(r.right(), r.top(), target.right() - r.right(), r.height())):
                p.fillRect(x, QColor(0, 0, 0, 110))
            self._frame(p, r)
            p.setPen(QColor("#000000"))
            p.setBrush(QColor("#FFFFFF"))
            c = r.center()
            for x in (r.left(), c.x(), r.right()):
                for y in (r.top(), c.y(), r.bottom()):
                    if (x, y) != (c.x(), c.y()):
                        p.drawRect(QRectF(x - 3, y - 3, 6, 6))
        p.end()

    @staticmethod
    def _frame(p, r):
        """Чёрно-белый пунктир: виден и на светлом, и на тёмном."""
        p.setRenderHint(QPainter.Antialiasing, False)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor("#FFFFFF"), 1))
        p.drawRect(r)
        p.setPen(QPen(QColor("#000000"), 1, Qt.DashLine))
        p.drawRect(r)

    @staticmethod
    def _checker():
        pm = QPixmap(16, 16)
        pm.fill(QColor("#CCCCCC"))
        q = QPainter(pm)
        q.fillRect(0, 0, 8, 8, QColor("#FFFFFF"))
        q.fillRect(8, 8, 8, 8, QColor("#FFFFFF"))
        q.end()
        return QBrush(pm)

    # ---------- мышь ----------
    def _edge(self, pos):
        """За что взялись у выделения: «l», «rt»… — край или угол, «move» — внутри, «» — мимо."""
        if self.sel.isEmpty() or self.tool != "select":
            return ""
        r = self.to_view(self.sel)
        if not r.adjusted(-NEAR, -NEAR, NEAR, NEAR).contains(pos):
            return ""

        def side(v, lo, hi, a, b):
            d = abs(v - lo), abs(v - hi)
            return "" if min(d) > NEAR else a if d[0] < d[1] else b
        return side(pos.x(), r.left(), r.right(), "l", "r") + side(pos.y(), r.top(), r.bottom(), "t", "b") or "move"

    def _on_piece(self, pos):
        return self.active and self.to_view(self.state.items[-1].rect()).contains(pos)

    def _cursor(self, pos):
        e = self._edge(pos)
        if self.tool == "text" and not self._on_piece(pos):
            self.viewport().setCursor(Qt.IBeamCursor if self._text_at(pos) is None else Qt.SizeAllCursor)
            return
        shape = Qt.SizeAllCursor if self._on_piece(pos) or e == "move" else {
            "l": Qt.SizeHorCursor, "r": Qt.SizeHorCursor, "t": Qt.SizeVerCursor, "b": Qt.SizeVerCursor,
            "lt": Qt.SizeFDiagCursor, "rb": Qt.SizeFDiagCursor, "rt": Qt.SizeBDiagCursor,
            "lb": Qt.SizeBDiagCursor}.get(e, Qt.CrossCursor)
        self.viewport().setCursor(shape)

    def mousePressEvent(self, e):
        pos = e.position()
        if self._drag is not None or self.state.image.isNull():
            return
        if e.button() == Qt.MiddleButton:
            self._drag = ("pan", pos, (self.horizontalScrollBar().value(), self.verticalScrollBar().value()))
            self.viewport().setCursor(Qt.ClosedHandCursor)
        elif e.button() == Qt.LeftButton:
            if self._on_piece(pos):
                self._drag = ("piece", pos, self.state)
                return
            self.active = False
            if self.tool == "text":
                if self.input is not None:   # щелчок мимо — надпись готова
                    self.finish_text()
                    return
                self._hit = self._text_at(pos)
                self._drag = ("text", pos, self.state)
                return
            if self.tool == "arrow":
                self._drag = ("arrow", pos, None)
                return
            self._grip = self._edge(pos)
            self._drag = ("edge" if self._grip else "new", pos, QRect(self.sel))
            if not self._grip:
                self.select(QRect())

    def mouseMoveEvent(self, e):
        pos = e.position()
        if self._drag is None:
            self._cursor(pos)
            return
        kind, start, was = self._drag
        a, b = self.to_image(start), self.to_image(pos)
        dx, dy = round(b.x() - a.x()), round(b.y() - a.y())
        img = self.state.image.rect()
        if kind == "pan":
            self.horizontalScrollBar().setValue(round(was[0] - pos.x() + start.x()))
            self.verticalScrollBar().setValue(round(was[1] - pos.y() + start.y()))
        elif kind == "piece":
            self.states[self.at] = was._replace(items=(*was.items[:-1], was.items[-1].moved(dx, dy)))
            self.viewport().update()
        elif kind == "text":
            if self._hit is not None and (self.state is not was or (pos - start).manhattanLength() > 4):
                items = list(was.items)
                items[self._hit] = items[self._hit].moved(dx, dy)
                new = was._replace(items=tuple(items))
                if self.state is was:
                    self.push(new)
                else:
                    self.states[self.at] = new
                self.viewport().update()
        elif kind == "arrow":
            if e.modifiers() & Qt.ShiftModifier:             # ровно по горизонтали, вертикали или диагонали
                n, t = math.hypot(b.x() - a.x(), b.y() - a.y()), math.atan2(b.y() - a.y(), b.x() - a.x())
                t = round(t / (math.pi / 4)) * (math.pi / 4)
                b = a + QPointF(math.cos(t) * n, math.sin(t) * n)
            self._preview = Arrow(a, b, self.color, self.arrow_width()) if (pos - start).manhattanLength() > 5 else None
            self.viewport().update()
        elif kind == "new":
            if (pos - start).manhattanLength() > 3:
                x0, x1 = math.floor(min(a.x(), b.x())), math.ceil(max(a.x(), b.x()))
                y0, y1 = math.floor(min(a.y(), b.y())), math.ceil(max(a.y(), b.y()))
                self.select(QRect(x0, y0, x1 - x0, y1 - y0))
        elif self._grip == "move":
            dx = max(-was.x(), min(dx, img.width() - was.x() - was.width()))
            dy = max(-was.y(), min(dy, img.height() - was.y() - was.height()))
            self.select(was.translated(dx, dy))
        else:
            x0, y0, x1, y1 = was.x(), was.y(), was.x() + was.width(), was.y() + was.height()
            x0, x1 = x0 + dx * ("l" in self._grip), x1 + dx * ("r" in self._grip)
            y0, y1 = y0 + dy * ("t" in self._grip), y1 + dy * ("b" in self._grip)
            self.select(QRect(min(x0, x1), min(y0, y1), max(1, abs(x1 - x0)), max(1, abs(y1 - y0))))

    def mouseReleaseEvent(self, e):
        if self._drag is None or e.button() != (Qt.MiddleButton if self._drag[0] == "pan" else Qt.LeftButton):
            return
        (kind, start, was), self._drag = self._drag, None
        arrow, self._preview = self._preview, None
        if kind == "arrow" and arrow:
            s = self.state
            self.push(s._replace(items=(*s.items, arrow)))
        if kind == "text" and self.state is was:             # щелчок: новая надпись или правка готовой
            if self._hit is not None:
                self.edit_text(was.items[self._hit], self._hit)
            else:
                size, at = self.text_size(), self.to_image(start)
                self.edit_text(Text("", at - QPointF(0, size * 0.6), self.color, size))
            return
        self._hit = None
        self._cursor(e.position())
        self._update()

    def wheelEvent(self, e):
        if e.modifiers() & Qt.ControlModifier:
            if e.angleDelta().y():
                self.zoom(1.25 if e.angleDelta().y() > 0 else 0.8, e.position())
            e.accept()
        else:
            super().wheelEvent(e)
