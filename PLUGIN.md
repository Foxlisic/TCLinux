# Writing TCLinux plugins

This document is the complete contract for TCLinux plugins (API version **8**).
It is written to be followed literally — by people and by code-generating models.
If something is not described here, it is not part of the API: do not use it.

## 1. What a plugin is

A plugin is a folder with two required files:

```
<plugin-id>/
├── plugin.json      # manifest (required)
├── __init__.py      # code, must define register(api) (required)
└── helper.py        # optional extra modules, imported relatively: from .helper import x
```

- `<plugin-id>` — folder name: lowercase `a-z`, digits, `_`, `-`; starts with a letter or digit; max 41 chars.
  Examples: `make`, `git-pull`, `copy_path`.
- One plugin may register several commands.
- Language: Python 3.10+. GUI: PySide6 (Qt 6) — only for the plugin's own dialogs.

## 2. Where plugins live

| Location | Kind | Enabled by default |
|---|---|---|
| `<TCLinux>/plugins/<id>/` (e.g. `/usr/share/tclinux/plugins/`) | built-in | **yes** |
| `~/.local/share/tclinux/plugins/<id>/` (or `$XDG_DATA_HOME/tclinux/plugins/`) | user | **no** — the user enables it in *Плагины → Управление плагинами…* |

A user plugin with the same id replaces the built-in one.
Install = copy the folder there, then open *Плагины → Управление плагинами…*, tick it, OK.
Changes are applied immediately; to reload edited code, untick + OK, tick + OK (or restart).

## 3. plugin.json

```json
{
  "id": "copy-path",
  "name": "Copy path",
  "version": "1.0.0",
  "api": 1,
  "description": "Ctrl+Alt+C — copy full paths of selected files",
  "author": "Your Name"
}
```

| Field | Required | Rules |
|---|---|---|
| `api` | **yes** | integer: the API version the plugin needs — the highest **[API N]** mark you use (`10` for `on_edit` / `show_window`, `9` for `audio`, `8` for `database`, `7` for `viewer_outline`, `6` for `viewer_command` / `settings`, `5` for `toolbar=` / `icon=`, `4` for `menu=` / `context=` / `visible=`, `3` for `panel_status` / `view_text`, `2` for archives / `on_open`, else `1`). A plugin asking for a higher version than the program has is refused with "обнови TCLinux" |
| `id` | no | if present, must equal the folder name |
| `name`, `version`, `description`, `author` | no | strings, shown in the plugin manager |

The file must be valid JSON: double quotes, no comments, no trailing commas.

## 4. `__init__.py`

```python
from plugin_api import PluginError, shell_join


def register(api):
    """Called once when the plugin is loaded. ONLY register commands here — no work, no dialogs."""
    api.command("run", "&Do something…", run, key="Ctrl+Alt+D")


def run(ctx):
    """Called each time the user runs the command. ctx — see section 6."""
    ctx.info(f"Active panel: {ctx.uri}")
```

Rules:

1. Import from the program **only** `plugin_api` (plus PySide6 for your own dialogs and the
   Python standard library). Never import `tclinux`, `fileops`, `dbdrv`, `vfs` or other internal
   modules: they change without notice.
2. `register(api)` must be fast and must not touch files, the network or the UI.
3. Do not start threads that outlive a command; use `ctx.run_bg` for slow work.
4. Do not keep `ctx` between commands: it describes the state at the moment of the call.
5. Module-level code runs at load time: keep it to imports and constants.

## 5. `api` — registration (`plugin_api.PluginAPI`)

### `api.command(id, title, run, key=None, where="files", menu=None, context=False, visible=None, toolbar=False, icon=None, tooltip=None)`

