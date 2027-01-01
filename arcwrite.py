"""Запись в архивы: упаковать (Alt+F5), дописать в открытый архив (F5), удалить из него (F8),
переименовать (Shift+F6), создать каталог (F7) или файл (Shift+F4) и вернуть правку файла (F4). Только zip и tar(.gz/.bz2/.xz),
только стандартная библиотека (zipfile, tarfile).

Главное правило — данные не теряются:
- существующий архив НЕ правится на месте. Новый собирается во временный файл рядом
  (старое содержимое + новое), и только когда он целиком записан и сброшен на диск, подменяет
  старый одним os.replace. Ошибка, нехватка места, «Отмена» — временный файл удаляется, архив прежний;
- старые элементы переносятся как есть (имена, права, ссылки, даты) — мы ничего не распаковываем,
  поэтому «опасные» имена в чужом архиве здесь не опасны и не теряются;
- совпадение имён — вопрос, как при копировании (заменить / пропустить / все); файл поверх каталога
  (и наоборот) — ошибка, ничего не меняем;
- источник прочитался не полностью (файл менялся, обрыв SFTP) — вся операция отменяется:
  недописанный элемент испортил бы архив;
- зашифрованные zip не трогаем (переупаковать их без пароля нельзя).

Сюда приходят только локальные пути архива; скачать с сервера / залить обратно — забота вызывающего
(tclinux.py), так же как для открытия архивов.
"""
import copy
import errno
import hashlib
import io
import os
import posixpath
import stat as st
import tarfile
import tempfile
import time
import zipfile
import zlib
import lzma

from arcfs import clean_name
from errors import Cancelled
import fileops
from vfs import Entry

CHUNK = 1 << 20

# суффикс -> формат записи; длинные суффиксы проверяются первыми
FORMATS = {
    ".zip": "zip",
    ".tar": "tar",
    ".tar.gz": "tar:gz", ".tgz": "tar:gz",
    ".tar.bz2": "tar:bz2", ".tbz2": "tar:bz2", ".tbz": "tar:bz2",
    ".tar.xz": "tar:xz", ".txz": "tar:xz",
}
# для выбора в окне «Упаковать»: подпись, суффикс
CHOICES = [("ZIP (.zip)", ".zip"), ("tar.gz (.tar.gz)", ".tar.gz"), ("tar.xz (.tar.xz)", ".tar.xz"),
           ("tar.bz2 (.tar.bz2)", ".tar.bz2"), ("tar (.tar)", ".tar")]


def writable_format(name: str):
    """Имя файла -> формат записи ('zip', 'tar', 'tar:gz'…) или None."""
    low = name.lower()
    for suf in sorted(FORMATS, key=len, reverse=True):
        if low.endswith(suf) and len(low) > len(suf):
            return FORMATS[suf]
    return None


def strip_suffix(name: str) -> str:
    low = name.lower()
    for suf in sorted(FORMATS, key=len, reverse=True):
        if low.endswith(suf) and len(low) > len(suf):
            return name[:-len(suf)]
    return name


class _Item:
    __slots__ = ("fs", "path", "name", "entry")

    def __init__(self, fs, path, name, entry):
        self.fs, self.path, self.name, self.entry = fs, path, name, entry


