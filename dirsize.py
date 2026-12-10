"""Размер каталога (Space на папке): обход в фоне, очередь, частичные итоги, отмена. Без Qt.

- Локально — os.scandir без рекурсии (свой стек): гигантская глубина не уронит Python, на каждую
  запись — один lstat из кэша scandir. По ссылкам не ходим, в другие файловые системы
  (точки монтирования, /proc, сетевые диски) не спускаемся — как du -x; файл с жёсткими
  ссылками считаем один раз.
- SFTP — отдельный SFTP-канал того же соединения: обход не держит общий замок, панели и
  копирование в это время работают.
- Другое (архив) — через fs.listdir.
Нет прав на подкаталог — считаем, что смогли, и пишем, сколько не прочитали.
"""
import os
import queue
import stat as st
import threading
import time

REPORT_EVERY = 0.25          # с — как часто отдавать промежуточный итог


class Result:
    __slots__ = ("size", "files", "dirs", "errors", "skipped_mounts", "done", "cancelled", "error")

    def __init__(self):
        self.size = self.files = self.dirs = self.errors = self.skipped_mounts = 0
        self.done = self.cancelled = False
        self.error = ""

    def copy(self):
        r = Result()
        for k in self.__slots__:
            setattr(r, k, getattr(self, k))
        return r


def walk_local(path, res, cancel, tick):
    try:
        root_dev = os.stat(path).st_dev          # Space на ссылке на папку — считаем то, куда она ведёт
    except OSError as e:
        res.error = e.strerror or str(e)
        return
    seen_inodes = set()
    stack = [path]
    while stack:
        if cancel.is_set():
            res.cancelled = True
            return
        d = stack.pop()
        try:
            it = os.scandir(d)
        except OSError:
            res.errors += 1
            continue
        with it:
            for e in it:
                try:
                    s = e.stat(follow_symlinks=False)
                except OSError:
                    res.errors += 1
                    continue
                if st.S_ISDIR(s.st_mode):
                    if s.st_dev != root_dev:
                        res.skipped_mounts += 1      # другая ФС — не наша забота (и /proc не обходим)
                        continue
                    res.dirs += 1
                    stack.append(e.path)
                else:
                    if s.st_nlink > 1 and not st.S_ISLNK(s.st_mode):
                        key = (s.st_dev, s.st_ino)
                        if key in seen_inodes:
                            continue
                        seen_inodes.add(key)
                    res.files += 1
                    if not st.S_ISLNK(s.st_mode):        # у ссылки «размер» — длина пути, не данные
                        res.size += s.st_size
                tick()
        # закрыть scandir до следующего уровня — открытых дескрипторов не больше одного


def walk_sftp(sftp, path, res, cancel, tick):
    stack = [path]
    while stack:
        if cancel.is_set():
            res.cancelled = True
            return
        d = stack.pop()
        try:
            items = sftp.listdir_attr(d)
        except (OSError, IOError):
            res.errors += 1
            continue
        for a in items:
            mode = a.st_mode or 0
            if st.S_ISDIR(mode):
                res.dirs += 1
                stack.append(d.rstrip("/") + "/" + a.filename)
            else:
                res.files += 1
                if not st.S_ISLNK(mode):
                    res.size += a.st_size or 0
            tick()


def walk_fs(fs, path, res, cancel, tick):
    stack = [path]
    while stack:
        if cancel.is_set():
            res.cancelled = True
            return
        d = stack.pop()
        try:
            items = fs.listdir(d)
        except OSError:
            res.errors += 1
            continue
        for e in items:
            if e.is_dir and not e.is_link:
                res.dirs += 1
                stack.append(e.path)
            elif not e.is_link:
                res.files += 1
                res.size += e.size
            tick()


def measure(fs, path, cancel, report=None):
    """Посчитать (в текущем потоке). report(Result) — промежуточные итоги не чаще REPORT_EVERY."""
    res = Result()
    last = [time.monotonic()]

    def tick():
        if report is not None:
            now = time.monotonic()
            if now - last[0] >= REPORT_EVERY:
                last[0] = now
                report(res.copy())
    try:
        from vfs import LocalFS
        if isinstance(fs, LocalFS):
            walk_local(path, res, cancel, tick)
        elif hasattr(fs, "open_walker"):
            sftp = fs.open_walker()
            try:
                walk_sftp(sftp, path, res, cancel, tick)
            finally:
                try:
                    sftp.close()
                except Exception:                    # noqa: BLE001
                    pass
        else:
            walk_fs(fs, path, res, cancel, tick)
    except Exception as e:                           # noqa: BLE001 — обрыв SFTP и т.п.: показать, не упасть
        res.error = str(e) or type(e).__name__
    res.done = True
    return res


class Sizer:
    """Очередь подсчётов: по рабочему потоку на каждую ФС (диск не ждёт сервер и наоборот).
    on_update(fs, path, Result) зовётся из рабочего потока — в Qt перекладывать сигналом."""

    def __init__(self, on_update):
        self.on_update = on_update
        self.lock = threading.Lock()
        self.queues = {}                 # id(fs) -> Queue
        self.pending = set()             # (id(fs), path) — в очереди или считается
        self.cancel = threading.Event()
        self.results = {}                # (id(fs), path) -> Result (последний, done или нет)

    def request(self, fs, path):
        key = (id(fs), path)
        with self.lock:
            if key in self.pending:
                return False
            done = self.results.get(key)
            if done is not None and done.done and not done.cancelled and not done.error:
                return False
            self.pending.add(key)
            q = self.queues.get(id(fs))
            if q is None:
                q = self.queues[id(fs)] = queue.Queue()
                threading.Thread(target=self._worker, args=(q,), daemon=True,
                                 name=f"dirsize-{getattr(fs, 'scheme', 'fs')}").start()
        if self.cancel.is_set():
            self.cancel = threading.Event()
        q.put((fs, path, self.cancel))
        return True

    def busy(self):
        with self.lock:
            return len(self.pending)

    def stop(self):
        """Остановить всё (в очереди — тоже)."""
        self.cancel.set()

    def forget(self, fs=None, under=None):
        """Сбросить результаты: все, или одной ФС, или внутри каталога under (и выше него)."""
        with self.lock:
            for key in list(self.results):
                if fs is not None and key[0] != id(fs):
                    continue
                if under is not None and not (key[1] == under or key[1].startswith(under.rstrip("/") + "/")
                                              or under.startswith(key[1].rstrip("/") + "/")):
                    continue
                if key not in self.pending:
                    del self.results[key]

    def get(self, fs, path):
        return self.results.get((id(fs), path))

    def _worker(self, q):
        while True:
            fs, path, cancel = q.get()
            key = (id(fs), path)
            if cancel.is_set():
                r = Result()
                r.cancelled = r.done = True
            else:
                def report(partial, key=key, fs=fs, path=path):
                    self.results[key] = partial
                    self.on_update(fs, path, partial)
                r = measure(fs, path, cancel, report)
                if cancel.is_set():
                    r.cancelled = True
            with self.lock:
                self.pending.discard(key)
                self.results[key] = r
            self.on_update(fs, path, r)
