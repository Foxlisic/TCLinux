"""Загрузка плагинов, меню «Плагины», окно управления. Публичный API — plugin_api.py, описание — PLUGIN.md.

Где ищем: <программа>/plugins/<id>/ (встроенные — включены по умолчанию) и
~/.local/share/tclinux/plugins/<id>/ (свои — ВЫКЛЮЧЕНЫ, пока не включить в «Плагины…»:
плагин — это код с полными правами пользователя, включать надо осознанно).

Плагин падает — команда/плагин сообщает об ошибке, программа живёт дальше.
"""
import importlib.util
import json
import os
import posixpath
import re
import shlex
import subprocess
import sys
import traceback

from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QAction, QKeySequence
from shiboken6 import isValid
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
                               QMenu, QMessageBox, QPushButton, QVBoxLayout)

import plugin_api
from bg import run_bg
from plugin_api import (API_VERSION, RESERVED_KEYS, STATUS_TAGS, VIEWER_KEYS, Context, PanelStatus, PluginAPI,
                        Progress, SettingsContext, ViewerContext, format_error, hold_script, match_suffix)
from settings import ssh_shell_command, terminal_command

APP_DIR = os.path.dirname(os.path.abspath(__file__))
BUILTIN_DIR = os.path.join(APP_DIR, "plugins")
USER_DIR = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"),
                        "tclinux", "plugins")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}$")


class Plugin:
    def __init__(self, folder, builtin):
        self.folder, self.builtin = folder, builtin
        self.id = os.path.basename(folder)
        self.meta, self.error, self.commands, self.loaded = {}, "", [], False
        self.archives, self.open_hooks, self.status_providers = [], [], []
        self.edit_hooks = []
        self.databases = []
        self.audios = []
        self.viewer_commands, self.settings_fn = [], None
        self.outlines = []

    @property
    def name(self):
        return self.meta.get("name") or self.id


def read_manifest(folder) -> dict:
    """plugin.json → dict; ошибки — ValueError с понятным текстом."""
    pid = os.path.basename(folder)
    if not ID_RE.match(pid):
        raise ValueError(f"имя папки «{pid}»: только a-z, 0-9, _ и -")
    try:
        with open(os.path.join(folder, "plugin.json"), encoding="utf-8") as f:
            meta = json.load(f)
    except FileNotFoundError:
        raise ValueError("нет plugin.json") from None
    except json.JSONDecodeError as e:
        raise ValueError(f"plugin.json: {e}") from None
    if not isinstance(meta, dict):
        raise ValueError("plugin.json: ожидался объект {…}")
    if meta.get("id", pid) != pid:
        raise ValueError(f"plugin.json: id «{meta.get('id')}» не совпадает с именем папки «{pid}»")
    api = meta.get("api")
    if not isinstance(api, int) or api < 1:
        raise ValueError("plugin.json: нужно поле \"api\": 1")
    if api > API_VERSION:
        raise ValueError(f"плагин для API {api}, а программа поддерживает {API_VERSION} — обнови TCLinux")
    if not os.path.isfile(os.path.join(folder, "__init__.py")):
        raise ValueError("нет __init__.py")
    return meta


def discover(dirs=None) -> list[Plugin]:
    """Все плагины: встроенные, потом свои (свой с тем же id перекрывает встроенный)."""
    found = {}
    for base, builtin in dirs or ((BUILTIN_DIR, True), (USER_DIR, False)):
        if not os.path.isdir(base):
            continue
        for name in sorted(os.listdir(base)):
            folder = os.path.join(base, name)
            if not os.path.isdir(folder) or name.startswith((".", "_")):
                continue
            p = Plugin(folder, builtin)
            try:
                p.meta = read_manifest(folder)
            except ValueError as e:
                p.error = str(e)
            found[p.id] = p
    return list(found.values())


