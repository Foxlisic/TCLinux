"""Git: экспорт изменений веток (GIT → «Экспорт изменений веток…», F12 → Э).

Список — от точки ответвления и по снимкам, переименования, удалённые, имена с пробелами/кириллицей/
переводом строки, исполняемость, ссылки, рабочая копия, защита: чужие фильтры не выполняются,
наружу через ссылку не пишем, в сам репозиторий не выгружаем. Окно — если есть PySide6.
"""
import importlib.util
import os
import shutil
import stat
import subprocess
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
if not shutil.which("git"):
    print("git export skip (нет git)")
    sys.exit(0)
for k, v in (("GIT_AUTHOR_NAME", "T"), ("GIT_AUTHOR_EMAIL", "t@t"), ("GIT_COMMITTER_NAME", "T"),
             ("GIT_COMMITTER_EMAIL", "t@t")):
    os.environ.setdefault(k, v)


def _load_plugin(name, rel):
    folder = os.path.join(ROOT, rel)
    spec = importlib.util.spec_from_file_location(name, os.path.join(folder, "__init__.py"),
                                                  submodule_search_locations=[folder])
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


pkg = _load_plugin("tclinux_plugin_git", "plugins/git")
gc = pkg.gitcore
tmp = tempfile.mkdtemp()


def sh(*args, cwd, stdin=None):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, input=stdin).stdout


def write(where, name, data, mode=None):
    p = os.path.join(where, name)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(data if isinstance(data, bytes) else data.encode())
    if mode:
        os.chmod(p, mode)
    return p


def read(p):
    with open(p, "rb") as f:
        return f.read()


def took(items):
    return {e.path: e.letter for e in items if e.take}


