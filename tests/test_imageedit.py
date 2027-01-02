"""Плагин «Редактор картинок»: F4, обрезка, стрелки, буфер обмена, сохранение (формат, EXIF, права), выход."""
import os, shutil, stat, struct, sys, tempfile, zipfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "plugins"))
from imageedit import exif


def block(e, orient=6, thumb=b"THUMBNAIL!"):
    """EXIF: поворот, камера, размеры, миниатюра."""
    I, H = e + "I", e + "H"
    ent = lambda tag, kind, n, v: struct.pack(e + "HHI", tag, kind, n) + v
    short = lambda v: struct.pack(H, v) + b"\0\0"
    long = lambda v: struct.pack(I, v)
    # 8: IFD0 (3 записи, 42 байта) -> 50: Exif IFD (2, 30) -> 80: IFD1 (2, 30) -> 110: «Canon\0» -> 116: миниатюра
    d = (b"II*\0" if e == "<" else b"MM\0*") + long(8)
    d += struct.pack(H, 3) + ent(0x010F, 2, 6, long(110)) + ent(0x0112, 3, 1, short(orient)) + ent(0x8769, 4, 1, long(50)) + long(80)
    d += struct.pack(H, 2) + ent(0xA002, 4, 1, long(999)) + ent(0xA003, 3, 1, short(999)) + long(0)
    d += struct.pack(H, 2) + ent(0x0201, 4, 1, long(116)) + ent(0x0202, 4, 1, long(len(thumb))) + long(0)
    return exif.HEAD + d + b"Canon\0" + thumb


for e in "<>":
    b = exif.clean(block(e), 320, 200)
    t = b[6:]
    assert b"Canon" in b and b"THUMB" not in b and len(b) == len(block(e))
    assert struct.unpack_from(e + "H", t, 8 + 2 + 12 + 8)[0] == 1                       # поворот сброшен
    assert struct.unpack_from(e + "I", t, 50 + 2 + 8)[0] == 320 and struct.unpack_from(e + "H", t, 50 + 2 + 12 + 8)[0] == 200
    assert struct.unpack_from(e + "I", t, 8 + 2 + 36)[0] == 0                           # миниатюры нет
for bad in (b"", b"Exif\0\0", b"Exif\0\0II*\0\xff\xff\xff\xff", block("<")[:60], exif.HEAD + b"XX" + bytes(50)):
    assert exif.clean(bad, 1, 1) is None, bad
jp = b"\xff\xd8\xff\xe0\0\4ab\xff\xdb\0\2\xff\xda\0\2zz\xff\xd9"
assert exif.take(jp) is None and exif.take(b"") is None and exif.take(exif.put(jp, block("<"))) == block("<")
assert exif.put(jp, block("<")).startswith(jp[:8] + b"\xff\xe1")

try:
    from PySide6.QtCore import QRect, Qt, QMimeData, QUrl
    from PySide6.QtGui import QColor, QImage, QImageReader, QPainter
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QMessageBox
except ImportError:
    print("imageedit ok (окно — skip, нет PySide6)")
    sys.exit(0)

