"""Свёрнутые файлы: .tclinux.conf, псевдопапка в панели, операции с группой и внутри неё."""
import json, os, shutil, sys, tempfile
from datetime import date
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import folds
from vfs import LOCAL

# ---------- без Qt ----------
G = [("a", ["x", "y"]), ("b", ["z"])]
assert folds.add(G, "b", ["x", "x", "..", "p/q", folds.CONF]) == [("a", ["y"]), ("b", ["z", "x"])]
assert folds.add(G, "c", ["z"])[0] == ("c", ["z"])
assert folds.rename_items(G, {"x": "z"}) == [("a", ["z", "y"]), ("b", [])]
assert folds.rename_items(G, {"x": "y", "y": "x"}) == [("a", ["y", "x"]), ("b", ["z"])]
D = date(2027, 1, 1)
assert folds.default_name([], D) == "Свернуто-2027-01-01"
assert folds.default_name([("Свернуто-2027-01-01", [])], D) == "Свернуто-2027-01-01 (2)"
evil = {"folded": [{"name": "ok", "items": ["../x", "/etc", "..", "", 5, "a\0b", "good", "good"]},
                   {"name": "a/b", "items": ["q"]}, {"name": "ok", "items": ["dup"]}, 7, {"name": "n"}]}
assert folds.parse(json.dumps(evil).encode())[1] == [("ok", ["good"])]
for bad in (b"{", b"[]", b'{"folded": 1}', b"\xff\xfe"):
    try:
        folds.parse(bad)
        raise SystemExit(f"не отвергнуто: {bad}")
    except folds.Broken:
        pass

try:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QMessageBox
except ImportError:
    print("folds ok (окно — skip, нет PySide6)")
    sys.exit(0)