class Packer:
    """Собрать архив `target` (локальный путь): старое содержимое (если архив есть) + sources.

    sources — [(fs, путь)]: файлы и каталоги из любой FS (локальная, SFTP, другой архив, список);
    base — каталог внутри архива, куда класть ('' — в корень). ui — как у fileops (begin/progress/
    ask_overwrite/end). run() -> список ошибок (пустой — всё хорошо). Cancelled — архив не тронут."""

    TITLE = "Упаковка"

    def __init__(self, ui, target: str, sources, base: str = "", label: str = ""):
        self.ui, self.target = ui, target
        self.fmt = writable_format(target)
        if not self.fmt:
            raise fileops.OpError(f"Писать умею только zip и tar (.tar.gz, .tar.bz2, .tar.xz):\n{target}")
        self.sources = list(sources)
        self.base = clean_name(base) or "" if base and base.strip("/") else ""
        self.label = label or target                 # как показывать архив в вопросах
        self.errors: list[str] = []
        self.policy = None
        self.done = self.total = 0
        self.added = 0
        self.written = False                         # True — архив подменён новым
        self.saved = False                           # True — и он уже на своём месте (в т.ч. на сервере)
        self.packed, self.folders = [], []           # для перемещения: что записано, какие каталоги обошли

    # ---------- план ----------
    def _plan(self):
        items = []
        for fs, path in self.sources:
            try:
                e = fs.lstat(path)
            except OSError as ex:
                self.errors.append(f"{fs.uri(path)}: {ex.strerror or ex}")
                continue
            top = posixpath.basename(posixpath.normpath(path)) or "root"
            name = clean_name(posixpath.join(self.base, top) if self.base else top)
            if name is None:
                self.errors.append(f"{fs.uri(path)}: имя не годится для архива")
                continue
            items.append(_Item(fs, path, name, e))
            if e.is_dir and not e.is_link:
                for sub in fileops._walk(fs, path):
                    if len(items) % 200 == 0:
                        self.ui.progress(f"Собираю список: {len(items)}", 0, 0)
                    rel = posixpath.relpath(sub.path, path)
                    n = clean_name(name + "/" + rel)
                    if n is None:
                        self.errors.append(f"{fs.uri(sub.path)}: имя не годится для архива")
                        continue
                    items.append(_Item(fs, sub.path, n, sub))
        return items

    def _old_members(self):
        """{нормализованное имя: (is_dir, size, mtime)} существующего архива."""
        out = {}
        if not os.path.exists(self.target):
            return out
        if self.fmt == "zip":
            with zipfile.ZipFile(self.target) as z:
                for i in z.infolist():
                    if i.flag_bits & 0x1:
                        raise fileops.OpError("В архиве есть зашифрованные файлы — изменять его не умею "
                                              "(пересобрать без пароля нельзя).")
                    n = clean_name(i.filename)
                    if n:
                        out[n] = (i.is_dir(), i.file_size, _zip_time(i.date_time))
        else:
            with tarfile.open(self.target, "r:*") as t:
                for m in t:
                    n = clean_name(m.name)
                    if n:
                        out[n] = (m.isdir(), m.size, m.mtime)
        return out

    def _resolve_conflicts(self, items, old):
        """Решить совпадения имён. Возвращает (что добавить, какие старые имена выкинуть)."""
        keep, drop = [], set()
        old_dirs = {n for n, v in old.items() if v[0]}
        # родители старых имён — тоже каталоги (в архиве их записи может не быть)
        for n in old:
            parts = n.split("/")
            for i in range(1, len(parts)):
                old_dirs.add("/".join(parts[:i]))
        skip_under = None
        for it in items:
            if skip_under and (it.name + "/").startswith(skip_under):
                continue
            is_dir = it.entry.is_dir and not it.entry.is_link
            if is_dir:
                if it.name in old and not old[it.name][0]:
                    raise fileops.OpError(f"В архиве уже есть файл «{it.name}», а добавляется каталог с тем же "
                                          "именем — ничего не меняю.")
                if it.name in old_dirs:
                    continue                    # каталог уже есть — сольём содержимое, саму запись не дублируем
                keep.append(it)
                continue
            if it.name in old_dirs:
                raise fileops.OpError(f"В архиве уже есть каталог «{it.name}», а добавляется файл с тем же "
                                      "именем — ничего не меняю.")
            if it.name in old:
                was = old[it.name]
                ans = self._ask(it, Entry(name=posixpath.basename(it.name), path="/" + it.name,
                                          mode=st.S_IFREG | 0o644, size=was[1], mtime=was[2], atime=was[2]))
                if ans in (fileops.SKIP, fileops.SKIP_ALL):
                    continue
                drop.add(it.name)
            keep.append(it)
        return keep, drop

    def _ask(self, it, old_entry):
        if self.policy == fileops.OVERWRITE_ALL:
            return fileops.OVERWRITE
        if self.policy == fileops.SKIP_ALL:
            return fileops.SKIP
        ans = self.ui.ask_overwrite(it.fs.uri(it.path), f"{self.label} → {it.name}", it.entry, old_entry)
        if ans == fileops.CANCEL:
            raise Cancelled
        if ans in (fileops.OVERWRITE_ALL, fileops.SKIP_ALL):
            self.policy = ans
        return ans

    def _changes(self):
        """Что меняем: (старые элементы, что добавить, какие старые имена выкинуть) или None — нечего."""
        items = self._plan()
        self.folders = [it for it in items if it.entry.is_dir and not it.entry.is_link]
        if self.target_inside(items):
            raise fileops.OpError("Нельзя упаковать архив сам в себя.")
        old = self._old_members()
        items, drop = self._resolve_conflicts(items, old)
        if not items:
            if not self.errors:
                self.errors.append("Нечего добавлять — всё пропущено")
            return None
        return old, items, drop

    def _dropped(self, name, is_dir, drop):
        return not is_dir and clean_name(name) in drop      # при замене файла записи каталогов не трогаем

    def _replace_zip(self, old, i, out):
        """Записать элемент по-своему (Updater). True — записан или пропущен, переносить не надо."""
        return False

    def _replace_tar(self, old, m, out):
        return False

    def _verify(self):
        """Последняя проверка перед подменой архива: OpError — оставить прежний."""

    def _new_name(self, name):
        """Имя старого элемента в новом архиве (Renamer меняет, остальные переносят как есть)."""
        return name

    @staticmethod
    def _dir_item(name):
        now = time.time()
        return _Item(None, "", name, Entry(name=posixpath.basename(name), path="/" + name,
                                           mode=st.S_IFDIR | 0o755, size=0, mtime=now, atime=now))

    def _emptied(self, parents, left):
        """Каталоги, из которых всё ушло, остаются: в zip/tar своей записи у них могло не быть."""
        return [self._dir_item(d) for d in sorted(parents - {""})
                if not any(n == d or n.startswith(d + "/") for n in left)]

    def _check_free(self, name, old):
        """Новому имени ничего не мешает — иначе OpError (архив не меняем)."""
        if name in old or any(n.startswith(name + "/") for n in old):
            raise fileops.OpError(f"В архиве уже есть «{name}» (ссылки и спецфайлы в панели не видны) — "
                                  "ничего не меняю.")
        parts = name.split("/")
        for i in range(1, len(parts)):
            up = "/".join(parts[:i])
            if up in old and not old[up][0]:
                raise fileops.OpError(f"«{up}» в архиве — файл, а не каталог — ничего не меняю.")

    # ---------- запуск ----------
    def run(self) -> list[str]:
        self.ui.begin(self.TITLE, 0)
        tmp = None
        try:
            changes = self._changes()
            if changes is None:
                return self.errors
            old, items, drop = changes
            new_bytes = sum(it.entry.size for it in items if it.entry.is_reg and not it.entry.is_link)
            old_bytes = sum(v[1] for n, v in old.items() if not v[0] and n not in drop)
            self.total = new_bytes + old_bytes
            folder = os.path.dirname(os.path.abspath(self.target))
            fd, tmp = tempfile.mkstemp(prefix="." + os.path.basename(self.target) + ".", suffix=".tclinux-tmp",
                                       dir=folder)
            os.close(fd)
            if self.fmt == "zip":
                self._write_zip(tmp, items, drop)
            else:
                self._write_tar(tmp, items, drop)
            self._verify()
            with open(tmp, "rb+") as f:            # сначала на диск, потом подмена
                os.fsync(f.fileno())
            try:
                mode = st.S_IMODE(os.stat(self.target).st_mode)
            except FileNotFoundError:
                um = os.umask(0)
                os.umask(um)
                mode = 0o666 & ~um
            os.chmod(tmp, mode)
            os.replace(tmp, self.target)
            tmp = None
            self.added, self.written = len(items), True
        except Cancelled:
            self.errors.append("Операция прервана — архив не изменён")
        except fileops.OpError as e:
            self.errors.append(str(e))
        except (OSError, tarfile.TarError, zipfile.BadZipFile, EOFError, zlib.error, lzma.LZMAError,
                NotImplementedError) as e:          # NotImplementedError — сжатие, которого zipfile не знает
            self.errors.append(f"{self.label}: {getattr(e, 'strerror', None) or e} — архив не изменён")
        finally:
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
            self.ui.end()
        return self.errors

    def target_inside(self, items):
        real = os.path.realpath(self.target)
        for it in items:
            if it.fs.local and it.entry.is_reg and os.path.realpath(it.path) == real:
                return True
        return False

    def _tick(self, label, n=0):
        self.done += n
        self.ui.progress(label, self.done, self.total)

    def _open_src(self, it):
        """Открыть источник до записи заголовка: не открылся — пропускаем с ошибкой, архив цел."""
        try:
            return it.fs.open_read(it.path)
        except OSError as e:
            self.errors.append(f"{it.fs.uri(it.path)}: {e.strerror or e} — не добавлен")
            return None

    # ---------- zip ----------
    def _write_zip(self, tmp, items, drop):
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as out:
            if os.path.exists(self.target):
                with zipfile.ZipFile(self.target) as old:
                    out.comment = old.comment
                    for i in old.infolist():
                        if self._dropped(i.filename, i.is_dir(), drop) or self._replace_zip(old, i, out):
                            continue
                        ni = _copy_zipinfo(i, self._new_name(i.filename))
                        if i.is_dir():
                            out.writestr(ni, b"")
                            continue
                        with old.open(i) as src, out.open(ni, "w", force_zip64=i.file_size >= zipfile.ZIP64_LIMIT) as dst:
                            self._copy(src, dst, i.filename)
            for it in items:
                e = it.entry
                zi = zipfile.ZipInfo(it.name + ("/" if e.is_dir and not e.is_link else ""),
                                     _zip_date(e.mtime))
                zi.create_system = 3                     # unix: права в external_attr
                if e.is_link:
                    try:
                        target = it.fs.readlink(it.path)
                    except OSError as ex:
                        self.errors.append(f"{it.fs.uri(it.path)}: {ex.strerror or ex} — не добавлен")
                        continue
                    zi.external_attr = (st.S_IFLNK | 0o777) << 16
                    out.writestr(zi, target.encode("utf-8", "surrogateescape"))
                    self.packed.append(it)
                elif e.is_dir:
                    zi.external_attr = ((st.S_IFDIR | st.S_IMODE(e.mode or 0o755)) << 16) | 0x10
                    out.writestr(zi, b"")
                elif e.is_reg:
                    zi.external_attr = (st.S_IFREG | st.S_IMODE(e.mode or 0o644)) << 16
                    zi.compress_type = zipfile.ZIP_DEFLATED
                    src = self._open_src(it)
                    if src is None:
                        continue
                    with src, out.open(zi, "w", force_zip64=e.size >= zipfile.ZIP64_LIMIT) as dst:
                        got = self._copy(src, dst, it.name)
                    if got != e.size:
                        raise OSError(errno.EIO, f"«{it.name}» изменился во время упаковки "
                                                 f"({e.size} → {got} байт)")
                    self.packed.append(it)
                else:
                    self.errors.append(f"{it.fs.uri(it.path)}: не файл и не каталог (устройство, сокет) — пропущен")

    # ---------- tar ----------
    def _write_tar(self, tmp, items, drop):
        comp = self.fmt.partition(":")[2]
        with tarfile.open(tmp, "w:" + comp if comp else "w", format=tarfile.PAX_FORMAT) as out:
            if os.path.exists(self.target):
                moved = {}                           # выкинутое имя -> жёсткая ссылка, которой достались данные
                with tarfile.open(self.target, "r:*") as old:
                    for m in old:
                        if self._dropped(m.name, m.isdir(), drop) or self._replace_tar(old, m, out):
                            continue
                        if m.islnk() and clean_name(m.linkname) in drop:
                            # данные лежали под выкинутым именем: первая ссылка становится файлом,
                            # остальные — ссылками на неё; иначе их содержимое пропало бы
                            gone = clean_name(m.linkname)
                            if gone in moved:
                                out.addfile(_relink(m, moved[gone]))
                                continue
                            try:
                                src = old.extractfile(m)
                            except KeyError:
                                src = None
                            if src is None:
                                out.addfile(m)       # ссылка и так была битой — оставляем как есть
                                continue
                            out.addfile(_as_file(m, src.seek(0, os.SEEK_END)), _rewound(src, self, m.name))
                            moved[gone] = m.name
                        elif m.isreg():
                            src = old.extractfile(m)         # дырки sparse разворачиваются здесь
                            out.addfile(self._header(_as_file(m, m.size) if m.issparse() else m),
                                        _Counting(src, self, m.name))
                        else:
                            out.addfile(self._header(m))       # каталоги, ссылки, устройства — как были
            for it in items:
                e = it.entry
                ti = tarfile.TarInfo(it.name)
                ti.mtime = int(e.mtime or time.time())
                ti.uname = ti.gname = ""
                if e.is_link:
                    try:
                        ti.linkname = it.fs.readlink(it.path)
                    except OSError as ex:
                        self.errors.append(f"{it.fs.uri(it.path)}: {ex.strerror or ex} — не добавлен")
                        continue
                    ti.type, ti.mode = tarfile.SYMTYPE, 0o777
                    out.addfile(ti)
                    self.packed.append(it)
                elif e.is_dir:
                    ti.type, ti.mode = tarfile.DIRTYPE, st.S_IMODE(e.mode or 0o755)
                    out.addfile(ti)
                elif e.is_reg:
                    ti.type, ti.mode, ti.size = tarfile.REGTYPE, st.S_IMODE(e.mode or 0o644), e.size
                    src = self._open_src(it)
                    if src is None:
                        continue
                    with src:
                        # tarfile сам проверит: короче заявленного — ошибка (вся операция отменится)
                        out.addfile(ti, _Counting(src, self, it.name))
                    self.packed.append(it)
                else:
                    self.errors.append(f"{it.fs.uri(it.path)}: не файл и не каталог (устройство, сокет) — пропущен")

    def _header(self, m):
        """Заголовок tar с новым именем; жёсткая ссылка хранит имя цели — оно тоже могло смениться."""
        name = self._new_name(m.name)
        link = self._new_name(m.linkname) if m.islnk() else m.linkname
        if name == m.name and link == m.linkname:
            return m
        c = _relink(m, link) if link != m.linkname else copy.copy(m)
        c.name = name
        c.pax_headers = {k: v for k, v in c.pax_headers.items() if k != "path"}
        return c

    def _copy(self, src, dst, label):
        n = 0
        while True:
            buf = src.read(CHUNK)
            if not buf:
                return n
            dst.write(buf)
            n += len(buf)
            self._tick(label, len(buf))