| Argument | Meaning |
|---|---|
| `id` | short name unique within the plugin, `a-z0-9_-` |
| `title` | menu text in *Плагины*. `&` marks the mnemonic letter: `"&Make…"`. Use `…` if the command opens a dialog |
| `run` | function `run(ctx) -> None` |
| `key` | optional hotkey in Qt notation: `"F9"`, `"Ctrl+Alt+M"`, `"Shift+F2"` |
| `where` | `"files"` (default) — only in file panels (local or SFTP); `"any"` — also in database panels |
| `menu` | **[API 4]** title of an own top-level menu instead of «Плагины», e.g. `"G&IT"`. It is placed right before «Плагины»; commands of several plugins with the same title share it. Use for a plugin with many commands that people use daily |
| `context` | **[API 4]** `True` — also show the command in the right-click menu of a panel (after the program's own Открыть / Копировать / Вырезать / Вставить / Переименовать / Удалить). Several commands with the same `menu` (or of the same plugin) become a submenu; one command — a plain item |
| `visible` | **[API 4]** `visible(ctx) -> bool`: show the command in the right-click menu only when `True` (e.g. "only inside a git repository"). Called in the **UI thread** every time the menu opens: must be instant — no processes, no network, no big file reads. An exception = not shown. **[API 5]** For a toolbar button: enabled only when `True`, re-checked whenever the active panel changes directory |
| `toolbar` | **[API 5]** `True` — also a button on the main toolbar, after the program's own buttons (each plugin's buttons — a group behind a separator). Only for commands people press many times a day |
| `icon` | **[API 5]** button icon: a file inside the plugin folder (`"icons/pull.svg"` — SVG or PNG, 32×32, readable on light **and** dark backgrounds: colored strokes, no black/white-only drawings) or a freedesktop theme icon name (`"vcs-pull"`). Nothing found — a text button with the title |
| `tooltip` | **[API 5]** button tooltip; default — title plus the hotkey |

The right-click menu puts the cursor on the clicked item first (marks are kept), so in `run(ctx)`
`ctx.current` is the clicked item and `ctx.selected` is the marked items or that one item.

Hotkeys:
- Keys used by the program are **refused** (the command stays in the menu without a key, the
  plugin manager shows a warning): `F1 F2 F3 F4 F5 F6 F7 F8`, `Alt+F5`, `Ctrl+F5`, `Alt+F7`, `Ctrl+F7`, `Shift+F4/F6/F8`, `Ctrl+M`, `Ctrl+O`, `Ctrl+Shift+O`, `Alt+Left/Right`, `Ctrl+Shift+Left/Right`, `Alt+F4`,
  `Ctrl+B C D F H L R T U V W X`, `Ctrl+Shift+F`, `Ctrl+Tab`, `Ctrl+Up`, `Enter`, `Shift+Enter`, `Tab`,
  `Backspace`, `Insert`, `Delete`, `Space`, `Esc`, and **any `Alt+letter`** (menu navigation).
- If two plugins want the same key, the first loaded (alphabetical by id) gets it.
- Free and recommended: `F9`–`F12` (`F9` and `Ctrl+F9` — built-in *Make*, `F12` and `Ctrl+I` — built-in *Git*),
  `Ctrl+Alt+<letter>`, `Ctrl+Shift+<letter>` (except `Ctrl+Shift+F`). `F2` — built-in *Terminal*.
- Avoid keys desktops take before the program sees them: `Ctrl+Alt+L` (lock screen), `Ctrl+Alt+T`
  (terminal), `Ctrl+Alt+D` (show desktop), `Ctrl+Alt+Delete`, `Ctrl+Alt+arrows` (workspaces).
- Many commands → one key that opens a small chooser dialog, the rest only in the menu.

### `api.get(name, default=None)`
Read a stored plugin setting during registration (rarely needed).

### `api.archive(suffixes, open, title="")` — **[API 2]** archives as folders

Files with these suffixes open **as folders**: Enter goes inside, `[..]` at the archive root goes
back (cursor on the archive), F3 views a file, F5 copies files out, archives inside archives work.
**Read-only** — the program refuses F4/F6/F7/F8/Shift+F4 inside and refuses copying into it.
Shift+Enter on the archive file still opens it with the system application.

| Argument | Meaning |
|---|---|
| `suffixes` | `[".zip"]`, `[".tar.gz", ".tgz"]` … case-insensitive; across all plugins the **longest** matching suffix wins (`.tar.gz` beats `.gz`) |
| `open` | `open(path) -> reader`. `path` is **always a local file** (from SFTP or from another archive the program downloads a temporary copy first). Runs in a **worker thread** — no Qt, no dialogs. Raise `ValueError("это не zip-архив")` for a file you cannot read |
| `title` | format name for the status bar ("ZIP", "tar") |

The **reader** object has exactly three methods:

