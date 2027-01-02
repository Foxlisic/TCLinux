"""Public plugin API of TCLinux. Plugins import ONLY this module (see PLUGIN.md).

Everything else in the program is internal and may change between versions; this module keeps
backward compatibility within one API_VERSION.

A plugin is a folder with plugin.json and __init__.py that defines register(api: PluginAPI).
Commands get a Context: what is open in the active panel plus safe helpers (read files on local
disk or SFTP, run a command in a terminal, ask the user, remember settings).

Deliberately absent: writing to databases from commands (a database driver, API 8, writes only when the
program asks it to), passwords and secrets, direct access to the main window.

API history: 1 — commands, Context. 2 — archives as folders (api.archive), «open file» hooks
(api.on_open), progress in run_bg, ctx.kind / ctx.readonly / color(). 3 — marks on panel items and
a note in the panel header (api.panel_status), ctx.view_text, ctx.reload(both=True). 4 — commands
in an own top-level menu (menu=), in the right-click menu (context=, visible=), status colors in
ctx.color(). 5 — buttons on the main toolbar (toolbar=, icon=). 6 — items in the «Файл» menu of the
viewer F3 (api.viewer_command, ViewerContext), a settings window of the plugin (api.settings). 7 — the
«Структура» panel of the viewer: symbols of a file (api.viewer_outline). 8 — database files open as a
database panel (api.database): the plugin is the driver, the program keeps read-only and the SQL checks.
9 — music formats for the player in F3 (api.audio): the plugin turns a file into sound (PCM).
10 — own editors on F4 (api.on_edit), ctx.show_window.
Plugins written for older versions still load.
"""
import posixpath
import shlex
import traceback

from errors import Cancelled  # noqa: F401 — public: raise/catch it in plugins

API_VERSION = 10

# keys the program itself uses — a plugin cannot take them
RESERVED_KEYS = {
    "F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "Alt+F5", "Ctrl+F5", "Alt+F7", "Ctrl+F7", "Shift+F4", "Shift+F6", "Ctrl+M", "Ctrl+O", "Ctrl+Shift+O", "Alt+Left", "Alt+Right", "Ctrl+Shift+Left", "Ctrl+Shift+Right", "Shift+F8", "Alt+F4",
    "Ctrl+B", "Ctrl+C", "Ctrl+X", "Ctrl+V", "Ctrl+D", "Ctrl+F", "Ctrl+Shift+F", "Ctrl+H", "Ctrl+L", "Ctrl+R",
    "Ctrl+T", "Ctrl+U", "Ctrl+W", "Ctrl+Tab", "Ctrl+Shift+Tab", "Ctrl+Up", "Ctrl+Shift+Up",
    "Ctrl+Return", "Ctrl+Enter", "Return", "Enter", "Shift+Return", "Shift+Enter", "Tab", "Backspace", "Insert", "Delete",
    "Shift+Delete", "Space", "Esc",
}
# [API 6] keys of the viewer F3 — a viewer_command cannot take them
VIEWER_KEYS = {
    "Esc", "F10", "1", "2", "3", "4", "W", "Ctrl+=", "Ctrl++", "Ctrl+-", "Ctrl+0", "Ctrl+1", "Ctrl+2", "Ctrl+3",
    "Ctrl+4", "Ctrl+5", "F7", "Ctrl+F", "F3", "Shift+F3", "Ctrl+S", "F8",
}
# [API 7] kinds of symbols for viewer_outline (an unknown kind is shown as "other")
OUTLINE_KINDS = (
    "namespace", "module", "package", "class", "interface", "trait", "enum", "struct", "union",
    "function", "method", "prototype", "property", "constant", "macro", "typedef", "variable",
    "task", "instance", "label", "heading", "other",
)
READ_LIMIT = 4 << 20                      # read_text: not more than 4 MB


class PluginError(Exception):
    """Raise it from a command to show a short message to the user (without a traceback)."""


