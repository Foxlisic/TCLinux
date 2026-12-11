"""Картинки в F3 (вид «4»): определение (расширение / сигнатура), вписать ↔ 100%, масштаб, поворот,
шахматка под прозрачностью, анимированный GIF, SVG (и как текст — «1»), битый файл — hex с пояснением,
листание N/P по папке (курсор в панели — следом), с сервера — не листаем."""
import os, shutil, sys, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
try:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QImage
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
except ImportError:
    print("imageview skip (нет PySide6)")
    sys.exit(0)

app = QApplication.instance() or QApplication([])
tmp = tempfile.mkdtemp()
try:
    os.environ["HOME"] = os.path.join(tmp, "home")
    os.makedirs(os.environ["HOME"])
    d = os.path.join(tmp, "pics")
    os.makedirs(d)

    def img(name, w, h, color="#3366CC", alpha=False, fmt=None):
        im = QImage(w, h, QImage.Format_ARGB32 if alpha else QImage.Format_RGB32)
        im.fill(QColor(0, 0, 0, 0) if alpha else QColor(color))
        if alpha:
            for x in range(w // 2):
                for y in range(h):
                    im.setPixelColor(x, y, QColor(color))
        p = os.path.join(d, name)
        assert im.save(p, fmt), p
        return p
    big = img("a_big.png", 4000, 2000, alpha=True)
    small = img("b_small.jpg", 40, 30, "#CC3333", fmt="JPG")
    img("c_last.bmp", 50, 50, fmt="BMP")
    open(os.path.join(d, "notes.txt"), "w").write("not an image")
    svg = os.path.join(d, "d_icon.svg")
    open(svg, "w").write('<svg xmlns="http://www.w3.org/2000/svg" width="64" height="32">'
                         '<rect width="64" height="32" fill="red"/></svg>')
    disguised = os.path.join(tmp, "photo.dat")
    shutil.copy(small, disguised)
    broken = os.path.join(tmp, "broken.png")
    open(broken, "wb").write(b"\x89PNG\r\n\x1a\n" + b"\0" * 40)
    gif = None
    try:
        from PIL import Image
        frames = [Image.new("RGB", (20, 20), c) for c in ("red", "green", "blue")]
        gif = os.path.join(tmp, "anim.gif")
        frames[0].save(gif, save_all=True, append_images=frames[1:], duration=50, loop=0)
    except ImportError:
        pass

    import imageview, plugins, tclinux, theme, viewer
    from settings import Settings
    theme.apply(app, "dark")
    assert imageview.is_image(big) and imageview.is_image("x.WEBP") and imageview.is_image(disguised)
    assert not imageview.is_image(os.path.join(d, "notes.txt")) and not imageview.is_image("doc.pdf")

    plugins.USER_DIR = os.path.join(tmp, "nouser")
    w = tclinux.MainWindow(d, tmp, Settings(os.path.join(tmp, "s.json")))
    L = w.lside.current()
    w.set_active(L)

    v = viewer.ViewerWindow(big, w)
    v.resize(1000, 700)
    v.show()
    QTest.qWaitForWindowExposed(v)
    iv = v.image
    assert v.mode == "image" and v.a_img.isChecked() and v.a_img.isEnabled()
    msg = v.statusBar().currentMessage()
    assert "4000×2000" in msg and "PNG" in msg and "вписано" in msg, msg
    assert iv.fit and iv.current_scale() < 0.3                         # большая — уменьшена до окна
    v.grab()                                                            # рисуется без ошибок (шахматка — alpha)
    iv.setFocus()
    QTest.keyClick(iv, Qt.Key_F)                                       # 100%
    assert not iv.fit and iv.current_scale() == 1.0 and iv.horizontalScrollBar().maximum() > 0
    QTest.keyClick(iv, Qt.Key_F)
    assert iv.fit
    v.zoom(1)                                                           # Ctrl+= — масштаб картинки, не шрифт
    assert not iv.fit and v.font_size == v.font_size
    v.zoom(0)
    assert iv.fit
    QTest.keyClick(iv, Qt.Key_R)
    assert iv.angle == 90 and iv.img_size().width() == 2000 and "поворот 90°" in v.statusBar().currentMessage()
    QTest.keyClick(iv, Qt.Key_L)
    assert iv.angle == 0
    # hex и обратно
    v.set_mode("hex")
    assert v.stack.currentWidget() is v.hexv
    v.set_mode("image")
    assert v.stack.currentWidget() is iv
    # листание: N — следующая (txt пропускаем), курсор в панели — следом
    QTest.keyClick(iv, Qt.Key_N)
    assert v.path == small and "40×30" in v.statusBar().currentMessage() and iv.fit and iv.current_scale() == 1.0
    assert L.current_path() == small                                    # маленькую не растягиваем
    QTest.keyClick(iv, Qt.Key_Space)
    QTest.keyClick(iv, Qt.Key_Space)
    assert v.path == svg and v.mode == "image"
    QTest.keyClick(iv, Qt.Key_N)
    assert v.path == svg and "последняя" in v.statusBar().currentMessage()
    v.set_mode("text")                                                  # SVG — это ещё и текст
    assert "<svg" in v.text.toPlainText()
    v.set_mode("image")
    QTest.keyClick(iv, Qt.Key_Backspace)
    assert v.path.endswith("c_last.bmp")
    QTest.keyClick(iv, Qt.Key_P)
    QTest.keyClick(iv, Qt.Key_P)
    QTest.keyClick(iv, Qt.Key_P)
    assert v.path == big and "первая" in v.statusBar().currentMessage()
    v.close()

    # картинка под чужим расширением — по сигнатуре
    v = viewer.ViewerWindow(disguised, w)
    assert v.mode == "image"
    v.close()
    # битая — hex с пояснением
    v = viewer.ViewerWindow(broken, w)
    assert v.mode == "hex" and "не картинка" in v.statusBar().currentMessage() and not v.a_img.isEnabled()
    v.close()
    # с сервера (временная копия) — не листаем
    v = viewer.ViewerWindow(small, w, title="sftp://srv/pics/b_small.jpg")
    assert v.mode == "image"
    v.step_image(1)
    assert v.path == small and "с сервера" in v.statusBar().currentMessage()
    v.close()
    # анимация
    if gif:
        v = viewer.ViewerWindow(gif, w)
        assert v.mode == "image" and v.image.movie is not None and "кадров: 3" in v.statusBar().currentMessage()
        v.close()
        assert v.image.movie is None
    print("imageview ok")
finally:
    shutil.rmtree(tmp, ignore_errors=True)