```python
class Reader:
    def entries(self):            # called ONCE, in a worker thread; a generator is best
        yield ArchiveEntry("dir/file.txt", "file", size=123, mtime=1700000000, mode=0o644, key=...)
        yield ArchiveEntry("dir", "dir")
        yield ArchiveEntry("a-symlink", "other")   # links, devices — report as "other"
        yield None                                 # "still working" (see below)

    def open(self, entry):        # -> binary file object with read(n) and close()
        ...                       # MAY BE CALLED FROM SEVERAL THREADS AT ONCE:
                                  # open a FRESH file handle every time, never share one

    def close(self):              # release resources (may do nothing)
        ...
```

`plugin_api.ArchiveEntry(name, kind="file", size=0, mtime=0, mode=0, key=None)`:

| Field | Meaning |
|---|---|
| `name` | path inside the archive **as stored** — do not clean it, the program does |
| `kind` | `"file"`, `"dir"` or `"other"` |
| `size` | exact size of the content in bytes; reading stops at it, a shorter stream is an error |
| `mtime` | Unix seconds, `0` if unknown |
| `mode` | Unix mode if known (only the executable bits are used) |
| `key` | anything `open()` needs to find the item again (offset, ZipInfo…) |

`yield None` from `entries()` every ~1 MB of slow work (e.g. while decompressing to learn a
size): the program checks «Отмена» at that moment.

**The program, not the plugin, is responsible for safety** — do not duplicate it, do not try to
"help": names are cleaned (`..`, absolute paths, backslashes, control characters → hidden or
fixed), `"other"` items are hidden, setuid/sticky and group/other write bits are dropped, reading
never returns more than `size` bytes, there is a limit of 200 000 items, nothing can be written.
The status bar tells the user what was hidden.

Reference: `plugins/archives/` (tar family, zip, single .gz/.bz2/.xz) — `readers.py` has no Qt.

### `api.database(suffixes, open, title="", probe=None)` — **[API 8]** database files as a database panel

Files with these suffixes open (Enter) as a **database panel** in a new tab next to the file panel —
the same panel as a MySQL/PostgreSQL connection from Ctrl+B: the list of tables, the structure of a
table, F3 — data and the SQL console, F1 — schema, F5 — tables to CSV, Insert on a table — allow
writing into it for this session. `[..]` from the list of tables goes back to the file (cursor on it).
Address: `dbf:<address of the file>#/main/<table>`. Checked **before** archives.

| Argument | Meaning |
|---|---|
| `suffixes` | `[".sqlite", ".db"]` … case-insensitive; the longest match wins |
| `open` | `open(path, writable) -> database`. `path` is **always a local file**: from SFTP or an archive the program downloads a temporary copy first and passes `writable=False`; also `False` when the user has no write permission on the file or its folder. Runs in a **worker thread** — no Qt, no dialogs. Raise `ValueError("…")` for a file you cannot open |
| `title` | format name ("SQLite") |
| `probe` | optional `probe(head: bytes) -> bool` — the first 512 bytes of the file; `False` = not this format, Enter then works as for any other file (`.db` is also `Thumbs.db`, Berkeley DB…). Pure and fast |

The **database** object (one connection, used by one thread at a time — the program serializes calls;
`interrupt()` comes from another thread):

| Member | Meaning |
|---|---|
| `dialect` | SQL dialect for the console's checks — one of `plugin_api.DB_DIALECTS` (now only `"sqlite"`); anything else is refused |
| `title` | `"SQLite 3.45.1"` — shown to the user |
| `writable` | `bool` — what `open` got; `False` → the program never offers writing |
| `cursor()` | DB-API 2.0 cursor: `execute(sql, args=None)`, `description`, `rowcount`, `fetchone/fetchmany/fetchall`, `close`. Placeholders are **`%s`** (paramstyle "format", `%%` — a literal `%`) **when `args` is given**; with `args=None` the SQL is the user's and goes as is |
| `is_read_only() -> bool` | the connection is in read-only mode **now**. Must be `True` right after `open` (else the file is not opened) and is asked after every query of the user: `False` → the program closes the connection |
| `begin_write()` | start ONE write transaction (only `INSERT/UPDATE/DELETE` — never DDL); `writable=False` → raise |
| `commit()` / `rollback()` | finish it; afterwards the connection is read-only again, **even if commit fails** |
| `interrupt()` | stop the running query (called from the UI thread on «Отмена») |
| `summary() -> dict` | `{"encoding": "UTF-8", "tables": 12, "size": bytes}` — the `main` line |
| `tables() -> list[dict]` | `{"name", "kind"` (`"table"`, `"view"`…), `"rows"` (int or `None`), `"exact"` (bool), `"size"` (bytes or `None`), `"comment"`, `"system"` (bool: hidden until Ctrl+H)`}`. Bound the time (counting rows of a huge table must not take minutes) |
| `describe(table) -> dict` | `{"columns": [{name, type, null, default, key, extra, comment}], "indexes": [{name, columns, unique, primary, type}], "pk": [names], "ddl": str or None, "rows", "size"}`; unknown table → `ValueError` |
| `close()` | release the file (roll back an unfinished transaction) |