def import_plugin(p: Plugin):
    """Импорт как пакета tclinux_plugin_<id> — внутри работают относительные импорты (from . import x)."""
    modname = f"tclinux_plugin_{p.id.replace('-', '_')}"
    for k in [k for k in sys.modules if k == modname or k.startswith(modname + ".")]:
        del sys.modules[k]                 # перезагрузка после правки / повторного включения
    spec = importlib.util.spec_from_file_location(modname, os.path.join(p.folder, "__init__.py"),
                                                  submodule_search_locations=[p.folder])
    mod = importlib.util.module_from_spec(spec)
    sys.modules[modname] = mod
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        sys.modules.pop(modname, None)
        raise
    if not callable(getattr(mod, "register", None)):
        raise ValueError("в __init__.py нет функции register(api)")
    return mod


class Host:
    """То, что Context может попросить у программы. Тонкий слой над MainWindow."""

    def __init__(self, main):
        self.main = main
        self.window = main
        self.windows = []                                  # окна плагинов (show_window)

    def active_panel(self):
        return self.main.active

    def other_panel(self):
        return self.main.other()

    def run_bg(self, title, fn, progress=False, parent=None):
        parent = parent or self.main
        if progress:                     # плагину — только begin/progress/cancelled, не весь внутренний ui
            return run_bg(parent, title, lambda ui: fn(Progress(ui)), delay=0.3)
        return run_bg(parent, title, lambda ui: fn(), delay=0.3)

    def show_window(self, w):
        if w not in self.windows:
            self.windows.append(w)
            w.destroyed.connect(lambda *_: self._forget())
        w.setWindowState(w.windowState() & ~Qt.WindowMinimized)
        w.show()
        w.raise_()
        w.activateWindow()

    def _forget(self):
        self.windows = [w for w in self.windows if isValid(w)]

    def close_windows(self) -> bool:
        """Выход из программы: закрыть окна плагинов. False — одно из них осталось (не сохранено)."""
        self._forget()
        return all(w.close() for w in list(self.windows) if isValid(w) and w.isVisible())

    def open_external(self, path):
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def view_text(self, title, text, lang):
        import tempfile
        from viewer import ViewerWindow
        ext = re.sub(r"[^\w]", "", lang or "")[:10] or "txt"
        if not self.main.tmpdir:
            self.main.tmpdir = tempfile.mkdtemp(prefix="tclinux-")
        d = os.path.join(self.main.tmpdir, "plugin-text")
        os.makedirs(d, exist_ok=True)
        fd, path = tempfile.mkstemp(dir=d, prefix="view-", suffix="." + ext)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        # из модального окна плагина (например, «Состояние» git) — окно просмотра делаем его дочерним:
        # иначе модальное окно перехватывает ввод, и просмотр тут же уходит под него и не открывается
        from PySide6.QtWidgets import QApplication
        parent = QApplication.activeModalWidget() or self.main
        w = ViewerWindow(path, parent, font=self.main.viewer_font(), title=title,
                         on_font_size=self.main.set_viewer_size)
        w.setWindowFlag(Qt.Window, True)
        w.show()
        w.raise_()
        w.activateWindow()

    def color(self, name):
        from theme import C
        if name in STATUS_TAGS:
            return getattr(C, "ST_" + name.upper()).name()
        return {"text": C.TEXT, "bg": C.BG, "hint": C.HINT, "error": C.ERROR, "ok": C.WRITABLE_FG,
                "accent": C.ACTIVE_HDR}[name].name()

    def message(self, kind, text, parent=None):
        parent = parent or self.main
        if kind == "ask":
            return QMessageBox.question(parent, "TCLinux", text) == QMessageBox.Yes
        (QMessageBox.information if kind == "info" else QMessageBox.warning)(parent, "TCLinux", text)
        return None

    def status(self, text, ms):
        self.main.statusBar().showMessage(text, ms)

    def run_in_terminal(self, fs, cwd, command, hold):
        if self.main.settings.get("plugins_in_console", True) and self.main.run_in_console(fs, cwd, command):
            return
        script = hold_script(command, cwd) if hold else f"cd {shlex.quote(cwd)} && {command}"
        if fs.local:
            cmd, where = terminal_command(self.main.settings, ["sh", "-c", script]), cwd
        else:
            ssh = ssh_shell_command(fs.alias, cwd)[:-1]           # ssh -t [-p] host — без своей оболочки
            cmd, where = terminal_command(self.main.settings, ssh + [script]), os.path.expanduser("~")
        subprocess.Popen(cmd, cwd=where, start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class _StatusBus(QObject):
    """Результаты panel_status из рабочих потоков -> в поток интерфейса (сигнал Qt между потоками)."""
    done = Signal(object, int, str, object, str)        # панель, поколение, путь, {имя: метка}, заметка


class PluginManager:
    def __init__(self, main, menu):
        self.main = main
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="panel-status")
        self.bus = _StatusBus()
        self.bus.done.connect(self._apply_status)
        self._status_errors = set()                        # о сломанном провайдере пишем в stderr один раз
        self.host = Host(main)
        self.plugins: list[Plugin] = []
        self.actions: list[QAction] = []
        self.menu = menu                                    # «Плагины» в главном меню
        self.top_menus = {}                                 # свои меню плагинов: заголовок -> QMenu
        self.tool_actions = []                              # кнопки плагинов на панели инструментов: (QAction, команда)

    # ---------- состояние ----------
    def enabled(self, p: Plugin) -> bool:
        state = self.main.settings.get("plugins", {}).get(p.id)
        return p.builtin if state is None else bool(state)

    def set_enabled(self, p: Plugin, on: bool):
        self.main.settings.setdefault("plugins", {})[p.id] = bool(on)
        self.main.save_settings()

    def store(self, pid) -> dict:
        data = self.main.settings.setdefault("plugin_data", {})
        if not isinstance(data.get(pid), dict):
            data[pid] = {}
        return data[pid]

    # ---------- загрузка ----------
    def load_all(self):
        for a in self.actions:
            self.main.removeAction(a)
        self.actions.clear()
        self.menu.clear()
        tb = getattr(self.main, "toolbar", None)
        for a, _c in self.tool_actions:                     # кнопки плагинов — заново
            if tb is not None:
                tb.removeAction(a)
            a.deleteLater()
        self.tool_actions.clear()
        for m in self.top_menus.values():                   # свои меню плагинов — заново
            self.main.menuBar().removeAction(m.menuAction())
            m.deleteLater()
        self.top_menus.clear()
        self.plugins = discover()
        taken = {}                                         # клавиша -> кто занял
        for p in self.plugins:
            if p.error or not self.enabled(p):
                continue
            api = PluginAPI(p.id, self.store(p.id), p.folder)
            try:
                import_plugin(p).register(api)
                p.loaded = True
            except BaseException as e:                      # noqa: BLE001 — чужой код, что угодно
                p.error = "ошибка при загрузке: " + format_error(e)
                traceback.print_exc()
                continue
            p.commands = api.commands
            self._add_buttons(p, api.commands)
            p.archives, p.open_hooks, p.edit_hooks = api.archives, api.open_hooks, api.edit_hooks
            p.databases = api.databases
            p.audios = api.audios
            p.status_providers = api.status_providers
            p.viewer_commands, p.settings_fn = api.viewer_commands, api.settings_fn
            p.outlines = api.outlines
            for vc in p.viewer_commands:
                if vc.key and (QKeySequence(vc.key).isEmpty() or QKeySequence(vc.key).toString() in VIEWER_KEYS):
                    p.error = f"клавиша {vc.key} занята просмотрщиком — «{vc.title}» без клавиши"
                    vc.key = None
            for c in api.commands:
                self._add(p, c, taken)
        self.menu.addSeparator()
        self.menu.addAction("Управление &плагинами…", self.dialog)
        if hasattr(self.main, "rside"):                     # перезагрузка плагинов при открытых панелях
            all_panels = self.main.all_panels
            for panel in all_panels():
                if getattr(panel.fs, "scheme", "") != "db":
                    self.request_status(panel)

    def _add(self, p, c, taken):
        a = QAction(c.title, self.main)
        a.triggered.connect(lambda _=False, c=c: self.run(c))
        if c.key:
            seq = QKeySequence(c.key)
            norm = seq.toString()
            alt_letter = re.fullmatch(r"Alt\+\w", norm) is not None      # Alt+буква — навигация по меню
            if seq.isEmpty() or norm in RESERVED_KEYS or c.key in RESERVED_KEYS or alt_letter:
                p.error = f"клавиша {c.key} занята программой — команда «{c.title}» без клавиши"
            elif norm in taken:
                p.error = f"клавиша {c.key} уже у плагина «{taken[norm]}» — команда «{c.title}» без клавиши"
            else:
                taken[norm] = p.name
                a.setShortcut(seq)
                self.main.addAction(a)                      # клавиша работает в любом месте окна
        self.target_menu(c).addAction(a)
        self.actions.append(a)

    def _add_buttons(self, p, commands):
        """Кнопки плагина на панели инструментов: после кнопок программы, группа плагина — через разделитель."""
        tb = getattr(self.main, "toolbar", None)
        cmds = [c for c in commands if c.toolbar]
        if tb is None or not cmds:
            return
        end = getattr(self.main, "toolbar_end", None)        # правее — только сообщения программы
        sep = tb.insertSeparator(end)
        self.tool_actions.append((sep, None))
        for c in cmds:
            title = c.title.replace("&", "").rstrip("…").strip()
            icon = self._icon(p, c.icon)
            a = QAction(icon, title, self.main) if icon is not None else QAction(title, self.main)
            a.setToolTip(c.tooltip or (title + (f" ({c.key})" if c.key else "")))
            a.triggered.connect(lambda _=False, c=c: self.run(c))
            tb.insertAction(end, a)
            self.tool_actions.append((a, c))
        self.update_buttons()

    @staticmethod
    def _icon(p, name):
        from PySide6.QtGui import QIcon
        if not name:
            return None
        path = os.path.normpath(os.path.join(p.folder, name))
        if path.startswith(os.path.normpath(p.folder) + os.sep) and os.path.isfile(path):
            icon = QIcon(path)                             # файл плагина (только внутри его папки)
            if not icon.isNull():
                return icon
        icon = QIcon.fromTheme(name)
        return None if icon.isNull() else icon

    def update_buttons(self):
        """Кнопки плагинов: доступны, только когда visible(ctx) для активной панели — True."""
        panel = getattr(self.main, "active", None)
        if panel is None:
            return
        is_db = getattr(panel.fs, "scheme", "") == "db"
        for a, c in self.tool_actions:
            if c is None:
                continue
            ok = not (c.where == "files" and is_db)
            if ok and c.visible is not None:
                try:
                    ctx = Context(self.host, self.store(c.plugin_id), self.main.save_settings, panel=panel)
                    ok = bool(c.visible(ctx))
                except Exception:                           # noqa: BLE001
                    ok = False
            a.setEnabled(ok)

    def target_menu(self, c):
        """Куда в главном меню: своё меню плагина (menu=…) — перед «Плагины», иначе «Плагины»."""
        if not c.menu:
            return self.menu
        key = c.menu.replace("&", "").strip().lower()
        m = self.top_menus.get(key)
        if m is None:
            m = QMenu(c.menu, self.main)
            self.main.menuBar().insertMenu(self.menu.menuAction(), m)
            self.top_menus[key] = m
        return m

    # ---------- контекстное меню (правая кнопка) ----------
    def context_commands(self, panel):
        """[(группа, [(заголовок, функция)])] для правой кнопки в этой панели.
        Группа — меню плагина (menu=…) или имя плагина; visible(ctx) решает, показывать ли."""
        groups = {}
        is_db = getattr(panel.fs, "scheme", "") == "db"
        for p in self.plugins:
            for c in p.commands:
                if not c.context or (c.where == "files" and is_db):
                    continue
                if c.visible is not None:
                    try:
                        ctx = Context(self.host, self.store(p.id), self.main.save_settings, panel=panel)
                        if not c.visible(ctx):
                            continue
                    except Exception:                       # noqa: BLE001 — не уверены — не показываем
                        continue
                title = (c.menu or p.name).replace("&", "").strip()
                groups.setdefault(title, []).append((c.title, lambda c=c: self.run(c, panel)))
        return list(groups.items())

    # ---------- архивы и «открыть файл» ----------
    def archive_format(self, name: str):
        """Формат архива по имени файла: самый длинный подходящий суффикс среди включённых плагинов."""
        best, best_len = None, 0
        for p in self.plugins:
            for f in p.archives:
                suf = match_suffix(name, f.suffixes)
                if suf and len(suf) > best_len:
                    best, best_len = f, len(suf)
        return best

    def audio_format(self, name: str):
        """[API 9] Музыкальный формат по имени файла: самый длинный суффикс среди включённых плагинов."""
        best, best_len = None, 0
        for p in self.plugins:
            for f in p.audios:
                suf = match_suffix(name, f.suffixes)
                if suf and len(suf) > best_len:
                    best, best_len = f, len(suf)
        return best

    def database_format(self, name: str, head: bytes | None = None):
        """[API 8] Формат файла базы по имени (самый длинный суффикс) и, если у формата есть probe, —
        по первым байтам head (None — байты не прочитаны: probe не спрашиваем)."""
        cands = []
        for p in self.plugins:
            for f in p.databases:
                suf = match_suffix(name, f.suffixes)
                if suf:
                    cands.append((len(suf), f))
        for _n, f in sorted(cands, key=lambda x: -x[0]):
            if f.probe is None or head is None:
                return f
            try:
                if f.probe(head):
                    return f
            except Exception:                                   # noqa: BLE001 — код плагина
                traceback.print_exc()
        return None

    def try_open(self, panel, path: str) -> bool:
        """Хуки «открыть файл»: True — плагин забрал файл. Упал — ошибка в окно, файл не открываем."""
        return self._try_hooks("open_hooks", panel, path)

    def try_edit(self, panel, path: str) -> bool:
        """[API 10] То же для F4; path — всегда файл на диске."""
        return self._try_hooks("edit_hooks", panel, path)

    def _try_hooks(self, kind, panel, path):
        name = posixpath.basename(path)
        for p in self.plugins:
            for h in getattr(p, kind):
                if not match_suffix(name, h.suffixes):
                    continue
                try:
                    ctx = Context(self.host, self.store(p.id), self.main.save_settings, panel=panel)
                    if h.fn(ctx, path):
                        return True
                except plugin_api.PluginError as e:
                    QMessageBox.warning(self.main, name, str(e))
                    return True
                except Exception as e:                          # noqa: BLE001
                    traceback.print_exc()
                    QMessageBox.warning(self.main, "Ошибка плагина",
                                        f"Плагин «{p.id}», открытие «{name}»:\n\n{format_error(e)}")
                    return True
        return False

    # ---------- пометки в панели (panel_status) ----------
    def request_status(self, panel):
        """Панель показала каталог: спросить провайдеров в фоне. Только локальные панели."""
        panel.status_gen = getattr(panel, "status_gen", 0) + 1
        providers = [(p.id, s.fn) for p in self.plugins for s in p.status_providers]
        if not providers or not panel.fs.local:
            if getattr(panel, "status_note", "") or getattr(panel, "status_marked", False):
                panel.apply_status({}, "")                  # плагин выключили — убрать старые пометки
            return
        gen, path = panel.status_gen, panel.path

        def work():
            marks, notes = {}, []
            for pid, fn in providers:
                try:
                    res = fn(path)
                except Exception as e:                      # noqa: BLE001 — чужой код
                    if pid not in self._status_errors:
                        self._status_errors.add(pid)
                        print(f"tclinux: плагин {pid}: panel_status: {format_error(e)}", file=sys.stderr)
                    continue
                if not isinstance(res, PanelStatus):
                    continue
                for name, tag in res.marks.items():
                    if isinstance(name, str) and tag in STATUS_TAGS and "/" not in name:
                        marks.setdefault(name, tag)         # первый плагин важнее
                if res.header.strip():
                    notes.append(" ".join(res.header.split())[:60])
            self.bus.done.emit(panel, gen, path, marks, "  ".join(notes))

        self.pool.submit(work)

    def _apply_status(self, panel, gen, path, marks, note):
        try:
            alive = panel.status_gen == gen and panel.path == path and panel.fs.local
        except RuntimeError:                               # панель уже закрыта (вкладку убрали)
            return
        if alive:
            try:
                panel.apply_status(marks, note)
            except RuntimeError:
                pass

    def run(self, c, panel=None):
        p = panel or self.main.active
        if c.where == "files" and getattr(p.fs, "scheme", "") == "db":
            self.main.statusBar().showMessage(f"«{c.title.replace('&', '')}» — только в файловой панели", 5000)
            return
        try:
            ctx = Context(self.host, self.store(c.plugin_id), self.main.save_settings, panel=p)
            c.fn(ctx)
        except plugin_api.PluginError as e:
            QMessageBox.warning(self.main, c.title.replace("&", ""), str(e))
        except Exception as e:                              # noqa: BLE001
            traceback.print_exc()
            QMessageBox.warning(self.main, "Ошибка плагина",
                                f"Плагин «{c.plugin_id}», команда «{c.title.replace('&', '')}»:\n\n{format_error(e)}")

    # ---------- просмотрщик F3 (API 6) ----------
    def viewer_menu(self, viewer, menu):
        """Пункты плагинов в меню «Файл» просмотрщика — по суффиксу открытого файла."""
        name = posixpath.basename(viewer.source.rstrip("/")) or os.path.basename(viewer.path)
        added = False
        for p in self.plugins:
            if not p.loaded or not self.enabled(p):
                continue
            for vc in p.viewer_commands:
                if vc.suffixes and not match_suffix(name, vc.suffixes):
                    continue
                if not added:
                    menu.addSeparator()
                    added = True
                a = QAction(vc.title, viewer)
                if vc.key:
                    a.setShortcut(QKeySequence(vc.key))
                a.triggered.connect(lambda _=False, vc=vc: self.run_viewer(vc, viewer))
                menu.addAction(a)

    def outline_providers(self, name):
        """[API 7] Функции структуры для файла name — включённые плагины, по суффиксу."""
        out = []
        for p in self.plugins:
            if p.loaded and self.enabled(p):
                out += [fn for suffixes, fn in p.outlines if match_suffix(name, suffixes)]
        return out

    def run_viewer(self, vc, viewer):
        title = vc.title.replace("&", "")
        try:
            vc.fn(ViewerContext(self.host, self.store(vc.plugin_id), self.main.save_settings, viewer))
        except plugin_api.PluginError as e:
            QMessageBox.warning(viewer, title, str(e))
        except plugin_api.Cancelled:
            viewer.statusBar().showMessage("Отменено", 4000)
        except Exception as e:                              # noqa: BLE001
            traceback.print_exc()
            QMessageBox.warning(viewer, "Ошибка плагина",
                                f"Плагин «{vc.plugin_id}», команда «{title}»:\n\n{format_error(e)}")

    def open_settings(self, p, parent=None):
        if not p.settings_fn:
            return
        parent = parent or self.main
        try:
            p.settings_fn(SettingsContext(self.host, self.store(p.id), self.main.save_settings, parent))
        except plugin_api.PluginError as e:
            QMessageBox.warning(parent, p.name, str(e))
        except Exception as e:                              # noqa: BLE001
            traceback.print_exc()
            QMessageBox.warning(parent, "Ошибка плагина", f"Плагин «{p.id}», настройки:\n\n{format_error(e)}")

    # ---------- окно «Плагины» ----------
    def dialog(self):
        d = QDialog(self.main)
        d.setWindowTitle("Плагины")
        d.resize(620, 420)
        lay = QVBoxLayout(d)
        lay.addWidget(QLabel(f"Встроенные: {BUILTIN_DIR}\nСвои: {USER_DIR}\n"
                             "Свои плагины по умолчанию выключены: плагин — это код с правами твоего пользователя."))
        lst = QListWidget()
        for p in self.plugins:
            src = "встроенный" if p.builtin else "свой"
            ver = p.meta.get("version", "")
            text = f"{p.name} {ver} — {src}"
            if p.meta.get("description"):
                text += f"\n    {p.meta['description']}"
            fmts = ([f.title for f in p.archives] + [f"база {f.title}: {' '.join(f.suffixes)}" for f in p.databases]
                    + [f"музыка {f.title}: {' '.join(f.suffixes)}" for f in p.audios]
                    + [f"открытие {', '.join(h.suffixes)}" for h in p.open_hooks]
                    + [f"F4: {' '.join(h.suffixes)}" for h in p.edit_hooks])
            if fmts:
                text += "\n    " + "; ".join(fmts)
            if p.outlines:
                text += "\n    Структура: " + " ".join(sorted({x for suf, _ in p.outlines for x in suf}))
            if p.viewer_commands:
                text += "\n    F3: " + "; ".join(vc.title.replace("&", "") for vc in p.viewer_commands)
            if p.commands:
                text += "\n    " + "; ".join(c.title.replace("&", "") + (f" [{c.key}]" if c.key else "")
                                             for c in p.commands)
            if p.error:
                text += f"\n    ⚠ {p.error}"
            it = QListWidgetItem(text)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if self.enabled(p) else Qt.Unchecked)
            it.setData(Qt.UserRole, p.id)
            lst.addItem(it)
        if not self.plugins:
            lst.addItem("Плагинов нет")
        lay.addWidget(lst, 1)
        row = QHBoxLayout()
        cfg = QPushButton("&Настройки…")
        cfg.setAutoDefault(False)
        by_id0 = {p.id: p for p in self.plugins}

        def cur_plugin():
            it = lst.currentItem()
            return by_id0.get(it.data(Qt.UserRole)) if it else None

        def upd():
            p = cur_plugin()
            cfg.setEnabled(bool(p and p.settings_fn and p.loaded))
            cfg.setToolTip("" if cfg.isEnabled() else "У плагина нет настроек (или он выключен)")
        lst.currentItemChanged.connect(lambda *_: upd())
        cfg.clicked.connect(lambda: self.open_settings(cur_plugin(), d))
        row.addWidget(cfg)
        row.addStretch(1)
        lay.addLayout(row)
        upd()
        self._dialog = d                                    # для тестов
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(d.accept)
        bb.rejected.connect(d.reject)
        lay.addWidget(bb)
        if d.exec() != QDialog.Accepted:
            return
        by_id = {p.id: p for p in self.plugins}
        for i in range(lst.count()):
            it = lst.item(i)
            pid = it.data(Qt.UserRole)
            if pid in by_id and (it.checkState() == Qt.Checked) != self.enabled(by_id[pid]):
                p = by_id[pid]
                if it.checkState() == Qt.Checked and not p.builtin and not QMessageBox.question(
                        self.main, "Включить плагин",
                        f"Включить «{p.name}»?\n\n{p.folder}\n\nПлагин выполняется с правами твоего "
                        "пользователя: может читать и менять файлы. Включай только то, чему доверяешь.") \
                        == QMessageBox.Yes:
                    continue
                self.set_enabled(p, it.checkState() == Qt.Checked)
        self.load_all()                                     # применяем сразу, без перезапуска
