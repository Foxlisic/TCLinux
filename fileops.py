"""Файловые операции TCLinux без привязки к GUI и к конкретной файловой системе.

Диск трогается только через объекты vfs.FS (LocalFS, позже SftpFS), поэтому
одна и та же логика копирует локально, на сервер, с сервера и между серверами.

Всё общение с пользователем идёт через объект ui с методами:
    begin(title, total)            — начало операции, total в «единицах прогресса»
    progress(label, done, total)   — может бросить Cancelled
    ask_overwrite(src, dst, s, d)  — src/dst — адреса для показа, s/d — vfs.Entry; вернуть OVERWRITE / OVERWRITE_ALL / SKIP / SKIP_ALL / CANCEL
    end()
Так логику можно гонять тестами, а Qt-диалоги живут отдельно (QtOpUI в tclinux.py).
"""
import errno
import os
import posixpath
import time
import shutil
import subprocess

from vfs import LOCAL, REGISTRY, FS, LocationError

CHUNK = 1 << 20  # копируем блоками по 1 МБ, между блоками — прогресс и проверка отмены

OVERWRITE, OVERWRITE_ALL, SKIP, SKIP_ALL, CANCEL = (
    "overwrite", "overwrite_all", "skip", "skip_all", "cancel")


from errors import Cancelled  # noqa: E402,F401 — здесь его всегда и искали: fileops.Cancelled


class OpError(Exception):
    pass


class NullUI:
    def begin(self, title, total): pass
    def progress(self, label, done, total): pass
    def ask_overwrite(self, src, dst, s, d): return SKIP
    def end(self): pass


def _walk(fs: FS, path: str):
    """Обход дерева без перехода по симлинкам: отдаёт Entry всего содержимого."""
    stack = [path]
    while stack:
        d = stack.pop()
        try:
            entries = fs.listdir(d)
        except OSError:
            continue
        for e in entries:
            yield e
            if e.is_dir and not e.is_link:
                stack.append(e.path)


def tree_size(fs: FS, path: str) -> int:
    """Сколько байт придётся перекачать. Симлинки копируются как ссылки — 0 байт."""
    try:
        e = fs.lstat(path)
    except OSError:
        return 0
    if e.is_link:
        return 0
    if not e.is_dir:
        return e.size
    return sum(x.size for x in _walk(fs, path) if x.is_reg and not x.is_link)


def count_items(fs: FS, path: str) -> int:
    if not fs.is_real_dir(path):
        return 1
    return 1 + sum(1 for _ in _walk(fs, path))


def resolve(sources: list[str], target: str, cwd: str, cwd_fs: FS = LOCAL,
            registry=REGISTRY) -> tuple[FS, list[tuple[str, str]]]:
    """Строка из диалога F5/F6 -> (FS назначения, пары (источник, цель)). Правила как в TC:
    существующий каталог — кладём внутрь; иначе, если источник один, это новое имя."""
    raw = target.strip()
    try:
        fs, path = registry.parse(raw, cwd_fs, cwd)
    except LocationError as e:
        raise OpError(str(e)) from None
    if fs.isdir(path):
        return fs, [(s, posixpath.join(path, posixpath.basename(s))) for s in sources]
    if len(sources) == 1 and not raw.endswith("/"):
        parent = posixpath.dirname(path)
        if not fs.isdir(parent):
            raise OpError(f"Каталог не существует:\n{fs.uri(parent)}")
        return fs, [(sources[0], path)]
    raise OpError(f"Каталог не существует:\n{fs.uri(path)}")


def resolve_targets(sources, target, cwd, cwd_fs: FS = LOCAL):
    """Только пары — для локального случая и старого кода."""
    return resolve(sources, target, cwd, cwd_fs)[1]


class RemoveLater:
    """Источник для перемещения, из которого нельзя удалять по одному (архив): remove/rmdir только
    запоминаются в `gone` — то, что Transfer успешно перенёс; удалить это разом — забота вызывающего."""

    def __init__(self, fs: FS):
        self._fs, self.gone = fs, set()

    def __getattr__(self, name):
        return getattr(self._fs, name)

    def remove(self, path):
        self.gone.add(posixpath.normpath(path))

    def rmdir(self, path):
        if any(posixpath.normpath(e.path) not in self.gone for e in self._fs.listdir(path)):
            raise OSError(errno.ENOTEMPTY, "каталог не пуст", path)
        self.gone.add(posixpath.normpath(path))


