"""Списки файлов: поиск → «В панель» / «Сохранить список» (.list.csv), открыть список как каталог
(Enter, правая кнопка), только чтение, F5 наружу, Enter — к самому файлу; Ctrl+F7 — поиск."""
import csv, io, os, shutil, stat, sys, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

import listfs
from search import Hit
from vfs import LOCAL

tmp = tempfile.mkdtemp()
try:
    def put(rel, data="x", mode=None):
        p = os.path.join(tmp, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(data)
        if mode is not None:
            os.chmod(p, mode)
        return p

    a = put("proj/src/App.php", "<?php // привет", 0o640)
    b = put("proj/lib/util.js", "привет js")
    c = put("proj/src/gone.txt", "удалим")
    d = os.path.join(tmp, "proj", "lib")

    # ---------- запись и чтение CSV ----------
    hits = []
    for p in (a, b, c, d):
        e = LOCAL.stat(p)
        hits.append(Hit(path=p, is_dir=os.path.isdir(p), size=e.size, mtime=e.mtime, mode=e.mode,
                        line=1 if p == a else 0, snippet="<?php // привет" if p == a else ""))
    out = os.path.join(tmp, "found.list.csv")
    listfs.write_list(out, LOCAL, hits)
    assert not os.path.exists(out + ".tmp")
    rows = list(csv.DictReader(io.open(out, encoding="utf-8", newline="")))
    assert [r["path"] for r in rows] == [a, b, c, d]
    assert rows[0]["permissions"] == "-rw-r-----" and rows[0]["type"] == "file"
    assert rows[0]["line"] == "1" and rows[0]["match"] == "<?php // привет"
    assert rows[3]["type"] == "dir" and rows[3]["size"] == "" and rows[3]["permissions"].startswith("d")
    assert listfs.is_list_file("x.LIST.csv") and not listfs.is_list_file(".list.csv")
    assert not listfs.is_list_file("x.csv")

    text = open(out, encoding="utf-8").read()
    paths, skipped = listfs.read_list(text + "sftp://h/etc/passwd,file\nrel/path,file\nfile://%s,file\n%s,file\n"
                                      % (a, a))
    assert paths == [a, b, c, d] and skipped == 2, (paths, skipped)    # повтор и file:// — один раз
    try:
        listfs.read_list("name,size\nx,1\n"); assert 0
    except ValueError as e:
        assert "path" in str(e)
    assert listfs.read_list("") == ([], 0)
    # поле с переводом строки внутри (кавычки CSV) — не ломает разбор
    assert listfs.read_list('path,match\n%s,"a\nb"\n' % a) == ([a], 0)

    # ---------- ListFS ----------
    os.remove(c)
    lfs = listfs.ListFS([a, b, c, d], LOCAL, out, "found.list.csv")
    assert lfs.count == 3 and lfs.missing == 1 and "нет на диске: 1" in lfs.skipped_text()
    assert lfs.readonly and lfs.base == os.path.join(tmp, "proj")
    names = sorted(e.name for e in lfs.listdir("/"))
    assert names == ["lib", "lib/util.js", "src/App.php"], names
    assert {e.path for e in lfs.listdir("/")} == {a, b, d}
    assert [e.name for e in lfs.listdir(d)] == ["util.js"]             # внутри — настоящий каталог
    with lfs.open_read(a) as f:
        assert f.read().decode() == "<?php // привет"
    assert lfs.prefix == "list:" + out + "#"
    assert listfs.ListFS([a], LOCAL, "/x", "t", key="Результаты 1").prefix == "list:Результаты 1#"
    assert listfs._common_dir([a]) == os.path.dirname(a)
    print("lists core ok")

    # ---------- в окне ----------
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QApplication, QDialog, QMessageBox
    except ImportError:
        print("lists: окно пропущено (нет PySide6)")
        sys.exit(0)
    app = QApplication.instance() or QApplication([])
    home = os.path.join(tmp, "home")
    os.makedirs(home)
    os.environ["HOME"] = home
    import plugins, search_dialog, tclinux, theme
    from settings import Settings
    from vfs import REGISTRY
    from tclinux import scheme
    from PySide6.QtGui import QAction, QShortcut
    theme.apply(app, "light")
    plugins.USER_DIR = os.path.join(tmp, "nouser")
    warned = []
    QMessageBox.warning = staticmethod(lambda *a, **k: warned.append(a[2] if len(a) > 2 else a))
    st = Settings(os.path.join(tmp, "s.json"))
    right = os.path.join(tmp, "right")
    os.makedirs(right)
    w = tclinux.MainWindow(tmp, right, st)
    w.bg = lambda title, fn, **kw: fn(type("UI", (), {"begin": lambda *a: 0, "progress": lambda *a: 0,
                                                       "end": lambda *a: 0, "ask_overwrite": lambda *a: "overwrite",
                                                       "cancel": __import__("threading").Event()})())
    L, R = w.lside.current(), w.rside.current()
    w.set_active(L)

    # Ctrl+F7 — тоже поиск (Alt+F7 часто занят рабочим столом)
    keys = {x.key().toString() for x in w.findChildren(QShortcut)}
    acts = {x.shortcut().toString() for x in w.findChildren(QAction)}
    assert "Ctrl+F7" in keys | acts and "Alt+F7" in keys | acts, (keys, acts)

    w.op_search()
    sw = w.search_window
    sw.where.setText(os.path.join(tmp, "proj"))
    sw.masks.setCurrentText("*")
    sw.text.setCurrentText("привет")
    sw.export()                                                         # до поиска — сохранять нечего
    assert "нечего" in sw.status.text()
    sw.start()
    end = time.time() + 10
    while sw.running() or sw.timer.isActive():
        app.processEvents(); QTest.qWait(20)
        assert time.time() < end
    assert sorted(h.path for h in sw.hits) == [b, a] or sorted(h.path for h in sw.hits) == sorted([a, b])
    assert all(h.mode for h in sw.hits)

    # «В панель»
    sw.to_panel()
    assert scheme(L.fs) == "list" and L.path == "/"
    rows = [L.tree.topLevelItem(i).text(0) for i in range(L.tree.topLevelItemCount())]
    assert "src/App" in rows and "lib/util" in rows, rows
    assert "Список «Результаты поиска»" in w.statusBar().currentMessage()
    # удалить / переместить / создать — нельзя (только чтение, как архив)
    L.tree.setCurrentItem([L.tree.topLevelItem(i) for i in range(L.tree.topLevelItemCount())
                      if L.tree.topLevelItem(i).text(0) == "src/App"][0])
    assert L.current_path() == a
    w.op_delete(); w.op_transfer(move=True, target=right); w.op_mkdir()
    assert os.path.exists(a) and not os.path.exists(os.path.join(right, "App.php"))
    # F5 — копия наружу, под своим именем
    w.op_transfer(move=False, target=right + "/")
    assert open(os.path.join(right, "App.php")).read() == "<?php // привет"
    # Ctrl+X из списка — только копия (файлы не наши)
    w.clip_put(L, cut=True)
    assert w.file_clip["fs"] is LOCAL and w.file_clip["cut"] is False
    R.load(right, select="App.php"); w.clip_put(R, cut=True)
    assert w.file_clip["cut"] is True                                   # в обычной панели вырезать можно
    w.file_clip = None
    app.clipboard().clear()
    # Enter — к самому файлу
    L.tree.setCurrentItem([L.tree.topLevelItem(i) for i in range(L.tree.topLevelItemCount())
                      if L.tree.topLevelItem(i).text(0) == "src/App"][0])
    L.enter()
    assert L.fs is LOCAL and L.path == os.path.dirname(a) and L.current_path() == a

    # «Сохранить список…»: имя, папка (запоминается), экспорт
    picked = []

    def fake_exec(dlg):
        picked.append((dlg.folder.text(), dlg.name.text()))
        assert dlg.name.text().endswith(".list.csv") and dlg.folder.text() == (st["search"].get("list_dir") or home)
        dlg.folder.setText(save_dir)
        dlg.name.setText("мой")                                         # расширение допишется само
        dlg._accept()
        return dlg.result()
    save_dir = os.path.join(tmp, "lists")
    os.makedirs(save_dir)
    search_dialog.ExportDialog.exec = fake_exec
    sw.export()
    saved = os.path.join(save_dir, "мой.list.csv")
    assert os.path.isfile(saved), os.listdir(save_dir)
    assert Settings(os.path.join(tmp, "s.json"))["search"]["list_dir"] == save_dir
    assert picked[0][0] == home
    # второй раз — папка уже та; файл есть — спросим, «нет» — не трогаем
    mtime = os.path.getmtime(saved)
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.No)
    sw.export()
    assert picked[1][0] == save_dir and os.path.getmtime(saved) == mtime
    # нет такой папки — диалог не закрывается
    dlg = search_dialog.ExportDialog(sw, "/нет/такой", "x.list.csv")
    dlg._accept()
    assert dlg.result() != QDialog.Accepted and "папки" in dlg.err.text()
    dlg.folder.setText(save_dir); dlg.name.setText("a/b")
    dlg._accept()
    assert dlg.result() != QDialog.Accepted
    sw.close()

    # ---------- открыть .list.csv: Enter и правая кнопка ----------
    L.load(save_dir, select="мой.list.csv")
    assert L.current_path() == saved
    L.enter()
    assert scheme(L.fs) == "list" and L.path == "/"
    lfs = L.fs
    assert lfs.prefix == "list:" + saved + "#" and lfs.count == 2
    # «..» в корне списка — туда, где лежит файл списка
    L.go_up()
    assert L.fs is LOCAL and L.path == save_dir, (L.fs, L.path)
    app.processEvents()
    w.gc_archives()
    assert lfs.closed and REGISTRY.find(lfs.prefix) is not lfs          # закрыт, когда никто не смотрит

    L.load(save_dir, select="мой.list.csv")
    menu = w.build_context_menu(L, L.tree.currentItem())
    texts = [x.text() for x in menu.actions()]
    assert any("Открыть &список" in t for t in texts), texts
    [x for x in menu.actions() if "Открыть &список" in x.text()][0].trigger()
    assert scheme(L.fs) == "list"
    menu.deleteLater()
    L.tree.setCurrentItem([L.tree.topLevelItem(i) for i in range(L.tree.topLevelItemCount())
                           if L.tree.topLevelItem(i).text(0) == "src/App"][0])
    menu = w.build_context_menu(L, L.tree.currentItem())
    assert any("Перейти к &файлу" in x.text() for x in menu.actions())
    menu.deleteLater()

    # испорченный список — сообщение, панель на месте
    bad = os.path.join(save_dir, "bad.list.csv")
    open(bad, "w").write("name,size\nx,1\n")
    L.load(save_dir, fs=LOCAL, select="bad.list.csv")
    warned.clear()
    L.enter()
    assert L.fs is LOCAL and L.path == save_dir and warned and "path" in str(warned[-1])
    print("lists window ok")
finally:
    shutil.rmtree(tmp, ignore_errors=True)