class Deleter(Packer):
    """Удалить из архива `target` элементы `paths` (пути внутри, каталоги — со всем содержимым).

    Тот же порядок, что у Packer: новый архив без них — рядом, затем подмена целиком. Каталог уходит
    вместе с тем, чего в панели не видно (ссылки, спецфайлы), файл — со всеми повторами своего имени
    (иначе «всплыла» бы старая версия). Элементы с опасными именами («..») не затрагиваются."""
    TITLE = "Удаление из архива"

    def __init__(self, ui, target: str, paths, label: str = "", exact: bool = False):
        """exact — для перемещения: удалить только перечисленное. Каталог, где есть что-то ещё (ссылки,
        спецфайлы: в панели их не видно и наружу они не скопировались), остаётся вместе с этим."""
        super().__init__(ui, target, [], "", label)
        self.paths, self.exact = list(paths), exact

    def _dropped(self, name, is_dir, drop):
        return clean_name(name) in drop

    def _changes(self):
        old = self._old_members()
        drop, parents = set(), set()
        for path in self.paths:
            if self.exact:
                break
            name = clean_name(path)                  # корень ("/") — None: «удалить всё» так не бывает
            hit = {n for n in old if n == name or n.startswith(name + "/")} if name else set()
            if not hit:
                self.errors.append(f"{self.label} → {name or path}: в архиве этого уже нет")
                continue
            drop |= hit
            parents.add(posixpath.dirname(name))
        if self.exact:
            names = {clean_name(p) for p in self.paths} - {None}
            drop = {n for n in names if n in old and not old[n][0]}
            for d in sorted(names - drop, key=len, reverse=True):       # изнутри наружу
                if any(n.startswith(d + "/") and n not in drop for n in old):
                    self.errors.append(f"{self.label} → {d}: в архиве остались ссылки или спецфайлы "
                                       "(в панели не видны)")
                elif d in old:
                    drop.add(d)
            parents = {posixpath.dirname(n) for n in names} - names
        if not drop:
            return None
        return old, self._emptied(parents, [n for n in old if n not in drop]), drop


