"""Фоновое выполнение долгих операций (копирование, удаление, сеть) с живым окном.

    result = run_bg(parent, "Копирование", lambda ui: Transfer(ui, ...).run(pairs))

fn выполняется в рабочем потоке и получает ui — ThreadUI с тем же интерфейсом,
что ждёт fileops (begin/progress/ask_overwrite/end). Из рабочего потока Qt не
трогается вообще: поток лишь пишет состояние в поля, а GUI-поток каждые 20 мс
забирает его, рисует прогресс и, если поток задал вопрос (call_gui), показывает
диалог и возвращает ответ. Пока работа идёт меньше delay секунд, окна прогресса
нет, а ввод с клавиатуры и мыши откладывается — быстрые операции выглядят мгновенными.

Сам вызов run_bg для кода выглядит синхронным: вернул результат или бросил исключение.
"""
import threading
import time

from PySide6.QtCore import QEventLoop, Qt
from PySide6.QtWidgets import QApplication, QProgressDialog

from fileops import Cancelled

busy = 0          # >0 — идёт фоновая операция (таймеры не должны запускать свои)


class ThreadUI:
    def __init__(self, title, ask_overwrite=None):
        self.cancel = threading.Event()
        self.title, self.label, self.done, self.total = title, "", 0, 0
        self._ask_overwrite = ask_overwrite
        self._lock = threading.Lock()
        self._call = None
        self.detached = False      # run_bg перестал нас слушать (отмена с abandon) — вопросы задавать некому

    # --- интерфейс для fileops (вызывается в рабочем потоке) ---
    def begin(self, title, total):
        self.title, self.total = title, total

    def progress(self, label, done, total):
        self.label, self.done, self.total = label, done, total
        if self.cancel.is_set():
            raise Cancelled

    def end(self):
        pass

    def ask_overwrite(self, src, dst, s, d):
        return self.call_gui(lambda: self._ask_overwrite(src, dst, s, d))

    def call_gui(self, fn):
        """Выполнить fn в GUI-потоке (диалог) и дождаться результата.
        Если GUI уже перестал ждать этот поток — Cancelled сразу: иначе поток повис бы навсегда
        (например, с открытой транзакцией и заблокированными строками)."""
        ev, box = threading.Event(), {}
        with self._lock:
            if self.detached:
                raise Cancelled
            self._call = (fn, ev, box)
        while not ev.wait(0.1):
            if self.detached:
                with self._lock:
                    self._call = None
                raise Cancelled
        if "e" in box:
            raise box["e"]
        return box["v"]

    # --- для GUI-потока ---
    def take_call(self):
        with self._lock:
            c, self._call = self._call, None
        return c


def _elide(s, n=80):
    return s if len(s) <= n else "…" + s[-(n - 1):]


def run_bg(parent, title, fn, delay=0.4, abandon=False, ask_overwrite=None):
    """abandon=True — по «Отмена» сразу вернуть Cancelled, не дожидаясь потока
    (для чтения каталога и подключения: их нельзя прервать посередине, но можно не ждать)."""
    global busy
    ui = ThreadUI(title, ask_overwrite)
    done, res = threading.Event(), {}

    def work():
        try:
            res["v"] = fn(ui)
        except BaseException as e:          # отдадим в GUI-поток как есть
            res["e"] = e
        finally:
            done.set()

    threading.Thread(target=work, daemon=True, name=f"tclinux: {title}").start()
    busy += 1
    QApplication.setOverrideCursor(Qt.BusyCursor)
    dlg, t0 = None, time.monotonic()
    try:
        while not done.wait(0.02):
            call = ui.take_call()
            if call:                         # поток спрашивает пользователя
                fn2, ev, box = call
                QApplication.restoreOverrideCursor()
                try:
                    box["v"] = fn2()
                except BaseException as e:
                    box["e"] = e
                finally:
                    ev.set()
                    QApplication.setOverrideCursor(Qt.BusyCursor)
                continue
            if dlg is None and time.monotonic() - t0 > delay:
                dlg = QProgressDialog(ui.title, "Отмена", 0, 1000, parent)
                dlg.setWindowTitle(ui.title)
                dlg.setWindowModality(Qt.WindowModal)
                dlg.setMinimumDuration(0)
                dlg.setAutoClose(False)
                dlg.setAutoReset(False)
                dlg.setMinimumWidth(520)
                dlg.show()
            if dlg is not None:
                if ui.cancel.is_set():
                    pass
                elif dlg.wasCanceled():
                    ui.cancel.set()          # поток остановится на ближайшем progress()
                    if abandon:
                        raise Cancelled
                else:
                    if ui.total:
                        dlg.setMaximum(1000)
                        dlg.setValue(int(ui.done * 1000 / ui.total))
                    else:
                        dlg.setMaximum(0)    # сколько всего — неизвестно: «бегущая» полоса
                    dlg.setLabelText(_elide(ui.label or ui.title))
            # пока окна нет — ввод откладываем (а не теряем): нажатия сработают после
            QApplication.processEvents(QEventLoop.AllEvents if dlg is not None
                                       else QEventLoop.ExcludeUserInputEvents)
    finally:
        ui.detached = True                   # вопросов из этого потока больше никто не услышит
        busy -= 1
        QApplication.restoreOverrideCursor()
        if dlg is not None:
            dlg.close()
            dlg.deleteLater()
    if "e" in res:
        raise res["e"]
    return res.get("v")
