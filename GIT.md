# Task: Git in TCLinux (plugin `git`, API 3)

Read `PLUGIN.md` first — it is the contract (this task needs **API 3**: `api.panel_status`,
`ctx.view_text`, `ctx.reload(both=True)`). This document is the **task**. Reference plugins:
`plugins/make/` (commands, dialogs, remembering choices) and `plugins/trdarc/` (pure logic in a
module without Qt + tests).

## 0. Rules

1. Write a plugin, **do not change the program**. Allowed files only:
   - `plugins/git/plugin.json` (`"api": 3`)
   - `plugins/git/__init__.py` — `register(api)`, command handlers, Qt dialogs
   - `plugins/git/gitcore.py` — everything else, **no Qt imports**: finding the repository,
     building safe git command lines, running git, parsing output, computing marks
   - `tests/test_git.py`
   If something seems impossible with the API, stop and explain it in `plugins/git/NOTES.md`.
2. Run git **only** through `subprocess.run([...])` with a **list** of arguments — never
   `shell=True`, never a string command, never `os.system`. Exception: pull/push go through
   `ctx.run_in_terminal(shell_join([...]))` (section 5).
3. Every git call goes through one helper in `gitcore.py` that adds the safety options from
   section 2. No other code may call `subprocess` for git.
4. User-visible texts in Russian. Code comments may be Russian or English.
5. Done = `python3 tests/test_git.py` prints `git ok`, and all other tests still pass:
   `for t in tests/test_*.py; do python3 $t || echo FAIL $t; done`.

## 1. What the user gets

**Marks in the panel** (local panels only, automatic):
- file names colored by status: modified, added, renamed, untracked, conflict, ignored;
- a folder containing changes is colored `changed_inside`;
- after the path in the panel header: branch and state, e.g. `main ↑2 ↓1 ●3`.

**Commands**: `F12` opens a small chooser dialog «Git» (section 4); the same commands are also
items of the «Плагины» menu (without hotkeys).

## 2. Safety — mandatory, tested