def _suffixes(items, what):
    out = []
    for x in items:
        x = str(x).strip().lower()
        if not x:
            continue
        out.append(x if x.startswith(".") else "." + x)
    if not out:
        raise ValueError(f"{what}: give at least one suffix, e.g. ['.zip']")
    return tuple(sorted(set(out), key=len, reverse=True))      # длинные первыми: .tar.gz раньше .gz


def match_suffix(name: str, suffixes) -> str | None:
    """Какой суффикс подошёл к имени файла (без учёта регистра), или None."""
    low = name.lower()
    for suf in suffixes:
        if low.endswith(suf) and len(low) > len(suf):
            return suf
    return None


class ArchiveEntry:
    """One item of an archive, as a plugin's reader yields it (see PluginAPI.archive).

    name  — path inside the archive as stored ("dir/file.txt"); the program cleans it itself
    kind  — "file", "dir" or "other" (links, devices… — the program hides them)
    size  — size of the content in bytes (must be exact: reading stops at it)
    mtime — modification time, Unix seconds (0 — unknown)
    mode  — Unix permission bits if known (only the x bits are kept)
    key   — anything the reader needs to find the item again in open() (offset, ZipInfo…)
    """
    __slots__ = ("name", "kind", "size", "mtime", "mode", "key")

    def __init__(self, name, kind="file", size=0, mtime=0, mode=0, key=None):
        self.name, self.kind, self.size, self.mtime, self.mode, self.key = name, kind, size, mtime, mode, key


class ArchiveFormat:
    def __init__(self, plugin_id, suffixes, open, title):
        self.plugin_id, self.suffixes, self.open, self.title = plugin_id, suffixes, open, title


class AudioTrack:
    """[API 9] One piece of music in a file: what api.audio players report in .tracks."""

    def __init__(self, title: str = "", seconds: float = 0, artist: str = "", album: str = ""):
        self.title, self.seconds, self.artist, self.album = title, seconds, artist, album


class AudioFormat:
    def __init__(self, plugin_id, suffixes, open, title):
        self.plugin_id, self.suffixes, self.open, self.title = plugin_id, suffixes, open, title


class DatabaseFormat:
    def __init__(self, plugin_id, suffixes, open, title, probe=None):
        self.plugin_id, self.suffixes, self.open, self.title, self.probe = plugin_id, suffixes, open, title, probe


# [API 8] SQL dialects the program can check in the SQL console (DatabaseFormat.open(...).dialect)
DB_DIALECTS = ("sqlite",)


class OpenHook:
    def __init__(self, plugin_id, suffixes, fn):
        self.plugin_id, self.suffixes, self.fn = plugin_id, suffixes, fn


# [API 3] marks a panel_status provider may put on items; the program picks theme colors for them
STATUS_TAGS = {
    "modified": "изменён",
    "added": "добавлен",
    "renamed": "переименован",
    "untracked": "не отслеживается",
    "conflict": "конфликт",
    "ignored": "игнорируется",
    "changed_inside": "внутри есть изменения",
}


class PanelStatus:
    """[API 3] Result of a panel_status provider for one directory.

    marks  — {item name in this directory: tag}, tag ∈ STATUS_TAGS; unknown tags are ignored
    header — short text shown after the path in the panel header ("main ↑2"), "" — nothing
    """
    __slots__ = ("marks", "header")

    def __init__(self, marks=None, header: str = ""):
        self.marks = dict(marks or {})
        self.header = str(header or "")


class StatusProvider:
    def __init__(self, plugin_id, fn):
        self.plugin_id, self.fn = plugin_id, fn


class Command:
    def __init__(self, plugin_id, cid, title, fn, key, where, menu=None, context=False, visible=None,
                 toolbar=False, icon=None, tooltip=None):
        self.plugin_id, self.id, self.title, self.fn, self.key, self.where = plugin_id, cid, title, fn, key, where
        self.menu, self.context, self.visible = menu, context, visible
        self.toolbar, self.icon, self.tooltip = toolbar, icon, tooltip


class ViewerCommand:
    def __init__(self, plugin_id, cid, title, fn, suffixes, key):
        self.plugin_id, self.id, self.title, self.fn, self.suffixes, self.key = plugin_id, cid, title, fn, suffixes, key