**The driver must enforce read-only itself** (the database's own mechanism, e.g. SQLite `PRAGMA
query_only` + an authorizer), not rely on the program: the console's checks are only the first line.
The program adds: SQL checks for the dialect, one statement at a time, writing only to tables the user
allowed with Insert, a confirmation with the number of changed rows before `commit()`, `rollback()` on
any error or «Отмена». Structure editing is not offered for database files.

Reference: `plugins/sqlite/` — `driver.py` has no Qt (stdlib `sqlite3`).

### `api.audio(suffixes, open, title="")` — **[API 9]** music formats for the player in F3

F3 on a file with such a suffix plays it in the program's own player (as mp3): the plugin only turns the
file into sound. The suffixes are checked **before** the built-in formats.

| Argument | Meaning |
|---|---|
| `suffixes` | `[".pt3"]` … case-insensitive; the longest match wins |
| `open` | `open(path) -> player`. `path` is **always a local file** (from SFTP / an archive — a temporary copy). Runs in a **worker thread** — no Qt, no dialogs. Raise `ValueError("…")` for a file you cannot play: the user sees the text, the file opens as hex |
| `title` | format name ("Pro Tracker 3") |

The **player** object:

| Member | Meaning |
|---|---|
| `tracks` | list of `plugin_api.AudioTrack(title, seconds, artist, album)`, at least one; `seconds` is the expected length (for the progress) |
| `rate` | samples per second, e.g. `44100` |
| `first` | optional: index of the track to start with (default `0`) |
| `render(n)` | iterable of `bytes`: track `n` as PCM — signed 16-bit little-endian, **stereo**, whole samples. Yield pieces of **up to a second**: between them the program updates the progress and stops you when the user closes the window. Must end by itself; over 2 hours is cut. May be called several times, always in a worker thread |

Everything else — window, keys, volume, seeking, the list of tracks, temporary files — is the program's.
Reference: `plugins/zxmusic/` (`.pt3`, `.ay`; no Qt, no numpy).

### `api.panel_status(compute)` — **[API 3]** marks on items and a note in the header

Colors file names in **local** panels and adds a short note after the path in the panel header —
for things like version-control status.

```python
from plugin_api import PanelStatus

def register(api):
    api.panel_status(compute)

def compute(path):                      # WORKER THREAD; path — a local directory being shown
    if not is_mine(path):
        return None                     # nothing to show here (fast path: no subprocess!)
    return PanelStatus({"main.py": "modified", "new.py": "untracked", "src": "changed_inside"},
                       header="main ↑2")
```

- Called every time a local panel shows a directory: navigation, Ctrl+R, after F5/F6/F7/F8,
  after changes on disk. Several calls may run at the same time (two panels).
- `marks`: `{name of an item in THIS directory: tag}`. Tags (`plugin_api.STATUS_TAGS`) and how they
  look are fixed by the program (colors follow the light/dark theme, tooltip in Russian):
  `modified`, `added`, `renamed`, `untracked`, `conflict`, `ignored`, `changed_inside` (for a folder
  that contains changes). Unknown tags and names with `/` are ignored. Marked (selected) items stay red.
- `header`: up to 60 characters, shown as `/path   ⎇ main ↑2`. Not shown while the path is edited.
- Must be **fast** (well under a second), must **not** change anything on disk, must not touch Qt,
  must not ask the user anything. Return `None` quickly for directories that are not yours.
- An exception is printed to stderr once; the panel simply shows no marks from your plugin.
- Results for a directory the user has already left are dropped by the program.
- Not called for SFTP, archive and database panels.

### `api.on_open(run, suffixes)` — **[API 2]** take over «open file»

`run(ctx, path) -> bool` is called on Enter / double click on a file with one of `suffixes`,
**before** archives and the system application. `True` — handled, nothing else happens;
`False` — not ours, continue as usual. `path` is in the panel's file system: check
`ctx.kind == "local"` before using `os` / `open()`, otherwise use the `ctx` file helpers.
Raising `PluginError` shows the message and stops (the file is not opened).
Use it sparingly: every user expects Enter to "open" a file.

### `api.on_edit(run, suffixes)` — **[API 10]** your own editor on F4

`run(ctx, path) -> bool` is called on F4 (and after Shift+F4 has created the file) instead of the user's
text editor. `True` — handled; `False` — not ours, the text editor opens. `path` is **always a local file**:
from SFTP or an archive it is a temporary copy, save into the same path and the program puts it back.
A file made by Shift+F4 is empty (0 bytes). Show the window with `ctx.show_window(window)`, not modally;
after saving call `ctx.reload(both=True)`. Reference: `plugins/imageedit/`.

### `api.viewer_command(id, title, run, suffixes=None, key=None)` — **[API 6]** item in the viewer F3

Adds an item to the **«Файл»** menu of the viewer (F3), after the program's own items.
`run(ctx: ViewerContext)` is called in the UI thread; slow work goes to `ctx.run_bg`.
`suffixes` — show the item only for files with these suffixes (`[".md", ".markdown"]`), `None` — for
every file. `key` — optional key inside the viewer; the viewer's own keys (`plugin_api.VIEWER_KEYS`:
`Esc F10 1 2 3 4 W Ctrl+= Ctrl+- Ctrl+0 Ctrl+1…5 F7 Ctrl+F F3 Shift+F3 Ctrl+S F8`) are refused (the item
stays, without a key, and the plugin manager shows a warning).

`ViewerContext` (`plugin_api.ViewerContext`):

| Attribute / method | Meaning |
|---|---|
| `ctx.path` | **local** file the viewer shows (for a file from SFTP or an archive — a temporary copy) |
| `ctx.source` | what the user opened: `/home/me/a.md`, `sftp://srv/…`, `arc:…#/…` |
| `ctx.name` | file name of `source` (`"README.md"`) |
| `ctx.folder` | local directory of `path` — base for relative links and images |
| `ctx.encoding`, `ctx.mode` | the viewer's encoding (`"utf-8"`…) and view (`"text"`, `"md"`, `"code"`, `"hex"`) |
| `ctx.text()` | content decoded with that encoding (first 8 MB) |
| `ctx.ask_save_path(title, name, filter="")` | «Save as» dialog → absolute local path or `None`; the folder is remembered (shared with the viewer's own «Сохранить PDF») |
| `ctx.run_bg(title, fn, progress=False)` | as `Context.run_bg`, progress window over the viewer |
| `ctx.status(text, ms=5000)` | message in the viewer's status bar |
| `ctx.open_external(path)` | open a local file in the system application |
| `ctx.info / warn / ask`, `ctx.get / set`, `ctx.color`, `ctx.window` | as in `Context` (dialogs — over the viewer) |

Write output files safely: into a temporary file in the same directory, then `os.replace` — a failed
run must not leave a half-written file in place of a good one. Run external programs with a list of
arguments (never `shell=True`), put `--` before file names, and kill them on «Отмена».

### `api.viewer_outline(fn, suffixes)` — **[API 7]** symbols for the «Структура» panel (F8)

The viewer shows a tree of the file's symbols on the right (click — go to the line, the symbol under
the cursor is highlighted, filter by name). Markdown headings are built in; for code it asks plugins.

`fn(path: str, text: str) -> list | None` — `path` is the local file shown, `text` its decoded text
(line ends `\n`, first 8 MB). Return the tree, or `None` for "can't parse this one" (the next plugin
with the suffix is asked):

```python
[{"name": "Foo", "kind": "class", "line": 7, "end": 40, "detail": "extends Bar",
  "children": [{"name": "baz", "kind": "method", "line": 10, "end": 13, "detail": "($a, $b)"}]}]
```

- `line` — 1-based (required); `end` — last line (optional: without it a symbol ends where the next
  sibling starts); `detail` — shown in the tooltip; `children` — optional.
- `kind` — one of `plugin_api.OUTLINE_KINDS`: `namespace module package class interface trait enum
  struct union function method prototype property constant macro typedef variable task instance
  label heading other` (unknown → `other`; the kind picks the badge and colour).
- **Called in a worker thread**: no Qt, no `ctx`, no dialogs — a pure function of `path` and `text`.
  External programs — a list of arguments, a timeout, never `shell=True`.
- The result is checked: non-dicts, empty names, non-integer or out-of-range lines are dropped;
  at most 20000 symbols, depth 32. An exception is caught and shown in the panel.

Example — the built-in **Структура кода** (`plugins/outline/`): `pyast.py` (Python, `ast`), `ctags.py`
(universal-ctags, JSON output, `--options=NONE`), `scan.py` (Pygments tokens + own nesting rules).

### `api.settings(run)` — **[API 6]** the plugin's settings window

`run(ctx: SettingsContext)` opens your own modal dialog (parent — `ctx.window`). It is started by the
**«Настройки…»** button in «Плагины → Управление плагинами» (enabled for the selected plugin that
registered settings). `SettingsContext` has `get / set` (saved immediately), `color`, `info / warn / ask`
and `window`. Keep values JSON-serializable; don't store what you can recompute (e.g. a default CSS
— store `""` and fall back to the default, so it updates with the plugin).

