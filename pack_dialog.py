"""Окно «Упаковать» (Alt+F5 / Ctrl+F5): куда (адрес архива) и формат. Сама упаковка — arcwrite.Packer."""
import posixpath

from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit,
                               QVBoxLayout)

import arcwrite


def default_name(sources, cwd):
    """Как в TC: один файл — его имя без расширения, иначе — имя текущего каталога."""
    if len(sources) == 1:
        base = posixpath.basename(sources[0].rstrip("/"))
        stem = arcwrite.strip_suffix(base)
        if stem == base and "." in base[1:]:
            stem = base.rsplit(".", 1)[0]
        return stem or "archive"
    return posixpath.basename(cwd.rstrip("/")) or "archive"


class PackDialog(QDialog):
    def __init__(self, parent, what: str, folder_uri: str, name: str, suffix: str = ".zip"):
        super().__init__(parent)
        self.setWindowTitle("Упаковать")
        self.setMinimumWidth(620)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(f"Упаковать {what} в архив:"))
        form = QFormLayout()
        self.fmt = QComboBox()
        for title, suf in arcwrite.CHOICES:
            self.fmt.addItem(title, suf)
        i = max(0, self.fmt.findData(suffix))
        self.fmt.setCurrentIndex(i)
        self.target = QLineEdit(folder_uri.rstrip("/") + "/" + name + self.fmt.itemData(i))
        form.addRow("&Архив:", self.target)
        form.addRow("&Формат:", self.fmt)
        lay.addLayout(form)
        hint = QLabel("Архив уже есть — файлы добавятся в него (совпадения имён — спрошу). Старый архив "
                      "подменяется новым только целиком собранным: ошибка или «Отмена» его не испортят.")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        bb = QDialogButtonBox(QDialogButtonBox.Cancel)
        ok = bb.addButton("&Упаковать", QDialogButtonBox.AcceptRole)
        ok.setDefault(True)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.fmt.currentIndexChanged.connect(self._fmt_changed)
        self.target.setFocus()
        t = self.target.text()
        start = t.rfind("/") + 1
        self.target.setSelection(start, len(t) - start - len(self.fmt.itemData(i)))

    def _fmt_changed(self, _i):
        t = self.target.text()
        folder, _, name = t.rpartition("/")
        name = arcwrite.strip_suffix(name) + self.fmt.currentData()
        self.target.setText((folder + "/" if folder or t.startswith("/") else "") + name)

    def value(self) -> str:
        return self.target.text().strip()