class PluginAPI:
    """Passed to register(api). Only registration happens here; work happens in command handlers."""

    version = API_VERSION

    def __init__(self, plugin_id: str, store: dict, folder: str = ""):
        self.plugin_id = plugin_id
        self.folder = folder                  # папка плагина: от неё считаются пути icon=
        self.commands: list[Command] = []
        self.archives: list[ArchiveFormat] = []
        self.databases: list[DatabaseFormat] = []
        self.audios: list = []
        self.open_hooks: list[OpenHook] = []
        self.edit_hooks: list[OpenHook] = []
        self.status_providers: list[StatusProvider] = []
        self.viewer_commands: list[ViewerCommand] = []
        self.outlines: list = []                    # [(suffixes, fn)]
        self.settings_fn = None
        self._store = store

    def command(self, id: str, title: str, run, key: str | None = None, where: str = "files",
                menu: str | None = None, context: bool = False, visible=None,
                toolbar: bool = False, icon: str | None = None, tooltip: str | None = None):
        """Add a command: item in the «Плагины» menu, optional hotkey.

        id     — short unique name within the plugin, [a-z0-9_-]
        title  — menu text; '&' marks the mnemonic letter ("&Make…")
        run    — function run(ctx: Context) -> None
        key    — "F9", "Ctrl+Alt+M", … (Qt key sequence); keys of the program are refused
        where  — "files": only in file panels (local/SFTP); "any": also in database panels
        menu   — [API 4] title of an own top-level menu instead of «Плагины» ("G&IT"); commands of
                 several plugins with the same title share it; it stands right before «Плагины»
        context — [API 4] also show the command in the right-click menu of a panel item
        visible — [API 4] function visible(ctx) -> bool: show it in the right-click menu only when
                 True. Called in the UI thread each time the menu opens: must be instant (no
                 processes, no network); an exception = not shown. [API 5] For a toolbar button:
                 enabled only when True (re-checked when the active panel changes directory)
        toolbar — [API 5] also a button on the main toolbar (after the program's buttons)
        icon    — [API 5] button icon: a file of the plugin ("icons/pull.svg", relative to the
                 plugin folder) or a freedesktop theme name ("vcs-pull"); none found — a text button
        tooltip — [API 5] tooltip of the button (default: title + key)
        """
        if not callable(run):
            raise TypeError("run must be callable")
        if where not in ("files", "any"):
            raise ValueError("where must be 'files' or 'any'")
        if visible is not None and not callable(visible):
            raise TypeError("visible must be callable")
        if menu is not None and not str(menu).replace("&", "").strip():
            raise ValueError("menu must be a non-empty title")
        self.commands.append(Command(self.plugin_id, id, title, run, key, where, menu, bool(context), visible,
                                     bool(toolbar), icon, tooltip))

    def archive(self, suffixes, open, title: str = ""):
        """[API 2] Show files with these suffixes as folders: Enter goes inside, F5 copies out.

        suffixes — [".zip"], [".tar.gz", ".tgz"] … (case-insensitive; the longest match wins)
        open     — function open(path: str) -> reader. path is ALWAYS a local file (the program
                   downloads it first if the panel is SFTP or another archive). Runs in a worker
                   thread: do not touch Qt. The reader must have:
                     reader.entries()      -> iterable of ArchiveEntry (called once, worker thread)
                     reader.open(entry)    -> binary file object with .read(n) and .close();
                                              may be called from several threads at once —
                                              open a FRESH file handle on every call
                     reader.close()        -> release everything
        title    — format name for messages ("ZIP", "tar.gz")
        Everything about safety (names, links, permissions, sizes, read-only) is done by the
        program — the reader just reports what is in the archive.
        """
        if not callable(open):
            raise TypeError("open must be callable")
        self.archives.append(ArchiveFormat(self.plugin_id, _suffixes(suffixes, "archive"), open,
                                           title or self.plugin_id))

    def database(self, suffixes, open, title: str = "", probe=None):
        """[API 8] Files with these suffixes open as a DATABASE panel (Enter): tables, structure,
        data and SQL console (F3), schema (F1), export to CSV (F5) — like a database from Ctrl+B.

        suffixes — [".sqlite", ".db"] … (case-insensitive; checked before archives)
        open     — function open(path: str, writable: bool) -> database. path is ALWAYS a local file
                   (from SFTP / an archive the program downloads a temporary copy, then writable=False).
                   Runs in a worker thread: no Qt. Raise ValueError("…") for a file you cannot open.
                   writable=False — open so that writing is impossible (e.g. SQLite mode=ro).
        title    — format name ("SQLite")
        probe    — optional probe(head: bytes) -> bool: the first 512 bytes of the file; False —
                   not this format (Enter then works as for any other file). Pure and fast.

        The database object (see PLUGIN.md, «api.database») must be READ-ONLY when returned and
        have: dialect ("sqlite" — one of DB_DIALECTS), title, cursor() (DB-API cursor, placeholders
        %s), is_read_only(), begin_write() / commit() / rollback(), interrupt(), summary(), tables(),
        describe(table), close(). The program never writes outside begin_write() … commit()/rollback()
        and checks is_read_only() after every query of the user.
        """
        if not callable(open):
            raise TypeError("open must be callable")
        if probe is not None and not callable(probe):
            raise TypeError("probe must be callable")
        self.databases.append(DatabaseFormat(self.plugin_id, _suffixes(suffixes, "database"), open,
                                             title or self.plugin_id, probe))

    def audio(self, suffixes, open, title: str = ""):
        """[API 9] Music files with these suffixes play in the viewer (F3), like mp3.

        suffixes — [".pt3"] … (case-insensitive; the longest match wins, before the built-in formats)
        open     — function open(path: str) -> player. path is ALWAYS a local file (from SFTP / an
                   archive — a temporary copy). Runs in a WORKER THREAD: no Qt. Raise ValueError("…")
                   for a file you cannot play (shown to the user; the file opens as hex). The player:
                     player.tracks     -> list of AudioTrack, at least one
                     player.rate       -> samples per second (44100)
                     player.first      -> optional: index of the track to start with (0)
                     player.render(n)  -> iterable of bytes: track n as PCM, signed 16 bit little
                                          endian, STEREO. Yield pieces of up to a second: between
                                          them the program shows progress and can stop you. Called
                                          again for every track, always in a worker thread.
        title    — format name ("Pro Tracker 3")
        The window, keys, volume, seeking and temporary files are the program's.
        """
        if not callable(open):
            raise TypeError("open must be callable")
        self.audios.append(AudioFormat(self.plugin_id, _suffixes(suffixes, "audio"), open,
                                       title or self.plugin_id))

    def on_open(self, run, suffixes):
        """[API 2] Take over «open file» (Enter / double click) for these suffixes.

        run(ctx, path) -> bool: True — handled, the program does nothing more; False — not ours,
        continue as usual (archive folder, then the system's default application).
        path is in the panel's file system (ctx.kind tells local / sftp / archive): use ctx file
        helpers, or check ctx.kind == "local" before using os / open().
        """
        if not callable(run):
            raise TypeError("run must be callable")
        self.open_hooks.append(OpenHook(self.plugin_id, _suffixes(suffixes, "on_open"), run))

    def on_edit(self, run, suffixes):
        """[API 10] Take over F4 (and Shift+F4 after the file is created) for these suffixes.

        run(ctx, path) -> bool: True — handled; False — not ours, the user's text editor opens.
        path is ALWAYS a local file. From SFTP / an archive it is a temporary copy: just save into the
        same path, the program notices it and puts the file back. A file made by Shift+F4 is empty.
        Show your window with ctx.show_window, not modally.
        """
        if not callable(run):
            raise TypeError("run must be callable")
        self.edit_hooks.append(OpenHook(self.plugin_id, _suffixes(suffixes, "on_edit"), run))

    def panel_status(self, compute):
        """[API 3] Marks on items of local panels (colors + tooltip) and a note in the header.

        compute(path: str) -> PanelStatus | None — called in a WORKER THREAD every time a local
        panel shows a directory (open, reload, after F5/F6/F8, after changes on disk); path is a
        local directory. Return None when the directory is not yours (e.g. not a git repo).
        Must be fast (well under a second), must not touch Qt, must not change anything on disk.
        Results that arrive after the user has left the directory are dropped by the program.
        """
        if not callable(compute):
            raise TypeError("compute must be callable")
        self.status_providers.append(StatusProvider(self.plugin_id, compute))

    def viewer_command(self, id: str, title: str, run, suffixes=None, key: str | None = None):
        """[API 6] An item in the «Файл» menu of the viewer (F3).

        run      — function run(ctx: ViewerContext) -> None (UI thread; slow work — ctx.run_bg)
        suffixes — show it only for files with these suffixes ([".md", ".markdown"]); None — always
        key      — optional key inside the viewer; the viewer's own keys (VIEWER_KEYS) are refused
        """
        if not callable(run):
            raise TypeError("run must be callable")
        self.viewer_commands.append(ViewerCommand(self.plugin_id, id, title, run,
                                                  _suffixes(suffixes, "viewer_command") if suffixes else None,
                                                  key))

    def viewer_outline(self, fn, suffixes):
        """[API 7] Symbols of a file for the «Структура» panel of the viewer (F3; F8 — show/hide).

        fn(path: str, text: str) -> list[dict] | None
            path — local file shown (read it only if you must: text is already decoded)
            text — its text (viewer's encoding, line ends — "\n"; first 8 MB)
            Return a tree: [{"name": "Foo", "kind": "class", "line": 3, "end": 40, "detail": "extends Bar",
                             "children": [{"name": "bar", "kind": "method", "line": 5, ...}]}]
            line — 1-based; end, detail, children — optional; kind — one of OUTLINE_KINDS.
            None — "can't parse this one": the next plugin for the suffix is asked.
        Called in a WORKER THREAD: no Qt, no ctx, no dialogs; pure function of path and text.
        Run external programs with a list of arguments and a timeout. Exceptions are caught and shown.
        suffixes — required ([".py", ".php"]).
        """
        if not callable(fn):
            raise TypeError("fn must be callable")
        self.outlines.append((_suffixes(suffixes, "viewer_outline"), fn))

    def settings(self, run):
        """[API 6] The plugin has its own settings window: run(ctx: SettingsContext) -> None.
        Opened by the «Настройки…» button in «Плагины → Управление плагинами»."""
        if not callable(run):
            raise TypeError("run must be callable")
        self.settings_fn = run

    # settings of the plugin (JSON-serializable values), kept in the TCLinux config
    def get(self, name, default=None):
        return self._store.get(name, default)