def remove_packed(ui, packer) -> list[str]:
    """Перемещение в архив: убрать исходники, которые уже записаны в него (packer — arcwrite.Packer).
    Пропущенное и не прочитанное остаётся; изменившееся за время упаковки — тоже."""
    errors, done = [], 0
    ui.begin("Удаление исходных файлов", len(packer.packed))
    try:
        for it in packer.packed:
            ui.progress(it.path, done, len(packer.packed))
            done += 1
            try:
                now = it.fs.lstat(it.path)
                if (now.size, now.mtime, now.mode) != (it.entry.size, it.entry.mtime, it.entry.mode):
                    errors.append(f"{it.fs.uri(it.path)}: изменился во время упаковки — исходный файл оставлен")
                else:
                    it.fs.remove(it.path)
            except OSError as e:
                errors.append(f"{it.fs.uri(it.path)}: {e.strerror or e}")
        for it in sorted(packer.folders, key=lambda it: it.path.count("/"), reverse=True):
            try:
                it.fs.rmdir(it.path)
            except OSError:
                pass                        # не пусто — там осталось пропущенное
    except Cancelled:
        errors.append("Операция прервана — часть исходных файлов осталась и на месте, и в архиве")
    finally:
        ui.end()
    return errors


class Transfer:
    """Копирование (move=False) или перемещение (move=True) из src_fs в dst_fs."""

    def __init__(self, ui, move: bool, src_fs: FS = LOCAL, dst_fs: FS = LOCAL):
        self.ui, self.move = ui, move
        self.s, self.d = src_fs, dst_fs
        self.same = src_fs.same(dst_fs)
        self.policy = None          # OVERWRITE_ALL / SKIP_ALL после «… все»
        self.errors: list[str] = []
        self.done = self.total = 0

    def run(self, pairs: list[tuple[str, str]]) -> list[str]:
        verb = "переместить" if self.move else "скопировать"
        checked = []
        for s, d in pairs:
            a, b = posixpath.normpath(s), posixpath.normpath(d)
            if self.same and a == b:
                self.errors.append(f"{s}: источник и цель совпадают")
            elif self.same and self.s.is_real_dir(s) and b.startswith(a.rstrip("/") + "/"):
                self.errors.append(f"{s}: нельзя {verb} каталог внутрь самого себя")
            else:
                checked.append((s, d))

        self.total = sum(tree_size(self.s, s) for s, _ in checked)
        self.ui.begin("Перемещение" if self.move else "Копирование", self.total)
        try:
            for s, d in checked:
                self._transfer(s, d, try_rename=self.move and self.same)
        except Cancelled:
            self.errors.append("Операция прервана")
        finally:
            self.ui.end()
        return self.errors

    # ---------- внутренности ----------
    def _tick(self, label: str, n: int = 0):
        self.done += n
        self.ui.progress(label, self.done, self.total)

    def _err(self, path: str, e: OSError):
        self.errors.append(f"{self.s.uri(path)}: {e.strerror or e}")

    def _transfer(self, src: str, dst: str, try_rename: bool):
        self._tick(src)
        try:
            if self.d.lexists(dst):
                self._conflict(src, dst)
                return
            if try_rename:
                # Тот же раздел — rename мгновенный, даже для огромного каталога
                size = tree_size(self.s, src)
                try:
                    self.s.rename(src, dst)
                    self._tick(src, size)
                    return
                except OSError as e:
                    if e.errno != errno.EXDEV:
                        raise
                    try_rename = False      # другой раздел: дальше только копия+удаление
            if self.s.is_real_dir(src):
                attrs = self.s.lstat(src)
                self.d.mkdir(dst)
                self._children(src, dst, try_rename)
                self.d.set_attrs(dst, attrs)    # после детей, иначе mtime перезапишется
                if self.move:
                    self._rmdir_if_empty(src)
            else:
                self._copy_file(src, dst)
                if self.move:
                    self.s.remove(src)
        except OSError as e:
            self._err(src, e)

    def _conflict(self, src: str, dst: str):
        s_dir, d_dir = self.s.is_real_dir(src), self.d.is_real_dir(dst)
        if s_dir and d_dir:                 # каталог в каталог — сливаем
            self._children(src, dst, self.move and self.same)
            if self.move:
                self._rmdir_if_empty(src)
            return
        if s_dir or d_dir:
            self.errors.append(f"{self.d.uri(dst)}: уже существует, и это {'каталог' if d_dir else 'файл'}")
            self._tick(src, tree_size(self.s, src))
            return
        if not self._ask(src, dst):
            self._tick(src, tree_size(self.s, src))
            return
        if self.move and self.same:
            try:
                size = tree_size(self.s, src)
                self.s.replace(src, dst)
                self._tick(src, size)
                return
            except OSError as e:
                if e.errno != errno.EXDEV:
                    raise
        # Пишем во временный файл и атомарно подменяем: если копия сорвётся,
        # старый файл останется цел.
        tmp = f"{dst}.tclinux-tmp"
        if self.d.lexists(tmp):
            self.d.remove(tmp)
        self._copy_file(src, tmp)
        self.d.replace(tmp, dst)
        if self.move:
            self.s.remove(src)

    def _ask(self, src: str, dst: str) -> bool:
        if self.policy == OVERWRITE_ALL:
            return True
        if self.policy == SKIP_ALL:
            return False
        ans = self.ui.ask_overwrite(self.s.uri(src), self.d.uri(dst), self.s.lstat(src), self.d.lstat(dst))
        if ans == CANCEL:
            raise Cancelled
        if ans in (OVERWRITE_ALL, SKIP_ALL):
            self.policy = ans
        return ans in (OVERWRITE, OVERWRITE_ALL)

    def _children(self, src: str, dst: str, try_rename: bool):
        for e in sorted(self.s.listdir(src), key=lambda e: e.name):
            self._transfer(e.path, posixpath.join(dst, e.name), try_rename)

    def _copy_file(self, src: str, dst: str):
        attrs = self.s.lstat(src)
        if attrs.is_link:
            self.d.symlink(self.s.readlink(src), dst)
            return
        if not attrs.is_reg:
            self.errors.append(f"{self.s.uri(src)}: спецфайл (fifo/устройство/сокет) пропущен")
            return
        with self.s.open_read(src) as fi:
            fo = self.d.open_write(dst)     # эксклюзивно — не затираем то, чего не ждали
            try:
                with fo:
                    while buf := fi.read(CHUNK):
                        fo.write(buf)
                        self._tick(src, len(buf))
            except BaseException:           # в т.ч. Cancelled — убираем огрызок
                try:
                    self.d.remove(dst)
                except OSError:
                    pass
                raise
        self.d.set_attrs(dst, attrs)

    def _rmdir_if_empty(self, p: str):
        try:
            self.s.rmdir(p)                 # не пусто = что-то пропустили, это не ошибка
        except OSError:
            pass


