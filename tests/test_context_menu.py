"""Правая кнопка в панели и буфер обмена файлов; API 4 — своё меню плагина и пункты в меню файла."""
import json, os, shutil, sys, tarfile, tempfile, threading
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
try:
    from PySide6.QtCore import QMimeData, QUrl
    from PySide6.QtWidgets import QApplication, QMessageBox
except ImportError:
    print("context menu skip (нет PySide6)")
    sys.exit(0)

app = QApplication.instance() or QApplication([])
tmp = tempfile.mkdtemp()
try:
    user = os.path.join(tmp, "plugins")
    d = os.path.join(user, "ctxp")
    os.makedirs(d)
    json.dump({"api": 4}, open(os.path.join(d, "plugin.json"), "w"))
    open(os.path.join(d, "__init__.py"), "w").write('''
hits = []
def register(api):
    api.command("one", "Раз", lambda ctx: hits.append(("one", ctx.current)), menu="&Мой", context=True,
                visible=lambda ctx: ctx.current.endswith(".txt"))
    api.command("two", "Два", lambda ctx: hits.append(("two", ctx.current)), menu="&Мой", context=True)
    api.command("bad", "Сломанный", lambda ctx: None, context=True, visible=lambda ctx: 1 / 0)
    api.command("plain", "Просто", lambda ctx: None)
''')
    os.environ["HOME"] = os.path.join(tmp, "home")
    os.makedirs(os.environ["HOME"])
    left, right = os.path.join(tmp, "left"), os.path.join(tmp, "right")
    os.makedirs(os.path.join(left, "sub"))
    os.makedirs(right)
    for n in ("a.txt", "b.bin", ".hidden"):
        open(os.path.join(left, n), "w").write(n)
    with tarfile.open(os.path.join(left, "pack.tar"), "w") as t:
        t.add(os.path.join(left, "a.txt"), arcname="in.txt")

    import plugins, tclinux, theme, plugin_api
    from settings import Settings
    theme.apply(app, "light")
    plugins.USER_DIR = user
    st = Settings(os.path.join(tmp, "s.json"))
    st["plugins"] = {"ctxp": True}
    w = tclinux.MainWindow(left, right, st)
    w.bg = lambda title, fn, **kw: fn(type("UI", (), {"begin": lambda *a: 0, "progress": lambda *a: 0,
                                                       "end": lambda *a: 0, "ask_overwrite": lambda *a: "overwrite",
                                                       "cancel": threading.Event()})())
    QMessageBox.warning = staticmethod(lambda *a, **k: None)
    L, R = w.lside.current(), w.rside.current()
    assert plugin_api.API_VERSION >= 4

    def item(panel, name):
        for i in range(panel.tree.topLevelItemCount()):
            it = panel.tree.topLevelItem(i)
            if it.data(0, tclinux.ROLE_SORT) != ".." and os.path.basename(it.data(0, tclinux.ROLE_PATH)) == name:
                return it
        raise KeyError(name)

    def titles(menu):
        out = []
        for a in menu.actions():
            if a.isSeparator():
                continue
            out.append(a.text().split("\t")[0] + (" >" if a.menu() else ""))
        return out

    def act(menu, text):
        for a in menu.actions():
            if a.text().split("\t")[0] == text:
                return a
            if a.menu():
                found = [b for b in a.menu().actions() if b.text().split("\t")[0] == text]
                if found:
                    return found[0]
        raise KeyError(text)

    # своё меню плагина — в главной строке перед «Плагины», без своих команд в «Плагины»
    bar = [a.text() for a in w.menuBar().actions()]
    assert bar.index("&Мой") == bar.index("&Плагины") - 1, bar
    assert "Раз" not in [a.text() for a in w.plugins.menu.actions()]
    assert "Просто" in [a.text() for a in w.plugins.menu.actions()]

    # меню на файле: ядро + команды плагина группой (visible решает; сломанный visible — не показан)
    L.tree.setCurrentItem(item(L, "a.txt"))
    m = w.build_context_menu(L, item(L, "a.txt"))
    t = titles(m)
    assert t[:4] == ["&Открыть", "&Копировать", "&Вырезать", "Вст&авить"], t
    assert "&Удалить…" in t and "&Переименовать…" in t and "Мой >" in t and "Сломанный" not in t
    assert not act(m, "Вст&авить").isEnabled()                       # буфер пуст
    act(m, "Раз").trigger()
    hits = sys.modules["tclinux_plugin_ctxp"].hits
    assert hits == [("one", os.path.join(left, "a.txt"))], hits
    L.tree.setCurrentItem(item(L, "b.bin"))
    m = w.build_context_menu(L, item(L, "b.bin"))
    assert "Раз" not in [b.text() for a in m.actions() if a.menu() for b in a.menu().actions()] \
        and "Два" in titles(m)                                          # одна команда — без подменю
    # пустое место: вставить и новый каталог
    assert titles(w.build_context_menu(L, None))[:2] == ["Вст&авить", "Создать &каталог…"]

    # «Копировать» -> «Вставить» в другую панель; буфер виден другим файловым менеджерам
    L.tree.setCurrentItem(item(L, "a.txt"))
    L.marked = {os.path.join(left, "a.txt"), os.path.join(left, "sub")}
    w.clip_put(L, cut=False)
    md = QApplication.clipboard().mimeData()
    assert bytes(md.data("x-special/gnome-copied-files")).startswith(b"copy\nfile://")
    assert {u.toLocalFile() for u in md.urls()} == {os.path.join(left, "a.txt"), os.path.join(left, "sub")}
    assert act(w.build_context_menu(R, None), "Вст&авить").isEnabled()
    w.clip_paste(R)
    assert sorted(os.listdir(right)) == ["a.txt", "sub"]
    assert os.path.exists(os.path.join(left, "a.txt"))                 # копия — исходник на месте
    # вставить ещё раз туда же, откуда копировали — «(копия)», а не перезапись
    L.marked = set()
    L.tree.setCurrentItem(item(L, "a.txt"))
    w.clip_put(L, cut=False)
    w.clip_paste(L)
    w.clip_paste(L)
    assert {"a (копия).txt", "a (копия 2).txt"} <= set(os.listdir(left)), os.listdir(left)
    assert open(os.path.join(left, "a (копия).txt")).read() == "a.txt"

    # «Вырезать» -> «Вставить» = перенос; после — буфер пуст
    L.load(left)
    L.tree.setCurrentItem(item(L, "b.bin"))
    w.clip_put(L, cut=True)
    assert bytes(QApplication.clipboard().mimeData().data("x-special/gnome-copied-files")).startswith(b"cut\n")
    w.clip_paste(R)
    assert os.path.exists(os.path.join(right, "b.bin")) and not os.path.exists(os.path.join(left, "b.bin"))
    assert w.clip_get() is None
    # вырезали и вставили туда же — ничего не происходит
    L.load(left)
    L.tree.setCurrentItem(item(L, ".hidden") if L.show_hidden else item(L, "a.txt"))
    name = os.path.basename(L.current_path())
    w.clip_put(L, cut=True)
    w.clip_paste(L)
    assert os.path.exists(os.path.join(left, name))

    # файлы, скопированные в другом файловом менеджере (только text/uri-list)
    ext = os.path.join(tmp, "external.txt")
    open(ext, "w").write("ext")
    md = QMimeData()
    md.setUrls([QUrl.fromLocalFile(ext)])
    QApplication.clipboard().setMimeData(md)
    w.clip_paste(R)
    assert open(os.path.join(right, "external.txt")).read() == "ext" and os.path.exists(ext)

    # архив: копировать — можно (и он не закрывается, пока лежит в буфере), вырезать/вставить внутрь — нет
    L.load(left)
    L.tree.setCurrentItem(item(L, "pack.tar"))
    L.enter(item(L, "pack.tar"))
    assert tclinux.scheme(L.fs) == "arc"
    L.tree.setCurrentItem(item(L, "in.txt"))
    m = w.build_context_menu(L, item(L, "in.txt"))
    assert act(m, "&Копировать").isEnabled() and not act(m, "&Вырезать").isEnabled()
    assert act(m, "&Удалить…").isEnabled()                                # zip/tar — удалить можно (1.21)
    assert act(m, "Вст&авить").isEnabled() == (w.clip_get() is not None)    # в zip/tar — дописать (1.11)
    w.clip_put(L, cut=False)
    L.go_up()
    w.gc_archives()
    w.clip_paste(R)
    assert open(os.path.join(right, "in.txt")).read() == "a.txt"
    # клавиши в списке: Ctrl+C / Ctrl+X / Ctrl+V — буфер файлов; в поле ввода — обычный текст
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    L.load(left); R.load(right)
    for n in list(os.listdir(right)):
        p = os.path.join(right, n)
        shutil.rmtree(p) if os.path.isdir(p) else os.remove(p)
    R.load(right)
    L.tree.setCurrentItem(item(L, "a.txt"))
    QTest.keyClick(L.tree, Qt.Key_C, Qt.ControlModifier)
    QTest.keyClick(R.tree, Qt.Key_V, Qt.ControlModifier)
    assert os.listdir(right) == ["a.txt"] and os.path.exists(os.path.join(left, "a.txt"))
    R.load(right)
    R.tree.setCurrentItem(item(R, "a.txt"))
    QTest.keyClick(R.tree, Qt.Key_X, Qt.ControlModifier)
    os.makedirs(os.path.join(left, "dst"))
    L.load(os.path.join(left, "dst"))
    QTest.keyClick(L.tree, Qt.Key_V, Qt.ControlModifier)
    assert os.listdir(os.path.join(left, "dst")) == ["a.txt"] and os.listdir(right) == []
    head = L.header                                                     # в поле ввода Ctrl+C — обычный, с текстом
    head.start_edit()
    head.setText("echo hello")
    head.selectAll()
    QTest.keyClick(head, Qt.Key_C, Qt.ControlModifier)
    assert QApplication.clipboard().text() == "echo hello" and w.clip_get() is None
    QTest.keyClick(head, Qt.Key_Escape)
    assert not head.editing
    # ` (и ё в русской раскладке) — домой
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QKeyEvent
    for key, text in ((Qt.Key_QuoteLeft, "`"), (Qt.Key_Ccedilla, "ё")):
        L.load(left)
        QApplication.sendEvent(L.tree, QKeyEvent(QEvent.KeyPress, key, Qt.NoModifier, text))
        assert L.path == os.path.expanduser("~"), (text, L.path)
    # «Терминал» — кнопкой на панели инструментов; «.H» — переключатель скрытых
    tb_texts = [a.text() for tb in w.findChildren(type(w.findChild(tclinux.QToolBar))) for a in tb.actions()]
    assert "Терминал" in tb_texts and ".H" in tb_texts and "★ Закладки" in tb_texts, tb_texts
    print("context menu ok")
finally:
    # платформа offscreen (тесты) падает при выходе, если в её буфере остались наши данные;
    # на настоящем X11 этого нет (проверено под Xvfb) — чистим только здесь
    QApplication.clipboard().clear()
    shutil.rmtree(tmp, ignore_errors=True)