class Progress:
    """[API 2] What fn gets in ctx.run_bg(title, fn, progress=True)."""

    def __init__(self, ui):
        self._ui = ui

    def begin(self, title: str, total: int):
        """Start (again): total — number of steps (bytes, files…)."""
        self._ui.begin(title, total)

    def progress(self, label: str, done: int, total: int):
        """Report progress; raises Cancelled if the user pressed «Отмена»."""
        self._ui.progress(label, done, total)

    @property
    def cancelled(self) -> bool:
        """True after «Отмена» — check it in long loops and raise Cancelled."""
        return self._ui.cancel.is_set()


COLORS = ("text", "bg", "hint", "error", "ok", "accent")   # + [API 4] every STATUS_TAGS key


class Context:
    """What a command sees. Paths are POSIX strings in the panel's file system."""

    def __init__(self, host, store: dict, save, panel=None):
        self._h = host                    # adapter over the main window (plugins.py)
        self._store, self._save = store, save
        p = panel if panel is not None else host.active_panel()
        self.path: str = p.path                       # directory of the panel
        self.is_local: bool = p.fs.local              # True — local disk
        scheme = getattr(p.fs, "scheme", "")
        # [API 2] "local", "sftp", "archive" (read-only folder inside an archive) or "db"
        self.kind: str = "local" if p.fs.local else {"sftp": "sftp", "arc": "archive", "list": "archive",
                                                     "db": "db"}.get(scheme, scheme)
        self.readonly: bool = bool(getattr(p.fs, "readonly", False))   # [API 2] nothing can be written here
        self.host: str | None = getattr(p.fs, "alias", None) if self.kind == "sftp" else None
        self.uri: str = p.fs.uri(p.path)              # "/home/me/x" or "sftp://srv/var/www"
        self.current: str | None = p.current_path()   # item under cursor (may be "..")
        self.selected: list[str] = p.selected_paths()  # marked items, or the one under cursor
        o = host.other_panel()
        self.other_path: str = o.path                 # directory of the other panel
        self._fs = p.fs
        self.window = host.window                     # parent for your own dialogs (QWidget)

    # ---------- files (local or SFTP — the same calls) ----------
    def join(self, *parts) -> str:
        return posixpath.join(self.path, *parts)

    def exists(self, path: str) -> bool:
        return self._fs.lexists(path)

    def isdir(self, path: str) -> bool:
        return self._fs.isdir(path)

    def listdir(self, path: str | None = None) -> list[str]:
        """Names in a directory (default — the panel's), without '.' and '..'."""
        return [e.name for e in self._fs.listdir(path or self.path)]

    def read_text(self, path: str, limit: int = READ_LIMIT, encoding: str = "utf-8") -> str:
        """Read a text file (local or SFTP). Bigger than limit — PluginError."""
        with self._fs.open_read(path) as f:
            data = f.read(limit + 1)
        if len(data) > limit:
            raise PluginError(f"{posixpath.basename(path)}: файл больше {limit >> 20} МБ")
        return data.decode(encoding, errors="replace")

    # ---------- running ----------
    def run_in_terminal(self, command: str, cwd: str | None = None, hold: bool = True):
        """Run a shell command in the program's console (or, if the user prefers, in a terminal
        window — then hold matters), in cwd (default — the panel's directory).
        On an SFTP panel it runs on that server over ssh. hold=True keeps the window open
        until Enter, so the output can be read. Quote arguments with shlex.quote / shlex.join!
        Inside an archive there is nowhere to run — PluginError."""
        if self.kind not in ("local", "sftp"):
            raise PluginError("Здесь нельзя запустить команду: каталог внутри архива или базы")
        self._h.run_in_terminal(self._fs, cwd or self.path, command, hold)

    def run_bg(self, title: str, fn, progress: bool = False):
        """Run fn in a background thread with a progress window; returns its result
        or raises its exception. Use for slow work so the UI does not freeze.
        progress=False: fn() without arguments. [API 2] progress=True: fn(p) gets a Progress —
        p.begin(title, total), p.progress(label, done, total), p.cancelled; «Отмена» → Cancelled."""
        return self._h.run_bg(title, fn, progress)

    def reload(self, both: bool = False):
        """Re-read the active panel (after your command changed files); [API 3] both=True — both panels."""
        self._h.active_panel().reload()
        if both:
            self._h.other_panel().reload()

    def show_window(self, window):
        """[API 10] Show your own top-level window (QWidget without a parent) and keep it alive. When the
        program exits it calls window.close(): ignore the close event to stay (unsaved changes)."""
        self._h.show_window(window)

    def view_text(self, title: str, text: str, lang: str = ""):
        """[API 3] Show text in the program's viewer (F3 window): command output, a diff, a log.
        lang — file extension for highlighting: "diff", "json", "py", … ("" — plain text)."""
        self._h.view_text(title, text, lang)

    # ---------- talking to the user ----------
    def info(self, text: str):
        self._h.message("info", text)

    def warn(self, text: str):
        self._h.message("warn", text)

    def ask(self, text: str) -> bool:
        return self._h.message("ask", text)

    def status(self, text: str, ms: int = 5000):
        self._h.status(text, ms)

    def color(self, name: str) -> str:
        """[API 2] '#rrggbb' of the current theme (light/dark) for your own widgets:
        "text", "bg", "hint", "error", "ok", "accent"; [API 4] also the status colors of the panel:
        "modified", "added", "renamed", "untracked", "conflict", "ignored", "changed_inside"."""
        if name not in COLORS and name not in STATUS_TAGS:
            raise ValueError(f"color: one of {', '.join(COLORS + tuple(STATUS_TAGS))}")
        return self._h.color(name)

    # ---------- plugin settings (persist between runs) ----------
    def get(self, name, default=None):
        return self._store.get(name, default)

    def set(self, name, value):
        """Value must be JSON-serializable. Saved immediately."""
        self._store[name] = value
        self._save()