Example — the built-in **Pandoc PDF** (`plugins/pandoc/`): `viewer_command("pdf", "Сохранить как PDF
(&Pandoc)…", save_pdf, suffixes=MD)` + `settings(configure)`; the work is in `engine.py` (no Qt: finds
`pandoc` / `xelatex` / `weasyprint`, builds argument lists, runs with cancel and timeout).

## 6. `ctx` — what a command gets (`plugin_api.Context`)

### State (read-only attributes)

| Attribute | Type | Meaning |
|---|---|---|
| `ctx.path` | `str` | directory of the active panel (POSIX path in its file system) |
| `ctx.uri` | `str` | the same for display: `/home/me/x` or `sftp://server/var/www` |
| `ctx.is_local` | `bool` | `True` — local disk |
| `ctx.kind` | `str` | **[API 2]** `"local"`, `"sftp"`, `"archive"` (inside an archive or a file list `*.list.csv` — both read-only) or `"db"` |
| `ctx.readonly` | `bool` | **[API 2]** `True` inside an archive: nothing can be written there |
| `ctx.host` | `str \| None` | SFTP host alias for a server panel, else `None` |
| `ctx.current` | `str \| None` | full path of the item under the cursor (may be the parent dir for `[..]`) |
| `ctx.selected` | `list[str]` | marked items; if nothing is marked — the item under cursor; may be empty |
| `ctx.other_path` | `str` | directory of the other panel |
| `ctx.window` | `QWidget` | parent for your own dialogs |

