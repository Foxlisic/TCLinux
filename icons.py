"""Иконки по типу файла.

Тип определяется через базу MIME-типов freedesktop (QMimeDatabase) — по имени/расширению,
без чтения содержимого, поэтому быстро. Дальше два режима:
  theme  — иконка из системной темы (Adwaita, Breeze, Papirus…): mp3 → audio-x-mpeg, …
  badges — свои цветные метки с расширением, рисуются QPainter'ом.
Если в теме иконки нет, режим theme сам откатывается на метку.
"""
import os
import stat

from PySide6.QtCore import QMimeDatabase, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPixmap

COLORS = {
    "audio": "#8E44AD", "video": "#C0392B", "image": "#27AE60", "text": "#7F8C8D",
    "code": "#2471A3", "doc": "#1F5FBF", "archive": "#A0522D", "exec": "#D35400",
    "other": "#95A5A6",
}
ARCHIVE_HINTS = ("zip", "tar", "rar", "7z", "xz", "bzip", "gzip", "zstd", "lzma", "lz4",
                 "compressed", "archive", "cpio", "iso9660", "cd-image", "debian", "rpm")
DOC_HINTS = ("pdf", "msword", "wordprocessing", "opendocument", "spreadsheet", "ms-excel",
             "presentation", "powerpoint", "rtf", "epub", "djvu")
EXEC_TYPES = ("application/x-executable", "application/x-pie-executable",
              "application/x-sharedlib", "application/x-shellscript",
              "application/vnd.appimage", "application/x-msdownload")
FALLBACK_THEMES = ("Adwaita", "breeze", "Papirus", "elementary", "Yaru", "Mint-Y", "hicolor")


def category(mime_name: str, is_text: bool, executable: bool) -> str:
    top = mime_name.split("/")[0]
    if top in ("audio", "video", "image"):
        return top
    if any(h in mime_name for h in ARCHIVE_HINTS):
        return "archive"
    if any(h in mime_name for h in DOC_HINTS):
        return "doc"
    if mime_name in EXEC_TYPES or executable:
        return "exec"
    if is_text:
        return "code" if (mime_name.startswith("text/x-") or "script" in mime_name
                          or mime_name.endswith(("json", "xml", "yaml", "toml"))) else "text"
    return "other"


class Icons:
    def __init__(self, mode: str = "theme"):
        self.mode = mode
        self.db = QMimeDatabase()
        self.cache: dict[str, QIcon] = {}
        if not QIcon.themeName():          # голый WM без настроенной темы — найдём хоть какую-то
            for t in FALLBACK_THEMES:
                if os.path.isdir(f"/usr/share/icons/{t}"):
                    QIcon.setThemeName(t)
                    break
        self.folder = self._theme("folder") or self._badge("other", "", folder=True)

    def set_mode(self, mode: str):
        if mode != self.mode:
            self.mode = mode
            self.cache.clear()

    def for_file(self, name: str, mode: int) -> QIcon:
        executable = bool(mode & 0o111) and stat.S_ISREG(mode)
        mime = self.db.mimeTypeForFile(name, QMimeDatabase.MatchExtension)
        mname = mime.name()
        ext = os.path.splitext(name)[1].lstrip(".").upper()[:4]   # у ".bashrc" расширения нет
        plain = mname == "application/octet-stream"
        key = f"{self.mode}|{mname}|{executable and plain}|{ext if self.mode == 'badges' or plain else ''}"
        icon = self.cache.get(key)
        if icon is not None:
            return icon

        icon = None
        if self.mode == "theme":
            names = ["application-x-executable"] if executable and plain else []
            names += [mime.iconName(), mime.genericIconName(), "text-x-generic" if mime.inherits("text/plain") else ""]
            icon = self._theme(*names)
        if icon is None:
            cat = category(mname, mime.inherits("text/plain"), executable)
            icon = self._badge(cat, ext or ("EXE" if cat == "exec" else ""))
        self.cache[key] = icon
        return icon

    @staticmethod
    def _theme(*names):
        for n in names:
            if n and QIcon.hasThemeIcon(n):
                return QIcon.fromTheme(n)
        return None

    @staticmethod
    def _badge(cat: str, label: str, folder: bool = False) -> QIcon:
        """Листок с загнутым уголком цвета категории и расширением на нём."""
        s = 64                                  # рисуем крупно — Qt сам уменьшит
        pm = QPixmap(s, s)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        color = QColor("#E0B040" if folder else COLORS[cat])
        if folder:
            p.setBrush(color.darker(115))
            p.setPen(Qt.NoPen)
            p.drawRoundedRect(QRectF(4, 10, 26, 12), 3, 3)
            p.setBrush(color)
            p.drawRoundedRect(QRectF(4, 16, 56, 40), 4, 4)
        else:
            fold = 16
            path = QPainterPath()
            path.moveTo(10, 2)
            path.lineTo(s - 10 - fold, 2)
            path.lineTo(s - 10, 2 + fold)
            path.lineTo(s - 10, s - 2)
            path.lineTo(10, s - 2)
            path.closeSubpath()
            p.setPen(Qt.NoPen)
            p.setBrush(color)
            p.drawPath(path)
            p.setBrush(color.lighter(140))     # загнутый уголок
            corner = QPainterPath()
            corner.moveTo(s - 10 - fold, 2)
            corner.lineTo(s - 10 - fold, 2 + fold)
            corner.lineTo(s - 10, 2 + fold)
            corner.closeSubpath()
            p.drawPath(corner)
            if label:
                f = QFont("DejaVu Sans")
                f.setBold(True)
                f.setPixelSize({1: 26, 2: 24, 3: 18}.get(len(label), 14))
                p.setFont(f)
                p.setPen(QColor("white"))
                p.drawText(QRectF(8, 22, s - 16, 36), Qt.AlignCenter, label)
        p.end()
        return QIcon(pm)
