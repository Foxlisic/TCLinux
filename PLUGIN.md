# Writing TCLinux plugins

This document is the complete contract for TCLinux plugins (API version **1**).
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
| `api` | **yes** | integer; `1` for this document. A plugin with a higher number is refused |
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

### `api.command(id, title, run, key=None, where="files")`

| Argument | Meaning |
|---|---|
| `id` | short name unique within the plugin, `a-z0-9_-` |
| `title` | menu text in *Плагины*. `&` marks the mnemonic letter: `"&Make…"`. Use `…` if the command opens a dialog |
| `run` | function `run(ctx) -> None` |
| `key` | optional hotkey in Qt notation: `"F9"`, `"Ctrl+Alt+M"`, `"Shift+F2"` |
| `where` | `"files"` (default) — only in file panels (local or SFTP); `"any"` — also in database panels |

Hotkeys:
- Keys used by the program are **refused** (the command stays in the menu without a key, the
  plugin manager shows a warning): `F1 F3 F4 F5 F6 F7 F8`, `Shift+F4/F6/F8`, `Alt+F4`,
  `Ctrl+B C D F H L R T U W`, `Ctrl+Shift+F`, `Ctrl+Tab`, `Ctrl+Up`, `Enter`, `Tab`,
  `Backspace`, `Insert`, `Delete`, `Space`, `Esc`, and **any `Alt+letter`** (menu navigation).
- If two plugins want the same key, the first loaded (alphabetical by id) gets it.
- Free and recommended: `F2`, `F9`–`F12` (`F9` is taken by the built-in *Make*),
  `Ctrl+Alt+<letter>`, `Ctrl+Shift+<letter>` (except `Ctrl+Shift+F`).

### `api.get(name, default=None)`
Read a stored plugin setting during registration (rarely needed).

## 6. `ctx` — what a command gets (`plugin_api.Context`)

### State (read-only attributes)

| Attribute | Type | Meaning |
|---|---|---|
| `ctx.path` | `str` | directory of the active panel (POSIX path in its file system) |
| `ctx.uri` | `str` | the same for display: `/home/me/x` or `sftp://server/var/www` |
| `ctx.is_local` | `bool` | `True` — local disk; `False` — SFTP server |
| `ctx.host` | `str \| None` | SFTP host alias for a server panel, else `None` |
| `ctx.current` | `str \| None` | full path of the item under the cursor (may be the parent dir for `[..]`) |
| `ctx.selected` | `list[str]` | marked items; if nothing is marked — the item under cursor; may be empty |
| `ctx.other_path` | `str` | directory of the other panel |
| `ctx.window` | `QWidget` | parent for your own dialogs |

All paths are in the **panel's** file system. On an SFTP panel they are paths on the server:
never pass them to `open()` / `os.*` — use the `ctx` file helpers below.

### Files — work the same on local disk and SFTP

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
| `ctx.run_in_terminal(command, cwd=None, hold=True)` | open a terminal window and run the **shell** command in `cwd` (default `ctx.path`). On an SFTP panel it runs **on that server** over ssh. `hold=True` keeps the window open until Enter and shows the exit code |
| `ctx.run_bg(title, fn)` | run `fn()` in a background thread with a progress window; returns its result or raises its exception |
| `ctx.reload()` | re-read the active panel |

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
| `ctx.status(text, ms=5000)` | message in the status bar (preferred for "nothing to do") |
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

## 9. Complete example: built-in *Make* plugin

`plugins/make/plugin.json`:

```json
{
  "id": "make",
  "name": "Make",
  "version": "1.0.0",
  "api": 1,
  "description": "F9 — запустить make в каталоге панели: выбор цели и аргументов",
  "author": "TCLinux"
}
```

What it does (read the source in `plugins/make/` — it is the reference implementation):

- `register`: `api.command("run", "&Make…", run, key="F9")`.
- `run(ctx)`: finds `GNUmakefile` / `makefile` / `Makefile` via `ctx.listdir()`; reads it with
  `ctx.read_text()`; parses targets **statically** (`makefile_parser.py`, no `make -p`);
  one target → runs at once; several → a dialog (target combo box, arguments field, "Запустить");
  arguments are split with `shlex.split` and re-quoted with `shell_join`;
  remembers the last target/arguments per directory with `ctx.get/ctx.set`;
  runs with `ctx.run_in_terminal(command)` — locally or on the SFTP server.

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

- [ ] Folder name = `id`, `plugin.json` is valid JSON with `"api": 1`
- [ ] `__init__.py` defines `register(api)` that only calls `api.command(...)`
- [ ] Only `plugin_api`, PySide6 and the standard library are imported
- [ ] Hotkey is not in the reserved list and is not `Alt+letter`
- [ ] Works on an SFTP panel or politely says it can't (`if not ctx.is_local: ctx.status(...)`)
- [ ] All shell commands are built with `shell_join` / `shlex.quote`
- [ ] Destructive actions ask first; expected problems raise `PluginError`
- [ ] User-visible texts are in Russian