All paths are in the **panel's** file system. On an SFTP panel they are paths on the server:
never pass them to `open()` / `os.*` — use the `ctx` file helpers below.

### Files — work the same on local disk, SFTP and inside archives

| Call | Returns |
|---|---|
| `ctx.join(*parts)` | `posixpath.join(ctx.path, *parts)` |
| `ctx.exists(path)` | `bool` |
| `ctx.isdir(path)` | `bool` |
| `ctx.listdir(path=None)` | `list[str]` — names (not paths), default — `ctx.path` |
| `ctx.read_text(path, limit=4 MB, encoding="utf-8")` | `str`; bigger than `limit` → `PluginError` |

There is intentionally no write helper in API 1. If a command creates files on the local disk,
use normal Python (`if ctx.is_local: …`), then call `ctx.reload()`.

### Running things

| Call | Meaning |
|---|---|
| `ctx.run_in_terminal(command, cwd=None, hold=True)` | run the **shell** command in `cwd` (default `ctx.path`) in the program's console — or in a terminal window, if the user chose so in the settings. On an SFTP panel it runs **on that server** over ssh. `hold=True` keeps the terminal window open until Enter and shows the exit code (the console stays anyway). Inside an archive → `PluginError` (check `ctx.kind` first) |
| `ctx.run_bg(title, fn, progress=False)` | run `fn()` in a background thread with a progress window; returns its result or raises its exception. **[API 2]** `progress=True`: `fn(p)` gets a `Progress`: `p.begin(title, total)`, `p.progress(label, done, total)` (raises `Cancelled` after «Отмена»), `p.cancelled` (bool). Catch `plugin_api.Cancelled` around `run_bg` to treat «Отмена» calmly |
| `ctx.reload(both=False)` | re-read the active panel; **[API 3]** `both=True` — both panels (after a command that changes files the other panel may show) |
| `ctx.show_window(window)` | **[API 10]** show your own top-level window and keep it alive; on exit the program calls `window.close()` — ignore the close event to stay (unsaved changes) |
| `ctx.view_text(title, text, lang="")` | **[API 3]** show text in the program's viewer window (F3): command output, a diff, a log. `lang` — extension for highlighting: `"diff"`, `"json"`, `"py"`… Called from your own modal dialog (`dlg.exec()`), the viewer opens as that dialog's child, so it is usable while the dialog is open |

