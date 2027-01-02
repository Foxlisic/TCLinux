"""Консоль внутри программы (Ctrl+O — вкладкой, Ctrl+Shift+O — на всё окно): оболочка пользователя в псевдотерминале, экран — vt.Screen.

Shell — запуск и обмен байтами, без знания о рисовании; Console — виджет: рисует, переводит клавиши и мышь
в последовательности xterm, выделяет, прокручивает историю. Пока фокус здесь, клавиши идут программе в
консоли, а не командам главного окна: себе оставляем только Ctrl+W, Ctrl+Shift+O, Ctrl+Shift+C/V, Shift+Insert,
Shift+PgUp/PgDn/Home/End и Ctrl+колесо; во вкладке (tabbed) — ещё Alt+←/→, Ctrl+Tab, Ctrl+Shift+Tab,
Ctrl+Shift+←/→. F9…F12 и Ctrl+F9 отдаём плагинам, пока оболочка ждёт команду. В полноэкранных программах (vim, nano, htop)
Ctrl+W и Alt+←/→ — их; там работают Ctrl+Shift+W и Ctrl+Tab.
"""
import errno
import fcntl
import os
import pty
import shlex
import signal
import struct
import subprocess
import sys
import termios

from PySide6.QtCore import QDeadlineTimer, QElapsedTimer, QEvent, QObject, QPoint, QRect, QSocketNotifier, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QGuiApplication, QPainter
from PySide6.QtWidgets import QAbstractScrollArea, QMenu

import vt
from menukeys import _SWAP

READ = 32768                          # за раз: между порциями окно успевает жить даже при потоке вывода
COLORS16 = ("#3A3D42 #E06C60 #6CC070 #D8A657 #6CA0E8 #C586C0 #4FB9C4 #D0D0D0 "
          "#7D8085 #FF8A80 #8FE388 #FFD479 #8FBCFF #E3A3E8 #7FE0EA #FFFFFF").split()
FG, BG = QColor("#FFFFFF"), QColor("#000000")          # в любой теме: чёрное — значит, консоль
SELECT = QColor(70, 120, 200, 130)
# управляющим терминалом псевдотерминал должен сделать сам потомок. Отдельный крошечный Python вместо
# preexec_fn: код между fork и exec в программе с потоками может зависнуть
CHILD = ("import fcntl,os,sys,termios;fcntl.ioctl(0,termios.TIOCSCTTY,0);"
         "os.execvp(sys.argv[1],sys.argv[1:])")


class Shell(QObject):
    output = Signal(bytes)
    finished = Signal()

    def __init__(self, cwd, cols, rows, cmd=None, parent=None):
        super().__init__(parent)
        cmd = cmd or [os.environ.get("SHELL") or "/bin/bash"]
        env = {k: v for k, v in os.environ.items() if k not in ("LINES", "COLUMNS", "TMUX", "WINDOWID")}
        env.update(TERM="xterm-256color", COLORTERM="truecolor", TERM_PROGRAM="TCLinux")
        self.fd, slave = pty.openpty()
        try:
            self._size(cols, rows)
            self.proc = subprocess.Popen([sys.executable, "-I", "-S", "-c", CHILD, *cmd], cwd=cwd, env=env,
                                         stdin=slave, stdout=slave, stderr=slave, start_new_session=True)
        except BaseException:
            os.close(self.fd)
            raise
        finally:
            os.close(slave)
        os.set_blocking(self.fd, False)
        self._queue = b""
        self._in = QSocketNotifier(self.fd, QSocketNotifier.Read, self)
        self._in.activated.connect(self._read)
        self._out = QSocketNotifier(self.fd, QSocketNotifier.Write, self)
        self._out.setEnabled(False)
        self._out.activated.connect(self._flush)

    def _size(self, cols, rows):
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def resize(self, cols, rows):
        if self.fd >= 0:
            self._size(cols, rows)

    def _read(self, *_):
        if self.fd < 0:
            return
        try:
            data = os.read(self.fd, READ)
        except BlockingIOError:
            return
        except OSError as e:                          # EIO — все программы терминала завершились
            if e.errno != errno.EIO:
                raise
            data = b""
        if data:
            self.output.emit(data)
        else:
            self.close()
            self.finished.emit()

    def write(self, data: bytes):
        if self.fd >= 0 and data:
            self._queue += data
            self._flush()

    def _flush(self, *_):
        """Большая вставка уходит частями: программа может читать медленно, окно ждать не должно."""
        while self._queue and self.fd >= 0:
            try:
                n = os.write(self.fd, self._queue[:4096])
            except BlockingIOError:
                break
            except OSError:
                self._queue = b""
                break
            self._queue = self._queue[n:]
        if self.fd >= 0:
            self._out.setEnabled(bool(self._queue))

    # ---------- состояние ----------
    def group(self):
        """Группа процессов на переднем плане (сама оболочка или запущенная из неё команда)."""
        try:
            return os.tcgetpgrp(self.fd) if self.fd >= 0 else 0
        except OSError:
            return 0

    def busy(self):
        g = self.group()
        return bool(g) and g != self.proc.pid

    def running(self):
        """Имя выполняемой команды или ''."""
        g = self.group()
        if not g or g == self.proc.pid:
            return ""
        try:
            with open(f"/proc/{g}/comm", encoding="utf-8", errors="replace") as f:
                return f.read().strip()
        except OSError:
            return "команда"

    def cwd(self):
        try:
            path = os.readlink(f"/proc/{self.proc.pid}/cwd")
        except OSError:
            return ""
        return path if os.path.isdir(path) else ""    # «… (deleted)» — каталог удалили

    def close(self):
        """Закрыть терминал: программы в нём получают SIGHUP, как при закрытии окна терминала."""
        if self.fd < 0:
            return
        self._in.setEnabled(False)
        self._out.setEnabled(False)
        groups = {self.proc.pid, self.group()} - {0}
        os.close(self.fd)
        self.fd = -1
        for g in groups:
            for sig in (signal.SIGHUP, signal.SIGCONT):
                try:
                    os.killpg(g, sig)
                except OSError:
                    pass
        try:
            self.proc.wait(0.3)
        except subprocess.TimeoutExpired:
            pass                                       # доживёт сам; зомби уберёт следующий Popen