# ---------- F3/F4 для удалённых файлов: временная копия ----------
def download(ui, fs: FS, remote: str, local: str):
    """Скачать содержимое (по симлинку — цель) в локальный файл. Возвращает Entry удалённого файла,
    чтобы потом понять, не изменился ли он на сервере, пока мы его редактировали."""
    e = fs.stat(remote)
    ui.begin("Скачивание", e.size)
    os.makedirs(os.path.dirname(local), exist_ok=True)
    part, done = local + ".part", 0
    try:
        with fs.open_read(remote) as fi, open(part, "wb") as fo:
            while buf := fi.read(CHUNK):
                fo.write(buf)
                done += len(buf)
                ui.progress(remote, done, e.size)
        os.replace(part, local)
    except BaseException:
        try:
            os.unlink(part)
        except OSError:
            pass
        raise
    finally:
        ui.end()
    return e


def upload_replace(ui, local: str, fs: FS, remote: str, mode: int | None = None):
    """Залить локальный файл поверх удалённого атомарно: пишем рядом *.tclinux-tmp,
    потом replace. Оборвалась связь посреди — на сервере остаётся старая версия, а не огрызок."""
    tmp = remote + ".tclinux-tmp"
    if fs.lexists(tmp):
        fs.remove(tmp)
    total, done = os.path.getsize(local), 0
    ui.begin("Загрузка на сервер", total)
    try:
        with open(local, "rb") as fi:
            fo = fs.open_write(tmp)
            try:
                with fo:
                    while buf := fi.read(CHUNK):
                        fo.write(buf)
                        done += len(buf)
                        ui.progress(remote, done, total)
            except BaseException:
                try:
                    fs.remove(tmp)
                except OSError:
                    pass
                raise
        if mode is not None:                # права как были у файла на сервере
            now = time.time()
            fs.set_attrs(tmp, _Attrs(mode, now))
        fs.replace(tmp, remote)
    finally:
        ui.end()
    return fs.stat(remote)


class _Attrs:
    """Минимальный «Entry» для set_attrs: права + время."""
    def __init__(self, mode, t):
        self.mode, self.mtime, self.atime = mode, t, t


# ---------- удаление ----------
def trash_available() -> bool:
    return shutil.which("gio") is not None


def trash(paths: list[str]) -> list[tuple[str, str]]:
    """В корзину через gio (freedesktop trash) — только для локальных файлов."""
    failed = []
    for p in paths:
        r = subprocess.run(["gio", "trash", "--", p], capture_output=True, text=True)
        if r.returncode:
            failed.append((p, r.stderr.strip() or f"код {r.returncode}"))
    return failed


class Remover:
    """Безвозвратное удаление с прогрессом по количеству объектов."""

    def __init__(self, ui, fs: FS = LOCAL):
        self.ui, self.fs = ui, fs
        self.errors: list[str] = []
        self.done = self.total = 0

    def run(self, paths: list[str]) -> list[str]:
        self.total = sum(count_items(self.fs, p) for p in paths)
        self.ui.begin("Удаление", self.total)
        try:
            for p in paths:
                self._rm(p)
        except Cancelled:
            self.errors.append("Операция прервана")
        finally:
            self.ui.end()
        return self.errors

    def _rm(self, p: str):
        self.ui.progress(p, self.done, self.total)
        try:
            if self.fs.is_real_dir(p):
                for e in self.fs.listdir(p):
                    self._rm(e.path)
                self.fs.rmdir(p)
            else:
                self.fs.remove(p)
            self.done += 1
        except OSError as e:
            self.errors.append(f"{self.fs.uri(p)}: {e.strerror or e}")
