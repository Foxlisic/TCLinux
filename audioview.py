"""Музыка в просмотрщике F3 (вид «4»): MP3, WAV, FLAC, OGG, Opus, M4A… — силами Qt Multimedia.

- F3 сразу играет; окно закрыли — замолчала. Второй проигрыватель ставит первый на паузу.
- Пробел — пауза, ←/→ — 5 с (с Shift — 30 с), Home — сначала, ↑/↓ или колесо — громкость, M — без звука,
  N/P — соседние в папке, A — играть подряд. Громкость и «подряд» запоминаются.
- Русские теги старых MP3 (cp1251, записанные как latin-1) чинятся; обложка — из файла или cover.jpg рядом.

QtMultimedia — отдельный пакет в дистрибутивах: нет его — available() вернёт False, файл откроется в hex.
Модуль тяжёлый (тянет FFmpeg), поэтому загружается только на первом музыкальном файле.

Форматы из плагинов (API 9): плагин в рабочем потоке превращает файл в PCM, мы пишем его во временный WAV
и играем как обычный файл — поэтому перемотка, громкость и «подряд» у них те же. Мелодий в файле несколько —
список над шкалой, PgUp/PgDn.
"""
import os
import re
import tempfile
import threading
import traceback
import wave
import weakref

from PySide6.QtCore import QEvent, QLoggingCategory, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QIcon, QPainter, QPalette, QPixmap
from PySide6.QtWidgets import (QCheckBox, QComboBox, QHBoxLayout, QLabel, QSizePolicy, QSlider, QStyle,
                               QStyleOptionSlider, QToolButton, QVBoxLayout, QWidget)

EXT = {"mp3", "mp2", "wav", "flac", "ogg", "oga", "opus", "m4a", "m4b", "aac", "wma", "aif", "aiff", "aifc",
       "ape", "wv", "ac3", "mka", "spx", "tta"}
COVERS = ("cover", "folder", "front", "albumart")
COVER_MAX = 20 << 20                 # файл обложки больше — не читаем
STEP, BIG_STEP = 5_000, 30_000       # перемотка, мс
RENDER_MAX = 2 * 3600               # с: больше плагин за раз не насчитает — страховка от бесконечной мелодии
NO_MODULE = ("нет модуля QtMultimedia: sudo apt install python3-pyside6.qtmultimedia "
             "(или pip install PySide6)")

_mm = None                           # модуль QtMultimedia; False — не загрузился
_views = weakref.WeakSet()


def available():
    global _mm
    if _mm is None:
        # сведения о каждом файле FFmpeg печатает в терминал — оставляем только предупреждения
        QLoggingCategory.setFilterRules("qt.multimedia.*.info=false\nqt.multimedia.*.debug=false")
        try:
            from PySide6 import QtMultimedia
            _mm = QtMultimedia
        except ImportError:          # нет пакета или системной библиотеки (libpulse…)
            _mm = False
    return bool(_mm)


def is_audio(path, sample=b""):
    """По расширению или по сигнатуре — музыка."""
    name = path.rsplit("/", 1)[-1]
    if "." in name and name.rsplit(".", 1)[-1].lower() in EXT:
        return True
    if sample[:4] == b"OggS":
        return b"theora" not in sample[:4096]
    return sample[:3] == b"ID3" or sample[:4] == b"fLaC" or sample[:4] == b"RIFF" and sample[8:12] == b"WAVE"


def fix_tag(s):
    """«Ñòàðàÿ ïåñíÿ» -> «Старая песня»: cp1251, прочитанная как latin-1. Настоящую латиницу
    (Motörhead, Été) не трогаем: там буквы с диакритикой не идут по три подряд и их меньшинство."""
    s = str(s or "").strip()
    letters = [c for c in s if c.isalpha()]
    high = [c for c in letters if "\xc0" <= c <= "\xff"]
    if not re.search("[\xc0-\xff]{3}", s) or len(high) * 2 <= len(letters):
        return s
    try:
        return s.encode("latin-1").decode("cp1251")
    except UnicodeError:
        return s