def _inner_name(path):
    """Имя, которое ввёл пользователь, -> имя в архиве; негодное — OpError, а не тихая замена."""
    name = path.strip("/")
    if clean_name(name) != name:
        raise fileops.OpError(f"Имя не годится для архива: «{path}»")
    return name


class Renamer(Packer):
    """Переименовать (или переместить внутри архива) src -> dst; каталог — со всем содержимым,
    в том числе с тем, чего в панели не видно. Занятое имя — ошибка, не замена.
    Несколько сразу — src: список пар (откуда, куда), dst не нужен."""
    TITLE = "Переименование в архиве"

    def __init__(self, ui, target: str, src, dst: str | None = None, label: str = ""):
        super().__init__(ui, target, [], "", label)
        self.pairs = [(src, dst)] if dst is not None else list(src)
        self.moves = {}

    def _new_name(self, name):
        n = clean_name(name)
        parts = n.split("/") if n else []
        for i in range(1, len(parts) + 1):
            src = "/".join(parts[:i])
            if src in self.moves:
                slash = "/" if name.endswith("/") else ""    # так zip отмечает каталоги
                return self.moves[src] + n[len(src):] + slash
        return name

    def _changes(self):
        pairs = [(src.strip("/"), _inner_name(dst)) for src, dst in self.pairs]
        old = self._old_members()
        for src, dst in pairs:
            if not src or not any(n == src or n.startswith(src + "/") for n in old):
                raise fileops.OpError(f"{self.label} → {src or '/'}: в архиве этого уже нет")
            if dst.startswith(src + "/"):
                raise fileops.OpError("Нельзя переместить каталог внутрь самого себя.")
            self._check_free(dst, old)
        if len({dst for _, dst in pairs}) != len(pairs):
            raise fileops.OpError("Два элемента получили бы одно имя — ничего не меняю.")
        self.moves = dict(pairs)
        left = [self._new_name(n) for n in old]
        return old, self._emptied({posixpath.dirname(src) for src, _ in pairs}, left), set()


