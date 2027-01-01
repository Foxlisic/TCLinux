"""F4 в архиве: временная копия в редакторе, каждое сохранение — в архив; из архива можно выйти;
файл в архиве изменился / исчез — вопрос; не записалось — правка не теряется молча."""
import gzip, os, shutil, sys, tarfile, tempfile, threading, zipfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
try:
    from PySide6.QtWidgets import QApplication, QMessageBox
except ImportError:
    print("arcedit skip (нет PySide6)")
    sys.exit(0)

app = QApplication.instance() or QApplication([])
tmp = tempfile.mkdtemp()
try:
    os.environ["HOME"] = os.path.join(tmp, "home")
    os.makedirs(os.environ["HOME"])
    d = os.path.join(tmp, "d")
    os.makedirs(d)
    arc, tgz = os.path.join(d, "a.zip"), os.path.join(d, "b.tar.gz")
    with zipfile.ZipFile(arc, "w") as z:
        z.writestr("sub/one.txt", "1"); z.writestr("sub/two.txt", "2"); z.writestr("x", "x")
    open(os.path.join(d, "in.txt"), "w").write("in")
    with tarfile.open(tgz, "w:gz") as t:
        t.add(os.path.join(d, "in.txt"), "in.txt")
    with gzip.open(os.path.join(d, "one.txt.gz"), "wb") as g:
        g.write(b"x")

    import arcwrite, fileops, plugins, tclinux, theme
    from arcfs import ArchiveFS
    from settings import Settings
    from vfs import LOCAL, REGISTRY, LocalFS
    theme.apply(app, "light")
    plugins.USER_DIR = os.path.join(tmp, "nouser")
    w = tclinux.MainWindow(d, d, Settings(os.path.join(tmp, "s.json")))
    w.watch_timer.stop()
    w.bg = lambda title, fn, **kw: fn(type("UI", (), {"begin": lambda *a: 0, "progress": lambda *a: 0,
                                                       "end": lambda *a: 0, "ask_overwrite": lambda *a: "overwrite",
                                                       "cancel": threading.Event()})())
    warned, asked, answer, opened = [], [], [QMessageBox.Yes], []
    QMessageBox.warning = staticmethod(lambda *a, **k: warned.append(str(a[2])))
    QMessageBox.question = staticmethod(lambda *a, **k: (asked.append(str(a[1]) + str(a[2])), answer[0])[1])
    w.open_in_editor = lambda fs, p: opened.append(p)
    L = w.lside.current()
    w.set_active(L)
    clock = [10 ** 18]

    def save(path, text):
        open(path, "w").write(text)
        clock[0] += 10 ** 9
        os.utime(path, ns=(clock[0], clock[0]))

    def poll():
        w.check_watches(); w.check_watches()

    def inside(name):
        with zipfile.ZipFile(arc) as z:
            return z.read(name).decode()

    def edit(archive, folder, name):
        if not (isinstance(L.fs, ArchiveFS) and L.fs.outer_path == archive):
            L.load(d, fs=LOCAL, select=os.path.basename(archive))
            L.enter()
        L.load(folder, fs=L.fs, select=name)
        w.op_edit()
        return opened[-1]

    # сохранили дважды; панель осталась на месте, пометки целы
    one = edit(arc, "/sub", "one.txt")
    assert open(one).read() == "1" and os.path.basename(one) == "one.txt"
    L.marked = {"/sub/two.txt"}
    save(one, "правка")
    w.check_watches()
    assert inside("sub/one.txt") == "1"                    # ждём, пока редактор допишет
    w.check_watches()
    assert inside("sub/one.txt") == "правка" and inside("sub/two.txt") == "2"
    assert L.path == "/sub" and L.marked == {"/sub/two.txt"} and L.current_path() == "/sub/one.txt"
    save(one, "правка 2"); poll()
    assert inside("sub/one.txt") == "правка 2" and not asked and not warned
    # сохранили без изменений — архив не переписываем
    ino = os.stat(arc).st_ino
    save(one, "правка 2"); poll()
    assert os.stat(arc).st_ino == ino
    # открыт вопрос или меню — ждём
    real = QApplication.activeModalWidget
    QApplication.activeModalWidget = staticmethod(lambda: w)
    save(one, "правка 3"); poll(); poll()
    assert inside("sub/one.txt") == "правка 2"
    QApplication.activeModalWidget = real
    poll()
    assert inside("sub/one.txt") == "правка 3"

    # вышли из архива (он закрыт) — сохранения доходят
    L.load(d, fs=LOCAL)
    w.gc_archives()
    assert not [f for f in REGISTRY.mounts.values() if isinstance(f, ArchiveFS)] and w.watches
    save(one, "снаружи"); poll()
    assert inside("sub/one.txt") == "снаружи" and not asked

    # F4 ещё раз: та же копия; а если в архиве уже другое — свежая
    assert edit(arc, "/sub", "one.txt") == one and open(one).read() == "снаружи"
    src = os.path.join(tmp, "src"); save(src, "из другой программы")
    other = lambda text: (save(src, text), arcwrite.Updater(fileops.NullUI(), arc, "/sub/one.txt", src).run())[1]
    assert not other("чужое")
    L.load(d, fs=LOCAL); w.gc_archives()
    assert edit(arc, "/sub", "one.txt") == one and open(one).read() == "чужое"
    poll()
    assert inside("sub/one.txt") == "чужое" and not asked

    # конфликт: «Нет» — чужое цело и второй раз не спрашиваем, «Да» — моё
    assert not other("чужое 2")
    answer[0] = QMessageBox.No
    save(one, "моё"); poll(); poll()
    assert len(asked) == 1 and "изменился" in asked[0] and inside("sub/one.txt") == "чужое 2"
    assert not other("чужое 3")
    answer[0] = QMessageBox.Yes
    save(one, "моё 2"); poll()
    assert len(asked) == 2 and inside("sub/one.txt") == "моё 2"

    # файл из архива удалили: «Да» — вернуть, «Нет» — больше не следим
    rm = lambda: arcwrite.Deleter(fileops.NullUI(), arc, ["/sub/one.txt"]).run()
    assert not rm()
    save(one, "вернулся"); poll()
    assert "уже нет" in asked[-1] and inside("sub/one.txt") == "вернулся"
    save(one, "и снова"); poll()
    assert inside("sub/one.txt") == "и снова"
    assert not rm()
    answer[0] = QMessageBox.No
    save(one, "нет"); poll()
    assert not w.watches and "sub/one.txt" not in zipfile.ZipFile(arc).namelist() and not warned

    # Shift+F4: новый файл — создан, открыт, сохранения доходят; отмена, каталог, уже есть
    reply = [None]
    w.ask_text = lambda *a, **k: reply[0]
    edit(arc, "/sub", "two.txt")
    n = len(opened)
    w.op_new_file()
    reply[0] = "/sub"
    w.op_new_file()
    assert len(opened) == n and "Это каталог" in warned.pop()
    reply[0] = "new.txt"
    w.op_new_file()
    assert len(opened) == n + 1 and inside("sub/new.txt") == "" and L.current_path() == "/sub/new.txt"
    save(opened[-1], "новый"); poll()
    assert inside("sub/new.txt") == "новый" and L.path == "/sub"
    w.op_new_file()                                        # уже есть — та же копия, содержимое цело
    assert opened[-1] == opened[-2] and inside("sub/new.txt") == "новый" and open(opened[-1]).read() == "новый"
    reply[0] = "deep/er/x.txt"
    w.op_new_file()
    save(opened[-1], "глубоко"); poll()
    assert inside("sub/deep/er/x.txt") == "глубоко" and L.current_path() == "/sub/deep"
    reply[0] = "two.txt/x"
    n = len(opened)
    w.op_new_file()
    assert len(opened) == n and "а не каталог" in warned.pop() and not warned
    w.watches.clear()

    # не записалось: предупреждение одно, при выходе — ещё попытка и честный текст
    x = edit(arc, "/", "x")
    shutil.move(arc, arc + ".away")
    save(x, "xx"); poll(); poll()
    assert len(warned) == 1 and x in warned[0]
    asked.clear()
    assert w.finish_remote_edits() is False and "НЕ СОХРАНЕНЫ" in asked[-1]
    shutil.move(arc + ".away", arc)
    asked.clear()
    assert w.finish_remote_edits() is False and "уже записано" in asked[-1] and inside("x") == "xx"
    warned.clear(); w.watches.clear()

    # tar.gz на «сервере»
    class Remote(LocalFS):
        local, scheme, alias, prefix = False, "sftp", "fake@host", "sftp://fake@host"

        def uri(self, path):
            return self.prefix + path

        def close(self):
            pass
    rfs = Remote()
    REGISTRY.add(rfs.prefix, rfs)
    L.load(d, fs=rfs, select="b.tar.gz")
    L.enter()
    L.load("/", fs=L.fs, select="in.txt")
    w.op_edit()
    save(opened[-1], "сервер"); poll()
    with tarfile.open(tgz) as t:
        assert t.extractfile("in.txt").read().decode() == "сервер"
    assert not warned and isinstance(L.fs, ArchiveFS)
    save(opened[-1], "сервер 2")
    L.load(d, fs=rfs)
    w.op_disconnect()                                      # последняя правка успевает, слежение снято
    with tarfile.open(tgz) as t:
        assert t.extractfile("in.txt").read().decode() == "сервер 2"
    assert not w.watches and not warned

    # .gz — только чтение
    n = len(opened)
    L.load(d, fs=LOCAL, select="one.txt.gz")
    L.enter()
    L.load("/", fs=L.fs, select="one.txt")
    w.op_edit()
    assert len(opened) == n and "только для чтения" in warned[-1]
    warned.clear()
    w.op_new_file()
    assert len(opened) == n and "только для чтения" in warned[-1]
    print("arcedit ok")
finally:
    shutil.rmtree(tmp, ignore_errors=True)