def clock(ms):
    s = max(0, int(ms)) // 1000
    return f"{s // 3600}:{s // 60 % 60:02}:{s % 60:02}" if s >= 3600 else f"{s // 60}:{s % 60:02}"


class JumpSlider(QSlider):
    """Щелчок по дорожке — сразу туда, а не на «страницу»."""

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            opt = QStyleOptionSlider()
            self.initStyleOption(opt)
            handle = self.style().subControlRect(QStyle.CC_Slider, opt, QStyle.SC_SliderHandle, self)
            if not handle.contains(e.position().toPoint()):
                half = handle.width() // 2
                self.setValue(QStyle.sliderValueFromPosition(self.minimum(), self.maximum(),
                                                             int(e.position().x()) - half,
                                                             max(1, self.width() - handle.width())))
                self.sliderMoved.emit(self.value())
        super().mousePressEvent(e)


class Cover(QLabel):
    """Обложка вписана в отведённое место; нет её — нота."""

    def __init__(self):
        super().__init__(alignment=Qt.AlignCenter)
        self.setMinimumSize(120, 120)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        self.pix = QPixmap()
        self.set_image(None)

    def set_image(self, img):
        self.pix = QPixmap.fromImage(img) if img is not None and not img.isNull() else QPixmap()
        self._fit()

    def _fit(self):
        if self.pix.isNull():
            f = self.font()
            f.setPixelSize(max(48, min(160, self.height() // 2)))
            self.setFont(f)
            self.setText("♪")
            return
        k = self.devicePixelRatioF()
        side = self.size().boundedTo(self.pix.size() * 2) * k      # маленькую — не больше чем вдвое
        p = self.pix.scaled(side, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        p.setDevicePixelRatio(k)
        self.setPixmap(p)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit()


class Rendering(threading.Thread):
    """Открыть файл плагином и записать мелодию во временный WAV. Итог — сигналами AudioView."""

    def __init__(self, view, fmt, path, reader=None, track=None):
        super().__init__(daemon=True, name="tclinux: music")
        self.view, self.fmt, self.path, self.reader, self.track = view, fmt, path, reader, track
        self.stop, self.wav = threading.Event(), ""

    def _tell(self, signal, *args):
        if not self.stop.is_set():
            try:
                getattr(self.view, signal).emit(self, *args)
            except RuntimeError:                      # окно уже закрыли
                self.stop.set()

    def run(self):
        try:
            if self.reader is None:
                self.reader = self.fmt.open(self.path)
                if not list(self.reader.tracks):
                    raise ValueError("в файле нет ни одной мелодии")
                self.track = max(0, min(int(getattr(self.reader, "first", 0)), len(self.reader.tracks) - 1))
            self._tell("opened")
            self._render()
        except (ValueError, OSError) as e:
            self._tell("broken", str(getattr(e, "strerror", None) or e))
        except Exception as e:                        # noqa: BLE001 — код плагина
            traceback.print_exc()
            self._tell("broken", f"ошибка плагина «{self.fmt.plugin_id}»: {type(e).__name__}: {e}")

    def _render(self):
        rate = int(self.reader.rate)
        want = max(1.0, float(self.reader.tracks[self.track].seconds)) * rate * 4
        fd, self.wav = tempfile.mkstemp(prefix="tclinux-", suffix=".wav")
        done, shown = 0, -1
        try:
            with os.fdopen(fd, "wb") as f, wave.open(f, "wb") as out:
                out.setnchannels(2)
                out.setsampwidth(2)
                out.setframerate(rate)
                for pcm in self.reader.render(self.track):
                    if self.stop.is_set():
                        break
                    out.writeframesraw(pcm)
                    done += len(pcm)
                    if done > RENDER_MAX * rate * 4:
                        break
                    percent = min(99, int(done * 100 / want))
                    if percent != shown:
                        shown = percent
                        self._tell("progress", percent)
            if not done and not self.stop.is_set():
                raise ValueError("мелодия пустая")
        except BaseException:
            self.cancel()
            raise
        if self.stop.is_set():
            self.cancel()
        else:
            self._tell("ready")

    def cancel(self):
        """Остановить и убрать временный файл (можно звать и после окончания)."""
        self.stop.set()
        if self.wav:
            try:
                os.unlink(self.wav)
            except OSError:
                pass


class AudioView(QWidget):
    changed = Signal()               # обновить строку состояния
    navigate = Signal(int, bool)     # +1 / -1 — соседний файл; True — сам, по окончании трека
    failed = Signal(str)             # не открылся
    # от Rendering, из рабочего потока (первый аргумент — он сам: ответы прошлого файла отбрасываем)
    opened = Signal(object)
    progress = Signal(object, int)
    ready = Signal(object)
    broken = Signal(object, str)

    def __init__(self, prefs=None, parent=None):
        """prefs — словарь {"volume": 0…100, "next": bool}, который меняем на месте."""
        super().__init__(parent)
        self.prefs = prefs if prefs is not None else {"volume": 80, "next": False}
        self.player = self.out = self.devices = None
        self.path, self.info, self.name = "", "", ""
        self.fmt, self.job, self.tracks = None, None, []      # формат из плагина
        self.opened.connect(self._opened)
        self.progress.connect(lambda job, n: self.note.setText(f"Готовлю звук… {n}%") if job is self.job else None)
        self.ready.connect(self._ready)
        self.broken.connect(lambda job, why: self.failed.emit(why) if job is self.job else None)
        self.setFocusPolicy(Qt.StrongFocus)

        self.cover = Cover()
        self.title, self.artist, self.album = QLabel(), QLabel(), QLabel()
        for lb, k, bold in ((self.title, 1.6, True), (self.artist, 1.2, False), (self.album, 1.0, False)):
            f = lb.font()
            f.setPointSizeF(max(1.0, f.pointSizeF()) * k)
            f.setBold(bold)
            lb.setFont(f)
            lb.setAlignment(Qt.AlignCenter)
            lb.setWordWrap(True)
            lb.setTextFormat(Qt.PlainText)        # теги чужие — никакой разметки
        self.note = QLabel(alignment=Qt.AlignCenter)
        self.note.hide()

        self.songs = QComboBox()                  # мелодии в одном файле
        self.songs.setFocusPolicy(Qt.NoFocus)
        self.songs.activated.connect(self.play_track)
        self.songs.hide()

        self.seek = JumpSlider(Qt.Horizontal)
        self.seek.sliderMoved.connect(self.seek_to)
        self.now, self.total = QLabel("0:00"), QLabel("0:00")
        self.b_prev = self._button(QStyle.SP_MediaSkipBackward, "Предыдущий (P)", lambda: self.navigate.emit(-1, False))
        self.b_play = self._button(QStyle.SP_MediaPlay, "Пуск / пауза (Пробел)", self.toggle)
        self.b_next = self._button(QStyle.SP_MediaSkipForward, "Следующий (N)", lambda: self.navigate.emit(1, False))
        self.b_mute = self._button(QStyle.SP_MediaVolume, "Без звука (M)", self.toggle_mute)
        self.vol = JumpSlider(Qt.Horizontal)
        self.vol.setRange(0, 100)
        self.vol.setFixedWidth(130)
        self.vol.setValue(max(0, min(100, int(self.prefs.get("volume", 80)))))
        self.vol.setToolTip("Громкость (↑/↓, колесо)")
        self.vol.valueChanged.connect(self._volume)
        self.follow = QCheckBox("Подряд")
        self.follow.setToolTip("После трека играть следующий в папке (A)")
        self.follow.setChecked(bool(self.prefs.get("next")))
        self.follow.toggled.connect(lambda on: self.prefs.__setitem__("next", on))
        for w in (self.seek, self.vol, self.follow):
            w.setFocusPolicy(Qt.NoFocus)          # клавиши — всегда проигрывателю

        line = QHBoxLayout()
        for w in (self.now, self.seek, self.total):
            line.addWidget(w, 1 if w is self.seek else 0)
        row = QHBoxLayout()
        row.addWidget(self.follow)
        row.addStretch(1)
        for w in (self.b_prev, self.b_play, self.b_next):
            row.addWidget(w)
        row.addStretch(1)
        row.addWidget(self.b_mute)
        row.addWidget(self.vol)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 16)
        lay.setSpacing(8)
        lay.addWidget(self.cover, 1)
        for w in (self.title, self.artist, self.album, self.note):
            lay.addWidget(w)
        lay.addWidget(self.songs, 0, Qt.AlignHCenter)
        lay.addLayout(line)
        lay.addLayout(row)

    def _button(self, icon, tip, fn):
        b = QToolButton(autoRaise=True, toolTip=tip)
        b.setIconSize(b.iconSize() * 1.5)
        self._icon(b, icon)
        b.setFocusPolicy(Qt.NoFocus)
        b.clicked.connect(lambda _=False: fn())
        return b

    def _icon(self, b, icon):
        """Системный значок цветом текста: сам он чёрный и на тёмной теме не виден."""
        b.setProperty("sp", icon.value)
        out = QIcon()
        for mode, group in ((QIcon.Normal, QPalette.Active), (QIcon.Disabled, QPalette.Disabled)):
            pm = self.style().standardIcon(icon).pixmap(b.iconSize(), self.devicePixelRatioF())
            p = QPainter(pm)
            p.setCompositionMode(QPainter.CompositionMode_SourceIn)
            p.fillRect(pm.rect(), self.palette().color(group, QPalette.WindowText))
            p.end()
            out.addPixmap(pm, mode)
        b.setIcon(out)

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() == QEvent.PaletteChange and hasattr(self, "b_mute"):
            for b in (self.b_prev, self.b_play, self.b_next, self.b_mute):
                self._icon(b, QStyle.StandardPixmap(b.property("sp")))

    # ---------- загрузка ----------
    def _create(self):
        self.player = _mm.QMediaPlayer(self)
        self.out = _mm.QAudioOutput(self)
        self.player.setAudioOutput(self.out)
        self.devices = _mm.QMediaDevices(self)
        self.devices.audioOutputsChanged.connect(self._device)      # воткнули наушники — звук туда
        self.player.positionChanged.connect(self._position)
        self.player.durationChanged.connect(self._duration)
        self.player.playbackStateChanged.connect(self._state)
        self.player.metaDataChanged.connect(self._meta)
        self.player.mediaStatusChanged.connect(self._status)
        self.player.errorOccurred.connect(self._error)
        self._volume(self.vol.value())
        self._device()
        _views.add(self)

    def load(self, path, name, neighbours=True, fmt=None):
        """Открыть и играть. fmt — формат из плагина. Ошибка придёт позже сигналом failed."""
        self._drop_job()
        self.fmt, self.tracks = fmt, []
        self.songs.hide()
        if self.player is None:
            self._create()
        self.path, self.name = path, name
        self.b_prev.setEnabled(neighbours)
        self.b_next.setEnabled(neighbours)
        self.follow.setEnabled(neighbours)
        self._position(0)
        self._duration(0)
        self.show_tags({}, None)
        self._device()
        if fmt is not None:
            self.player.stop()
            self.player.setSource(QUrl())
            self._start(Rendering(self, fmt, path))
            return
        self.player.setSource(QUrl.fromLocalFile(os.path.abspath(path)))
        self.play()

    # ---------- форматы из плагинов ----------
    def _start(self, job):
        self.job = job
        self.note.setText("Готовлю звук…")
        self.note.show()
        job.start()

    def _drop_job(self):
        if self.job is not None:
            self.job.cancel()
            self.job = None

    def _opened(self, job):
        if job is not self.job:
            return
        if not self.tracks:
            self.tracks = list(job.reader.tracks)
            self.songs.clear()
            self.songs.addItems([f"{i}. {t.title or 'без названия'} — {clock(t.seconds * 1000)}"
                                 for i, t in enumerate(self.tracks, 1)])
            self.songs.setVisible(len(self.tracks) > 1)
        self.songs.setCurrentIndex(job.track)
        t = self.tracks[job.track]
        self.show_tags({"title": t.title, "artist": t.artist, "album": t.album,
                        "track": f"{job.track + 1} из {len(self.tracks)}" if len(self.tracks) > 1 else ""}, None)

    def _ready(self, job):
        if job is self.job:
            self._device()                        # убрать «Готовлю звук…»
            self.player.setSource(QUrl.fromLocalFile(job.wav))
            self.play()

    def play_track(self, n):
        """Другая мелодия того же файла."""
        job = self.job
        if job is None or not self.tracks or not 0 <= n < len(self.tracks):
            return
        self.player.stop()
        self.player.setSource(QUrl())
        self._drop_job()
        self._start(Rendering(self, self.fmt, self.path, job.reader, n))

    def step_track(self, delta):
        if self.job is not None and self.tracks:
            self.play_track(self.job.track + delta)

    def clear(self):
        """Замолчать и отпустить файл (окно закрывают)."""
        if self.player is not None:
            self.path = ""
            self.player.stop()
            self.player.setSource(QUrl())
            self._drop_job()
            _views.discard(self)

    # ---------- управление ----------
    def playing(self):
        return self.player is not None and self.player.playbackState() == _mm.QMediaPlayer.PlayingState

    def play(self):
        for v in list(_views):
            if v is not self and v.playing():
                v.player.pause()
        self.player.play()

    def toggle(self):
        if self.player is None:
            return
        if self.playing():
            self.player.pause()
        elif not self.player.source().isEmpty():      # звук ещё готовится — играть нечего
            self.play()

    def seek_to(self, ms):
        if self.player is None:
            return
        end = self.player.duration()
        self.player.setPosition(max(0, min(int(ms), end) if end > 0 else int(ms)))

    def skip(self, delta):
        if self.player is not None:
            self.seek_to(self.player.position() + delta)

    def toggle_mute(self):
        if self.out is not None:
            self.out.setMuted(not self.out.isMuted())
            self._icon(self.b_mute, QStyle.SP_MediaVolumeMuted if self.out.isMuted() else QStyle.SP_MediaVolume)

    def _volume(self, v):
        self.prefs["volume"] = v
        if self.out is not None:
            if self.out.isMuted() and v:
                self.toggle_mute()
            # слух логарифмический: без пересчёта вся регулировка была бы в первой четверти шкалы
            self.out.setVolume(_mm.QtAudio.convertVolume(v / 100, _mm.QtAudio.LogarithmicVolumeScale,
                                                         _mm.QtAudio.LinearVolumeScale))

    # ---------- сигналы проигрывателя ----------
    def _device(self):
        dev = _mm.QMediaDevices.defaultAudioOutput()
        self.note.setVisible(dev.isNull())
        self.note.setText("Не найдено устройство вывода звука" if dev.isNull() else "")
        if not dev.isNull() and self.out.device() != dev:
            self.out.setDevice(dev)

    def _position(self, ms):
        if not self.seek.isSliderDown():
            self.seek.setValue(int(ms))
        self.now.setText(clock(ms))

    def _duration(self, ms):
        self.seek.setRange(0, max(0, int(ms)))
        self.seek.setPageStep(BIG_STEP)
        self.total.setText(clock(ms))
        self._describe()

    def _state(self, _s):
        self._icon(self.b_play, QStyle.SP_MediaPause if self.playing() else QStyle.SP_MediaPlay)

    def _status(self, s):
        if s != _mm.QMediaPlayer.EndOfMedia or not self.path or not self.follow.isChecked():
            return
        if self.tracks and self.job is not None and self.job.track + 1 < len(self.tracks):
            job = self.job                        # сначала — остальные мелодии этого файла
            QTimer.singleShot(0, self, lambda: self.step_track(1) if self.job is job else None)
        elif self.follow.isEnabled():
            # не из сигнала: смена источника внутри него перезаходит в проигрыватель
            path = self.path
            QTimer.singleShot(0, self, lambda: self.navigate.emit(1, True) if self.path == path else None)

    def _error(self, _e, text):
        if self.path:
            path = self.path
            QTimer.singleShot(0, self, lambda: self.failed.emit(text or "не открылся") if self.path == path else None)

    def _meta(self):
        if self.fmt is not None:                  # временный WAV: названия — от плагина
            return
        md, K = self.player.metaData(), _mm.QMediaMetaData.Key

        def text(*keys):
            for k in keys:
                v = md.value(k)
                v = ", ".join(map(str, v)) if isinstance(v, (list, tuple)) else v
                if v:
                    return v
            return ""
        date = md.value(K.Date)
        year = date.date().year() if hasattr(date, "date") else 0
        cover = md.value(K.CoverArtImage)
        if cover is None or cover.isNull():
            cover = md.value(K.ThumbnailImage)
        self.show_tags({"title": text(K.Title), "artist": text(K.ContributingArtist, K.AlbumArtist, K.Author),
                        "album": text(K.AlbumTitle), "track": text(K.TrackNumber),
                        "year": str(year) if year > 1 else ""}, cover)

    # ---------- показ ----------
    def show_tags(self, tags, cover):
        self.title.setText(fix_tag(tags.get("title")) or self.name)
        self.artist.setText(fix_tag(tags.get("artist")))
        track = tags.get("track")
        self.album.setText(", ".join(x for x in (fix_tag(tags.get("album")), tags.get("year"),
                                                 f"трек {track}" if track else "") if x))
        self.artist.setVisible(bool(self.artist.text()))
        self.album.setVisible(bool(self.album.text()))
        self.cover.set_image(cover if cover is not None and not cover.isNull() else self._folder_cover())
        self._describe()

    def _folder_cover(self):
        folder = os.path.dirname(os.path.abspath(self.path)) if self.path else ""
        try:
            names = {n.lower(): n for n in os.listdir(folder)} if folder else {}
        except OSError:
            return None
        for base in COVERS:
            for ext in (".jpg", ".jpeg", ".png"):
                p = os.path.join(folder, names.get(base + ext, ""))
                try:
                    if base + ext in names and os.path.getsize(p) <= COVER_MAX:
                        return QPixmap(p).toImage()
                except OSError:
                    pass
        return None

    def _describe(self):
        """Формат и средний битрейт (по размеру файла: у VBR в заголовке его часто нет)."""
        parts = [os.path.splitext(self.name)[1][1:].upper()]
        ms = self.player.duration() if self.player is not None else 0
        if self.fmt is not None:
            parts = [self.fmt.title]
        if ms > 0 and self.path:
            parts.append(clock(ms))
        if ms > 0 and self.path and self.fmt is None:
            try:
                parts.append(f"{os.path.getsize(self.path) * 8 / ms:.0f} кбит/с")
            except OSError:
                pass
        self.info = "   |   ".join(p for p in parts if p)
        self.changed.emit()

    # ---------- клавиши / мышь ----------
    def wheelEvent(self, e):
        d = e.angleDelta().y()
        if d and not e.modifiers():
            self.vol.setValue(self.vol.value() + (5 if d > 0 else -5))
        e.accept()

    def keyPressEvent(self, e):
        k, mods = e.key(), e.modifiers() & ~Qt.KeypadModifier
        step = BIG_STEP if mods == Qt.ShiftModifier else STEP
        if mods in (Qt.NoModifier, Qt.ShiftModifier) and k in (Qt.Key_Left, Qt.Key_Right):
            self.skip(step if k == Qt.Key_Right else -step)
            return
        keys = {Qt.Key_Space: self.toggle, Qt.Key_MediaTogglePlayPause: self.toggle, Qt.Key_M: self.toggle_mute,
                Qt.Key_Home: lambda: self.seek_to(0), Qt.Key_A: self.follow.click,
                Qt.Key_PageDown: lambda: self.step_track(1), Qt.Key_PageUp: lambda: self.step_track(-1),
                Qt.Key_N: self.b_next.click, Qt.Key_P: self.b_prev.click,
                Qt.Key_MediaNext: self.b_next.click, Qt.Key_MediaPrevious: self.b_prev.click,
                Qt.Key_Up: lambda: self.vol.setValue(self.vol.value() + 5),
                Qt.Key_Down: lambda: self.vol.setValue(self.vol.value() - 5)}
        if mods == Qt.NoModifier and k in keys:
            if not (e.isAutoRepeat() and k in (Qt.Key_Space, Qt.Key_M, Qt.Key_A, Qt.Key_N, Qt.Key_P)):
                keys[k]()
            return
        super().keyPressEvent(e)
