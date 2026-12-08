"""GIT.md §6: разбор `git status --porcelain=v2 -z --branch`, метки панели, заголовок, безопасность.

Qt не нужен. С настоящим git проверки идут, если git установлен (иначе — print("git skip ...")).
gitcore грузится так же, как его грузит программа (пактом plugins/git), чтобы `from . import
gitcore` внутри плагина работал.
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")

# тесты должны работать без настроенного git: автор коммитов берётся из окружения
for _k, _v in (("GIT_AUTHOR_NAME", "TCLinux Test"), ("GIT_AUTHOR_EMAIL", "test@example.com"),
               ("GIT_COMMITTER_NAME", "TCLinux Test"), ("GIT_COMMITTER_EMAIL", "test@example.com")):
    os.environ.setdefault(_k, _v)

sys.path.insert(0, ROOT)

import importlib.util


def _load_plugin(name, rel):
    """Как plugins.import_plugin: плагин — пакет tclinux_plugin_<id>."""
    folder = os.path.join(ROOT, rel)
    spec = importlib.util.spec_from_file_location(name, os.path.join(folder, "__init__.py"),
                                                  submodule_search_locations=[folder])
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


pkg = _load_plugin("tclinux_plugin_git", "plugins/git")
gc = pkg.gitcore

GIT_OK = shutil.which("git") is not None
tmp = tempfile.mkdtemp()


def git_at(where, *args, stdin=None, check=True):
    """Служебный вызов git НАД тестовым репозиторием (не то, что проверяется)."""
    res = subprocess.run(["git", "-C", where, *args], capture_output=True, input=stdin,
                         env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_PAGER": "cat",
                              "LC_ALL": "C", "GIT_EDITOR": "true"})
    if check and res.returncode != 0:
        raise AssertionError(f"git {' '.join(args)}: {res.stderr.decode('utf-8', 'replace')}")
    return res


def write(where, name, text):
    path = os.path.join(where, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(text)
    return path


def read(where, name):
    with open(os.path.join(where, name)) as fh:
        return fh.read()


try:
    # ============================================ 1. find_root / .git (без процессов)
    repo = os.path.join(tmp, "repo")
    deep = os.path.join(repo, "a", "b")
    os.makedirs(deep)
    os.makedirs(os.path.join(repo, ".git"))
    assert gc.find_root(repo) == repo
    assert gc.find_root(deep) == repo
    assert gc.find_root(os.path.join(repo, "a", "c.txt")) == repo      # путь под курсором
    assert gc.find_root(os.path.join(tmp, "other")) is None
    assert gc.find_root(os.path.join(repo, ".git")) == repo           # вверх от .git — тот же корень
    assert gc.find_root(os.path.join(repo, ".git", "refs")) == repo   # «внутри .git» проверяет compute_for

    wt = os.path.join(tmp, "wt")                                       # .git как файл «gitdir:»
    os.makedirs(wt)
    write(wt, ".git", "gitdir: ../realll/.git\n")
    assert gc.find_root(wt) is None                                    # gitdir ещё не существует
    os.makedirs(os.path.join(tmp, "realll", ".git"))
    assert gc.find_root(wt) == wt
    write(os.path.join(tmp, "bad"), ".git", "репозиторий\n")
    assert gc.find_root(os.path.join(tmp, "bad")) is None
    assert gc.find_root("") is None
    print("find_root ok")

    # ============================================ 2. parse_status на ручном выводе (без git)
    raw = (
        b"# branch.oid 1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b\x00"
        b"# branch.head main\x00"
        b"# branch.upstream origin/main\x00"
        b"# branch.ab +2 -1\x00"
        # изменён в индексе и в рабочем дереве
        b"1 AM N... 100644 100644 100644 " + b"0" * 40 + b" " + b"1" * 40 + b" staged.txt\x00"
        # просто изменён
        b"1 .M N... 100644 100644 100644 " + b"2" * 40 + b" " + b"2" * 40 + b" a.txt\x00"
        # добавлен в индексе
        b"1 A. N... 100644 100644 100644 " + b"0" * 40 + b" " + b"3" * 40 + b" new.txt\x00"
        # переименован: 10-е поле до конца, следующий NUL-records — старый путь
        b"2 R. N... 100644 100644 100644 " + b"4" * 40 + b" " + b"4" * 40 + b" R100 docs/e.md\x00"
        b"docs/d.md\x00"
        # конфликт (unmerged)
        b"u DD N... 100644 100644 100644 100644 " + b"5" * 40 + b" " + b"6" * 40 + b" " + b"7" * 40
        + b" both.txt\x00"
        # untracked-файл и untracked-каталог (git называет каталог с /)
        b"? untracked.txt\x00"
        b"? subdir/\x00"
        # ignored: файл и каталог
        b"! ignore.me\x00"
        b"! build/\x00"
        # путь с пробелом и переводом строки внутри имени
        b"1 .M N... 100644 100644 100644 " + b"8" * 40 + b" " + b"8" * 40
        + b" odd\nname with space.txt\x00"
    )
    st = gc.parse_status(raw)
    tags = {e.path: e.tag for e in st.entries}
    assert st.branch == "main" and st.upstream == "origin/main"
    assert st.ahead == 2 and st.behind == 1 and not st.initial and not st.detached
    assert tags["a.txt"] == gc.MODIFIED and tags["new.txt"] == gc.ADDED
    assert tags["staged.txt"] == gc.ADDED                     # XY=AM: X == A -> added
    assert tags["both.txt"] == gc.CONFLICT
    assert tags["untracked.txt"] == gc.UNTRACKED and tags["subdir/"] == gc.UNTRACKED
    assert tags["ignore.me"] == gc.IGNORED and tags["build/"] == gc.IGNORED
    assert tags["docs/e.md"] == gc.RENAMED
    old = [e.old for e in st.entries if e.path == "docs/e.md"]
    assert old == ["docs/d.md"], old                                   # старый путь прочитан
    assert tags["odd\nname with space.txt"] == gc.MODIFIED             # всё поле — путь
    staged = {e.path for e in st.entries if e.staged}
    assert staged == {"staged.txt", "new.txt", "docs/e.md"}, staged    # '1 AM' X!= пробел

    # метки для корня панели
    marks = gc.panel_marks(st, "")
    assert marks["a.txt"] == gc.MODIFIED and marks["new.txt"] == gc.ADDED
    assert marks["docs"] == gc.INSIDE                                  # docs/e.md -> каталог
    assert marks["both.txt"] == gc.CONFLICT
    assert marks["untracked.txt"] == gc.UNTRACKED and marks["subdir"] == gc.UNTRACKED
    assert marks["ignore.me"] == gc.IGNORED and marks["build"] == gc.IGNORED
    assert marks["odd\nname with space.txt"] == gc.MODIFIED
    assert ".git" not in marks
    # панель в подпапке: видны только её элементы
    sub = gc.panel_marks(st, "docs")
    assert sub == {"e.md": gc.RENAMED}, sub
    assert gc.panel_marks(st, "a") == {}

    # приоритет: conflict > modified > ... > ignored; глубокий путь -> changed_inside
    deep_st = gc.parse_status(b"# branch.head main\x001 .M N... 100644 100644 100644 "
                              + b"0" * 40 + b" " + b"0" * 40 + b" a/b/c.txt\x00"
                              + b"u DD N... 100644 100644 100644 100644 " + b"0" * 40 + b" "
                              + b"0" * 40 + b" " + b"0" * 40 + b" a/x.txt\x00")
    dm = gc.panel_marks(deep_st, "")
    assert dm == {"a": gc.INSIDE}, dm                            # глубоко -> changed_inside
    pr = gc.panel_marks(gc.parse_status(b"# branch.head main\x00"
                                        b"1 .M N... 100644 100644 100644 " + b"0" * 40 + b" " + b"0" * 40 + b" a\x00"
                                        b"! a/\x00"), "")
    assert pr == {"a": gc.MODIFIED}, pr                          # приоритет: modified > ignored
    assert gc.panel_marks(gc.parse_status(b"# branch.head main\x00? a/b/\x00"), "") == {"a": gc.UNTRACKED}
    assert gc.panel_marks(None, "") == {} and gc.header_text(None) == ""

    # заголовок
    assert gc.header_text(st) == "main ↑2 ↓1 ●6", gc.header_text(st)  # 5 записей '1' + '2' + 'u' = 6
    assert gc.header_text(gc.parse_status(b"# branch.oid (initial)\x00# branch.head master\x00")) == "master (пусто)"
    assert gc.header_text(gc.parse_status(b"# branch.oid abc1234567890\x00# branch.head (detached)\x00"
                                          b"1 .M N... 100644 100644 100644 " + b"0" * 40 + b" "
                                          + b"0" * 40 + b" f\x00")) == "detached abc1234 ●1"
    assert gc.header_text(gc.parse_status(b"# branch.oid 1234567890abcdef\x00# branch.head main\x00")) == "main"
    print("parse_status / panel_marks / header_text ok")

    # ============================================ 3. safety: командная строка и среда
    if not GIT_OK:
        print("git skip (нет git)")
        raise SystemExit(0)

    git_at(repo, "init", "-q")
    git_at(repo, "config", "--local", "core.fsmonitor", f"touch {tmp}/PWN_FSM; true")
    git_at(repo, "config", "--local", "filter.evil.clean", f"touch {tmp}/PWN_FILTER; cat")
    git_at(repo, "config", "--local", "filter.evil.smudge", "cat")
    git_at(repo, "config", "--local", "filter.other.process", "cat")
    filters = sorted(gc.local_filters(repo))
    assert filters == ["evil", "other"], filters
    argv = gc.git_cmd(repo, "status", "--porcelain")
    assert argv[:3] == ["git", "-C", repo] and "--no-optional-locks" in argv
    assert "core.fsmonitor=false" in argv
    assert "core.hooksPath=/dev/null" in argv                          # read-only: хуки выключены
    for key in ("filter.evil.clean=", "filter.evil.smudge=", "filter.evil.process=",
                "filter.other.clean=", "filter.other.smudge=", "filter.other.process="):
        assert key in argv, key
    argv_w = gc.git_cmd(repo, "add", "--", "a.txt", readonly=False)
    assert "core.hooksPath=/dev/null" not in argv_w                    # commit/add — хуки живые
    assert argv_w[-2:] == ["--", "a.txt"]
    env = gc.git_env()
    assert env["GIT_TERMINAL_PROMPT"] == "0" and env["GIT_OPTIONAL_LOCKS"] == "0"
    assert env["GIT_PAGER"] == "cat" and env["PAGER"] == "cat" and env["LC_ALL"] == "C"
    assert env["GIT_EDITOR"] == "true" and env.get("HOME") == env.get("HOME")
    print("git_cmd / git_env ok")

    # ============================================ 4. настоящий репозиторий: метки и заголовок
    write(repo, ".gitattributes", "* filter=evil\n")
    write(repo, ".gitignore", "ignored/\nignore.me\n")
    git_at(repo, *gc.git_cmd(repo, "add", "--", ".gitignore", ".gitattributes", readonly=False)[3:])
    git_at(repo, "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "первый")
    # .gitattributes не должен был сломать коммит (фильтры обнулены в нашем git_cmd)
    write(repo, "a.txt", "раз\nдва\n")
    write(repo, "b.txt", "b\n")
    write(repo, "sub/deep.txt", "deep\n")
    git_at(repo, *gc.git_cmd(repo, "add", "--", "a.txt", "b.txt", "sub/deep.txt", readonly=False)[3:])
    git_at(repo, *gc.git_cmd(repo, "commit", "-q", "-m", "второй", readonly=False)[3:])
    write(repo, "a.txt", "раз\nтри\n")                                 # modified
    write(repo, "sub/deep.txt", "другое\n")                            # изменён на 2 уровня глубже
    os.makedirs(os.path.join(repo, "ignored"))
    write(repo, "ignored/x.txt", "x\n")
    write(repo, ".gitignore", "ignored/\nignore.me\n")
    write(repo, "ignore.me", "x\n")
    write(repo, "untracked.txt", "u\n")
    os.makedirs(os.path.join(repo, "untrackeddir"))
    write(repo, "untrackeddir/f.txt", "u\n")
    git_at(repo, "-c", "core.hooksPath=/dev/null", "mv", "b.txt", "moved.txt")

    status = gc.parse_status(gc.run_status(repo).stdout)
    assert status.branch == "master" and not status.initial
    tags = {e.path: e.tag for e in status.entries}
    assert tags["a.txt"] == gc.MODIFIED
    assert tags["moved.txt"] == gc.RENAMED and "b.txt" in [e.old for e in status.entries]
    assert tags["untracked.txt"] == gc.UNTRACKED and tags["untrackeddir/"] == gc.UNTRACKED
    assert tags["ignore.me"] == gc.IGNORED and tags["ignored/"] == gc.IGNORED
    assert not any(e.path.startswith(".git") for e in status.entries)

    marks = gc.panel_marks(status, "")
    assert marks["a.txt"] == gc.MODIFIED and marks["moved.txt"] == gc.RENAMED
    assert marks["sub"] == gc.INSIDE                                   # sub/deep.txt -> каталог
    assert marks["untracked.txt"] == gc.UNTRACKED and marks["untrackeddir"] == gc.UNTRACKED
    assert marks["ignore.me"] == gc.IGNORED and marks["ignored"] == gc.IGNORED
    assert ".git" not in marks and "sub/deep.txt" not in marks
    # панель открыта в подпапке
    assert gc.panel_marks(status, "sub") == {"deep.txt": gc.MODIFIED}
    assert gc.header_text(status).startswith("master") and "●" in gc.header_text(status)

    # compute_for: PanelStatus для панели
    write(repo, "a.txt", "снова изменено\n")            # снова грязное рабочее дерево
    ps = gc.compute_for(repo)
    assert ps is not None and ps.marks["a.txt"] == gc.MODIFIED, ps.marks and ps.header.startswith("master")
    assert gc.compute_for(os.path.join(repo, "sub")).marks == {"deep.txt": gc.MODIFIED}
    assert gc.compute_for(os.path.join(repo, ".git")) is None
    assert gc.compute_for(os.path.join(tmp, "other")) is None

    # diff / log через хелпер: только выбранный файл, без внешних фильтров
    d = gc.run_git(repo, "diff", "--no-ext-diff", "--no-textconv", "HEAD", "--", "a.txt")
    text = gc.decode(d.stdout)
    assert d.returncode == 0 and "+снова изменено" in text and "deep" not in text
    assert gc.run_git(repo, "diff", "--no-ext-diff", "--no-textconv", "HEAD", "--", "ignore.me").stdout == b""
    lg = gc.run_git(repo, "log", "--no-ext-diff", "--no-textconv", "--date=short",
                    "--format=%h %ad %an  %s", "-n", "300", "--", "a.txt")
    assert lg.returncode == 0 and "второй" in gc.decode(lg.stdout)

    # add + commit + restore
    assert gc.run_git(repo, "add", "--", "a.txt", readonly=False, timeout=gc.WRITE_TIMEOUT).returncode == 0
    res = gc.run_git(repo, "commit", "-q", "-F", "-", readonly=False,
                     input="третий коммит\n".encode(), timeout=gc.WRITE_TIMEOUT)
    assert res.returncode == 0, gc.err_text(res)
    status = gc.parse_status(gc.run_status(repo).stdout)
    tags = {e.path: e.tag for e in status.entries}
    assert "a.txt" not in tags and tags.get("untracked.txt") == gc.UNTRACKED

    write(repo, "a.txt", "мусор\n")
    assert gc.run_git(repo, "restore", "--worktree", "--source=HEAD", "--", "a.txt",
                      readonly=False, timeout=gc.WRITE_TIMEOUT).returncode == 0
    assert read(repo, "a.txt") == "снова изменено\n"
    assert os.path.exists(os.path.join(repo, "untracked.txt"))         # untracked не тронут
    print("real repo: marks / header / diff / add / commit / restore ok")

    # ============================================ 5. конфликт (unmerged)
    c = os.path.join(tmp, "conflict")
    os.makedirs(c)
    git_at(c, "init", "-q")
    git_at(c, "config", "user.email", "t@t")
    git_at(c, "config", "user.name", "T")
    write(c, "f.txt", "общее\n")
    git_at(c, "add", "--", "f.txt")
    git_at(c, "commit", "-q", "-m", "база")
    git_at(c, "checkout", "-q", "-b", "side")
    write(c, "f.txt", "из side\n")
    git_at(c, "commit", "-q", "-am", "side")
    git_at(c, "checkout", "-q", "master")
    write(c, "f.txt", "из master\n")
    git_at(c, "commit", "-q", "-am", "master")
    merge = git_at(c, "merge", "side", "-m", "m", check=False)
    assert merge.returncode != 0
    cst = gc.parse_status(gc.run_status(c).stdout)
    ctags = {e.path: e.tag for e in cst.entries}
    assert ctags.get("f.txt") == gc.CONFLICT, ctags
    assert gc.panel_marks(cst, "")["f.txt"] == gc.CONFLICT
    assert "●" in gc.header_text(cst)
    git_at(c, "merge", "--abort", check=False)
    print("conflict ok")

    # ============================================ 6. ahead/behind (↑ ↓)
    up = os.path.join(tmp, "upstream.git")
    work = os.path.join(tmp, "work")
    os.makedirs(up)
    git_at(up, "init", "--bare", "-q")
    os.makedirs(work)
    git_at(work, "clone", "-q", up, ".")
    git_at(work, "config", "user.email", "t@t")
    git_at(work, "config", "user.name", "T")
    git_at(work, "config", "push.default", "current")
    write(work, "f.txt", "1\n")
    git_at(work, "add", "--", "f.txt")
    git_at(work, "commit", "-q", "-m", "c1")
    git_at(work, "push", "-q", "-u", "origin", "HEAD:master")
    # локальная ветка после clone пустого репозитория уже master
    write(work, "f.txt", "2\n")
    git_at(work, "commit", "-q", "-am", "c2")
    write(work, "g.txt", "3\n")
    git_at(work, "add", "--", "g.txt")
    git_at(work, "commit", "-q", "-m", "c3")
    wst = gc.parse_status(gc.run_status(work).stdout)
    assert wst.ahead == 2 and wst.behind == 0, (wst.ahead, wst.behind)
    assert gc.header_text(wst) == "master ↑2", gc.header_text(wst)
    other = os.path.join(tmp, "other-clone")
    os.makedirs(other)
    git_at(other, "clone", "-q", up, ".")
    git_at(other, "config", "user.email", "t@t")
    git_at(other, "config", "user.name", "T")
    write(other, "f.txt", "чужое\n")
    git_at(other, "commit", "-q", "-am", "other")
    git_at(other, "push", "-q", "origin", "HEAD:master", check=False)
    git_at(work, "fetch", "-q")
    wst = gc.parse_status(gc.run_status(work).stdout)
    assert wst.ahead == 2 and wst.behind == 1, (wst.ahead, wst.behind)
    assert gc.header_text(wst) == "master ↑2 ↓1", gc.header_text(wst)
    # initial репозиторий
    fresh = os.path.join(tmp, "fresh")
    os.makedirs(fresh)
    git_at(fresh, "init", "-q")
    fst = gc.parse_status(gc.run_status(fresh).stdout)
    assert fst.initial and gc.header_text(fst).endswith("(пусто)"), gc.header_text(fst)
    # detached HEAD
    sha = gc.decode(git_at(work, "rev-parse", "HEAD").stdout).strip()
    git_at(work, "checkout", "-q", "--detach", sha)
    dst = gc.parse_status(gc.run_status(work).stdout)
    assert dst.detached and gc.header_text(dst).startswith("detached " + sha[:7]), gc.header_text(dst)
    git_at(work, "checkout", "-q", "master")
    print("header: ahead/behind/initial/detached ok")

    # ============================================ 7. безопасность: ловушки не срабатывают
    # (ловушки fsmonitor/фильтры уже стоят в repo; проверяем compute_for и команды плагина)
    # служебные вызовы git выше были без защиты (это не то, что проверяется) — убираем следы
    for f in ("PWN_FSM", "PWN_FILTER"):
        if os.path.exists(os.path.join(tmp, f)):
            os.remove(os.path.join(tmp, f))
    write(repo, "a.txt", "ловушки\n")            # снова грязное рабочее дерево
    ps = gc.compute_for(repo)
    assert ps is not None and ps.marks["a.txt"] == gc.MODIFIED, ps.marks
    for f in ("PWN_FSM", "PWN_FILTER"):
        assert not os.path.exists(os.path.join(tmp, f)), f
    # имя файла, похожее на опцию: не должно стать аргументом git
    tricky = "--exec=touch " + os.path.join(tmp, "PWN_ARG")
    write(repo, tricky, "x\n")
    assert gc.run_git(repo, "add", "--", tricky, readonly=False, timeout=gc.WRITE_TIMEOUT).returncode == 0
    assert not os.path.exists(os.path.join(tmp, "PWN_ARG"))
    idx = gc.decode(git_at(repo, "diff", "--cached", "--name-only").stdout)
    assert tricky in idx                                               # файл действительно в индексе
    git_at(repo, "reset", "-q")
    os.remove(os.path.join(repo, tricky))
    # ловушка в хуке: read-only команды их не выполняют
    hooks = os.path.join(repo, ".git", "hooks")
    os.makedirs(hooks, exist_ok=True)
    hook = os.path.join(hooks, "post-update")
    with open(hook, "w") as fh:
        fh.write("#!/bin/sh\ntouch %s/PWN_HOOK\n" % tmp)
    os.chmod(hook, 0o755)
    assert gc.hooks_present(repo)
    gc.compute_for(repo)
    gc.run_git(repo, "diff", "--no-ext-diff", "HEAD")
    assert not os.path.exists(os.path.join(tmp, "PWN_HOOK"))
    print("safety: fsmonitor / filters / tricky path / hooks ok")

    # ============================================ 8. коммит с кавычками и $() (через git_cmd)
    tricky_msg = 'кавычка " двойная \' $(touch ' + os.path.join(tmp, 'PWN_MSG') + ') `id`\nвторая строка\n'
    assert gc.run_git(repo, "commit", "-q", "-F", "-", "--allow-empty", readonly=False,
                      input=tricky_msg.encode("utf-8", "surrogateescape"),
                      timeout=gc.WRITE_TIMEOUT).returncode == 0
    assert not os.path.exists(os.path.join(tmp, "PWN_MSG"))
    got = gc.decode(git_at(repo, "log", "-1", "--format=%B").stdout)
    assert got.strip() == tricky_msg.strip(), repr(got)
    print("commit message (quotes, $(), backticks) ok")

    # ============================================ 9. вне репозитория — ни одного процесса git
    plain = os.path.join(tmp, "plain")
    os.makedirs(plain)
    write(plain, "f.txt", "x\n")
    calls = []
    real_spawn = gc._spawn

    def counting(argv, timeout, data=None):
        calls.append(argv)
        return real_spawn(argv, timeout, data)

    gc._spawn = counting
    try:
        assert gc.compute_for(plain) is None
        assert calls == [], calls                                      # поиск репозитория — без git
        assert gc.compute_for(repo) is not None
        assert len(calls) <= 2, calls                                 # status + config за фильтрами
    finally:
        gc._spawn = real_spawn
    print("no git processes outside a repo / <=2 inside ok")

    # ============================================ 10. таймаут: не падает, пометок нет
    slow = os.path.join(tmp, "slowbin")
    os.makedirs(slow)
    fake = os.path.join(slow, "git")
    with open(fake, "w") as fh:
        fh.write("#!/bin/sh\nsleep 5\n")
    os.chmod(fake, 0o755)
    old_path = os.environ.get("PATH", "")
    os.environ["PATH"] = slow + os.pathsep + old_path
    try:
        assert gc.run_git(repo, "status", "--porcelain", timeout=0.5) is None
        assert gc.compute_for(repo) is None
    finally:
        os.environ["PATH"] = old_path
    assert gc.compute_for(repo) is not None                            # после — снова работает
    print("timeout ok")

    # ============================================ 11. плагин: регистрация и команды
    import plugin_api
    api = plugin_api.PluginAPI("git", {})
    pkg.register(api)
    ids = [c.id for c in api.commands]
    assert "git" in ids and "pull" in ids and "push" in ids, ids
    assert any(c.key == "F12" for c in api.commands)
    assert api.status_providers and callable(api.status_providers[0].fn)
    print("register ok:", len(api.commands), "commands")

    print("git ok")
finally:
    shutil.rmtree(tmp, ignore_errors=True)