`git status` executes programs configured in the **repository's own** `.git/config`. A repository
can come from anywhere (an archive copied out with F5, a colleague's folder). Verified on git 2.43:
a plain `git status` in a repository with `core.fsmonitor = "touch /tmp/x; true"` runs that command.
So merely **opening a folder in the panel** would run foreign code. Never allow that.

The helper `git_cmd(repo, *args)` in `gitcore.py` must build:

```
git -C <repo>
    --no-optional-locks                      # status must not write .git/index
    -c core.fsmonitor=false                  # no fsmonitor hook
    -c core.hooksPath=/dev/null              # only for read-only commands (see below)
    -c filter.<name>.clean=  -c filter.<name>.smudge=  -c filter.<name>.process=
                                             # for EVERY filter <name> defined in the repository's
                                             # LOCAL config (see below) — empty = no filter
    <args...>
```

with environment (copy of `os.environ` plus):

```
GIT_OPTIONAL_LOCKS=0  GIT_TERMINAL_PROMPT=0  GIT_PAGER=cat  PAGER=cat  LC_ALL=C
GIT_EDITOR=true                               # never open an editor
GIT_LITERAL_PATHSPECS=1                       # paths are literal: a file named ":(top)" or ":!x"
                                              # must not mean "the whole repository" (verified:
                                              # without it `git add -- ':(top)'` stages everything)
```

and `timeout=` (status: 3 s; other read commands: 15 s; commit/add/switch/restore: 30 s).

**Filter names**: read them with

```
git -C <repo> config --local --includes --name-only --get-regexp "^filter\..*\.(clean|smudge|process)$"
```

(reading config executes nothing). Exit code 1 means "no such keys" — not an error. Take `<name>`
from `filter.<name>.<key>`. Only the **local** config is untrusted; global/system filters (e.g.
git-lfs set up by the user) stay working.

**Diff and log** must add `--no-ext-diff --no-textconv` (external diff tools and textconv run
programs).

**Status** must add `--ignore-submodules=all` (git would run status inside submodules, with their
own configs).

**Hooks**: read-only commands (status, diff, log, branch list) get `-c core.hooksPath=/dev/null`.
Commands the user explicitly asks for that normally run hooks (`commit`, `switch`) keep the
repository hooks — this is the user's own deliberate action in their own project — but the commit
dialog shows a note «будут выполнены хуки репозитория, если они есть» when `.git/hooks` contains
any executable non-`.sample` file (or `core.hooksPath` is set in local config).

**Paths from the panel** passed to git always go after `--` (`git add -- <paths>`): a file named
`--exec=…` must not become an option. `--` does **not** stop pathspec magic (`:(top)`, `:!`,
`:(glob)`) — that is what `GIT_LITERAL_PATHSPECS=1` is for. Paths are relative to the repository root.

## 3. Marks: `api.panel_status(compute)`

`compute(path)` runs in a worker thread (see PLUGIN.md). Algorithm:

1. **Find the repository without starting a process**: walk up from `path` looking for an entry
   named `.git` (directory, or a file containing `gitdir: …` for worktrees/submodules). Stop at `/`.
   Not found → `return None`. **No git process may be started for a non-repository directory**
   (a panel in `/usr/share` must not spawn git on every keystroke) — tested.
2. If `path` is inside the `.git` directory itself → `return None`.
3. Run status:
   ```
   git_cmd(root, "status", "--porcelain=v2", "-z", "--branch",
           "--untracked-files=normal", "--ignored=matching", "--ignore-submodules=all")
   ```
   Timeout or non-zero exit → `return None` (no marks, no error dialog: it is background work).
4. Parse **porcelain v2 with -z** (records separated by NUL; never split on spaces for paths —
   names may contain spaces, newlines, quotes, unicode):

   | Record | Meaning | Path |
   |---|---|---|
   | `# branch.oid <sha>` or `(initial)` | current commit | — |
   | `# branch.head <name>` or `(detached)` | branch | — |
   | `# branch.upstream <name>` | upstream | — |
   | `# branch.ab +<ahead> -<behind>` | ahead/behind | — |
   | `1 <XY> <sub> <mH> <mI> <mW> <hH> <hI> <path>` | changed | 9th field to the end of record |
   | `2 <XY> <sub> <mH> <mI> <mW> <hH> <hI> <X><score> <path>` then **next record** = original path | renamed/copied | 10th field to end; the next NUL record is the old path — consume it |
   | `u <XY> <sub> <m1> <m2> <m3> <mW> <h1> <h2> <h3> <path>` | unmerged (conflict) | 11th field to end |
   | `? <path>` | untracked | rest |
   | `! <path>` | ignored | rest (a directory ends with `/`) |

   Split a record with `split(" ", n)` with the right `n` so the path keeps its spaces.
   `XY`: X = index (staged), Y = worktree; `.` = unchanged.
5. **Tag of a path**: `u` → `conflict`; `2` → `renamed`; `1` with `X == "A"` → `added`; other `1` →
   `modified`; `?` → `untracked`; `!` → `ignored`.
6. **Project paths onto the panel directory**. Let `rel` = path of the panel directory relative to
   the root (`""` for the root itself). For every status path `p` (relative to root, `/`-separated):
   - not under `rel` → skip;
   - remainder `r` = part after `rel/`; `name` = first component of `r`;
   - if `r` has more components (`a/b/c` → name `a`), or is a directory entry `a/` of a status other
     than untracked/ignored → the item `name` gets `changed_inside`;
   - `a/` for untracked/ignored (whole directory untracked/ignored) → `name` gets that tag;
   - otherwise `name` gets the path's own tag.
   - Several tags for one item: keep the strongest:
     `conflict > modified > renamed > added > untracked > changed_inside > ignored`.
   - Never mark `.git`.
7. **Header**: `<branch>` (or `detached <first 7 chars of oid>`), then ` ↑N` if ahead > 0, ` ↓N` if
   behind > 0, then ` ●K` where K = number of records of types `1`, `2`, `u` (changes, not
   untracked) if K > 0. Initial repository (`(initial)` oid) → `<branch> (пусто)`.
   Examples: `main`, `main ↑2 ↓1 ●3`, `detached 3e91ce4 ●1`.
8. Return `PanelStatus(marks, header)`.

Keep `compute` **fast**: one `git status` per call, no other processes (filter names may be read
with the one config call from section 2 — that is allowed, so at most 2 processes per call in a
repository and 0 outside).

## 4. Commands

All commands: if `ctx.kind != "local"` → `ctx.status("Git работает с локальными папками")` and
return — except **pull/push**, which also work on SFTP panels (they run in a terminal on that
server). Not in a repository → `ctx.status("Здесь нет git-репозитория")`.

`F12` → dialog «Git — <branch>» with a list of the commands below, each with an underlined letter
(`&`, all letters different), Enter runs the command selected **at that moment**, pressing a letter
runs its command at once, Esc closes. Remember the last chosen command (`ctx.get/ctx.set`) and
select it next time.

**No status cache**: `panel_status` is called only when a directory is (re)read — exactly when a
fresh answer is needed. A cache makes marks stale after F5 or an external edit.

| Command (menu text) | What it does |
|---|---|
| `&Изменения (diff)` | `diff --no-ext-diff --no-textconv HEAD -- <selected paths>` (nothing selected / cursor on `..` → whole repo). Empty output → status «Изменений нет». Otherwise `ctx.view_text("git diff — …", output, "diff")`. In an initial repository (no HEAD) use `diff --cached` + `diff` instead of `HEAD`. |
| `&Добавить в индекс` | `add -- <selected paths>`; `ctx.reload(both=True)`; status «Добавлено: N». |
| `&Коммит…` | dialog: multi-line message (QPlainTextEdit), checkbox «Сначала добавить все изменения (-a)», list of what will be committed (from status: staged files, or all tracked changes when -a is checked), hooks note (section 2), buttons «Коммит» (default) / «Отмена». Empty message → not allowed (button disabled). Runs `commit [-a] -F -` with the message on **stdin** (so any characters are safe and no editor opens). Error → show git's stderr. Success → `ctx.reload(both=True)`, status with the new short hash. |
| `&Вернуть файлы…` | **destructive**. From a fresh status take only entries with tag `modified` that are the selected paths or inside selected folders, and run `restore --worktree --source=HEAD -- <those exact files>` after `ctx.ask` that lists **every file** that will lose its changes (a selected folder is expanded to its files). Skip and name in the message: untracked (nothing to restore), **added and renamed** (they are not in HEAD — `restore --source=HEAD` would DELETE them from disk; verified), conflicts. Nothing to restore → explain, do nothing. |
| `В&етка…` | dialog with local branches (`branch --format=%(refname:short)`), current one selected; Enter → `switch <branch>`; git's error (uncommitted changes in the way) shown as is. |
| `&Журнал` | `log --no-ext-diff --no-textconv --date=short --format=%h %ad %an  %s -n 300 -- <path under cursor or nothing>` → `ctx.view_text("git log — …", output)`. |
| `&Получить (pull)` | `ctx.run_in_terminal(shell_join(["git", "pull", "--ff-only"]))` — the terminal handles passwords/keys; works on SFTP panels too. |
| `&Отправить (push)` | `ctx.run_in_terminal(shell_join(["git", "push"]))` — same. |

"Selected paths" = `ctx.selected`, excluding the `..` entry (it is the parent directory: compare
with `posixpath.dirname(ctx.path)`), converted to paths relative to the repository root.

After any command that changes the repository: `ctx.reload(both=True)` so both panels' marks are
fresh.

## 5. Running git (gitcore.py API — suggested shape)

```python
def find_root(path) -> str | None           # section 3.1–3.2, no processes
def local_filters(root) -> list[str]         # section 2
def git_cmd(root, *args, readonly=True) -> list[str]   # full argv with all safety options
def run_git(root, *args, readonly=True, input=None, timeout=15) -> subprocess.CompletedProcess
def parse_status(data: bytes) -> Status      # branch info + list of (tag, path) — pure function
def panel_marks(status, rel) -> dict[str, str]   # section 3.6 — pure function
def header_text(status) -> str               # section 3.7 — pure function
```

Pure functions (`parse_status`, `panel_marks`, `header_text`) take bytes/objects, not paths, so
tests can feed them hand-made porcelain output.

Decode paths from git as UTF-8 with `errors="surrogateescape"` and compare with panel names the
same way.

## 6. Tests (`tests/test_git.py`)

Use **real** repositories created in a temp directory with the system `git` (set `user.name`,
`user.email` per repo; `git init -b main` if supported, else rename). Skip the whole test with
`print("git skip (нет git)")` if `git` is not installed.

Required cases:

1. `parse_status` on hand-written porcelain v2 bytes: ordinary, rename (two records!), unmerged,
   untracked dir `a/`, ignored, a path with spaces and a newline, `branch.ab`.
2. Real repo: modified, added, untracked, ignored (via `.gitignore`), renamed (`git mv`), a change
   two levels deep → `changed_inside` on the top folder; panel opened in a subfolder gets marks
   relative to it; `.git` never marked.
3. Conflict: create a merge conflict between two branches → `conflict`, header shows the branch.
4. Header: `main`, ahead/behind against a local bare "remote" (`git clone --bare`, push, commit,
   fetch), `●K`, detached HEAD, initial repository `(пусто)`.
5. **Safety**: a repository whose local config has
   `core.fsmonitor = touch <tmp>/PWN_FSMON; true` and `filter.evil.clean = touch <tmp>/PWN_FILTER; cat`
   with `.gitattributes` `* filter=evil` and a modified tracked file → run `compute(path)`, `run_git`
   diff/log through the helpers → neither `PWN_*` file exists afterwards. Also a file named
   `--exec=touch PWN_ARG` added via the add command → no `PWN_ARG` file, and it is staged.
6. **No process outside a repository**: monkeypatch `subprocess.run` in `gitcore` with a counter;
   `compute()` on a non-repo directory → returns `None`, counter is 0.
7. Inside `.git` → `None`.
8. Commit through the helper with a message containing quotes, `$(...)`, a backtick and a second
   line → `git log -1 --format=%B` returns exactly that message.
9. Restore: a modified tracked file gets its committed content back; an untracked file selected
   together with it is left untouched.
10. Timeout: `run_git` with a tiny timeout on a command that waits (e.g. feed a fake `git` via a
    temp dir first in `PATH` that sleeps) → no exception escapes `compute`, it returns `None`.

Qt parts (dialogs) need not be tested; keep them thin — all decisions live in `gitcore.py`.
End with `print("git ok")`.

## 7. Done when

- [ ] Only `plugins/git/` (+ `tests/test_git.py`, optional `NOTES.md`) changed
- [ ] `python3 tests/test_git.py` → `git ok`; all other tests pass
- [ ] No `shell=True`, no string commands, every git call through `git_cmd`
- [ ] In TCLinux: a repo folder shows colored names and `⎇ main …` in the header; a non-repo folder
      shows nothing; F12 opens the chooser; diff opens in the viewer with highlighting; commit works;
      pull/push open a terminal
- [ ] User-visible texts in Russian

## 8. Branch export (plugin 1.6.0)

Command `&Экспорт изменений веток…` (GIT menu, `F12` → `Э`): files added/changed on the current
branch relative to another ref are written to a folder, keeping the directory structure.
Logic in `gitcore.py` (`export_plan`, `export_files`, `export_target_error`, `parse_raw_diff`),
window in `export_dialog.py`, tests in `tests/test_git_export.py`.

- List: `diff --raw -z --no-abbrev --find-renames --no-ext-diff --no-textconv --ignore-submodules=all
  <start> [HEAD]`, `<start>` = `merge-base <base> HEAD` (default, "since fork") or `<base>` itself
  ("snapshots"); without `HEAD` — against the working tree. Base is checked with
  `rev-parse --verify --end-of-options <base>^{commit}` (a name like `--exec=…` is not an option).
- Content: `cat-file --filters HEAD:<path>` (as checkout would give; local filters are disabled by
  `git_cmd`), symlinks — `cat-file blob` → `os.symlink`; mode `100755` → +x; `160000` (submodule),
  `D`, `U` — not exported (deleted ones are listed to the user afterwards).
- Target: absolute; not the repository root, not inside `.git`. Never write through a symlink:
  an existing symlink at a file's place is removed first, and a parent directory that resolves outside
  the target is an error.