class DirMaker(Packer):
    """Создать в архиве пустой каталог (можно a/b/c)."""
    TITLE = "Создание каталога в архиве"

    def __init__(self, ui, target: str, path: str, label: str = ""):
        super().__init__(ui, target, [], "", label)
        self.path = path

    def _changes(self):
        name = _inner_name(self.path)
        if not os.path.exists(self.target):
            raise fileops.OpError(f"{self.label}: архива уже нет")
        old = self._old_members()
        self._check_free(name, old)
        return old, [self._new_item(name)], set()

    def _new_item(self, name):
        return self._dir_item(name)


class _Nothing:
    """Источник пустого файла."""
    @staticmethod
    def open_read(_path):
        return io.BytesIO()


class FileMaker(DirMaker):
    """Создать в архиве пустой файл (можно dir/file.txt)."""
    TITLE = "Создание файла в архиве"

    def _new_item(self, name):
        now = time.time()
        return _Item(_Nothing, name, name, Entry(name=posixpath.basename(name), path="/" + name,
                                                 mode=st.S_IFREG | 0o644, size=0, mtime=now, atime=now))


def digest(f) -> str:
    h = hashlib.sha256()
    while buf := f.read(CHUNK):
        h.update(buf)
    return h.hexdigest()


def file_digest(path) -> str:
    with open(path, "rb") as f:
        return digest(f)


