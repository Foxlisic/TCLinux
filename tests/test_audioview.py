"""Музыка в F3: определение, игра и пауза, перемотка, громкость (запоминается), соседние и подряд, теги
(в т.ч. cp1251), обложка рядом, битый файл и отсутствие QtMultimedia — hex с пояснением."""
import os, shutil, struct, sys, tempfile, time, wave
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
try:
    from PySide6.QtCore import QEventLoop, Qt, QTimer
    from PySide6.QtGui import QColor, QImage
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
except ImportError:
    print("audioview skip (нет PySide6)")
    sys.exit(0)

app = QApplication.instance() or QApplication([])
tmp = tempfile.mkdtemp()
try:
    os.environ["HOME"] = os.path.join(tmp, "home")
    os.makedirs(os.environ["HOME"])
    d = os.path.join(tmp, "music")
    os.makedirs(d)

    def wav(name, sec, folder=d):
        p = os.path.join(folder, name)
        with wave.open(p, "wb") as f:
            f.setnchannels(1); f.setsampwidth(2); f.setframerate(8000)
            f.writeframes(struct.pack("<h", 500) * int(8000 * sec))
        return p
    one, two, last = wav("1.wav", 90), wav("2.wav", 0.4), wav("3.wav", 90)
    open(os.path.join(d, "2a.txt"), "w").write("текст")
    hidden = wav("song.dat", 5, tmp)
    bad = os.path.join(tmp, "bad.mp3")
    open(bad, "wb").write(b"junk\0" * 500)
    empty = os.path.join(tmp, "empty.mp3")
    open(empty, "w").close()

    import audioview, plugins, tclinux, theme, viewer
    from settings import Settings
    assert audioview.is_audio("X.MP3") and audioview.is_audio("a", b"fLaC") and audioview.is_audio("a", b"ID3\3")
    assert not audioview.is_audio("mp3") and not audioview.is_audio("a.txt", b"text") and not audioview.is_audio("a", b"RIFF1234AVI ")
    fix = audioview.fix_tag
    assert fix("Старая песня".encode("cp1251").decode("latin-1")) == "Старая песня"
    assert fix("ДДТ".encode("cp1251").decode("latin-1")) == "ДДТ"
    for s in ("Motörhead", "Été", "Björk", "Кино", "AC/DC", "Sigur Rós", ""):
        assert fix(s) == s, s
    assert audioview.clock(65_000) == "1:05" and audioview.clock(3_661_000) == "1:01:01"

    theme.apply(app, "dark")
    plugins.USER_DIR = os.path.join(tmp, "nouser")
    conf = os.path.join(tmp, "s.json")
    w = tclinux.MainWindow(d, tmp, Settings(conf))
    L = w.lside.current()
    w.set_active(L)

    # нет QtMultimedia — как раньше, hex, и сказано, чего не хватает
    audioview._mm = False
    v = viewer.ViewerWindow(one, w)
    assert v.mode == "hex" and "QtMultimedia" in v.statusBar().currentMessage() and not v.a_img.isEnabled()
    v.close()
    audioview._mm = None
    if not audioview.available():
        print("audioview skip (нет QtMultimedia)")
        sys.exit(0)

    def wait(ms):
        """Не QTest.qWait: тот держит GIL, а поток звука Qt ждёт его при остановке — взаимная блокировка.
        В программе её нет: app.exec, диалоги и меню GIL отпускают."""
        loop = QEventLoop()
        QTimer.singleShot(ms, loop.quit)
        loop.exec()

    def until(cond, what, sec=10):
        t = time.monotonic()
        while not cond():
            assert time.monotonic() - t < sec, what
            wait(20)

    ended = lambda x: x.player.mediaStatus() == audioview._mm.QMediaPlayer.EndOfMedia
    v = viewer.ViewerWindow(one, w)
    v.show()
    a = v.audio
    assert v.mode == "audio" and v.stack.currentWidget() is a
    until(lambda: a.playing() and a.player.position() > 100, "не играет")
    assert a.seek.maximum() == 90_000 and a.total.text() == "1:30" and a.title.text() == "1.wav"
    assert "128 кбит/с" in v.statusBar().currentMessage(), v.statusBar().currentMessage()
    key = lambda k, m=Qt.NoModifier: QTest.keyClick(a, k, m)
    key(Qt.Key_Space)
    assert not a.playing()
    key(Qt.Key_Home); key(Qt.Key_Right); key(Qt.Key_Right, Qt.ShiftModifier); key(Qt.Key_Left)
    until(lambda: abs(a.player.position() - 30_000) < 500, a.player.position())
    key(Qt.Key_Left, Qt.ShiftModifier); key(Qt.Key_Left, Qt.ShiftModifier)
    until(lambda: a.player.position() == 0, "перемотка за начало")
    key(Qt.Key_Down)
    assert a.vol.value() == 75 and 0 < a.out.volume() < 0.75
    key(Qt.Key_M); assert a.out.isMuted()
    key(Qt.Key_Up); assert not a.out.isMuted() and a.vol.value() == 80
    key(Qt.Key_Down)
    # теги, обложка — рядом с файлом
    im = QImage(40, 40, QImage.Format_RGB32); im.fill(QColor("red")); im.save(os.path.join(d, "Cover.PNG"))
    a.show_tags({"title": "Ïåñíÿ", "artist": "<b>x</b>", "album": "A", "year": "1999", "track": "3"}, None)
    assert a.title.text() == "Песня" and a.album.text() == "A, 1999, трек 3" and a.artist.textFormat() == Qt.PlainText
    assert not a.cover.pix.isNull()
    v.grab()
    # hex и обратно — тот же трек с того же места
    key(Qt.Key_Right)
    until(lambda: a.player.position() == 5_000, "5 с")
    v.set_mode("hex"); v.set_mode("audio")
    assert a.player.position() == 5_000
    v.find(); assert "искать нечего" in v.statusBar().currentMessage()
    # второй проигрыватель — первый на паузу
    key(Qt.Key_Space); assert a.playing()
    v2 = viewer.ViewerWindow(hidden, w)
    assert v2.mode == "audio" and not a.playing()                       # и узнан по содержимому
    v2.close()
    # N — следующий (текст пропущен), курсор в панели следом; без «подряд» доиграл и стоит
    key(Qt.Key_N)
    assert v.path == two and L.current_path() == two
    until(lambda: ended(a), "не доиграл")
    wait(100)
    assert v.path == two
    key(Qt.Key_A); key(Qt.Key_Space)                                    # «подряд» — сам перейдёт дальше
    until(lambda: v.path == last and a.playing(), "не перешёл")
    key(Qt.Key_N)
    assert v.path == last and "последний" in v.statusBar().currentMessage()
    v.close()
    assert not a.playing() and a.player.source().isEmpty()
    assert Settings(conf)["player"] == {"volume": 75, "next": True}

    # с сервера / из архива — только этот файл
    v = viewer.ViewerWindow(two, w, title="arc:/x.zip#/2.wav")
    assert v.mode == "audio" and not v.audio.b_next.isEnabled()
    until(lambda: ended(v.audio), "не доиграл")
    wait(100)
    assert v.path == two
    v.close()
    # битый и пустой
    v = viewer.ViewerWindow(bad, w)
    until(lambda: v.mode == "hex", "битый")
    assert "не проигрывается" in v.statusBar().currentMessage() and not v.a_img.isEnabled()
    v.close()
    v = viewer.ViewerWindow(empty, w)
    assert v.mode != "audio"
    v.close()
    print("audioview ok")
finally:
    shutil.rmtree(tmp, ignore_errors=True)