app = QApplication.instance() or QApplication([])
tmp = tempfile.mkdtemp()
try:
    os.environ["HOME"] = os.path.join(tmp, "home")
    os.makedirs(os.environ["HOME"])
    d, e = os.path.join(tmp, "d"), os.path.join(tmp, "e")
    for n in ("Desktop", "Music", "work"):
        os.makedirs(os.path.join(d, n))
    os.makedirs(e)
    for n in ("a.txt", "b.txt", "c.txt", "other.txt"):
        open(os.path.join(d, n), "w").write(n.encode("utf-8", "replace").decode())
    conf = os.path.join(d, folds.CONF)

    import fileops, plugins, tclinux, theme
    from settings import Settings
    theme.apply(app, "light")
    plugins.USER_DIR = os.path.join(tmp, "nouser")
    fileops.trash_available = lambda: False
    asked, warned = [], []
    answer = [QMessageBox.Yes]
    QMessageBox.question = staticmethod(lambda _p, t, q, *a: (asked.append(q), answer[0])[1])
    QMessageBox.exec = lambda self: (asked.append(self.text()), answer[0])[1]
    QMessageBox.warning = staticmethod(lambda _p, t, q, *a: warned.append(q))
    w = tclinux.MainWindow(d, e, Settings(os.path.join(tmp, "s.json")))
    w.resize(1100, 500)
    w.show()
    w.activateWindow()
    QTest.qWaitForWindowActive(w)
    p, o = w.lside.current(), w.rside.current()
    w.set_active(p)

    def rows(x=None):
        x = x or p
        return [x.tree.topLevelItem(i).text(0) for i in range(x.tree.topLevelItemCount())]

    def item(name, x=None):
        x = x or p
        return next(i for i in x._items() if os.path.basename(i.data(0, tclinux.ROLE_PATH)).lstrip("\0") == name)

    def click(name, mod=Qt.ControlModifier):
        QTest.mouseClick(p.tree.viewport(), Qt.LeftButton, mod, p.tree.visualItemRect(item(name)).center())

    def menu(name, *path):
        m = w.build_context_menu(p, item(name))
        for t in path:
            a = next(a for a in m.actions() if a.text().replace("&", "").split("\t")[0] == t)
            m = a.menu() or a
        m.trigger()

    def marked():
        return sorted(os.path.basename(x) for x in p.marked)

    def stored():
        return {g["name"]: g["items"] for g in json.load(open(conf, encoding="utf8", errors="surrogateescape"))["folded"]}

    def at(name):
        p.tree.setCurrentItem(item(name))
        p.tree.setFocus()

    # мышь
    click("Desktop"); click("Music"); click("a.txt")
    assert marked() == ["Desktop", "Music", "a.txt"]
    click("a.txt")
    assert marked() == ["Desktop", "Music"]
    click("c.txt", Qt.ShiftModifier)
    assert marked() == ["Desktop", "Music", "a.txt", "b.txt", "c.txt"], marked()
    click("b.txt"); click("c.txt")

    # свернуть
    menu("Desktop", "Свернуть файлы")
    N = folds.default_name([])
    assert rows()[:3] == ["[..]", f"[{N}]", "[work]"], rows()
    assert not any("Desktop" in r or "Music" in r or r.startswith("a") for r in rows()[2:])
    assert p.current_fold() == N and not p.marked
    assert item(N).background(0).color().name().upper() == theme.LIGHT["FOLD_BG"]
    assert sorted(stored()[N]) == ["Desktop", "Music", "a.txt"]
    for col in range(5):                                # сортировка — группа всегда под [..]
        for order in (Qt.AscendingOrder, Qt.DescendingOrder):
            p.tree.sortItems(col, order)
            assert rows()[:2] == ["[..]", f"[{N}]"], (col, order, rows())
    p.tree.sortItems(0, Qt.AscendingOrder)
    at(N)
    assert p.current_path() is None

    # войти и выйти
    QTest.keyClick(p.tree, Qt.Key_Return)
    assert p.fold == N and p.path == d and rows()[1:3] == ["[Desktop]", "[Music]"] and len(rows()) == 4
    assert N in p.header.text()
    at("Music")
    QTest.keyClick(p.tree, Qt.Key_Return)
    assert p.path.endswith("Music") and not p.fold
    p.go_up()
    assert p.fold == N and p.current_path().endswith("Music")          # вернулись в группу
    p.reload()
    assert p.fold == N
    # созданное и переименованное внутри — в той же группе
    w.ask_text = lambda *a: "new"
    w.op_mkdir()
    assert p.fold == N and "new" in stored()[N] and p.current_path().endswith("new")
    at("a.txt")
    w.ask_text = lambda *a: "aa.txt"
    w.op_rename()
    assert p.fold == N and "aa.txt" in stored()[N] and "a.txt" not in stored()[N]
    # F8 внутри — настоящее удаление, и из группы тоже
    at("new")
    w.op_delete()
    assert not os.path.exists(os.path.join(d, "new")) and "new" not in stored()[N]
    # вернуть в общий список
    menu("aa.txt", "Вернуть в общий список")
    assert p.fold == N and "aa.txt" not in stored()[N]
    p.go_up()
    assert not p.fold and p.current_fold() == N and any(r.startswith("aa") for r in rows())

    # вторая группа, перенос между ними
    at("other.txt")
    menu("other.txt", "Свернуть файлы")
    assert p.current_fold() == N + " (2)" and len(stored()) == 2
    at("b.txt")
    menu("b.txt", "Добавить к свёрнутым", N)
    assert "b.txt" in stored()[N]
    # переименовать группу
    at(N)
    w.ask_text = lambda *a: N + " (2)"
    w.op_rename()
    assert warned and N in stored()
    w.ask_text = lambda *a: "Система"
    w.op_rename()
    assert p.current_fold() == "Система" and sorted(stored()["Система"]) == ["Desktop", "Music", "b.txt"]
    # группа во вкладке, вкладка запоминается
    w.op_open_in_tab()
    q = w.active
    assert q is not p and q.fold == "Система" and w.lside.state()[0][1]["fold"] == "Система"
    assert w.lside.bar.tabText(1) == "Система"
    w.lside.close_tab(1)
    w.set_active(p)

    # F5 на группе — её файлы
    at("Система")
    w.op_transfer(False, e + "/")
    assert sorted(os.listdir(e)) == ["Desktop", "Music", "b.txt"]
    # «Выделить всё» и маска
    p.mark_mask("*", True)
    assert not any("\0" in x for x in p.marked)
    p.mark_all(False)

    # F8 на группе: отказ, затем развернуть — файлы целы
    at("Система")
    answer[0] = QMessageBox.No
    w.op_delete()
    assert "Система" in stored()
    answer[0] = QMessageBox.Yes
    asked.clear()
    w.op_delete()
    assert len(asked) == 1 and "останутся" in asked[0]
    assert "Система" not in stored() and all(os.path.exists(os.path.join(d, n)) for n in ("Desktop", "Music", "b.txt"))
    assert "[Desktop]" in rows()
    # последняя группа развёрнута — файла нет
    at(N + " (2)")
    w.op_delete()
    assert not os.path.exists(conf) and os.path.exists(os.path.join(d, "other.txt"))

    # группа и обычный файл вместе: группа разворачивается, удаляется только файл
    at("b.txt"); w.op_fold()
    g = p.current_fold()
    click(g); click("c.txt")
    w.op_delete()
    assert os.path.exists(os.path.join(d, "b.txt")) and not os.path.exists(os.path.join(d, "c.txt"))
    assert not os.path.exists(conf)

    # F6 группы в соседнюю панель: группа исчезает вместе с файлами
    at("aa.txt"); w.op_fold()
    w.op_transfer(True, e + "/")
    assert os.path.exists(os.path.join(e, "aa.txt")) and not p.folds and not os.path.exists(conf)
    # F5 в открытую группу соседней панели — файл в ней виден
    w.set_active(o); o.reload()
    o.tree.setCurrentItem(item("b.txt", o)); w.op_fold()
    o.load(e, fold=o.current_fold())
    w.set_active(p); at("other.txt")
    w.op_transfer(False, e + "/")
    assert o.fold and len(rows(o)) == 3, rows(o)

    # испорченный файл: каталог виден, файл не тронут
    open(conf, "w").write("{не json")
    p.reload()
    at("b.txt"); warned.clear(); w.op_fold()
    assert warned and open(conf).read() == "{не json" and any(r.startswith("b") for r in rows())
    # чужие поля сохраняются
    json.dump({"version": 1, "my": 5}, open(conf, "w"))
    p.reload(); at("b.txt"); w.op_fold()
    w.op_delete()
    assert json.load(open(conf))["my"] == 5
    os.remove(conf)
    # нет прав на запись
    if os.getuid():
        os.chmod(d, 0o555); p.reload(); at("b.txt"); warned.clear(); w.op_fold(); os.chmod(d, 0o755)
        assert warned
    # канал вместо файла — не виснем
    os.mkfifo(conf); p.reload(); os.remove(conf)

    # «сервер»
    class Srv(type(LOCAL)):
        local, scheme = False, "sftp"
        def uri(self, path): return "sftp://x" + path
    srv = Srv()
    p.load(d, fs=srv); at("b.txt"); w.op_fold()
    assert p.current_fold() and os.path.exists(conf)
    p.load(d, fold=p.current_fold())
    assert len(rows()) == 2
    p.load(d, fs=LOCAL, fold="")
    app.clipboard().clear()
    w.close()
finally:
    shutil.rmtree(tmp, ignore_errors=True)
print("folds ok")