class Updater(Packer):
    """Вернуть в архив исправленный файл: содержимое `inner` — из локального `source`, остальное как было.

    base — digest содержимого, с которого начали правку: в архиве теперь другое — conflict, архив не тронут
    (None — не проверять). Элемента уже нет — missing. Имя, права, владелец и место в архиве прежние."""
    TITLE = "Сохранение в архив"

    def __init__(self, ui, target: str, inner: str, source: str, base=None, label: str = ""):
        super().__init__(ui, target, [], "", label)
        self.inner, self.source, self.base_digest = clean_name(inner), source, base
        self.conflict = self.missing = False
        self.was = self.now = None                  # digest: что лежало в архиве и что записали
        self._sig = None

    def _stat(self):
        s = os.stat(self.source)
        return s.st_size, s.st_mtime_ns

    def _changes(self):
        if not os.path.exists(self.target):
            raise fileops.OpError(f"{self.label}: архива уже нет")
        old = self._old_members()
        if self.inner not in old or old[self.inner][0]:
            self.missing = True
            raise fileops.OpError(f"{self.label} → {self.inner}: в архиве этого файла уже нет")
        self._sig = self._stat()
        return old, [], set()

    def _seen(self, src):
        """Содержимое элемента, который заменяем. True — первый с этим именем (повторы не нужны)."""
        first = self.was is None
        with src:
            self.was = digest(src)                   # при повторах имени важен последний: его и правили
        return first

    def _replace_zip(self, old, i, out):
        if i.is_dir() or clean_name(i.filename) != self.inner:
            return False
        if self._seen(old.open(i)):
            ni = _copy_zipinfo(i, i.filename)
            ni.date_time = _zip_date(time.time())
            ni.extra = _strip_extra(ni.extra, {0x000a, 0x5455, 0x5855})     # прежние даты (NTFS, unix)
            with open(self.source, "rb") as src, \
                    out.open(ni, "w", force_zip64=self._sig[0] >= zipfile.ZIP64_LIMIT) as dst:
                self._copy(src, dst, i.filename)
        return True

    def _replace_tar(self, old, m, out):
        if not (m.isreg() or m.islnk()) or clean_name(m.name) != self.inner:
            return False
        src = old.extractfile(m)
        if self._seen(src):
            c = _as_file(m, self._sig[0])
            c.mtime = int(time.time())
            c.pax_headers = {k: v for k, v in c.pax_headers.items() if k not in ("mtime", "atime", "ctime")}
            with open(self.source, "rb") as f:
                out.addfile(c, _Counting(f, self, m.name))
        return True

    def _verify(self):
        if self.base_digest is not None and self.was != self.base_digest:
            self.conflict = True
            raise fileops.OpError(f"{self.label} → {self.inner}: файл в архиве изменился")
        self.now = file_digest(self.source)
        if self._stat() != self._sig:
            raise fileops.OpError(f"«{self.inner}» изменился во время сохранения — архив не изменён")