try:
    os.environ["HOME"] = os.path.join(tmp, "home")
    os.makedirs(os.environ["HOME"])
    repo = os.path.join(tmp, "r")
    os.makedirs(repo)
    sh("init", "-q", cwd=repo)
    sh("checkout", "-q", "-b", "master", cwd=repo)
    write(repo, "src/a.php", "a\n")
    write(repo, "src/lib/b.php", "b\n")
    write(repo, "old.txt", "old\n" * 20)
    write(repo, "del.txt", "del\n")
    write(repo, "same.txt", "same\n")
    sh("add", ".", cwd=repo)
    sh("commit", "-qm", "init", cwd=repo)

    # 1. pure-разбор --raw -z: имена с пробелами и \n, переименование (два пути), удаление, подмодуль
    raw = (b":100644 100644 aa bb M\0src/a b.php\0"
           b":000000 100755 00 cc A\0new\nline.sh\0"
           b":100644 100644 dd ee R087\0old.txt\0src/renamed.txt\0"
           b":100644 000000 ff 00 D\0del.txt\0"
           b":000000 160000 00 11 A\0sub\0"
           b":000000 120000 00 22 A\0link\0")
    items = gc.parse_raw_diff(raw)
    by = {e.path: e for e in items}
    assert [e.path for e in items] == ["src/a b.php", "new\nline.sh", "src/renamed.txt", "del.txt", "sub", "link"], items
    assert by["new\nline.sh"].mode == "100755" and by["new\nline.sh"].take
    assert by["src/renamed.txt"].old == "old.txt" and "было: old.txt" in by["src/renamed.txt"].state
    assert not by["del.txt"].take and by["del.txt"].letter == "D"
    assert not by["sub"].take and "подмодуль" in by["sub"].why
    assert by["link"].mode == "120000" and by["link"].take

    # 2. ветка: изменения, новые (с пробелом, кириллицей), переименование, удаление, +x, ссылка, двоичный
    sh("checkout", "-q", "-b", "feature", cwd=repo)
    write(repo, "src/a.php", "a\na2\n")
    write(repo, "new dir/файл.php", "n\n")
    write(repo, "run.sh", "#!/bin/sh\necho hi\n", 0o755)
    write(repo, "bin.dat", b"\x00\x01\xff\x00")
    os.symlink("src/a.php", os.path.join(repo, "a-link"))
    sh("mv", "old.txt", "src/renamed.txt", cwd=repo)
    sh("rm", "-q", "del.txt", cwd=repo)
    sh("add", "-A", ".", cwd=repo)
    sh("commit", "-qm", "feature", cwd=repo)
    # на master потом что-то меняют: от точки ответвления это не изменение ветки
    sh("checkout", "-q", "master", cwd=repo)
    write(repo, "master_only.txt", "m\n")
    write(repo, "same.txt", "changed on master\n")
    sh("add", ".", cwd=repo)
    sh("commit", "-qm", "m", cwd=repo)
    sh("checkout", "-q", "feature", cwd=repo)

    items, what = gc.export_plan(repo, "master")
    assert "master...HEAD" in what, what
    assert took(items) == {"src/a.php": "M", "new dir/файл.php": "A", "run.sh": "A", "bin.dat": "A",
                           "a-link": "A", "src/renamed.txt": "R"}, took(items)
    assert [e.path for e in items if e.letter == "D"] == ["del.txt"]

    # снимки: правки master тоже видны (master_only — «удалён», same.txt — изменён)
    snap, what = gc.export_plan(repo, "master", since_fork=False)
    assert "master..HEAD" in what
    assert took(snap).get("same.txt") == "M" and any(e.path == "master_only.txt" and e.letter == "D" for e in snap)

    # 3. выгрузка: структура, содержимое из коммита, +x, ссылка ссылкой, двоичное — байт в байт
    write(repo, "src/a.php", "UNCOMMITTED\n")                # рабочая копия не в счёт
    out = os.path.join(tmp, "out")
    steps = []
    n = gc.export_files(repo, items, out, progress=lambda l, d, t: steps.append((d, t)))
    assert n == 6 and steps[-1] == (6, 6), (n, steps)
    assert read(os.path.join(out, "src/a.php")) == b"a\na2\n"
    assert read(os.path.join(out, "new dir/файл.php")) == b"n\n"
    assert read(os.path.join(out, "bin.dat")) == b"\x00\x01\xff\x00"
    assert read(os.path.join(out, "src/renamed.txt")) == b"old\n" * 20
    assert os.stat(os.path.join(out, "run.sh")).st_mode & stat.S_IXUSR
    assert not os.stat(os.path.join(out, "src/a.php")).st_mode & stat.S_IXUSR
    assert os.readlink(os.path.join(out, "a-link")) == "src/a.php"
    assert not os.path.exists(os.path.join(out, "del.txt"))
    assert not os.path.exists(os.path.join(out, "same.txt")) and not os.path.exists(os.path.join(out, "master_only.txt"))
    assert sorted(gc.export_existing(items, out)) == sorted(took(items))     # второй раз — всё уже есть

    # 4. рабочая копия: незакоммиченная правка уходит в выгрузку
    wt, what = gc.export_plan(repo, "master", worktree=True)
    assert "рабочая копия" in what and took(wt).get("src/a.php") == "M"
    out2 = os.path.join(tmp, "out2")
    gc.export_files(repo, wt, out2, worktree=True)
    assert read(os.path.join(out2, "src/a.php")) == b"UNCOMMITTED\n"
    assert os.readlink(os.path.join(out2, "a-link")) == "src/a.php"
    sh("checkout", "--", "src/a.php", cwd=repo)

    # 5. куда нельзя: сам репозиторий, .git, файл, относительный путь
    assert gc.export_target_error(repo, repo)
    assert gc.export_target_error(repo, os.path.join(repo, ".git", "x"))
    assert gc.export_target_error(repo, os.path.join(repo, "run.sh"))
    assert gc.export_target_error(repo, "rel/path")
    assert gc.export_target_error(repo, os.path.join(repo, "build")) == ""   # подпапка — можно
    assert gc.export_target_error(repo, out) == ""

    # 6. ошибки: нет ветки; ветка без общего предка
    for bad in ("nope", "--exec=touch PWN"):
        try:
            gc.export_plan(repo, bad)
            raise AssertionError("ждали ValueError")
        except ValueError as e:
            assert "Нет такой ветки" in str(e), e
    assert not os.path.exists(os.path.join(repo, "PWN"))
    sh("checkout", "-q", "--orphan", "lonely", cwd=repo)
    sh("rm", "-rfq", ".", cwd=repo)
    write(repo, "x.txt", "x\n")
    sh("add", ".", cwd=repo)
    sh("commit", "-qm", "lonely", cwd=repo)
    try:
        gc.export_plan(repo, "master")
        raise AssertionError("ждали ValueError")
    except ValueError as e:
        assert "общего предка" in str(e), e
    assert took(gc.export_plan(repo, "master", since_fork=False)[0]) == {"x.txt": "A"}
    sh("checkout", "-q", "-f", "feature", cwd=repo)

    # 7. наружу через ссылку в папке выгрузки не пишем; старая ссылка на месте файла — заменяется
    out3 = os.path.join(tmp, "out3")
    outside = os.path.join(tmp, "outside")
    os.makedirs(out3)
    os.makedirs(outside)
    os.symlink(outside, os.path.join(out3, "new dir"))
    try:
        gc.export_files(repo, [e for e in items if e.path == "new dir/файл.php"], out3)
        raise AssertionError("ждали ValueError")
    except ValueError as e:
        assert "ссылка наружу" in str(e), e
    assert os.listdir(outside) == []
    victim = write(tmp, "victim.txt", "keep\n")
    os.makedirs(os.path.join(out3, "src"))
    os.symlink(victim, os.path.join(out3, "src", "a.php"))
    gc.export_files(repo, [e for e in items if e.path == "src/a.php"], out3)
    assert read(victim) == b"keep\n" and not os.path.islink(os.path.join(out3, "src", "a.php"))
    try:
        gc._dest(out3, "../x")
        raise AssertionError("ждали ValueError")
    except ValueError:
        pass

    # 8. безопасность: фильтр из чужого .git/config при выгрузке не выполняется
    pwn = os.path.join(tmp, "PWN_FILTER")
    sh("config", "filter.evil.smudge", f"touch {pwn}; cat", cwd=repo)
    sh("config", "filter.evil.clean", "cat", cwd=repo)
    write(repo, ".gitattributes", "*.php filter=evil\n")
    sh("add", ".gitattributes", cwd=repo)
    sh("commit", "-qm", "attrs", cwd=repo)
    plan, _ = gc.export_plan(repo, "master")
    gc.export_files(repo, plan, os.path.join(tmp, "out4"))
    assert not os.path.exists(pwn), "smudge-фильтр из .git/config выполнился"
    assert read(os.path.join(tmp, "out4", "src/a.php")) == b"a\na2\n"

    # 9. по умолчанию — прошлый выбор, иначе main/master
    assert gc.default_base(["feature", "master", "origin/master"], "feature") == "master"
    assert gc.default_base(["feature", "master", "dev"], "feature", "dev") == "dev"
    assert gc.default_base(["feature", "origin/main"], "feature", "gone") == "origin/main"
    assert gc.default_base(["feature"], "feature") == ""
    local, remote = gc.branch_refs(repo)
    assert "master" in local and "feature" in local, local

    # 10. команда есть в F12 под своей буквой, буквы не повторяются
    titles = [t for _, t, _ in pkg._COMMANDS]
    assert "&Экспорт изменений веток…" in titles
    letters = [pkg._plain(t)[pkg._mnemonic_pos(t)].lower() for t in titles]
    assert len(letters) == len(set(letters)), letters

    # 11. окно (если есть Qt): список, кнопка, смена ветки
    try:
        from PySide6.QtWidgets import QApplication
    except ImportError:
        print("git export: окно пропущено (нет PySide6)")
    else:
        app = QApplication.instance() or QApplication([])

        class Ctx:
            window = None

            def color(self, name):
                return "#808080"
        from tclinux_plugin_git.export_dialog import ExportDialog
        dlg = ExportDialog(Ctx(), repo, "feature", ["master", "lonely"], "master", "")
        assert dlg.tree.topLevelItemCount() >= 7 and not dlg.ok.isEnabled()      # папки нет — нельзя
        dlg.dir_le.setText(os.path.join(tmp, "out5"))
        assert dlg.ok.isEnabled()
        dlg.dir_le.setText(repo)
        assert not dlg.ok.isEnabled() and "репозиторий" in dlg.ok.toolTip()
        dlg.base_cb.setCurrentText("nope")
        assert dlg.tree.topLevelItemCount() == 0 and "Нет такой ветки" in dlg.note.text()
        dlg.base_cb.setCurrentText("master")
        dlg.dir_le.setText(os.path.join(tmp, "out5"))
        dlg._accept()
        assert dlg.result() and dlg.base == "master" and dlg.target.endswith("out5") and dlg.since_fork
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print("git export ok")