**Quoting is mandatory.** `command` is a shell string: build it with
`plugin_api.shell_join([...])` or `shlex.quote()` — never with f-strings around paths or user
input:

```python
from plugin_api import shell_join
ctx.run_in_terminal(shell_join(["git", "log", "--oneline", "--", ctx.current]))   # correct
ctx.run_in_terminal(f"git log -- {ctx.current}")                                    # WRONG: breaks on spaces, allows injection
```

For quick local commands whose output you need in Python, use `subprocess.run([...], cwd=ctx.path,
capture_output=True, text=True, timeout=...)` with a **list** of arguments (no `shell=True`),
inside `ctx.run_bg`, and only when `ctx.is_local` is `True`.

### Talking to the user

| Call | Meaning |
|---|---|
| `ctx.info(text)` | information box |
| `ctx.warn(text)` | warning box |
| `ctx.ask(text) -> bool` | Yes/No question |
| `ctx.status(text, ms=5000)` | message on the right of the main toolbar (preferred for "nothing to do") |
| `ctx.color(name)` | **[API 2]** `"#rrggbb"` of the current light/dark theme: `"text"`, `"bg"`, `"hint"`, `"error"`, `"ok"`, `"accent"`; **[API 4]** also the panel status colors `"modified"`, `"added"`, `"renamed"`, `"untracked"`, `"conflict"`, `"ignored"`, `"changed_inside"` — never hard-code colors in your dialogs |
| `raise PluginError(text)` | stop the command and show `text` as a warning (no traceback) |

Any other exception is caught by TCLinux and shown as "Ошибка плагина" with the exception
text; the program keeps working. Prefer `PluginError` for expected problems.

### Plugin settings (persist between runs)

| Call | Meaning |
|---|---|
| `ctx.get(name, default=None)` | read |
| `ctx.set(name, value)` | write and save immediately; `value` must be JSON-serializable (dict, list, str, int, float, bool, None) |

Settings are per plugin and live in the TCLinux config. Keep them small; cap growing
collections (e.g. remember the last 50 directories, not all of them).

## 7. User interface conventions

