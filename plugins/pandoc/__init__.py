"""Pandoc PDF: в просмотре F3 markdown-файла — «Файл → Сохранить как PDF (Pandoc)…».

Движок — в настройках плагина (Плагины → Управление плагинами → Pandoc PDF → Настройки…):
pandoc (через LaTeX) или weasyprint (HTML + свой CSS). Встроенное «Сохранить PDF» просмотрщика
(средствами Qt) работает и без этого плагина; здесь — для вёрстки получше.
"""
import os

from plugin_api import PluginError

from . import engine

MD = [".md", ".markdown", ".mdown", ".mkd", ".mkdn"]


def register(api):
    api.viewer_command("pdf", "Сохранить как PDF (&Pandoc)…", save_pdf, suffixes=MD)
    api.settings(configure)


def save_pdf(ctx):
    eng = ctx.get("engine", "pandoc")
    if eng not in engine.ENGINES:
        eng = "pandoc"
    missing = engine.check(eng)
    if missing:
        raise PluginError(f"Для «{engine.ENGINES[eng]}» не хватает:\n\n{missing}\n\n"
                          "Движок выбирается в «Плагины → Управление плагинами → Pandoc PDF → Настройки…». "
                          "Без внешних программ — «Файл → Сохранить PDF» (средствами Qt).")
    stem = os.path.splitext(ctx.name)[0] or "document"
    out = ctx.ask_save_path("Сохранить как PDF", stem + ".pdf", "PDF (*.pdf)")
    if not out:
        return
    if not out.lower().endswith(".pdf"):
        out += ".pdf"
    text = ctx.text()
    css, font = ctx.get("css", ""), ctx.get("font", engine.DEFAULT_FONT)
    used = ctx.run_bg(f"PDF: {ctx.name}",
                      lambda p: engine.make_pdf(eng, text, stem, ctx.folder, out, css, font, p), progress=True)
    ctx.status(f"PDF сохранён ({used}): {out}", 10000)


def configure(ctx):
    from .settings_dialog import SettingsDialog
    SettingsDialog(ctx).exec()
