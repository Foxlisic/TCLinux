"""Сообщения программы («Скопировано в буфер…», «Отключено: …») — справа на панели инструментов.

Замена QStatusBar: те же showMessage / clearMessage / currentMessage, но место уже есть и окно не
дёргается. Длинное — в две строки, что не влезло — «…» и целиком в подсказке; щелчок — убрать.
"""
from PySide6.QtCore import QPointF, QSize, Qt, QTimer
from PySide6.QtGui import QPainter, QTextLayout, QTextOption
from PySide6.QtWidgets import QSizePolicy, QWidget

LINES = 2


class MessageBar(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        # ширину не просим: кнопки важнее, сообщению — что осталось
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self._text = ""
        self._timer = QTimer(self, singleShot=True)
        self._timer.timeout.connect(self.clearMessage)

    def showMessage(self, text, timeout=0):
        self._text = str(text)
        self.setToolTip(self._text)
        self.setAccessibleName(self._text)
        self._timer.stop()
        if timeout > 0:
            self._timer.start(int(timeout))
        self.update()

    def clearMessage(self):
        self.showMessage("")

    def currentMessage(self):
        return self._text

    def sizeHint(self):
        return QSize(40, self.fontMetrics().lineSpacing() * LINES)

    def minimumSizeHint(self):
        return QSize(0, 0)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.clearMessage()

    def lines(self, width):
        """Текст, разложенный не более чем на LINES строк; хвост последней — с «…»."""
        text = " ".join(self._text.split())
        out, fm = [], self.fontMetrics()
        if not text or width < 20:
            return out
        opt = QTextOption()
        opt.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)      # путь без пробелов — тоже
        lay = QTextLayout(text, self.font())
        lay.setTextOption(opt)
        lay.beginLayout()
        while len(out) < LINES:
            line = lay.createLine()
            if not line.isValid():
                break
            line.setLineWidth(width)
            start, n = line.textStart(), line.textLength()
            last = len(out) == LINES - 1
            out.append(fm.elidedText(text[start:], Qt.ElideRight, width) if last else text[start:start + n].strip())
        lay.endLayout()
        return out

    def paintEvent(self, _e):
        lines = self.lines(self.width() - 16)
        if not lines:
            return
        p = QPainter(self)
        fm = self.fontMetrics()
        y = (self.height() - fm.lineSpacing() * len(lines)) / 2 + fm.ascent()
        for s in lines:
            p.drawText(QPointF(self.width() - 8 - fm.horizontalAdvance(s), y), s)
            y += fm.lineSpacing()
        p.end()