class RemoteShell(Shell):
    """ssh на сервер. Что делает оболочка там, отсюда не видно — узнаём по меткам перед приглашением
    (settings.ssh_shell_command): ready — метки идут (bash), here — каталог, waiting — команду отправили,
    приглашения ещё не было."""
    ready = waiting = False
    here = ""

    def mark(self, path):
        self.ready, self.waiting, self.here = True, False, path

    def write(self, data):
        if b"\r" in data:
            self.waiting = True
        super().write(data)

    def logged_in(self):
        """Вход завершён: ssh перевёл терминал в «сырой» режим. До того там вопрос о ключе или пароле —
        печатать команды туда нельзя."""
        try:
            return self.fd >= 0 and not termios.tcgetattr(self.fd)[3] & termios.ICANON
        except termios.error:
            return False

    def busy(self):
        return self.fd >= 0 and self.ready and self.waiting

    def running(self):
        return "команда на сервере" if self.busy() else ""

    def cwd(self):
        return self.here


KEYS = {Qt.Key_Up: "A", Qt.Key_Down: "B", Qt.Key_Right: "C", Qt.Key_Left: "D", Qt.Key_Home: "H", Qt.Key_End: "F"}
TILDE = {Qt.Key_Insert: 2, Qt.Key_Delete: 3, Qt.Key_PageUp: 5, Qt.Key_PageDown: 6, Qt.Key_F5: 15, Qt.Key_F6: 17,
         Qt.Key_F7: 18, Qt.Key_F8: 19, Qt.Key_F9: 20, Qt.Key_F10: 21, Qt.Key_F11: 23, Qt.Key_F12: 24}
F1_4 = {Qt.Key_F1: "P", Qt.Key_F2: "Q", Qt.Key_F3: "R", Qt.Key_F4: "S"}


def latin(key):
    """Клавиша -> латинский символ на ней в любой раскладке: Ctrl+С (русская) — это Ctrl+C."""
    if not 0x20 <= key < 0x3000:
        return ""
    c = chr(key).lower()
    return c if c.isascii() else _SWAP.get(c, "")


def encode_key(key, mods, text, app_cursor=False):
    """Нажатие -> байты для программы (как у xterm) или None, если клавиша ничего не шлёт."""
    shift, alt, ctrl = (bool(mods & m) for m in (Qt.ShiftModifier, Qt.AltModifier, Qt.ControlModifier))
    mod = 1 + shift + 2 * alt + 4 * ctrl
    esc = b"\x1b" if alt else b""
    if key in KEYS:
        if mod > 1:
            return f"\x1b[1;{mod}{KEYS[key]}".encode()
        return ("\x1bO" if app_cursor else "\x1b[").encode() + KEYS[key].encode()
    if key in TILDE:
        return f"\x1b[{TILDE[key]}{f';{mod}' if mod > 1 else ''}~".encode()
    if key in F1_4:
        return (f"\x1b[1;{mod}{F1_4[key]}" if mod > 1 else f"\x1bO{F1_4[key]}").encode()
    if key in (Qt.Key_Return, Qt.Key_Enter):
        return esc + b"\r"
    if key == Qt.Key_Backspace:
        return esc + (b"\x08" if ctrl else b"\x7f")
    if key == Qt.Key_Backtab or key == Qt.Key_Tab and shift:
        return b"\x1b[Z"
    if key == Qt.Key_Tab:
        return esc + b"\t"
    if key == Qt.Key_Escape:
        return esc + b"\x1b"
    if ctrl:
        c = latin(key)
        if "a" <= c <= "z" and len(c) == 1:
            return esc + bytes((ord(c) - 96,))
        code = {" ": 0, "@": 0, "2": 0, "[": 27, "3": 27, "\\": 28, "4": 28, "]": 29, "5": 29, "^": 30, "6": 30,
                "_": 31, "-": 31, "/": 31, "7": 31, "8": 127}.get(c)
        return None if code is None else esc + bytes((code,))
    if text and (text >= " " and text != "\x7f"):
        if alt and not text.isascii():
            text = latin(key) or text                  # Alt+Б в русской раскладке — Alt+, у bash ничего не значит
        return esc + text.encode("utf-8", "replace")
    return None


