"""Синхронизация каталогов: состояния (=, новее, ≠, только слева/справа, конфликт), исключения и маски,
по содержимому, направления и «зеркало»; выполнение (даты сохраняются — после синхронизации всё «=»,
удаление только отмеченного и после успешных копий); локально ↔ «сервер»; окно."""
import os, shutil, sys, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

import fileops
import syncdirs as sd
from vfs import LOCAL, LocalFS, REGISTRY

tmp = tempfile.mkdtemp()
T0 = time.time() - 10000


def put(root, rel, data, t):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(data)
    os.utime(p, (t, t))


def state_map(rows):
    return {r.rel: (r.state, r.action) for r in rows}


def remover(fs, paths, ui):
    return fileops.Remover(ui, fs).run(paths)


class Remote(LocalFS):                       # «сервер»: другая ФС, даты — целые секунды
    local, scheme, alias, prefix = False, "sftp", "fake", "sftp://fake"

    def uri(self, path):
        return self.prefix + path

    def listdir(self, path):
        out = super().listdir(path)
        for e in out:
            e.mtime = int(e.mtime)
        return out


try:
    L, R = os.path.join(tmp, "L"), os.path.join(tmp, "R")
    put(L, "same.txt", "aaa", T0)
    put(R, "same.txt", "aaa", T0 + 1.5)                    # в пределах допуска
    put(L, "lnew.txt", "new", T0 + 100)
    put(R, "lnew.txt", "old", T0)
    put(L, "rnew.txt", "old", T0)
    put(R, "rnew.txt", "newer", T0 + 100)
    put(L, "differ.txt", "abc", T0)
    put(R, "differ.txt", "abcd", T0)
    put(L, "only_l.txt", "l", T0)
    put(R, "only_r.txt", "r", T0)
    put(L, "newdir/a.php", "<?php", T0)
    put(L, "newdir/node_modules/x.js", "x", T0)
    put(R, "olddir/z.txt", "z", T0)
    put(L, "clash", "file", T0)
    os.makedirs(os.path.join(R, "clash"))
    put(L, ".git/HEAD", "ref", T0)
    put(R, "sub/deep.txt", "d", T0)
    put(L, "sub/deep.txt", "d", T0)
    put(L, "sub/notes.log", "log", T0)

    rows = sd.compare(LOCAL, L, LOCAL, R, sd.Options())
    m = state_map(rows)
    assert m == {
        "clash": (sd.CONFLICT, ""), "differ.txt": (sd.DIFFER, ""), "lnew.txt": (sd.LEFT_NEWER, ">"),
        "newdir": (sd.LEFT_ONLY, ">"), "newdir/a.php": (sd.LEFT_ONLY, ">"), "olddir": (sd.RIGHT_ONLY, "<"),
        "olddir/z.txt": (sd.RIGHT_ONLY, "<"), "only_l.txt": (sd.LEFT_ONLY, ">"), "only_r.txt": (sd.RIGHT_ONLY, "<"),
        "rnew.txt": (sd.RIGHT_NEWER, "<"), "same.txt": (sd.EQUAL, ""), "sub/deep.txt": (sd.EQUAL, ""),
        "sub/notes.log": (sd.LEFT_ONLY, ">")}, m
    # маски файлов; исключения — свои
    m = state_map(sd.compare(LOCAL, L, LOCAL, R, sd.Options(exclude="*.log;.git;node_modules;newdir", include="*.txt")))
    assert "sub/notes.log" not in m and "newdir/a.php" not in m and "clash" in m and "lnew.txt" in m
    # без подкаталогов
    m = state_map(sd.compare(LOCAL, L, LOCAL, R, sd.Options(subdirs=False)))
    assert "sub/deep.txt" not in m and "newdir" not in m
    # только направо; зеркало — удалить лишнее справа
    m = state_map(sd.compare(LOCAL, L, LOCAL, R, sd.Options(direction="right")))
    assert m["rnew.txt"] == (sd.RIGHT_NEWER, "") and m["only_r.txt"] == (sd.RIGHT_ONLY, "") and m["lnew.txt"][1] == ">"
    m = state_map(sd.compare(LOCAL, L, LOCAL, R, sd.Options(direction="right", mirror=True)))
    assert m["only_r.txt"][1] == sd.DELETE_RIGHT and m["olddir"][1] == sd.DELETE_RIGHT
    m = state_map(sd.compare(LOCAL, L, LOCAL, R, sd.Options(direction="left", mirror=True)))
    assert m["only_l.txt"][1] == sd.DELETE_LEFT and m["rnew.txt"][1] == "<" and m["lnew.txt"][1] == ""
    # без даты / по содержимому
    put(R, "same2.txt", "zzz", T0 + 500)
    put(L, "same2.txt", "zzz", T0)
    m = state_map(sd.compare(LOCAL, L, LOCAL, R, sd.Options()))
    assert m["same2.txt"] == (sd.RIGHT_NEWER, "<")
    m = state_map(sd.compare(LOCAL, L, LOCAL, R, sd.Options(by_content=True)))
    assert m["same2.txt"] == (sd.EQUAL, "") and m["lnew.txt"] == (sd.LEFT_NEWER, ">")
    m = state_map(sd.compare(LOCAL, L, LOCAL, R, sd.Options(ignore_date=True)))
    assert m["same2.txt"][0] == sd.EQUAL and m["differ.txt"][0] == sd.DIFFER
    assert sd.allowed(sd.Row("x", None, object(), sd.RIGHT_ONLY), sd.TO_RIGHT) is False
    print("sync compare ok")

    # ---------- выполнение: в обе стороны, потом всё «=» ----------
    rows = sd.compare(LOCAL, L, LOCAL, R, sd.Options())
    errs = sd.run(rows, LOCAL, L, LOCAL, R, fileops.NullUI(), fileops.Transfer, remover)
    assert not errs, errs
    m = state_map(sd.compare(LOCAL, L, LOCAL, R, sd.Options()))
    left_over = {k: v for k, v in m.items() if v[0] != sd.EQUAL}
    assert left_over == {"clash": (sd.CONFLICT, ""), "differ.txt": (sd.DIFFER, "")}, left_over
    assert open(os.path.join(R, "lnew.txt")).read() == "new" and open(os.path.join(L, "rnew.txt")).read() == "newer"
    assert os.path.exists(os.path.join(R, "newdir", "a.php")) and not os.path.exists(os.path.join(R, "newdir",
                                                                                                    "node_modules"))
    assert os.path.exists(os.path.join(L, "olddir", "z.txt"))
    assert abs(os.path.getmtime(os.path.join(R, "lnew.txt")) - (T0 + 100)) < 1        # дата сохранилась
    assert not os.path.exists(os.path.join(R, ".git"))
    # зеркало направо: лишнее справа — удаляется (папка — целиком, одной операцией)
    put(R, "junk/a/b.txt", "j", T0)
    put(R, "junk.txt", "j", T0)
    rows = sd.compare(LOCAL, L, LOCAL, R, sd.Options(direction="right", mirror=True))
    dels = [r.rel for r in rows if r.action == sd.DELETE_RIGHT]
    assert set(dels) >= {"junk", "junk/a", "junk/a/b.txt", "junk.txt"}, dels
    errs = sd.run(rows, LOCAL, L, LOCAL, R, fileops.NullUI(), fileops.Transfer, remover)
    assert not errs and not os.path.exists(os.path.join(R, "junk")) and not os.path.exists(os.path.join(R, "junk.txt"))
    # ошибка копирования — удаление не выполняется
    put(R, "keepme.txt", "k", T0)
    put(L, "boom.txt", "b", T0 + 999)
    rows = sd.compare(LOCAL, L, LOCAL, R, sd.Options(direction="right", mirror=True))

    class BadTransfer(fileops.Transfer):
        def run(self, pairs):
            return ["диск полон"]
    errs = sd.run(rows, LOCAL, L, LOCAL, R, fileops.NullUI(), BadTransfer, remover)
    assert "диск полон" in errs and any("Удаление не выполнялось" in e for e in errs)
    assert os.path.exists(os.path.join(R, "keepme.txt"))
    os.remove(os.path.join(R, "keepme.txt"))

    # ---------- локально ↔ «сервер» (даты — секунды) ----------
    rfs = Remote()
    REGISTRY.add(rfs.prefix, rfs)
    S = os.path.join(tmp, "S")
    os.makedirs(S)
    rows = sd.compare(LOCAL, L, rfs, S, sd.Options(direction="right"))
    errs = sd.run(rows, LOCAL, L, rfs, S, fileops.NullUI(), fileops.Transfer, remover)
    assert not errs, errs
    m = state_map(sd.compare(LOCAL, L, rfs, S, sd.Options()))
    assert all(v[0] in (sd.EQUAL,) for k, v in m.items() if k not in ("clash", "differ.txt")), m
    print("sync run ok")

    # ---------- окно ----------
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QApplication, QDialog, QMessageBox
    except ImportError:
        print("sync window skip")
        sys.exit(0)
    app = QApplication.instance() or QApplication([])
    os.environ["HOME"] = os.path.join(tmp, "home")
    os.makedirs(os.environ["HOME"])
    import plugins, tclinux, theme, sync_dialog, bg
    from settings import Settings
    theme.apply(app, "dark")
    plugins.USER_DIR = os.path.join(tmp, "nouser")
    st = Settings(os.path.join(tmp, "s.json"))
    put(L, "win.txt", "w", T0 + 2000)
    w = tclinux.MainWindow(L, R, st)
    asked = []
    QMessageBox.question = staticmethod(lambda *a, **k: (asked.append(a[2]), QMessageBox.Yes)[1])
    seen = {}

    def fake(dlg):
        assert dlg.left.text() == L and dlg.right.text() == R
        dlg.exclude.setText(sd.DEFAULT_EXCLUDE + ";*.log")
        dlg.compare()
        seen["rows"] = [dlg.tree.topLevelItem(i).text(0) for i in range(dlg.tree.topLevelItemCount())]
        seen["note"] = dlg.note.text()
        # «=» по умолчанию скрыты; включить — видно
        dlg.filters["equal"].setChecked(True)
        seen["with_equal"] = dlg.tree.topLevelItemCount()
        dlg.filters["equal"].setChecked(False)
        # стрелка влево на win.txt — не копировать направо (справа его нет — нельзя), пробел — ничего
        it = [dlg.tree.topLevelItem(i) for i in range(dlg.tree.topLevelItemCount())
              if dlg.tree.topLevelItem(i).text(0) == "win.txt"][0]
        dlg.tree.setCurrentItem(it)
        it.setSelected(True)
        QTest.keyClick(dlg.tree, Qt.Key_Left)
        seen["left_refused"] = it.data(0, sync_dialog.ROW).action == sd.TO_RIGHT
        QTest.keyClick(dlg.tree, Qt.Key_Space)
        seen["none"] = it.data(0, sync_dialog.ROW).action
        QTest.keyClick(dlg.tree, Qt.Key_Right)
        dlg.synchronize()
        seen["after"] = [dlg.tree.topLevelItem(i).text(0) for i in range(dlg.tree.topLevelItemCount())]
        return QDialog.Accepted
    sync_dialog.SyncDialog.exec = fake
    w.op_sync()
    assert seen["rows"] == ["boom.txt", "clash", "differ.txt", "win.txt"], seen["rows"]
    assert "→ направо: 2" in seen["note"] and "не решено (≠, ⚠): 2" in seen["note"], seen["note"]
    assert seen["with_equal"] > 3 and seen["left_refused"] and seen["none"] == ""
    assert asked and "Скопировать направо: 2" in asked[-1]
    assert seen["after"] == ["clash", "differ.txt"] and os.path.exists(os.path.join(R, "win.txt"))
    assert st["sync"]["exclude"].endswith(";*.log")
    REGISTRY.remove(rfs)
    print("sync window ok")
finally:
    shutil.rmtree(tmp, ignore_errors=True)