class SettingsContext:
    """[API 6] What api.settings(run) gets: plugin settings and a parent for your dialog."""

    def __init__(self, host, store: dict, save, window=None):
        self._h, self._store, self._save = host, store, save
        self.window = window or host.window           # parent for your own dialogs (QWidget)

    def get(self, name, default=None):
        return self._store.get(name, default)

    def set(self, name, value):
        """Value must be JSON-serializable. Saved immediately."""
        self._store[name] = value
        self._save()

    def color(self, name: str) -> str:
        if name not in COLORS and name not in STATUS_TAGS:
            raise ValueError(f"color: one of {', '.join(COLORS + tuple(STATUS_TAGS))}")
        return self._h.color(name)

    def info(self, text: str):
        self._h.message("info", text, self.window)

    def warn(self, text: str):
        self._h.message("warn", text, self.window)

    def ask(self, text: str) -> bool:
        return self._h.message("ask", text, self.window)


class ViewerContext(SettingsContext):
    """[API 6] What a viewer_command gets: the file shown in the viewer F3.

    path     — LOCAL file the viewer shows (for a file from SFTP / an archive — a temporary copy)
    source   — what the user opened: local path, "sftp://srv/…", "arc:…#/…"
    name     — file name of source ("README.md")
    folder   — local directory for relative links and images (directory of path)
    encoding — encoding chosen in the viewer ("utf-8", "cp1251", …)
    mode     — current view: "text", "md", "code", "hex"
    window   — the viewer window: parent for your dialogs
    """

    def __init__(self, host, store, save, viewer):
        super().__init__(host, store, save, viewer)
        self._v = viewer
        self.path: str = viewer.path
        self.source: str = viewer.source
        self.name: str = posixpath.basename(viewer.source.rstrip("/")) or posixpath.basename(viewer.path)
        self.folder: str = posixpath.dirname(viewer.path)
        self.encoding: str = viewer.encoding
        self.mode: str = viewer.mode

    def text(self) -> str:
        """Content decoded with the viewer's encoding (first 8 MB)."""
        return self._v.decoded_text()

    def ask_save_path(self, title: str, name: str, filter: str = "") -> str | None:
        """«Save as» dialog; the folder is remembered (shared with the viewer's own «Сохранить PDF»).
        Returns an absolute local path or None (cancelled)."""
        return self._v.ask_save_path(title, name, filter)

    def run_bg(self, title: str, fn, progress: bool = False):
        """Like Context.run_bg: slow work in a background thread with a progress window."""
        return self._h.run_bg(title, fn, progress, self.window)

    def status(self, text: str, ms: int = 5000):
        """Message in the viewer's status bar."""
        self._v.statusBar().showMessage(text, ms)

    def open_external(self, path: str):
        """Open a local file in the system's default application (a PDF you just made, …)."""
        self._h.open_external(path)


def shell_join(args) -> str:
    """Safe command line from a list of arguments."""
    return shlex.join([str(a) for a in args])


def hold_script(command: str, cwd: str) -> str:
    """sh script: go to cwd, run, show exit code, wait for Enter."""
    return (f"cd {shlex.quote(cwd)} || exit 1; {command}; s=$?; echo; "
            f"echo \"[код выхода $s] Enter — закрыть\"; read _")


def format_error(e: BaseException) -> str:
    if isinstance(e, PluginError):
        return str(e)
    return "".join(traceback.format_exception_only(type(e), e)).strip()
