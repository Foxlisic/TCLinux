"""F3 — просмотрщик в духе Lister: текст (1) / markdown или подсветка кода (2) / hex (3), кодировки, поиск.

Файл не читается целиком: он отображается в память (mmap), и hex-режим рисует
только видимые строки, поэтому открывается мгновенно даже файл на десятки ГБ.
Текстовый режим декодирует первые TEXT_LIMIT байт.
"""
import mmap
import os
import stat
import tempfile

from PySide6.QtCore import QEvent, QMarginsF, Qt, QUrl
from PySide6.QtGui import (QAction, QActionGroup, QColor, QDesktopServices, QFont, QFontDatabase,
                           QGuiApplication, QKeySequence, QPageLayout, QPageSize, QPainter, QPalette,
                           QPdfWriter, QSyntaxHighlighter, QTextCharFormat, QTextCursor, QTextDocument,
                           QTextFormat, QTextFrameFormat)
from PySide6.QtWidgets import (QAbstractScrollArea, QFileDialog, QInputDialog, QMainWindow, QMessageBox,
                               QPlainTextEdit, QStackedWidget, QTextBrowser)

import syntax
import theme
from theme import C

TEXT_LIMIT = 8 << 20
DEFAULT_SIZE = 12                     # Ctrl+0
# цвета подложек кода, hex-вида и т.п. — в theme.C (светлая/тёмная)
CODE_PADDING = 10                     # внутренний отступ блока кода, px
INLINE_PAD = "\u2009"                 # тонкий пробел по краям `инлайн-кода`
ENCODINGS = ["utf-8", "cp1251", "cp866", "koi8-r", "latin-1"]
MD_EXT = {".md", ".markdown", ".mdown", ".mkd", ".mkdn"}   # открываются сразу в режиме 2
RU_FREQ = set("оеаинтсрвлОЕАИНТСРВЛ")   # частые русские буквы — для угадывания 8-битной кодировки


def make_white(w):
    """Фон и текст темы (белый/чёрный или тёмный/светлый) во всех состояниях окна —
    иначе системная тема рисует неактивное окно серым."""
    pal = w.palette()
    for g in (QPalette.Active, QPalette.Inactive, QPalette.Disabled):
        pal.setColor(g, QPalette.Base, C.BG)
        pal.setColor(g, QPalette.Text, C.TEXT)
    w.setPalette(pal)


def _block_texts(first, last):
    b = first
    while True:
        yield b.text()
        if b == last:
            return
        b = b.next()


def _token_format(table, ttype):
    f = QTextCharFormat()
    st = syntax.style_for(table, ttype)
    if st:
        color, bold, italic = st
        if color:
            f.setForeground(QColor(color))
        if bold:
            f.setFontWeight(QFont.Bold)
        if italic:
            f.setFontItalic(True)
    return f


class MdBrowser(QTextBrowser):
    """Markdown: при копировании убираем тонкие пробелы, добавленные вокруг `инлайн-кода`."""

    def createMimeDataFromSelection(self):
        md = super().createMimeDataFromSelection()
        if md.hasText():
            md.setText(md.text().replace(INLINE_PAD, ""))
        return md


class TokenHighlighter(QSyntaxHighlighter):
    """Qt зовёт highlightBlock для каждой строки; мы не разбираем её заново,
    а красим заранее найденные pygments куски этой строки."""

    def __init__(self, doc, spans, table):
        self.spans, self.table, self.cache = spans, table, {}
        super().__init__(doc)                     # тут Qt сразу раскрасит документ

    def _fmt(self, ttype):
        f = self.cache.get(ttype)
        if f is None:
            f = QTextCharFormat()
            st = syntax.style_for(self.table, ttype)
            if st:
                color, bold, italic = st
                if color:
                    f.setForeground(QColor(color))
                if bold:
                    f.setFontWeight(QFont.Bold)
                f.setFontItalic(bool(italic))
            self.cache[ttype] = f
        return f

    def highlightBlock(self, text):
        for start, n, ttype in self.spans.get(self.currentBlock().blockNumber(), ()):
            self.setFormat(start, n, self._fmt(ttype))


def looks_binary(sample: bytes) -> bool:
    return b"\0" in sample


