"""Public plugin API of TCLinux. Plugins import ONLY this module (see PLUGIN.md).

Everything else in the program is internal and may change between versions; this module keeps
backward compatibility within one API_VERSION.

A plugin is a folder with plugin.json and __init__.py that defines register(api: PluginAPI).
Commands get a Context: what is open in the active panel plus safe helpers (read files on local
disk or SFTP, run a command in a terminal, ask the user, remember settings).

Deliberately absent: writing to databases, passwords and secrets, direct access to the main window.
"""
import posixpath
import shlex
import traceback

API_VERSION = 1

# keys the program itself uses — a plugin cannot take them
RESERVED_KEYS = {
    "F1", "F3", "F4", "F5", "F6", "F7", "F8", "Shift+F4", "Shift+F6", "Shift+F8", "Alt+F4",
    "Ctrl+B", "Ctrl+C", "Ctrl+D", "Ctrl+F", "Ctrl+Shift+F", "Ctrl+H", "Ctrl+L", "Ctrl+R",
    "Ctrl+T", "Ctrl+U", "Ctrl+W", "Ctrl+Tab", "Ctrl+Shift+Tab", "Ctrl+Up", "Ctrl+Shift+Up",
    "Ctrl+Return", "Ctrl+Enter", "Return", "Enter", "Tab", "Backspace", "Insert", "Delete",
    "Shift+Delete", "Space", "Esc",
}
READ_LIMIT = 4 << 20                      # read_text: not more than 4 MB


class PluginError(Exception):
    """Raise it from a command to show a short message to the user (without a traceback)."""


class Command:
    def __init__(self, plugin_id, cid, title, fn, key, where):
        self.plugin_id, self.id, self.title, self.fn, self.key, self.where = plugin_id, cid, title, fn, key, where


class PluginAPI:
    """Passed to register(api). Only registration happens here; work happens in command handlers."""

    version = API_VERSION

    def __init__(self, plugin_id: str, store: dict):
        self.plugin_id = plugin_id
        self.commands: list[Command] = []
        self._store = store

    def command(self, id: str, title: str, run, key: str | None = None, where: str = "files"):
        """Add a command: item in the «Плагины» menu, optional hotkey.

        id     — short unique name within the plugin, [a-z0-9_-]
        title  — menu text; '&' marks the mnemonic letter ("&Make…")
        run    — function run(ctx: Context) -> None
        key    — "F9", "Ctrl+Alt+M", … (Qt key sequence); keys of the program are refused
        where  — "files": only in file panels (local/SFTP); "any": also in database panels
        """
        if not callable(run):
            raise TypeError("run must be callable")
        if where not in ("files", "any"):
            raise ValueError("where must be 'files' or 'any'")
        self.commands.append(Command(self.plugin_id, id, title, run, key, where))

    # settings of the plugin (JSON-serializable values), kept in the TCLinux config
    def get(self, name, default=None):
        return self._store.get(name, default)


class Context:
    """What a command sees. Paths are POSIX strings in the panel's file system."""

    def __init__(self, host, store: dict, save):
        self._h = host                    # adapter over the main window (plugins.py)
        self._store, self._save = store, save
        p = host.active_panel()
        self.path: str = p.path                       # directory of the active panel
        self.is_local: bool = p.fs.local              # False — SFTP server (or database panel)
        self.host: str | None = getattr(p.fs, "alias", None)   # SFTP host alias, None for local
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
        """Run a shell command in a terminal window, in cwd (default — the panel's directory).
        On an SFTP panel it runs on that server over ssh. hold=True keeps the window open
        until Enter, so the output can be read. Quote arguments with shlex.quote / shlex.join!"""
        self._h.run_in_terminal(self._fs, cwd or self.path, command, hold)

    def run_bg(self, title: str, fn):
        """Run fn() in a background thread with a progress window; returns its result
        or raises its exception. Use for slow work so the UI does not freeze."""
        return self._h.run_bg(title, fn)

    def reload(self):
        """Re-read the active panel (after your command changed files)."""
        self._h.active_panel().reload()

    # ---------- talking to the user ----------
    def info(self, text: str):
        self._h.message("info", text)

    def warn(self, text: str):
        self._h.message("warn", text)

    def ask(self, text: str) -> bool:
        return self._h.message("ask", text)

    def status(self, text: str, ms: int = 5000):
        self._h.status(text, ms)

    # ---------- plugin settings (persist between runs) ----------
    def get(self, name, default=None):
        return self._store.get(name, default)

    def set(self, name, value):
        """Value must be JSON-serializable. Saved immediately."""
        self._store[name] = value
        self._save()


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