class Console(QAbstractScrollArea):
    leave = Signal()                                   # Ctrl+Shift+O
    closed = Signal()                                  # оболочка завершилась
    zoomed = Signal(int)                               # новый размер шрифта
    command = Signal(str)                              # клавиша для программы: "next", "prev", "close", "left", "right", "again"
    started = Signal()                                 # что-то выполняется (заметили опросом)
    done = Signal(str)                                 # команда закончилась; имя — если заметили, какая
    moved = Signal(str)                                # оболочка перешла в каталог
    refused = Signal(str)                              # run() не смог запустить — почему
    raw_keys = True                                    # menukeys: Alt+буква — программе, а не в меню

    def __init__(self, font, lines=10_000, parent=None):
        super().__init__(parent)
        self.lines = lines
        self.shell = None
        self.screen = vt.Screen(80, 24, lines)
        self.dirty = False                             # в строке оболочки что-то набрано и не отправлено
        self.follow, self._top = True, 0               # держимся низа; иначе — номер верхней строки (сквозной)
        self.sel = None                                # ((строка, столбец), (…)) — сквозные номера
        self._drag = self._unit = None
        self.tabbed = False
        self.alone = lambda: False                     # вкладка одна: Alt+←/→ — оболочке
        self.boot = None                               # как запустить оболочку, если не просто start(каталог)
        self.ended = False                             # ssh не удался: экран оставлен, Enter — ещё раз
        self._entered = self._was_busy = False         # нажали Enter; была занята при прошлом опросе
        self._name = self._dir = ""
        self._todo = None                              # (команда, каталог, крайний срок) — ждёт приглашения
        self._quiet = QElapsedTimer()
        self._fed = False
        self._watch = QTimer(self, interval=300)
        self._watch.timeout.connect(self._poll)
        self._try = QTimer(self, interval=30)
        self._try.timeout.connect(self._run_when_ready)
        self._pressed = Qt.NoButton
        self._preedit = ""
        self._wheel = 0
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAttribute(Qt.WA_InputMethodEnabled)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.viewport().setCursor(Qt.IBeamCursor)
        self.viewport().setMouseTracking(True)
        self.viewport().setAttribute(Qt.WA_OpaquePaintEvent)
        self.verticalScrollBar().valueChanged.connect(self._scrolled)
        self._paint_later = QTimer(self, singleShot=True, interval=16)
        self._paint_later.timeout.connect(self._refresh)
        self.set_font(font)
        self._make_palette()

    # ---------- оболочка ----------
    def start(self, cwd, cmd=None, token=""):
        """Запустить оболочку (если ещё не работает) в каталоге cwd. token — это ssh с метками (RemoteShell)."""
        if self.shell is not None:
            return
        cols, rows = self._grid()
        self.screen = vt.Screen(cols, rows, self.lines, reply=lambda b: self.shell and Shell.write(self.shell, b),
                                on_osc=lambda num, arg: self._mark(num, arg, token))
        self.ended = False
        self.screen.colors, self._brushes = self._base, {}
        self.sel, self.follow, self.dirty = None, True, False
        self.shell = (RemoteShell if token else Shell)(cwd, cols, rows, cmd, self)
        self.shell.output.connect(self._output)
        self.shell.finished.connect(self._finished)
        self._entered = self._was_busy = self._fed = False
        self._name, self._dir = "", "" if token else cwd
        self._quiet.start()
        self._watch.start()
        self._refresh()

    def _mark(self, num, arg, token):
        if num == "7777" and token and arg.startswith(token + ";") and self.shell is not None:
            self.shell.mark(arg[len(token) + 1:])

    def remote(self):
        return isinstance(self.shell, RemoteShell)

    def _output(self, data):
        self.screen.feed(data)
        self._fed = True
        self._quiet.restart()
        if not self._paint_later.isActive():
            self._paint_later.start()

    # ---------- что делает оболочка ----------
    def _poll(self):
        sh = self.shell
        if sh is None:
            return
        if sh.busy():
            self._name = sh.running() or self._name
            if not self._was_busy:
                self._was_busy = True
                self.started.emit()
            return
        cwd = sh.cwd()
        if cwd and cwd != self._dir:
            self._dir = cwd
            self.moved.emit(cwd)
        if self._was_busy or self._entered and self._quiet.elapsed() > 100:
            if self._was_busy:
                self.dirty = False
            name = self._name if self._was_busy else ""
            self._was_busy = self._entered = False
            self._name = ""
            self.done.emit(name)

    def available(self):
        """Можно дать команду: оболочка ждёт и в строке пусто (или ещё не запущена)."""
        return self._todo is None and not self.ended and (
            self.shell is None or not self.dirty and not self.shell.busy()
            and (not self.remote() or self.shell.logged_in()))

    def run(self, line, cwd=None):
        """Выполнить команду в каталоге cwd, как если бы её набрали. Сначала cd, потом дождаться приглашения:
        набранное заранее оболочка показала бы дважды. Не перешли в каталог — не запускаем."""
        if self.shell is None:
            self.boot() if self.boot else self.start(cwd or os.path.expanduser("~"))
        elif cwd and not self._at(cwd) and (not self.remote() or self.shell.ready):
            self.change_dir(cwd)
        self._todo = (line, cwd, QDeadlineTimer(60_000 if self.remote() else 5000))   # на сервер ещё войти
        self._quiet.restart()
        self._try.start()

    def _at(self, path):
        here = self.shell.cwd() if self.shell is not None else ""
        return here == path if self.remote() else os.path.realpath(here or "/") == os.path.realpath(path)

    def _run_when_ready(self):
        line, cwd, limit = self._todo
        sh = self.shell
        late = limit.hasExpired()
        if sh is None:
            self._try.stop()
            self._todo = None
            return
        if self.remote() and not sh.ready and sh.logged_in() and self._fed and self._quiet.elapsed() > 1500:
            # меток нет (zsh, fish): каталог проверит сама команда
            self._try.stop()
            self._todo = None
            self.send((f"cd {shlex.quote(cwd)} && " if cwd else "").encode() + line.encode() + b"\r")
            return
        if self.remote() and sh.ready and cwd and not self._at(cwd) and not sh.busy() and not late:
            self.change_dir(cwd)
            return
        there = not cwd or self._at(cwd)
        ready = there and not sh.busy() and self._fed and self._quiet.elapsed() > 80
        if not ready and not late:
            return
        self._try.stop()
        self._todo = None
        if not there or sh.busy():
            self.refused.emit(f"Не запущено: «{line}» — консоль не перешла в {cwd}" if not there else
                              f"Не запущено: «{line}» — консоль занята")
            return
        self.dirty, self._entered = False, True
        self.send(line.encode("utf-8", "surrogateescape") + b"\r")

    def _finished(self):
        self._watch.stop()
        failed = self.remote() and self.shell.proc.poll() not in (0, None) and not self.shell.ready
        lost = self.remote() and self.shell.proc.poll() == 255
        self.shell.deleteLater()
        self.shell = None
        if failed or lost:                             # сообщение ssh должно остаться на экране
            self.ended = True
            self.screen.feed("\r\n\x1b[1;33m[соединения нет]\x1b[0m Enter — ещё раз, Ctrl+W — закрыть\r\n".encode())
            self._refresh()
            return
        self.closed.emit()

    def stop(self):
        self._watch.stop()
        self._try.stop()
        self._todo = None
        if self.shell is not None:
            self.shell.close()
            self.shell.deleteLater()
            self.shell = None

    def send(self, data: bytes):
        if self.shell is not None:
            self.shell.write(data)
            self.sel = None
            self.to_bottom()

    def change_dir(self, path):
        """Перейти в каталог — только если оболочка ждёт команду и в строке пусто. -> True, если команда ушла.
        Пробел в начале — чтобы не засорять историю (bash и zsh это умеют)."""
        if self.shell is None or self.dirty or self.shell.busy() or self.remote() and not self.shell.ready:
            return False
        self.send(b" cd -- " + shlex.quote(path).encode("utf-8", "surrogateescape") + b"\r")
        return True

    # ---------- размеры ----------
    def set_font(self, font):
        f = QFont(font)
        f.setStyleHint(QFont.Monospace)
        f.setKerning(False)
        adv = QFontMetricsF(f).horizontalAdvance("M" * 20) / 20
        self.cw = max(1, round(adv))
        f.setLetterSpacing(QFont.AbsoluteSpacing, self.cw - adv)       # ширина ячейки — целая: столбцы не плывут
        m = QFontMetricsF(f)
        self.chh, self.asc = max(1, round(m.height())), round(m.ascent())
        self._fonts, self._brushes = {}, {}
        for bold in (False, True):
            for italic in (False, True):
                g = QFont(f)
                g.setBold(bold)
                g.setItalic(italic)
                self._fonts[bold, italic] = g
        self.font_size = f.pointSize()
        self._base_font = QFont(font)
        self._fit()
        self.viewport().update()

    def zoom(self, delta):
        f = QFont(self._base_font)
        size = max(6, min(40, self.font_size + delta))
        if size != self.font_size:
            f.setPointSize(size)
            self.set_font(f)
            self.zoomed.emit(size)

    def _grid(self):
        vp = self.viewport()
        return max(2, (vp.width() - 4) // self.cw), max(1, (vp.height() - 2) // self.chh)

    def _fit(self):
        if not self.isVisible():
            return                                     # спрятана — прежний размер: программы не перерисовываются зря
        cols, rows = self._grid()
        if (cols, rows) != (self.screen.cols, self.screen.rows):
            self.sel = None
            self.screen.resize(cols, rows)
            if self.shell is not None:
                self.shell.resize(cols, rows)
        self._refresh()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit()

    def showEvent(self, e):
        super().showEvent(e)
        self._fit()

    # ---------- прокрутка ----------
    def _first(self):
        """Сквозной номер самой старой строки, которая ещё хранится."""
        return self.screen.pushed - len(self.screen.history)

    def _refresh(self):
        bar, s = self.verticalScrollBar(), self.screen
        h = 0 if s.alt else len(s.history)
        bar.blockSignals(True)
        bar.setRange(0, h)
        bar.setPageStep(s.rows)
        if self.follow or s.alt:
            bar.setValue(h)
        else:
            bar.setValue(max(0, self._top - self._first()))
        bar.blockSignals(False)
        self.viewport().update()

    def _scrolled(self, v):
        self.follow = v >= self.verticalScrollBar().maximum()
        self._top = self._first() + v
        self.viewport().update()

    def to_bottom(self):
        if not self.follow:
            self.follow = True
            self._refresh()

    def _view_top(self):
        """Номер (в screen.line) верхней видимой строки."""
        s = self.screen
        return len(s.history) if s.alt else self.verticalScrollBar().value()

    # ---------- цвета и рисование ----------
    def _make_palette(self):
        self._base = (FG.name(), BG.name())
        self.screen.colors = self._base
        pal = [QColor(x) for x in COLORS16]
        step = (0, 95, 135, 175, 215, 255)
        pal += [QColor(step[r], step[g], step[b]) for r in range(6) for g in range(6) for b in range(6)]
        pal += [QColor(8 + i * 10, 8 + i * 10, 8 + i * 10) for i in range(24)]
        self._palette = pal
        self._brushes = {}
        self.viewport().update()

    def _color(self, c, default):
        if c is None:
            return default
        return QColor.fromRgb(c & 0xFFFFFF) if c & vt.RGB else self._palette[c]

    def _look(self, attr):
        """Номер оформления -> (цвет текста, цвет фона или None, шрифт, подчеркнуть, зачеркнуть)."""
        look = self._brushes.get((id(self.screen), attr))
        if look is None:
            fg, bg, fl = self.screen.styles[attr]
            text = self._color(fg, FG)
            back = None if bg is None else self._color(bg, BG)
            if fl & vt.REVERSE:
                text, back = back or BG, text
            if fl & vt.DIM:
                b = back or BG
                text = QColor(*((a + 2 * c) // 3 for a, c in zip(b.getRgb()[:3], text.getRgb()[:3])))
            if fl & vt.HIDDEN:
                text = back or BG
            look = (text, back, self._fonts[bool(fl & vt.BOLD), bool(fl & vt.ITALIC)], fl & vt.UNDER, fl & vt.STRIKE)
            self._brushes[id(self.screen), attr] = look
        return look

    def paintEvent(self, e):
        p = QPainter(self.viewport())
        p.fillRect(e.rect(), BG)
        s, top = self.screen, self._view_top()
        base = self._first()
        y1, y2 = e.rect().top() // self.chh, min(s.rows, e.rect().bottom() // self.chh + 1)
        sel = sorted(self.sel) if self.sel else None
        for row in range(max(0, y1), y2):
            n = top + row
            if n >= s.total():
                break
            self._paint_line(p, s.line(n), 2, 1 + row * self.chh)
            if sel and sel[0][0] <= base + n <= sel[1][0]:
                a = sel[0][1] if base + n == sel[0][0] else 0
                b = sel[1][1] if base + n == sel[1][0] else s.cols
                p.fillRect(2 + a * self.cw, 1 + row * self.chh, (b - a) * self.cw, self.chh, SELECT)
        self._paint_cursor(p, top)
        p.end()

    def _paint_line(self, p, ln, x0, y):
        ch, at = ln.ch, ln.at
        n, cw, h = min(len(ch), self.screen.cols), self.cw, self.chh
        x = 0
        one = isinstance(at, int)                      # строка из истории одного цвета
        while x < n:
            a = at if one else at[x]
            e = n if one else x + 1
            if not one:
                while e < n and at[e] == a:
                    e += 1
            text, back, font, under, strike = self._look(a)
            if back is not None:
                p.fillRect(x0 + x * cw, y, (e - x) * cw, h, back)
            run = "".join(ch[x:e])
            if not run.isspace():
                p.setPen(text)
                p.setFont(font)
                if run.isascii():
                    p.drawText(x0 + x * cw, y + self.asc, run)
                else:
                    self._paint_odd(p, ch, x, e, x0, y)
            if under:
                p.setPen(text)
                p.drawLine(x0 + x * cw, y + self.asc + 2, x0 + e * cw - 1, y + self.asc + 2)
            if strike:
                p.setPen(text)
                p.drawLine(x0 + x * cw, y + h // 2, x0 + e * cw - 1, y + h // 2)
            x = e

    def _paint_odd(self, p, ch, x, e, x0, y):
        """Буквы кириллицы и латиницы — словами, прочее (рамки, иероглифы, эмодзи) — по ячейкам: у них
        в запасном шрифте может быть другая ширина."""
        cw, a = self.cw, x
        while a < e:
            b = a
            while b < e and len(ch[b]) == 1 and ch[b] < "\u0530":
                b += 1
            if b > a:
                p.drawText(x0 + a * cw, y + self.asc, "".join(ch[a:b]))
                a = b
                continue
            c = ch[a]
            if c and not self._box(p, c, x0 + a * cw, y):
                p.drawText(x0 + a * cw, y + self.asc, c)
            a += 1

    def _box(self, p, c, x, y):
        """Линии рамок и блоки рисуем сами — без щелей между строками."""
        arms = BOX.get(c)
        w, h = self.cw, self.chh
        if arms is not None:
            cx, cy = x + w // 2, y + h // 2
            up, right, down, left = arms
            if up:
                p.drawLine(cx, y, cx, cy)
            if down:
                p.drawLine(cx, cy, cx, y + h - 1)
            if left:
                p.drawLine(x, cy, cx, cy)
            if right:
                p.drawLine(cx, cy, x + w - 1, cy)
            return True
        if c in "█▀▄▌▐":
            r = {"█": (0, 0, w, h), "▀": (0, 0, w, h // 2), "▄": (0, h // 2, w, h - h // 2), "▌": (0, 0, w // 2, h),
                 "▐": (w // 2, 0, w - w // 2, h)}[c]
            p.fillRect(x + r[0], y + r[1], r[2], r[3], p.pen().color())
            return True
        return False

    def _paint_cursor(self, p, top):
        s = self.screen
        row = len(s.history) + s.y - top
        if self.shell is None or 25 not in s.modes or not 0 <= row < s.rows:
            return
        x, y = 2 + s.x * self.cw, 1 + row * self.chh
        if self._preedit:
            p.fillRect(x, y, self.cw * len(self._preedit), self.chh, BG)
            p.setPen(FG)
            p.setFont(self._fonts[False, False])
            p.drawText(x, y + self.asc, self._preedit)
            p.drawLine(x, y + self.asc + 2, x + self.cw * len(self._preedit), y + self.asc + 2)
            return
        ln = s.lines[s.y]
        wide = s.x + 1 < s.cols and ln.ch[s.x + 1] == ""
        w = self.cw * (2 if wide else 1)
        if not self.hasFocus():
            p.setPen(FG)
            p.drawRect(x, y, w - 1, self.chh - 1)
        elif s.cursor_shape in (3, 4):
            p.fillRect(x, y + self.chh - 2, w, 2, FG)
        elif s.cursor_shape in (5, 6):
            p.fillRect(x, y, 2, self.chh, FG)
        else:
            p.fillRect(x, y, w, self.chh, FG)
            p.setPen(BG)
            p.setFont(self._look(ln.at[s.x])[2])
            p.drawText(x, y + self.asc, ln.ch[s.x])

    # ---------- клавиатура ----------
    def event(self, e):
        if e.type() == QEvent.ShortcutOverride:
            if (e.key() in (Qt.Key_F9, Qt.Key_F10, Qt.Key_F11, Qt.Key_F12) and not e.modifiers()
                    or e.key() == Qt.Key_F9 and e.modifiers() == Qt.ControlModifier) \
                    and not self.screen.alt and self.available():
                self.command.emit("plugin")            # каталог панели — как в консоли; затем клавишу ловит окно
                return False                           # F9 — Make; самой оболочке эти клавиши не нужны
            e.accept()                                 # F5, Ctrl+W… — программе в консоли, а не окну
            return True
        if e.type() == QEvent.KeyPress and e.key() in (Qt.Key_Tab, Qt.Key_Backtab):
            self.keyPressEvent(e)
            return True
        return super().event(e)

    def keyPressEvent(self, e):
        k, mods = e.key(), e.modifiers() & ~(Qt.KeypadModifier | Qt.GroupSwitchModifier)
        ctrl, shift = Qt.ControlModifier, Qt.ShiftModifier
        bar = self.verticalScrollBar()
        if mods == ctrl | shift and latin(k) == "o":
            self.leave.emit()
            return
        if mods & ctrl and latin(k) == "w" and (mods == ctrl | shift or mods == ctrl and not self.screen.alt):
            self.command.emit("close")
            return
        if self.tabbed and mods in (ctrl, ctrl | shift, Qt.AltModifier):
            name = {(Qt.Key_Tab, ctrl): "next", (Qt.Key_Backtab, ctrl | shift): "prev", (Qt.Key_Tab, ctrl | shift): "prev",
                    (Qt.Key_Left, ctrl | shift): "left", (Qt.Key_Right, ctrl | shift): "right"}.get((k, mods))
            if mods == Qt.AltModifier and not self.screen.alt and not self.alone():   # в полноэкранных — программе
                name = {Qt.Key_Left: "prev", Qt.Key_Right: "next"}.get(k)
            if name:
                self.command.emit(name)
                return
        if self.ended and k in (Qt.Key_Return, Qt.Key_Enter):
            self.command.emit("again")
            return
        if mods == ctrl | shift and latin(k) in ("c", "v"):
            self.copy() if latin(k) == "c" else self.paste()
            return
        if mods == shift and k == Qt.Key_Insert:
            self.paste()
            return
        if mods == shift and not self.screen.alt and k in (Qt.Key_PageUp, Qt.Key_PageDown, Qt.Key_Home, Qt.Key_End):
            bar.setValue({Qt.Key_PageUp: bar.value() - self.screen.rows + 1, Qt.Key_PageDown: bar.value() + self.screen.rows - 1,
                          Qt.Key_Home: 0, Qt.Key_End: bar.maximum()}[k])
            return
        data = encode_key(k, mods, e.text(), 1 in self.screen.modes)
        if data is None:
            return
        if data in (b"\r", b"\x03", b"\x04", b"\x15"):  # Enter, Ctrl+C, Ctrl+D, Ctrl+U — строка снова пустая
            self.dirty = False
            self._entered = self._entered or data == b"\r"
        elif k not in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Home, Qt.Key_End):     # ход курсора ничего не набирает
            self.dirty = True
        self.send(data)

    def inputMethodEvent(self, e):
        self._preedit = e.preeditString()
        if e.commitString():
            self.dirty = True
            self.send(e.commitString().encode())
        self.viewport().update()
        e.accept()

    def inputMethodQuery(self, q):
        if q == Qt.ImCursorRectangle:
            row = len(self.screen.history) + self.screen.y - self._view_top()
            return QRect(2 + self.screen.x * self.cw, 1 + row * self.chh, self.cw, self.chh)
        return super().inputMethodQuery(q)

    def _focus(self, on):
        if 1004 in self.screen.modes and self.shell is not None:
            self.shell.write(b"\x1b[I" if on else b"\x1b[O")
        self.viewport().update()

    def focusInEvent(self, e):
        super().focusInEvent(e)
        self._focus(True)

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        self._focus(False)

    # ---------- буфер обмена ----------
    def selected(self):
        if not self.sel:
            return ""
        base = self._first()
        (y1, x1), (y2, x2) = sorted(self.sel)
        if y2 < base:
            return ""
        return self.screen.text((max(0, y1 - base), x1 if y1 >= base else 0), (y2 - base, x2))

    def copy(self):
        t = self.selected()
        if t:
            QGuiApplication.clipboard().setText(t)

    def paste(self, mode=None):
        cb = QGuiApplication.clipboard()
        self.paste_text(cb.text() if mode is None else cb.text(mode))

    def paste_text(self, t):
        if not t or self.shell is None:
            return
        # ESC из буфера вырезаем: иначе вставленное могло бы закрыть «скобки» и выполниться как набранное
        t = t.replace("\r\n", "\r").replace("\n", "\r").replace("\x1b", "")
        data = t.encode("utf-8", "replace")
        if 2004 in self.screen.modes:
            data = b"\x1b[200~" + data + b"\x1b[201~"
        self.dirty = True
        self.send(data)

    # ---------- мышь ----------
    def _cell(self, pos, half=False):
        x = (pos.x() - 2 + (self.cw / 2 if half else 0)) // self.cw
        y = (pos.y() - 1) // self.chh
        return int(max(0, min(self.screen.cols if half else self.screen.cols - 1, x))), int(max(0, min(self.screen.rows - 1, y)))

    def _mouse(self, e, button, release=False, move=False):
        """Отдать событие программе, если она просила (htop, mc, vim с mouse=a). С Shift — нам."""
        m = self.screen.modes
        if self.shell is None or e.modifiers() & Qt.ShiftModifier or not m & {1000, 1002, 1003}:
            return False
        if move and not (1003 in m or 1002 in m and self._pressed != Qt.NoButton):
            return True
        x, y = self._cell(e.position())
        code = button + (32 if move else 0) + (8 if e.modifiers() & Qt.AltModifier else 0) \
            + (16 if e.modifiers() & Qt.ControlModifier else 0)
        if 1006 in m:
            self.shell.write(f"\x1b[<{code};{x + 1};{y + 1}{'m' if release else 'M'}".encode())
        elif x < 223 and y < 223:
            self.shell.write(b"\x1b[M" + bytes((32 + (3 if release else code), 33 + x, 33 + y)))
        return True

    BUTTONS = {Qt.LeftButton: 0, Qt.MiddleButton: 1, Qt.RightButton: 2}

    def _serial(self, pos):
        x, y = self._cell(pos, half=True)
        return self._first() + self._view_top() + y, x

    def mousePressEvent(self, e):
        b = self.BUTTONS.get(e.button())
        if b is None:
            return
        self._pressed = e.button()
        if self._mouse(e, b):
            return
        if b == 0:
            at = self._serial(e.position())
            if e.modifiers() & Qt.ShiftModifier and self.sel:
                self.sel = (self.sel[0], at)
            else:
                self.sel = None
            self._drag, self._unit = at, None
            self.viewport().update()
        elif b == 1 and QGuiApplication.clipboard().supportsSelection():
            self.paste(QGuiApplication.clipboard().Mode.Selection)

    def mouseMoveEvent(self, e):
        b = self.BUTTONS.get(self._pressed, 3)
        if self._mouse(e, b, move=True):
            return
        if self._drag is not None and e.buttons() & Qt.LeftButton:
            y = e.position().y()
            if y < 0 or y > self.viewport().height():  # тянут за край — прокручиваем
                bar = self.verticalScrollBar()
                bar.setValue(bar.value() + (-1 if y < 0 else 1))
            self.sel = (self._drag, self._serial(e.position()))
            self.viewport().update()

    def mouseReleaseEvent(self, e):
        b = self.BUTTONS.get(e.button())
        self._pressed = Qt.NoButton
        if b is None or self._mouse(e, b, release=True):
            return
        if b == 0:
            self._drag = None
            if self.sel and self.sel[0] == self.sel[1]:
                self.sel = None
            cb = QGuiApplication.clipboard()
            if self.sel and cb.supportsSelection():
                cb.setText(self.selected(), cb.Mode.Selection)

    def mouseDoubleClickEvent(self, e):
        """Слово (путь, имя файла с номером строки) — целиком."""
        if e.button() != Qt.LeftButton or self._mouse(e, 0):
            return
        x, y = self._cell(e.position())
        n = self._view_top() + y
        ch = self.screen.line(n).ch
        part = lambda c: c == "" or c.isalnum() or c[:1] in "_-./~:@%+=,$\\"
        if x < len(ch) and part(ch[x]):
            a = b = x
            while a > 0 and part(ch[a - 1]):
                a -= 1
            while b < len(ch) and part(ch[b]):
                b += 1
            base = self._first()
            self.sel = ((base + n, a), (base + n, b))
            self.viewport().update()

    def wheelEvent(self, e):
        d = e.angleDelta().y()
        if e.modifiers() & Qt.ControlModifier:
            if d:
                self.zoom(1 if d > 0 else -1)
            return
        self._wheel += d
        steps, self._wheel = int(self._wheel / 120), self._wheel - int(self._wheel / 120) * 120
        for _ in range(abs(steps)):
            if self._mouse(e, 64 if d > 0 else 65):
                continue
            if self.screen.alt:                        # less, man: колесо — стрелки
                if self.shell is not None:
                    self.shell.write(encode_key(Qt.Key_Up if d > 0 else Qt.Key_Down, Qt.NoModifier, "",
                                                1 in self.screen.modes) * 3)
            else:
                bar = self.verticalScrollBar()
                bar.setValue(bar.value() + (-3 if d > 0 else 3))
        e.accept()

    def contextMenuEvent(self, e):
        if e.reason() == e.Reason.Mouse and self.screen.modes & {1000, 1002, 1003} \
                and not e.modifiers() & Qt.ShiftModifier:
            return
        m = QMenu(self)
        m.addAction("&Копировать\tCtrl+Shift+C", self.copy).setEnabled(bool(self.sel))
        m.addAction("&Вставить\tCtrl+Shift+V", self.paste).setEnabled(bool(QGuiApplication.clipboard().text()))
        m.addSeparator()
        m.addAction("&Очистить историю", self.clear_history)
        m.addSeparator()
        m.addAction("На всё &окно / обратно\tCtrl+Shift+O" if self.tabbed else "К &панелям\tCtrl+Shift+O", self.leave.emit)
        m.addAction("&Закрыть\tCtrl+W", lambda: self.command.emit("close"))
        m.exec(e.globalPos() if isinstance(e.globalPos(), QPoint) else e.globalPos().toPoint())
        m.deleteLater()

    def clear_history(self):
        self.screen.history.clear()
        self.sel, self.follow = None, True
        self._refresh()


def _boxes():
    """Символ рамки -> (вверх, вправо, вниз, влево)."""
    out = {}
    for chars, arms in (("─━═╌┄┈", (0, 1, 0, 1)), ("│┃║╎┆┊", (1, 0, 1, 0)), ("┌┏╔╭╒╓", (0, 1, 1, 0)),
                        ("┐┓╗╮╕╖", (0, 0, 1, 1)), ("└┗╚╰╘╙", (1, 1, 0, 0)), ("┘┛╝╯╛╜", (1, 0, 0, 1)),
                        ("├┣╠╞╟", (1, 1, 1, 0)), ("┤┫╣╡╢", (1, 0, 1, 1)), ("┬┳╦╤╥", (0, 1, 1, 1)),
                        ("┴┻╩╧╨", (1, 1, 0, 1)), ("┼╋╬╪╫", (1, 1, 1, 1))):
        for c in chars:
            out[c] = arms
    return out


BOX = _boxes()