def guess_encoding(sample: bytes) -> str:
    try:
        sample.decode("utf-8")
        return "utf-8"
    except UnicodeDecodeError as e:
        if e.reason == "unexpected end of data":   # выборку обрезали посреди символа
            return "utf-8"
    # Правильная 8-битная кодировка даёт больше всего частых русских букв
    best, score = "latin-1", 0
    for enc in ("cp1251", "koi8-r", "cp866"):
        s = sum(ch in RU_FREQ for ch in sample.decode(enc, errors="replace"))
        if s > score:
            best, score = enc, s
    return best


class HexView(QAbstractScrollArea):
    BPL = 16  # байт в строке

    def __init__(self, data, font, parent=None):
        super().__init__(parent)
        self.data = data
        self.size = len(data)
        self.highlight = None                     # (offset, length) — найденное
        self.offw = max(8, len(f"{self.size:X}"))
        self.lines = (self.size + self.BPL - 1) // self.BPL   # до 2^31 строк = 32 ГБ
        self.setFocusPolicy(Qt.StrongFocus)
        self.set_font(font)

    def set_font(self, font):
        self.setFont(font)
        fm = self.fontMetrics()
        self.cw, self.lh, self.asc = fm.horizontalAdvance("0"), fm.height(), fm.ascent()
        self._update_scroll()
        self.viewport().update()

    def _page(self):
        return max(1, self.viewport().height() // self.lh)

    def _update_scroll(self):
        sb = self.verticalScrollBar()
        sb.setRange(0, max(0, self.lines - self._page()))
        sb.setPageStep(self._page())
        sb.setSingleStep(1)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._update_scroll()

    def scroll_to_offset(self, off):
        line = off // self.BPL
        sb = self.verticalScrollBar()
        if not (sb.value() <= line < sb.value() + self._page()):
            sb.setValue(line - self._page() // 3)
        self.viewport().update()

    def top_offset(self):
        return self.verticalScrollBar().value() * self.BPL

    def paintEvent(self, _e):
        p = QPainter(self.viewport())
        pal = self.palette()
        fg, dim, asc_c = pal.text().color(), C.HEX_DIM, C.HEX_ASCII
        hl = C.FOUND_BG
        x_hex = 4 + (self.offw + 2) * self.cw
        x_asc = x_hex + (self.BPL * 3 + 2) * self.cw
        first = self.verticalScrollBar().value()
        for i in range(self._page() + 1):
            off = (first + i) * self.BPL
            if off >= self.size:
                break
            y = i * self.lh
            chunk = self.data[off:off + self.BPL]
            # подсветка найденного
            if self.highlight:
                h0, hn = self.highlight
                for j in range(len(chunk)):
                    if h0 <= off + j < h0 + hn:
                        gap = 1 if j >= 8 else 0
                        p.fillRect(x_hex + (j * 3 + gap) * self.cw, y, 2 * self.cw, self.lh, hl)
                        p.fillRect(x_asc + j * self.cw, y, self.cw, self.lh, hl)
            p.setPen(dim)
            p.drawText(4, y + self.asc, f"{off:0{self.offw}X}")
            p.setPen(fg)
            hexs = " ".join(f"{b:02X}" for b in chunk[:8])
            if len(chunk) > 8:
                hexs += "  " + " ".join(f"{b:02X}" for b in chunk[8:])
            p.drawText(x_hex, y + self.asc, hexs)
            p.setPen(asc_c)
            p.drawText(x_asc, y + self.asc, "".join(chr(b) if 32 <= b < 127 else "." for b in chunk))

    def keyPressEvent(self, e):
        sb, k = self.verticalScrollBar(), e.key()
        moves = {Qt.Key_Up: -1, Qt.Key_Down: 1, Qt.Key_PageUp: -self._page(), Qt.Key_PageDown: self._page()}
        if k in moves:
            sb.setValue(sb.value() + moves[k])
        elif k == Qt.Key_Home:
            sb.setValue(0)
        elif k == Qt.Key_End:
            sb.setValue(sb.maximum())
        else:
            super().keyPressEvent(e)


class ViewerWindow(QMainWindow):
    # главное окно ставит себя сюда: настройки (куда сохраняли PDF) и пункты плагинов в меню «Файл»
    host = None
    PDF_FONT_SIZE = 11                    # pt — размер текста в PDF (на экране — свой, Ctrl+колесо)

    def __init__(self, path: str, parent=None, font=None, title=None, on_font_size=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.path = path
        self.source = title or path               # что показываем: локальный путь или адрес на сервере
        st = os.stat(path)
        if not stat.S_ISREG(st.st_mode):
            raise OSError(0, "это не обычный файл")
        self.f = open(path, "rb")
        self.size = st.st_size
        self.map = mmap.mmap(self.f.fileno(), 0, access=mmap.ACCESS_READ) if self.size else b""
        sample = bytes(self.map[:65536])

        self.encoding = guess_encoding(sample)
        self.text_loaded_as = self.md_loaded_as = self.code_loaded_as = None
        self.lexer = syntax.lexer_for(path, sample.decode(self.encoding, errors="replace"))
        self.hl = None
        self.code_note = ""
        self.needle = ""
        self.hex_pos = 0                          # откуда искать дальше в hex

        mono = QFont(font) if font else QFontDatabase.systemFont(QFontDatabase.FixedFont)
        self.on_font_size = on_font_size          # сообщить наружу новый размер — запомнить в настройках
        self.text = QPlainTextEdit(readOnly=True)
        self.text.setFont(mono)
        self.text.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self.hexv = HexView(self.map, mono)
        # Markdown рендерит сам Qt (md4c внутри QTextDocument): заголовки, списки, таблицы,
        # [x]-задачи, код — без внешних зависимостей. Шрифт — обычный, размер — как у просмотрщика.
        self.mono = mono
        self.md = MdBrowser()
        self.md.setFont(QFont())                  # обычный шрифт; размер выставит _apply_size
        self.md.setOpenLinks(False)              # ссылки разбираем сами: http — в браузер, .md — тут же
        self.md.anchorClicked.connect(self._on_link)
        self.md.document().setBaseUrl(QUrl.fromLocalFile(os.path.dirname(os.path.abspath(path)) + "/"))
        self.code = QPlainTextEdit(readOnly=True)   # тот же виджет, что для текста, + раскраска
        self.code.setFont(mono)
        self.code.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        for w in (self.text, self.md, self.code, self.hexv):
            make_white(w)
            w.viewport().installEventFilter(self)  # Ctrl+колесо — масштаб
        self._apply_size(mono.pointSize() if mono.pointSize() > 0 else DEFAULT_SIZE)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.text)
        self.stack.addWidget(self.md)
        self.stack.addWidget(self.code)
        self.stack.addWidget(self.hexv)
        self.setCentralWidget(self.stack)

        self._build_menu()
        self._place()
        self.setWindowTitle(f"Просмотр — {title or path}")   # для файла с сервера — его адрес
        if looks_binary(sample):
            mode = "hex"
        elif os.path.splitext(path)[1].lower() in MD_EXT:
            mode = "md"
        elif self.lexer:
            mode = "code"
        else:
            mode = "text"
        self.set_mode(mode)

    def _place(self):
        """По центру экрана, где главное окно, 80% ширины и высоты."""
        p = self.parent()
        screen = (p.screen() if p is not None else None) or QGuiApplication.primaryScreen()
        a = screen.availableGeometry()
        w, h = int(a.width() * 0.8), int(a.height() * 0.8)
        self.setGeometry(a.x() + (a.width() - w) // 2, a.y() + (a.height() - h) // 2, w, h)

    # ---------- масштаб ----------
    def _apply_size(self, size):
        size = max(6, min(40, size))
        self.font_size = size
        self.mono.setPointSize(size)
        for w in (self.text, self.code):
            w.setFont(self.mono)
        self.hexv.set_font(self.mono)
        body = QFont(self.md.font())
        body.setPointSize(size)
        self.md.setFont(body)

    def zoom(self, delta):
        new = DEFAULT_SIZE if delta == 0 else self.font_size + delta
        if new != self.font_size:
            self._apply_size(new)
            self._status(f"шрифт {self.font_size} pt")
            if self.on_font_size:
                self.on_font_size(self.font_size)

    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.Wheel and ev.modifiers() & Qt.ControlModifier:
            self.zoom(1 if ev.angleDelta().y() > 0 else -1)
            return True                           # не даём QPlainTextEdit зумить по-своему (без запоминания)
        return super().eventFilter(obj, ev)

    # ---------- меню / клавиши ----------
    def _act(self, menu, title, keys, fn, checkable=False):
        a = QAction(title, self, checkable=checkable)
        a.setShortcuts([QKeySequence(k) for k in keys])
        a.triggered.connect(lambda _=False: fn())
        menu.addAction(a)
        return a

    def _build_menu(self):
        mb = self.menuBar()
        m = mb.addMenu("&Файл")
        self.a_pdf = self._act(m, "&Сохранить PDF…", ["Ctrl+S"], self.save_pdf)
        hook = getattr(self.host, "viewer_menu", None)
        if hook:                                  # пункты плагинов (API 6)
            try:
                hook(self, m)
            except Exception:                     # noqa: BLE001 — меню без плагинов лучше, чем без окна
                import traceback
                traceback.print_exc()
        m.addSeparator()
        self._act(m, "Закрыть", ["Esc", "F10"], self.close)

        m = mb.addMenu("&Вид")
        g = QActionGroup(self)
        self.a_text = self._act(m, "Текст", ["1"], lambda: self.set_mode("text"), True)
        # «2» — «красивый» вид: для кода подсветка, для остального — markdown
        self.a_md = self._act(m, "Подсветка кода / Markdown", ["2"],
                              lambda: self.set_mode("code" if self.lexer else "md"), True)
        self.a_hex = self._act(m, "Hex", ["3"], lambda: self.set_mode("hex"), True)
        for a in (self.a_text, self.a_md, self.a_hex):
            g.addAction(a)
        m.addSeparator()
        self.a_wrap = self._act(m, "Перенос строк", ["W"], self.toggle_wrap, True)
        self.a_wrap.setChecked(True)
        m.addSeparator()
        self._act(m, "Крупнее", ["Ctrl+=", "Ctrl++"], lambda: self.zoom(1))
        self._act(m, "Мельче", ["Ctrl+-"], lambda: self.zoom(-1))
        self._act(m, f"Обычный размер ({DEFAULT_SIZE} pt)", ["Ctrl+0"], lambda: self.zoom(0))

        m = mb.addMenu("&Кодировка")
        g = QActionGroup(self)
        self.enc_actions = {}
        for i, enc in enumerate(ENCODINGS):
            a = self._act(m, enc.upper(), [f"Ctrl+{i + 1}"], lambda e=enc: self.set_encoding(e), True)
            g.addAction(a)
            self.enc_actions[enc] = a
        self.enc_actions[self.encoding].setChecked(True)

        m = mb.addMenu("&Поиск")
        self._act(m, "Найти…", ["F7", "Ctrl+F"], self.find)
        self._act(m, "Найти далее", ["F3"], lambda: self.find_next(False))
        self._act(m, "Найти назад", ["Shift+F3"], lambda: self.find_next(True))

    def retheme(self):
        """Сменилась тема: перекрасить фон и заново построить «красивые» виды (подложки, подсветка)."""
        for w in (self.text, self.md, self.code, self.hexv):
            make_white(w)
        cur = self.stack.currentWidget()
        pos = cur.verticalScrollBar().value() if hasattr(cur, "verticalScrollBar") else 0
        self.md_loaded_as = self.code_loaded_as = None
        self.set_mode(self.mode)
        if hasattr(cur, "verticalScrollBar"):
            cur.verticalScrollBar().setValue(pos)
        self.hexv.viewport().update()

    # ---------- режимы ----------
    def set_mode(self, mode):
        self.mode = mode
        if mode == "text":
            self._load_text()
            self.stack.setCurrentWidget(self.text)
            self.a_text.setChecked(True)
        elif mode == "md":
            self._load_md()
            self.stack.setCurrentWidget(self.md)
            self.a_md.setChecked(True)
        elif mode == "code":
            self._load_code()
            self.stack.setCurrentWidget(self.code)
            self.a_md.setChecked(True)
        else:
            self.stack.setCurrentWidget(self.hexv)
            self.a_hex.setChecked(True)
        self.a_pdf.setEnabled(mode == "md")
        self.stack.currentWidget().setFocus()
        self._status()

    def _load_text(self):
        if self.text_loaded_as == self.encoding:
            return
        raw = bytes(self.map[:TEXT_LIMIT])
        self.text.setPlainText(raw.decode(self.encoding, errors="replace"))
        self.text_loaded_as = self.encoding

    def _load_md(self):
        if self.md_loaded_as == self.encoding:
            return
        raw = bytes(self.map[:TEXT_LIMIT])
        self.md.setMarkdown(raw.decode(self.encoding, errors="replace"))
        self._shade_code()
        self.md_loaded_as = self.encoding

    def _shade_code(self, doc=None):
        """Qt рендерит `код` и ```блоки``` моноширинным шрифтом, но без фона и отступов. Добавляем:
        - блок кода (подряд идущие строки — у Qt это отдельные абзацы) переносим в рамку QTextFrame
          с фоном и внутренним отступом; если у ``` указан язык — красим pygments;
        - `инлайн-коду` — серую подложку и по тонкому пробелу (U+2009) с той же подложкой по краям:
          у символов нет padding, а так текст не прилипает к краю фона. При копировании они убираются.
        Сначала собираем диапазоны, потом правим с конца документа: вставка сдвигает позиции дальше."""
        doc = doc or self.md.document()
        groups, spans = [], []                  # groups: [первый, последний блок, язык]
        b = doc.begin()
        while b.isValid():
            bf = b.blockFormat()
            ranges = [r for r in b.textFormats() if self._is_mono(r.format)]
            # BlockCodeLanguage (пусть пустой) Qt ставит и ```блокам, и блокам с отступом в 4 пробела;
            # строка целиком из `кода` (в том числе ячейка таблицы) — это инлайн, не блок
            if bf.hasProperty(QTextFormat.BlockCodeFence) or bf.hasProperty(QTextFormat.BlockCodeLanguage):
                lang = bf.stringProperty(QTextFormat.BlockCodeLanguage)
                g = groups[-1] if groups else None
                if g and g[1].next() == b and g[2] == lang:
                    g[1] = b
                else:
                    groups.append([b, b, lang])
            else:
                spans += [(b.position() + r.start, r.length) for r in ranges]
            b = b.next()
        edits = [(first.position(), "block", (first, last, lang)) for first, last, lang in groups] + \
                [(start, "span", n) for start, n in spans]
        cur = QTextCursor(doc)
        cur.beginEditBlock()
        for pos, kind, arg in sorted(edits, key=lambda e: e[0], reverse=True):
            if kind == "span":
                self._pad_inline(cur, pos, arg)
            else:
                self._code_frame(cur, *arg)
        cur.endEditBlock()

    @staticmethod
    def _pad_inline(cur, start, n):
        cfmt = QTextCharFormat()
        cfmt.setBackground(C.INLINE_CODE_BG)
        cur.setPosition(start)
        cur.setPosition(start + n, QTextCursor.KeepAnchor)
        cur.mergeCharFormat(cfmt)
        mono = cur.charFormat()                 # формат последнего символа фрагмента
        cur.setPosition(start + n)
        cur.insertText(INLINE_PAD, mono)
        cur.setPosition(start + 1)
        mono = cur.charFormat()                 # формат первого символа
        cur.setPosition(start)
        cur.insertText(INLINE_PAD, mono)

    def _code_frame(self, cur, first, last, lang):
        text = "\n".join(_block_texts(first, last))
        start, end = first.position(), last.position() + last.length() - 1
        lx = syntax.lexer_by_name(lang) if lang else None
        if lx and len(text) <= syntax.HIGHLIGHT_LIMIT:
            table, cache = syntax.style_table(), {}
            b, line = first, 0
            for ln, items in sorted(syntax.token_spans(text, lx).items()):
                while line < ln:
                    b, line = b.next(), line + 1
                for col, n, ttype in items:
                    f = cache.get(ttype)
                    if f is None:
                        f = cache[ttype] = _token_format(table, ttype)
                    cur.setPosition(b.position() + col)
                    cur.setPosition(b.position() + col + n, QTextCursor.KeepAnchor)
                    cur.mergeCharFormat(f)
        ff = QTextFrameFormat()
        ff.setBackground(C.CODE_BLOCK_BG)
        ff.setBorder(1)
        ff.setBorderBrush(C.CODE_BORDER)
        ff.setBorderStyle(QTextFrameFormat.BorderStyle_Solid)
        ff.setPadding(CODE_PADDING)
        ff.setTopMargin(2)
        ff.setBottomMargin(2)
        cur.setPosition(start)
        cur.setPosition(end, QTextCursor.KeepAnchor)
        cur.insertFrame(ff)                     # выделение переезжает внутрь рамки

    @staticmethod
    def _is_mono(fmt):
        if fmt.fontFixedPitch():
            return True
        fams = fmt.fontFamilies() or []
        fixed = QFontDatabase.systemFont(QFontDatabase.FixedFont).family()
        return any(f == fixed or "mono" in f.lower() or "courier" in f.lower() for f in fams)

    def _load_code(self):
        if self.code_loaded_as == self.encoding:
            return
        raw = bytes(self.map[:TEXT_LIMIT])
        text = syntax.normalize(raw.decode(self.encoding, errors="replace"))
        if self.hl:
            self.hl.setDocument(None)            # старую раскраску — отцепить
            self.hl = None
        self.code.setPlainText(text)
        if len(raw) > syntax.HIGHLIGHT_LIMIT:
            self.code_note = f"файл больше {syntax.HIGHLIGHT_LIMIT >> 20} МБ — без подсветки"
        else:
            self.code_note = ""
            self.hl = TokenHighlighter(self.code.document(), syntax.token_spans(text, self.lexer),
                                       syntax.style_table())
        self.code_loaded_as = self.encoding

    def _on_link(self, url: QUrl):
        if url.scheme() in ("http", "https", "mailto", "ftp"):
            QDesktopServices.openUrl(url)
            return
        target = url.toLocalFile() if url.isLocalFile() else url.path()
        if not target:                            # чистый #якорь
            if url.fragment():
                self.md.scrollToAnchor(url.fragment())
            return
        if not os.path.isabs(target):
            target = os.path.join(os.path.dirname(os.path.abspath(self.path)), target)
        target = os.path.normpath(target)
        if os.path.isfile(target):
            ViewerWindow(target, self.parent(), font=self.mono,
                         on_font_size=self.on_font_size).show()   # соседний .md — в новом окне
        else:
            self._status(f"ссылка не найдена: {target}")

    # ---------- Файл → Сохранить PDF (средствами Qt, без внешних программ) ----------
    def decoded_text(self) -> str:
        return bytes(self.map[:TEXT_LIMIT]).decode(self.encoding, errors="replace")

    def ask_save_path(self, title, name, filt=""):
        """Диалог «Сохранить как»; папка запоминается (общая для PDF ядра и плагинов)."""
        h = self.host
        folder = (h.settings.get("save_dir") if h else "") or ""
        if not os.path.isdir(folder):
            # локальный файл — рядом с ним; копия с сервера / текст плагина (есть title) — домой
            folder = os.path.dirname(os.path.abspath(self.path)) if self.source == self.path \
                else os.path.expanduser("~")
        path, _ = QFileDialog.getSaveFileName(self, title, os.path.join(folder, name), filt)
        if path and h:
            h.settings["save_dir"] = os.path.dirname(path)
            h.save_settings()
        return path or None

    def pdf_name(self):
        base = os.path.basename(self.source.rstrip("/")) or "document"
        return os.path.splitext(base)[0] + ".pdf"

    def save_pdf(self):
        if self.mode != "md":
            self._status("PDF — из вида Markdown (2)")
            return
        path = self.ask_save_path("Сохранить PDF", self.pdf_name(), "PDF (*.pdf)")
        if not path:
            return
        if not path.lower().endswith(".pdf"):
            path += ".pdf"
        try:
            write_pdf(self.print_document(), path, os.path.basename(self.source))
        except OSError as e:
            QMessageBox.warning(self, "Сохранить PDF", f"Не удалось записать:\n{path}\n\n{e.strerror or e}")
            return
        self._status(f"PDF сохранён: {path}")

    def print_document(self) -> QTextDocument:
        """Markdown, сверстанный заново для бумаги: светлые подложки и подсветка (даже в тёмной теме),
        текст PDF_FONT_SIZE pt, картинки — относительно файла."""
        with theme.light_colors():
            b = MdBrowser()                       # картинки грузит QTextBrowser.loadResource — нужен он
            b.document().setBaseUrl(self.md.document().baseUrl())
            f = QFont(self.md.font())
            f.setPointSize(self.PDF_FONT_SIZE)
            b.document().setDefaultFont(f)
            b.setMarkdown(self.decoded_text())
            self._shade_code(b.document())
            _wrap_code(b.document())
        doc = b.document()
        doc.setParent(None)                       # документ живёт дольше временного виджета
        b.deleteLater()
        return doc

    def set_encoding(self, enc):
        self.encoding = enc
        self.enc_actions[enc].setChecked(True)
        if self.mode == "text":
            self._load_text()
        elif self.mode == "md":
            self._load_md()
        elif self.mode == "code":
            self._load_code()
        self._status()

    def toggle_wrap(self):
        mode = QPlainTextEdit.WidgetWidth if self.a_wrap.isChecked() else QPlainTextEdit.NoWrap
        self.text.setLineWrapMode(mode)
        self.code.setLineWrapMode(mode)

    def _status(self, extra=""):
        names = {"text": "текст (1)", "md": "markdown (2)", "hex": "hex (3)",
                 "code": f"подсветка: {self.lexer.name if self.lexer else ''} (2)"}
        parts = [f"{self.size:,} байт".replace(",", " "), self.encoding.upper(), names[self.mode]]
        if self.mode == "code" and self.code_note:
            parts.append(self.code_note)
        if self.mode in ("text", "md", "code") and self.size > TEXT_LIMIT:
            parts.append(f"показаны первые {TEXT_LIMIT >> 20} МБ — весь файл в hex (3)")
        if extra:
            parts.append(extra)
        self.statusBar().showMessage("   |   ".join(parts))

    # ---------- поиск ----------
    def find(self):
        s, ok = QInputDialog.getText(self, "Поиск", "Искать:", text=self.needle)
        if ok and s:
            self.needle = s
            self.hex_pos = self.hexv.top_offset()
            self.find_next(False, first=True)

    def find_next(self, backward, first=False):
        if not self.needle:
            self.find()
            return
        if self.mode == "hex":
            found = self._find_hex(backward, first)
        else:                                     # QPlainTextEdit и QTextBrowser ищут одинаково
            found = self._find_text({"text": self.text, "md": self.md, "code": self.code}[self.mode], backward)
        self._status("" if found else f"«{self.needle}» не найдено")

    def _find_text(self, w, backward):
        def go():
            if backward:
                return w.find(self.needle, QTextDocument.FindBackward)
            return w.find(self.needle)
        if go():
            return True
        # дошли до края — пробуем с другого конца
        cur = w.textCursor()
        cur.movePosition(QTextCursor.End if backward else QTextCursor.Start)
        w.setTextCursor(cur)
        return go()

    def _find_hex(self, backward, first):
        nb = self.needle.encode(self.encoding, errors="replace")
        if not self.size:
            return False
        if backward:
            pos = self.map.rfind(nb, 0, max(0, self.hex_pos - 1 + len(nb)))
        else:
            pos = self.map.find(nb, self.hex_pos if first else self.hex_pos + 1)
        if pos < 0:
            return False
        self.hex_pos = pos
        self.hexv.highlight = (pos, len(nb))
        self.hexv.scroll_to_offset(pos)
        return True

    def closeEvent(self, e):
        self.hexv.data = b""                 # отцепить view до закрытия mmap
        self.hexv.size = 0
        if isinstance(self.map, mmap.mmap):
            self.map.close()
        self.f.close()
        super().closeEvent(e)


def _wrap_code(doc):
    """На бумаге нет горизонтальной прокрутки: длинные строки кода переносим, а не обрезаем."""
    cur = QTextCursor(doc)
    b = doc.begin()
    while b.isValid():
        f = b.blockFormat()
        if f.nonBreakableLines():
            f.setNonBreakableLines(False)
            cur.setPosition(b.position())
            cur.setBlockFormat(f)
        b = b.next()


def write_pdf(doc: QTextDocument, path: str, title: str = ""):
    """QTextDocument -> PDF (A4, поля 15 мм). Пишем во временный файл рядом и подменяем:
    не дописанный PDF не затрёт прежний."""
    folder = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".tclinux-", suffix=".pdf", dir=folder)
    os.close(fd)
    try:
        w = QPdfWriter(tmp)
        w.setPageSize(QPageSize(QPageSize.A4))
        w.setPageMargins(QMarginsF(15, 15, 15, 15), QPageLayout.Millimeter)
        w.setTitle(title)
        w.setCreator("TCLinux")
        doc.print_(w)
        del w                                     # файл дописывается при уничтожении
        if os.path.getsize(tmp) == 0:
            raise OSError(0, "Qt не смог записать PDF")
        os.chmod(tmp, 0o666 & ~_umask())
        os.replace(tmp, path)
        tmp = None
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _umask():
    m = os.umask(0)
    os.umask(m)
    return m
