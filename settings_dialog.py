"""Конфигурация -> Настройки."""
from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFontComboBox,
                               QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit,
                               QPushButton, QSpinBox, QSystemTrayIcon, QVBoxLayout)

import theme
from settings import auto_editor, find_terminal


def font_row(family: str, size: int, mono_only: bool):
    combo = QFontComboBox()
    if mono_only:
        combo.setFontFilters(QFontComboBox.MonospacedFonts)
    combo.setCurrentFont(QFont(family) if family else QFontDatabase.systemFont(QFontDatabase.FixedFont))
    spin = QSpinBox()
    spin.setRange(6, 40)
    spin.setValue(size)
    spin.setSuffix(" pt")
    row = QHBoxLayout()
    row.addWidget(combo, 1)
    row.addWidget(spin)
    return row, combo, spin


class SettingsDialog(QDialog):
    def __init__(self, settings: dict, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Настройки")
        self.resize(560, 0)

        # --- редактор ---
        self.editor = QLineEdit(settings["editor"])
        self.editor.setPlaceholderText(f"авто: {auto_editor()}")
        browse = QPushButton("Обзор…")
        browse.clicked.connect(self._browse)
        erow = QHBoxLayout()
        erow.addWidget(self.editor, 1)
        erow.addWidget(browse)
        self.term = QCheckBox("Запускать в терминале (для vim, nano, micro…)")
        self.term.setChecked(settings["editor_terminal"])
        hint = QLabel("Путь к файлу допишется в конец команды. Если нужно в другое место — "
                      "используй <code>{file}</code>, например <code>code -g {file}</code>.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: gray;")
        g1 = QGroupBox("Редактор (F4)")
        l1 = QVBoxLayout(g1)
        l1.addLayout(erow)
        l1.addWidget(self.term)
        l1.addWidget(hint)

        # --- терминал ---
        self.terminal = QLineEdit(settings.get("terminal", ""))
        t = find_terminal()
        self.terminal.setPlaceholderText(f"авто: {t[0]}" if t else "авто: не найден — впиши, например, konsole")
        g0 = QGroupBox("Терминал (F2) и консоль")
        l0 = QVBoxLayout(g0)
        l0.addWidget(self.terminal)

        self.lines = QSpinBox()
        self.lines.setRange(100, 200_000)
        self.lines.setSingleStep(1000)
        self.lines.setValue(settings.get("console_lines", 10000))
        self.lines.setSuffix(" строк")
        self.lines.setToolTip("Более старый вывод забывается. Действует со следующего запуска консоли")
        crow = QHBoxLayout()
        crow.addWidget(QLabel("Консоль (Ctrl+O) помнит последние"))
        crow.addWidget(self.lines)
        crow.addStretch(1)
        l0.addLayout(crow)
        self.in_console = QCheckBox("Команды плагинов (make, git pull и push) — в консоли, а не в терминале")
        self.in_console.setChecked(settings.get("plugins_in_console", True))
        l0.addWidget(self.in_console)

        # --- шрифты ---
        prow, self.pfont, self.psize = font_row(settings["panel_font"], settings["panel_font_size"], False)
        vrow, self.vfont, self.vsize = font_row(settings["viewer_font"], settings["viewer_font_size"], True)
        g2 = QGroupBox("Вид")
        l2 = QFormLayout(g2)
        self.theme = QComboBox()
        for key, title in theme.MODES:
            self.theme.addItem(title, key)
        self.theme.setCurrentIndex(max(0, self.theme.findData(settings.get("theme", "system"))))
        self.theme.setToolTip("«Как в системе» — следует за светлой/тёмной темой рабочего стола")
        l2.addRow("Тема:", self.theme)
        l2.addRow("Панели:", prow)
        l2.addRow("Просмотр (F3):", vrow)
        self.icons = QComboBox()
        self.icons.addItem("Системная тема", "theme")
        self.icons.addItem("Цветные метки с расширением", "badges")
        self.icons.setCurrentIndex(max(0, self.icons.findData(settings["icons"])))
        l2.addRow("Иконки файлов:", self.icons)
        self.tray = QCheckBox("Сворачивать в системный трей")
        self.tray.setChecked(settings["minimize_to_tray"])
        if not QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.setEnabled(False)
            self.tray.setToolTip("Трей недоступен (в GNOME нужно расширение AppIndicator)")
        l2.addRow("", self.tray)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        lay = QVBoxLayout(self)
        lay.addWidget(g1)
        lay.addWidget(g0)
        lay.addWidget(g2)
        g3 = QGroupBox("Базы данных")
        l3 = QFormLayout(g3)
        self.log_name = QLineEdit(settings.get("log_name", ""))
        self.log_name.setPlaceholderText("например: Сергей Иванов")
        l3.addRow("Подпись в журнале изменений:", self.log_name)
        hint3 = QLabel("Пишется в журнал tclinux_ddl_log рядом с пользователем БД при каждом изменении структуры.")
        hint3.setWordWrap(True)
        hint3.setStyleSheet("color: gray;")
        l3.addRow(hint3)
        lay.addWidget(g3)
        lay.addStretch(1)
        lay.addWidget(buttons)

    def _browse(self):
        path, _ = QFileDialog.getOpenFileName(self, "Выбрать редактор", "/usr/bin")
        if path:
            self.editor.setText(path)

    def values(self) -> dict:
        return {
            "editor": self.editor.text().strip(),
            "editor_terminal": self.term.isChecked(),
            "terminal": self.terminal.text().strip(),
            "console_lines": self.lines.value(),
            "plugins_in_console": self.in_console.isChecked(),
            "panel_font": self.pfont.currentFont().family(),
            "panel_font_size": self.psize.value(),
            "viewer_font": self.vfont.currentFont().family(),
            "viewer_font_size": self.vsize.value(),
            "theme": self.theme.currentData(),
            "icons": self.icons.currentData(),
            "log_name": self.log_name.text().strip(),
            "minimize_to_tray": self.tray.isChecked(),
        }