app = QApplication.instance() or QApplication([])
tmp = tempfile.mkdtemp()
try:
    os.environ["HOME"] = os.path.join(tmp, "home")
    os.makedirs(os.environ["HOME"])
    d = os.path.join(tmp, "d")
    os.makedirs(d)
    P = lambda n: os.path.join(d, n)

    def picture(w=400, h=200, fmt=QImage.Format_RGB32):
        im = QImage(w, h, fmt)
        im.fill(QColor("#FFFFFF"))
        p = QPainter(im)
        p.fillRect(0, 0, w // 2, h // 2, QColor("#0000FF"))       # синий — левый верхний угол
        p.end()
        return im
    picture().save(P("a.png"))
    picture().convertToFormat(QImage.Format_Grayscale8).save(P("gray.png"))
    picture().save(P("photo.jpg"), quality=95)
    data = open(P("photo.jpg"), "rb").read()
    open(P("photo.jpg"), "wb").write(exif.put(data, block("<")))  # снято боком: видно 200 × 400
    picture().save(P("fake.jpg"), "PNG")                          # PNG под чужим именем
    open(P("text.txt"), "w").write("x")
    open(P("broken.png"), "w").write("это не картинка")
    with zipfile.ZipFile(P("z.zip"), "w") as z:
        z.write(P("a.png"), "in.png")

    import plugins, tclinux, theme
    from settings import Settings
    theme.apply(app, "light")
    plugins.USER_DIR = os.path.join(tmp, "nouser")
    texted, warned, asked, answer = [], [], [], [QMessageBox.Yes]
    QMessageBox.warning = staticmethod(lambda *a, **k: warned.append(str(a[2])))
    QMessageBox.information = staticmethod(lambda *a, **k: warned.append(str(a[2])))
    QMessageBox.question = staticmethod(lambda *a, **k: (asked.append(str(a[2])), answer[0])[1])
    w = tclinux.MainWindow(d, d, Settings(os.path.join(tmp, "s.json")))
    tclinux.editor_command = lambda _s, path: (texted.append(os.path.basename(path)), ["true"])[1]
    w.show()
    host = w.plugins.host
    K, S, N = Qt.ControlModifier, Qt.ShiftModifier, Qt.NoModifier

    def f4(name, panel=None):
        a = panel or w.active
        it = next(i for i in a._items() if os.path.basename(i.data(0, tclinux.ROLE_PATH)) == name)
        a.tree.setCurrentItem(it)
        n = len(host.windows)
        w.op_edit()
        app.processEvents()
        if len(host.windows) == n:
            return None
        e = host.windows[-1]
        e.activateWindow()
        QTest.qWaitForWindowActive(e)
        return e

    def drag(e, x0, y0, x1, y1, mods=N, release=True):
        """Координаты — картинки."""
        c, vp = e.canvas, e.canvas.viewport()
        v = lambda x, y: c.to_view(QRect(x, y, 1, 1)).topLeft().toPoint()
        QTest.mousePress(vp, Qt.LeftButton, mods, v(x0, y0))
        QTest.mouseMove(vp, v((x0 + x1) // 2, (y0 + y1) // 2))
        from PySide6.QtCore import QEvent, QPointF
        from PySide6.QtGui import QMouseEvent
        p = QPointF(v(x1, y1))
        app.sendEvent(vp, QMouseEvent(QEvent.MouseMove, p, vp.mapToGlobal(p), Qt.NoButton, Qt.LeftButton, mods))
        if release:
            QTest.mouseRelease(vp, Qt.LeftButton, mods, v(x1, y1))
        vp.grab()

    def key(e, k, mods=N):
        QTest.keyClick(e.canvas, k, mods)

    def discard(e):
        answer[0] = QMessageBox.Discard
        e.close()
        app.processEvents()
        answer[0] = QMessageBox.Yes

    # не картинка — обычный редактор
    assert f4("text.txt") is None and texted == ["text.txt"]
    assert f4("broken.png") is None and texted[-1] == "broken.png"

    # ---------- обрезать ----------
    e = f4("a.png")
    c = e.canvas
    assert c.current_scale() == 1 and not e.dirty() and not e.a_save.isEnabled()
    assert f4("a.png") is None and len(host.windows) == 1          # второй раз — то же окно
    drag(e, 100, 50, 300, 150)
    assert c.sel == QRect(100, 50, 200, 100), c.sel
    drag(e, 300, 100, 320, 100)                                    # за правый край
    assert c.sel == QRect(100, 50, 220, 100), c.sel
    drag(e, 200, 100, 390, 100)                                    # за середину — упирается в край картинки
    assert c.sel == QRect(180, 50, 220, 100), c.sel
    drag(e, 180, 50, 100, 60)                                      # за угол
    assert c.sel == QRect(100, 60, 300, 90), c.sel
    key(e, Qt.Key_Return)
    assert c.state.image.size().toTuple() == (300, 90) and e.dirty() and c.sel.isEmpty()
    key(e, Qt.Key_Z, K)
    assert not e.dirty() and c.state.image.width() == 400
    key(e, Qt.Key_Z, K | S)
    assert e.dirty()
    os.chmod(P("a.png"), 0o640)
    key(e, Qt.Key_S, K)
    assert not e.dirty() and not warned, warned
    im = QImage(P("a.png"))
    assert im.size().toTuple() == (300, 90) and im.pixelColor(50, 20).name() == "#0000ff"
    assert stat.S_IMODE(os.stat(P("a.png")).st_mode) == 0o640
    assert not [n for n in os.listdir(d) if n.startswith("a.png.")]

    # ---------- стрелка ----------
    key(e, Qt.Key_2)
    assert c.tool == "arrow"
    e.set_color(QColor("#FF0000"))
    drag(e, 20, 70, 200, 70)
    assert len(c.state.items) == 1 and c.copied().pixelColor(190, 70).name() == "#ff0000"
    assert c.copied().pixelColor(190, 40).name() != "#ff0000"
    drag(e, 20, 10, 120, 16, S)                                    # Shift — ровно
    assert abs(c.state.items[1].b.y() - c.state.items[1].a.y()) < 1e-6
    drag(e, 50, 50, 51, 51)                                        # щелчок — не стрелка
    assert len(c.state.items) == 2
    drag(e, 50, 50, 150, 80, release=False)
    key(e, Qt.Key_Escape)                                          # передумал, не отпуская мышь
    QTest.mouseRelease(c.viewport(), Qt.LeftButton)
    assert len(c.state.items) == 2 and c._preview is None
    # обрезка двигает стрелки вместе с картинкой
    key(e, Qt.Key_1)
    drag(e, 100, 40, 250, 85)
    key(e, Qt.Key_Return)
    assert c.copied().pixelColor(90, 30).name() == "#ff0000"

    # ---------- надпись ----------
    def click(e, x, y):
        v = c.to_view(QRect(x, y, 1, 1)).topLeft().toPoint()
        QTest.mouseClick(c.viewport(), Qt.LeftButton, N, v)
        c.viewport().grab()
    before = c.state
    key(e, Qt.Key_3)
    click(e, 20, 20)
    assert c.input is not None and not c.text_changed()
    QTest.keyClicks(c.input, "12 Ab")                              # цифры — в текст, а не смена инструмента
    assert c.tool == "text" and e.dirty() and e.a_save.isEnabled()
    QTest.keyClick(c.input, Qt.Key_Return, S)
    QTest.keyClicks(c.input, "z")
    QTest.keyClick(c.input, Qt.Key_Return)
    t = c.state.items[-1]
    assert c.input is None and t.text == "12 Ab\nz" and len(c.state.items) == 3 and e.isVisible()
    assert c.state.image.rect().contains(t.rect().toRect()) or t.pos.y() == 0
    im = c.copied()
    assert any(im.pixelColor(x, y).name() == "#ff0000" for x in range(20, 50) for y in range(im.height() // 2))
    old = t.pos
    r = t.rect().center().toPoint()
    drag(e, r.x(), r.y(), r.x() + 20, r.y())                       # подвинуть — один шаг отмены
    assert c.state.items[-1].pos.x() == old.x() + 20
    key(e, Qt.Key_Z, K)
    assert c.state.items[-1].pos == old
    drag(e, r.x(), r.y(), r.x() + 20, r.y(), release=False)        # передумал двигать
    key(e, Qt.Key_Escape)
    QTest.mouseRelease(c.viewport(), Qt.LeftButton)
    assert c.state.items[-1].pos == old and c.input is None
    click(e, r.x(), r.y())                                         # исправить
    assert c.input.toPlainText() == "12 Ab\nz"
    e.set_color(QColor("#00FF00"))
    QTest.keyClicks(c.input, "ok")
    click(e, 140, 40)                                              # щелчок мимо — готово, новая не начата
    assert c.input is None and (c.state.items[-1].text, c.state.items[-1].color.name()) == ("ok", "#00ff00")
    n = len(c.states)
    r = c.state.items[-1].rect().center().toPoint()
    click(e, r.x(), r.y())
    QTest.keyClicks(c.input, "zzz")
    QTest.keyClick(c.input, Qt.Key_Escape)                         # Esc — как было, окно открыто
    assert c.input is None and c.state.items[-1].text == "ok" and len(c.states) == n and e.isVisible()
    click(e, r.x(), r.y())
    QTest.keyClick(c.input, Qt.Key_Delete)
    QTest.keyClick(c.input, Qt.Key_Return)                         # стёрли текст — надписи нет
    assert len(c.state.items) == 2
    click(e, 20, 20)
    QTest.keyClicks(c.input, "WWWWWWWWWW")
    c.zoom(1.25); c.viewport().grab()
    e.a_select.trigger()                                           # смена инструмента набранное не теряет
    assert c.input is None and c.state.items[-1].text.startswith("WWW") and c.state.items[-1].pos.x() >= 0
    while c.state is not before:
        c.undo()
    e.set_color(QColor("#FF0000"))
    c.zoom(1)

    # ---------- буфер обмена ----------
    key(e, Qt.Key_C, K)
    assert app.clipboard().image().size() == c.state.image.size()
    drag(e, 80, 20, 100, 40)
    key(e, Qt.Key_C, K)
    clip = app.clipboard().image()
    assert clip.size().toTuple() == (20, 20) and clip.pixelColor(10, 10).name() == "#ff0000"
    small = QImage(30, 20, QImage.Format_RGB32)
    small.fill(QColor("#00FF00"))
    app.clipboard().setImage(small)
    key(e, Qt.Key_V, K)
    assert c.active and c.copied().pixelColor(5, 5).name() == "#00ff00"
    drag(e, 10, 10, 60, 20)                                        # подвинуть
    assert c.copied().pixelColor(55, 15).name() == "#00ff00" and c.copied().pixelColor(5, 5).name() != "#00ff00"
    n = len(c.states)
    key(e, Qt.Key_Escape)
    assert not c.active and not [i for i in c.state.items if hasattr(i, "pos")]
    key(e, Qt.Key_V, K)
    key(e, Qt.Key_Return)                                          # оставить
    assert not c.active and c.copied().pixelColor(5, 5).name() == "#00ff00"
    big = QImage(500, 10, QImage.Format_RGB32)
    big.fill(QColor("#00FF00"))
    app.clipboard().setImage(big)
    key(e, Qt.Key_V, K)
    assert c.state.image.width() == 500 and c.copied().pixelColor(499, 5).name() == "#00ff00"
    md = QMimeData()                                               # файл, скопированный в панели
    md.setUrls([QUrl.fromLocalFile(P("gray.png"))])
    app.clipboard().setMimeData(md)
    key(e, Qt.Key_V, K)
    assert c.state.items[-1].image.width() == 400
    app.clipboard().setText("текст")
    n = len(c.states)
    key(e, Qt.Key_V, K)
    assert len(c.states) == n

    # сохранить, не закончив печатать, — надпись в файле
    app.clipboard().clear()
    key(e, Qt.Key_3)
    click(e, 200, 30)
    QTest.keyClicks(c.input, "Q")
    QTest.keyClick(c.input, Qt.Key_S, K)
    assert c.input is None and c.state.items[-1].text == "Q" and not e.dirty()
    key(e, Qt.Key_1)
    drag(e, 5, 5, 40, 20)
    key(e, Qt.Key_Return)
    # файл тем временем изменили — вопрос; «Нет» — не тронут
    picture(50, 50).save(P("a.png"))
    answer[0] = QMessageBox.No
    asked.clear()
    assert not e.save() and "изменён" in asked[0] and QImage(P("a.png")).width() == 50
    answer[0] = QMessageBox.Cancel                                 # закрыть — «Отмена»: окно и программа остаются
    assert not e.close() and not host.close_windows() and e.isVisible()
    discard(e)
    assert not host.windows and QImage(P("a.png")).width() == 50

    # ---------- серая картинка, JPEG с EXIF, чужое расширение ----------
    e = f4("gray.png")
    drag(e, 0, 0, 100, 100)
    key(e, Qt.Key_Return); key(e, Qt.Key_S, K)
    assert QImage(P("gray.png")).format() == QImage.Format_Grayscale8       # только обрезали — формат прежний
    key(e, Qt.Key_2); drag(e, 10, 50, 90, 50); key(e, Qt.Key_S, K)
    assert QImage(P("gray.png")).pixelColor(85, 50).name() == "#ff0000"
    e.close(); app.processEvents()

    e = f4("photo.jpg")
    assert e.canvas.state.image.size().toTuple() == (200, 400)
    e.canvas.select(QRect(0, 0, 120, 300)); key(e, Qt.Key_Return); key(e, Qt.Key_S, K)
    data = open(P("photo.jpg"), "rb").read()
    assert b"Canon" in data and b"THUMB" not in data
    r = QImageReader(P("photo.jpg")); r.setAutoTransform(True)
    assert r.read().size().toTuple() == (120, 300)                 # не повернулась второй раз
    e.close(); app.processEvents()

    e = f4("fake.jpg")
    e.canvas.select(QRect(0, 0, 10, 10)); e.crop(); assert e.save()
    assert open(P("fake.jpg"), "rb").read(4) == b"\x89PNG"
    # «Сохранить как»: прозрачное в JPEG — на белом
    im = QImage(20, 20, QImage.Format_ARGB32); im.fill(Qt.transparent)
    app.clipboard().setImage(im)
    e.canvas.push(type(e.canvas.state)(im))
    e.ask_path = lambda: P("new.jpg")
    assert e.save_as() and e.path == P("new.jpg") and QImage(P("new.jpg")).pixelColor(5, 5).lightness() > 250
    assert open(P("fake.jpg"), "rb").read(4) == b"\x89PNG"
    e.ask_path = lambda: P("x.gif")
    warned.clear()
    assert not e.save_as() and warned and not os.path.exists(P("x.gif"))
    # не записалось — сказали, правка не потеряна
    e.canvas.select(QRect(0, 0, 5, 5)); e.crop()
    e.ask_path = lambda: os.path.join(tmp, "нет", "x.png")
    warned.clear()
    assert not e.save_as() and warned and e.dirty()
    discard(e)

    # ---------- новый файл: Shift+F4 и вставка ----------
    w.ask_text = lambda *a, **k: "shot.png"
    w.op_new_file()
    app.processEvents()
    e = host.windows[-1]
    e.canvas.viewport().grab()
    drag(e, 1, 1, 50, 50)
    app.clipboard().setImage(small)
    key(e, Qt.Key_V, K)
    assert e.canvas.state.image.width() == 30 and not e.canvas.active
    key(e, Qt.Key_S, K)
    assert QImage(P("shot.png")).size() == small.size()
    e.close(); app.processEvents()

    # ---------- из архива: сохранённое возвращается в архив ----------
    a = w.active
    a.reload()
    a.enter(next(i for i in a._items() if os.path.basename(i.data(0, tclinux.ROLE_PATH)) == "z.zip"))
    e = f4("in.png")
    assert not e.path.startswith(d)
    e.canvas.select(QRect(0, 0, 33, 22)); e.crop()
    assert e.save()
    e.close(); app.processEvents()
    w.check_watches(force=True)
    with zipfile.ZipFile(P("z.zip")) as z:
        assert QImage.fromData(z.read("in.png")).size().toTuple() == (33, 22)

    # выключили плагин — F4 как раньше
    a.go_up()
    w.plugins.set_enabled(next(p for p in w.plugins.plugins if p.id == "imageedit"), False)
    w.plugins.load_all()
    assert f4("a.png") is None and texted[-1] == "a.png"
    app.clipboard().clear()
    w.close()
finally:
    shutil.rmtree(tmp, ignore_errors=True)
print("imageedit ok")
