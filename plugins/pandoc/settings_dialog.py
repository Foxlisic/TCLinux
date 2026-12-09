"""Настройки Pandoc PDF: движок, шрифт (pandoc + LaTeX), CSS (weasyprint)."""
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel,
                               QLineEdit, QPlainTextEdit, QPushButton, QVBoxLayout)

from . import engine


class SettingsDialog(QDialog):
    def __init__(self, ctx):
        super().__init__(ctx.window)
        self.ctx = ctx
        self.setWindowTitle("Pandoc PDF — настройки")
        self.resize(720, 620)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.engine = QComboBox()
        for key, title in engine.ENGINES.items():
            self.engine.addItem(title, key)
        self.engine.setCurrentIndex(max(0, self.engine.findData(ctx.get("engine", "pandoc"))))
        form.addRow("&Движок:", self.engine)
        self.found = QLabel()
        self.found.setWordWrap(True)
        form.addRow("", self.found)
        self.font = QLineEdit(ctx.get("font", engine.DEFAULT_FONT))
        self.font.setPlaceholderText(engine.DEFAULT_FONT)
        self.font.setToolTip("Основной шрифт для pandoc + LaTeX (нужен с кириллицей). Мимо — шрифт LaTeX "
                             "по умолчанию, русские буквы могут пропасть.")
        form.addRow("&Шрифт (pandoc):", self.font)
        lay.addLayout(form)

        row = QHBoxLayout()
        self.css_label = QLabel("&CSS (weasyprint; пусто — стандартный):")
        row.addWidget(self.css_label, 1)
        self.reset = QPushButton("Стандартный &CSS")
        self.reset.setAutoDefault(False)
        self.reset.clicked.connect(lambda: self.css.setPlainText(engine.default_css()))
        row.addWidget(self.reset)
        lay.addLayout(row)
        self.css = QPlainTextEdit(ctx.get("css", "") or engine.default_css())
        self.css.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        self.css_label.setBuddy(self.css)
        lay.addWidget(self.css, 1)

        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.save)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.engine.currentIndexChanged.connect(lambda _i: self._update())
        self._update()

    def _update(self):
        eng = self.engine.currentData()
        ok, bad = self.ctx.color("ok"), self.ctx.color("error")

        def mark(name, path):
            return f"<span style='color:{ok if path else bad}'>{'✓' if path else '✗'} {name}</span>"
        latex = engine.find_latex()
        parts = [mark("pandoc", engine.find_pandoc()),
                 mark(f"LaTeX ({latex})" if latex else "LaTeX (xelatex/lualatex)", latex),
                 mark("weasyprint", engine.find_weasyprint())]
        miss = engine.check(eng)
        text = " &nbsp; ".join(parts)
        if miss:
            text += "<br>" + miss.replace("\n", "<br>")
        elif eng == "pandoc" and not latex:
            text += "<br>LaTeX нет — pandoc напечатает через weasyprint (с CSS ниже)."
        self.found.setText(text)
        uses_css = eng == "weasyprint" or not latex
        for w in (self.css, self.css_label, self.reset):
            w.setEnabled(uses_css)
        self.font.setEnabled(eng == "pandoc" and bool(latex))

    def save(self):
        css = self.css.toPlainText()
        self.ctx.set("engine", self.engine.currentData())
        self.ctx.set("font", self.font.text().strip() or engine.DEFAULT_FONT)
        # стандартный не храним — пусть обновляется вместе с плагином
        self.ctx.set("css", "" if css.strip() == engine.default_css().strip() else css)
        self.accept()