- Language of all user-visible texts: **Russian** (the program's UI language).
- Dialogs: `QDialog` with `ctx.window` as parent; call `dlg.exec()`; the default button is the
  action ("Запустить"), there is always "Отмена"; Esc cancels.
- Put mnemonics (`&`) on form labels and buttons so everything works from the keyboard.
- Remember the user's last choice when it saves typing (see the *Make* plugin).
- "Nothing to do" (no file, not applicable) → `ctx.status(...)`, not a modal box.

## 8. Safety rules (mandatory)

TCLinux treats user data as valuable. A plugin runs with the user's full rights, so:

1. Never delete or overwrite files without `ctx.ask(...)` confirmation naming what will change.
2. Never run code from the files being viewed (e.g. do not `make -p`, `eval`, `exec`, `source`
   project files just to *read* information) — parse text instead.
3. Always quote shell arguments (section 6). Never use `shell=True` with user input.
4. Never access databases, passwords, keyring, `~/.config/tclinux/` or `~/.ssh/` contents.
5. No network access unless that is the plugin's stated purpose, and then only after the user
   ran the command.
6. Bound everything: file sizes (`read_text` limit), subprocess `timeout`, number of items.

## 9. Complete examples: built-in *Make* and *Archives*

`plugins/make/plugin.json`:

```json
{
  "id": "make",
  "name": "Make",
  "version": "1.2.0",
  "api": 2,
  "description": "F9 — запустить make в каталоге панели: выбор цели и аргументов; Ctrl+F9 — сразу make -jN на все физические ядра",
  "author": "TCLinux"
}
```

What it does (read the source in `plugins/make/` — it is the reference implementation):

- `register`: `api.command("run", "&Make…", run, key="F9")` and `"fast"` on `Ctrl+F9`.
- `run_fast(ctx)`: `make -jN` at once; N — physical cores from `/proc/cpuinfo`, read with `ctx.read_text()`,
  so on an SFTP panel these are the server's cores.
- `run(ctx)`: outside `local`/`sftp` (e.g. inside an archive) just says so in the status bar;
  finds `GNUmakefile` / `makefile` / `Makefile` via `ctx.listdir()`; reads it with
  `ctx.read_text()`; parses targets **statically** (`makefile_parser.py`, no `make -p`);
  one target → runs at once; several → a dialog (target combo box, arguments field, "Запустить");
  arguments are split with `shlex.split` and re-quoted with `shell_join`;
  remembers the last target/arguments per directory with `ctx.get/ctx.set`;
  runs with `ctx.run_in_terminal(command)` — locally or on the SFTP server.

**Archives** (`plugins/archives/`) — the reference for `api.archive`:

```python
from .readers import SingleReader, TarReader, ZipReader

def register(api):
    api.archive([".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tbz", ".tar.xz", ".txz"], TarReader, "tar")
    api.archive([".zip"], ZipReader, "ZIP")
    for suffix, title in ((".gz", "gzip"), (".bz2", "bzip2"), (".xz", "xz")):
        api.archive([suffix], lambda path, s=suffix: SingleReader(path, s), title)
```

- `TarReader.open(entry)` opens the file again (through gzip/bz2/lzma if compressed) and seeks to
  the member's data offset — a fresh handle per call, so two threads never share a stream.
- `ZipReader.open(entry)` opens a new `ZipFile` per call and closes it together with the stream.
- `SingleReader.entries()` decompresses once to learn the size and `yield None`s between blocks.

## 10. Small example: copy selected paths

```python
# ~/.local/share/tclinux/plugins/copy-path/__init__.py
from PySide6.QtGui import QGuiApplication


def register(api):
    api.command("copy", "&Копировать пути", run, key="Ctrl+Alt+C")


def run(ctx):
    if not ctx.selected:
        ctx.status("Нечего копировать")
        return
    prefix = "" if ctx.is_local else f"{ctx.host}:"
    QGuiApplication.clipboard().setText("\n".join(prefix + p for p in ctx.selected))
    ctx.status(f"Скопировано путей: {len(ctx.selected)}")
```

## 11. Testing a plugin

Put pure logic (parsers, command builders) in a separate module without Qt imports and test it
with plain `assert`s, like `tests/test_plugins.py` does for `makefile_parser.py`:

```bash
python3 -c "import sys; sys.path.insert(0, 'plugins/make'); from makefile_parser import parse_targets; print(parse_targets(open('Makefile').read()))"
```

Then: copy the folder to `~/.local/share/tclinux/plugins/`, enable it in the plugin manager,
run the command. Errors at load time are shown in the plugin manager next to the plugin
(and printed to stderr with a traceback if TCLinux was started from a terminal).

## 12. Checklist before finishing a plugin

- [ ] Folder name = `id`, `plugin.json` is valid JSON with `"api"` = the highest **[API N]** you use
- [ ] `__init__.py` defines `register(api)` that only calls `api.command(...)` / `api.archive(...)` / `api.viewer_command(...)` and other `api.*` registrations
- [ ] Only `plugin_api`, PySide6 and the standard library are imported
- [ ] Hotkey is not in the reserved list and is not `Alt+letter`
- [ ] Works on an SFTP panel and inside an archive, or politely says it can't (`if ctx.kind != "local": ctx.status(...)`)
- [ ] Archive readers: no Qt, fresh file handle in every `open()`, exact `size`, `yield None` during long work
- [ ] Music players: no Qt, `render()` yields pieces up to a second and ends by itself, bad files raise `ValueError`
- [ ] Database drivers: no Qt, read-only enforced by the database itself and confirmed by `is_read_only()`, `%s` placeholders, `commit()`/`rollback()` always return to read-only
- [ ] All shell commands are built with `shell_join` / `shlex.quote`
- [ ] Destructive actions ask first; expected problems raise `PluginError`
- [ ] User-visible texts are in Russian
