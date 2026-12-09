"""Поиск файлов (Alt+F7): маски, текст внутри (UTF-8, кириллица без учёта регистра), двоичные,
исключённые каталоги, ссылки-петли, отмена, архив; окно — найти, перейти к файлу."""
import os, shutil, sys, tarfile, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "plugins"))

import search
from search import Query, Search, compile_masks
from vfs import LOCAL

# ---------- маски ----------
m = compile_masks("*.php; *.JS ;readme", case=False)
assert m("index.php") and m("APP.js") and m("README.md") and not m("style.css")
assert compile_masks("", False)("x") and compile_masks("*", False)("y")
mc = compile_masks("*.PHP", case=True)
assert mc("A.PHP") and not mc("a.php")
try:
    Search(LOCAL, Query(root="/", text="([", regex=True)); assert 0
except ValueError as e:
    assert "регулярном" in str(e)

tmp = tempfile.mkdtemp()
try:
    def put(rel, data):
        p = os.path.join(tmp, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(data if isinstance(data, bytes) else data.encode("utf-8"))
        return p

    put("src/App.php", "<?php\n// Привет, Мир\n$x = 1;\nfunction привет() {}\n")
    put("src/lib/util.js", "const a = 1;\n// привет из js\n")
    put("src/readme.md", "no match here")
    put("node_modules/pkg/index.js", "привет из node_modules")
    put(".git/config", "привет из .git")
    put(".env", "SECRET=привет")
    put("bin/blob.bin", b"\x00\x01" + "привет".encode())
    put("long.txt", "a" * 300 + "привет" + "b" * 300 + "\nвторая\nпривет ещё раз")
    put("nolf.txt", "без перевода строки привет")
    os.symlink(tmp, os.path.join(tmp, "src", "loop"))                 # петля: src/loop -> корень

    def run(**kw):
        hits = []
        stats = Search(LOCAL, Query(root=tmp, **kw), on_hit=hits.append).run()
        return {os.path.relpath(h.path, tmp): h for h in hits}, stats

    # по имени: каталоги тоже находятся; в исключённые и по ссылке-петле не заходим
    hits, st = run(masks="*.js")
    assert set(hits) == {"src/lib/util.js"}, set(hits)
    hits, _ = run(masks="src")
    assert set(hits) == {"src"} and hits["src"].is_dir
    hits, _ = run(masks="loop")
    assert set(hits) == {"src/loop"}                                    # ссылку на каталог видно по имени
    hits, _ = run(masks="App.php")
    assert set(hits) == {"src/App.php"}                                 # внутрь петли не ходили
    hits, _ = run(masks="*.js", exclude="")
    assert "node_modules/pkg/index.js" in hits
    hits, _ = run(masks="*", hidden=False)
    assert not any(p.startswith(".") for p in hits) and "src/App.php" in hits
    hits, _ = run(masks="*.php", subdirs=False)
    assert hits == {}

    # текст: кириллица без учёта регистра, номер строки и фрагмент; сколько строк подошло
    hits, st = run(masks="*", text="ПРИВЕТ")
    assert set(hits) == {"src/App.php", "src/lib/util.js", ".env", "long.txt", "nolf.txt"}, set(hits)
    assert hits["src/App.php"].line == 2 and "Привет, Мир" in hits["src/App.php"].snippet
    assert hits["src/App.php"].count == 2                              # и «function привет»
    assert hits["long.txt"].snippet.startswith("…") and len(hits["long.txt"].snippet) < 200
    assert hits["long.txt"].count == 2 and hits["nolf.txt"].line == 1
    assert st.skipped_binary == 1 and not any(h.is_dir for h in hits.values())
    hits, _ = run(masks="*", text="ПРИВЕТ", case=True)
    assert hits == {}
    hits, _ = run(masks="*.bin", text="привет", binary=True)
    assert set(hits) == {"bin/blob.bin"}
    hits, _ = run(masks="*.php", text=r"function\s+\w+", regex=True)
    assert hits["src/App.php"].line == 4

    # отмена: сразу — ничего не находим, но и не падаем
    hits = []
    Search(LOCAL, Query(root=tmp, masks="*"), on_hit=hits.append, cancel=lambda: True).run()
    assert hits == []
    # потолок результатов
    old = search.MAX_RESULTS
    search.MAX_RESULTS = 3
    hits, st = run(masks="*")
    assert len(hits) == 3 and st.truncated
    search.MAX_RESULTS = old

    # внутри архива (через тот же FS-интерфейс)
    from arcfs import ArchiveFS
    from archives.readers import TarReader
    with tarfile.open(os.path.join(tmp, "a.tar"), "w") as t:
        t.add(os.path.join(tmp, "src"), arcname="src", filter=lambda ti: None if ti.issym() else ti)
    afs = ArchiveFS(TarReader(os.path.join(tmp, "a.tar")), LOCAL, os.path.join(tmp, "a.tar"), "tar").build_index()
    found = []
    Search(afs, Query(root="/", masks="*", text="привет"), on_hit=found.append).run()
    assert sorted(h.path for h in found) == ["/src/App.php", "/src/lib/util.js"], [h.path for h in found]
    print("search ok")

    # ---------- окно ----------
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QApplication
    except ImportError:
        print("search: окно пропущено (нет PySide6)")
        sys.exit(0)
    app = QApplication.instance() or QApplication([])
    os.environ["HOME"] = os.path.join(tmp, "home")
    os.makedirs(os.environ["HOME"])
    import plugins, tclinux, theme
    from settings import Settings
    theme.apply(app, "light")
    plugins.USER_DIR = os.path.join(tmp, "nouser")
    st = Settings(os.path.join(tmp, "s.json"))
    w = tclinux.MainWindow(tmp, os.environ["HOME"], st)
    w.set_active(w.lside.current())
    w.op_search()
    sw = w.search_window
    assert sw.where.text() == tmp and sw.isVisible()
    sw.masks.setCurrentText("*.php;*.js")
    sw.text.setCurrentText("привет")
    QTest.keyClick(sw.text.lineEdit(), Qt.Key_Return)               # Enter в поле — искать
    end = time.time() + 10
    while sw.running() or sw.timer.isActive():
        app.processEvents()
        QTest.qWait(20)
        assert time.time() < end
    rows = [sw.tree.topLevelItem(i).text(0) for i in range(sw.tree.topLevelItemCount())]
    assert sorted(rows) == ["src/App.php", "src/lib/util.js"], rows
    assert "Найдено: 2" in sw.status.text()
    # история и настройки запомнились
    st2 = Settings(os.path.join(tmp, "s.json"))
    assert st2["search"]["masks_history"][0] == "*.php;*.js" and st2["search"]["text_history"][0] == "привет"
    # перейти к файлу: активная панель — в каталог файла, курсор на нём
    it = [sw.tree.topLevelItem(i) for i in range(sw.tree.topLevelItemCount())
          if sw.tree.topLevelItem(i).text(0) == "src/lib/util.js"][0]
    sw.reveal(it)
    assert w.active.path == os.path.join(tmp, "src", "lib")
    assert w.active.current_path() == os.path.join(tmp, "src", "lib", "util.js")
    # неверное регулярное выражение — сообщение, без запуска
    sw.regex.setChecked(True)
    sw.text.setCurrentText("([")
    sw.start()
    assert not sw.running() and "регулярном" in sw.status.text()
    sw.close()
    print("search window ok")
finally:
    shutil.rmtree(tmp, ignore_errors=True)