class _Counting:
    """Поток-обёртка для tarfile.addfile: прогресс и «Отмена» между блоками."""

    def __init__(self, raw, packer, label):
        self.raw, self.p, self.label = raw, packer, label

    def read(self, n=-1):
        buf = self.raw.read(n if n and n > 0 else CHUNK)
        if buf:
            self.p._tick(self.label, len(buf))
        return buf


def _rewound(src, packer, label):
    src.seek(0)
    return _Counting(src, packer, label)


def _relink(m, linkname):
    """Та же жёсткая ссылка, но на другое имя."""
    c = copy.copy(m)
    c.linkname = linkname
    c.pax_headers = {k: v for k, v in m.pax_headers.items() if k != "linkpath"}
    return c


def _as_file(m, size):
    """Обычный файл с именем и атрибутами m (из sparse-файла или жёсткой ссылки)."""
    c = tarfile.TarInfo(m.name)
    c.size = size
    for a in ("mtime", "mode", "uid", "gid", "uname", "gname"):
        setattr(c, a, getattr(m, a))
    c.pax_headers = {k: v for k, v in m.pax_headers.items() if not k.startswith("GNU.sparse") and k not in ("size", "linkpath")}
    c.type = tarfile.REGTYPE
    return c


def _copy_zipinfo(i, name):
    n = zipfile.ZipInfo(name, i.date_time)
    for a in ("compress_type", "comment", "extra", "create_system", "external_attr", "internal_attr",
              "flag_bits"):
        setattr(n, a, getattr(i, a))
    n.flag_bits &= 0x800                                 # оставляем только «имя в UTF-8»
    if n.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED, zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA):
        n.compress_type = zipfile.ZIP_DEFLATED
    # zip64 zipfile допишет сам (иначе будет два); 0x7075 — старое имя в Unicode, после смены имени лишнее
    n.extra = _strip_extra(i.extra, {0x0001} if name == i.filename else {0x0001, 0x7075})
    return n


def _strip_extra(extra: bytes, tags) -> bytes:
    """Убрать из extra поля с этими номерами."""
    out, i = b"", 0
    while i + 4 <= len(extra):
        tag = int.from_bytes(extra[i:i + 2], "little")
        ln = int.from_bytes(extra[i + 2:i + 4], "little")
        if tag not in tags:
            out += extra[i:i + 4 + ln]
        i += 4 + ln
    return out


def _zip_date(mtime):
    t = time.localtime(mtime or time.time())
    if t.tm_year < 1980:
        return (1980, 1, 1, 0, 0, 0)
    return t[:6]


def _zip_time(dt):
    try:
        return time.mktime(tuple(dt) + (0, 0, -1))
    except (OverflowError, ValueError):
        return 0
