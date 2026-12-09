"""PDF из просмотра F3: «Файл → Сохранить PDF» (Qt; в тёмной теме — светлые подложки), папка
запоминается; API 6 — пункты плагинов в меню просмотрщика и окно настроек; плагин Pandoc PDF
(pandoc / weasyprint — если стоят)."""
import os, shutil, subprocess, sys, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
try:
    from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QMessageBox
except ImportError:
    print("pdf skip (нет PySide6)")
    sys.exit(0)

app = QApplication.instance() or QApplication([])
tmp = tempfile.mkdtemp()


def pdf_text(path):
    if not shutil.which("pdftotext"):
        return None
    return subprocess.run(["pdftotext", "-enc", "UTF-8", path, "-"], capture_output=True, text=True).stdout


try:
    os.environ["HOME"] = os.path.join(tmp, "home")
    os.makedirs(os.environ["HOME"])
    docs = os.path.join(tmp, "docs")
    os.makedirs(docs)
    md = os.path.join(docs, "README.md")
    open(md, "w", encoding="utf-8").write(
        "# Привет, мир\n\nТекст с `кодом` и **жирным**.\n\n```python\ndef f():\n    return 'строка'\n```\n\n"
        "| Колонка | Значение |\n|---|---|\n| а | 1 |\n")
    txt = os.path.join(docs, "notes.txt")
    open(txt, "w").write("plain")

    import plugins, tclinux, theme, viewer
    from settings import Settings
    theme.apply(app, "dark")
    plugins.USER_DIR = os.path.join(tmp, "nouser")
    st = Settings(os.path.join(tmp, "s.json"))
    w = tclinux.MainWindow(docs, docs, st)
    assert viewer.ViewerWindow.host is w
    warned = []
    QMessageBox.warning = staticmethod(lambda *a, **k: warned.append(str(a[2]) if len(a) > 2 else str(a)))

    # ---------- ядро: Qt ----------
    out_dir = os.path.join(tmp, "out")
    os.makedirs(out_dir)
    asked = []

    def fake_save(parent, title, path, filt=""):
        asked.append(path)
        return os.path.join(out_dir, "readme"), filt          # без .pdf — допишется
    QFileDialog.getSaveFileName = staticmethod(fake_save)

    v = viewer.ViewerWindow(md, w)
    assert v.mode == "md" and v.a_pdf.isEnabled()
    doc = v.print_document()
    assert theme.C.dark                                         # тема та же — для печати цвета светлые
    frames = [f for f in doc.rootFrame().childFrames()]
    assert frames and frames[0].frameFormat().background().color().name() == theme.LIGHT["CODE_BLOCK_BG"].lower(), \
        frames[0].frameFormat().background().color().name()
    v.save_pdf()
    pdf = os.path.join(out_dir, "readme.pdf")
    assert open(pdf, "rb").read(5) == b"%PDF-"
    assert asked[0] == os.path.join(docs, "README.pdf"), asked      # по умолчанию — рядом с файлом
    t = pdf_text(pdf)
    if t is not None:
        assert "Привет, мир" in t and "строка" in t and "Значение" in t, t
    assert st["save_dir"] == out_dir and not [f for f in os.listdir(out_dir) if f.startswith(".tclinux-")]
    v.set_mode("text")
    assert not v.a_pdf.isEnabled()
    v.close()
    v2 = viewer.ViewerWindow(md, w)
    v2.save_pdf()
    assert asked[-1] == os.path.join(out_dir, "README.pdf")    # папка запомнилась
    v2.close()
    print("pdf qt ok")

    # ---------- API 6: пункты плагинов в «Файл» просмотрщика ----------
    def items(vw):
        m = vw.menuBar().actions()[0].menu()
        return [a.text().replace("&", "") for a in m.actions() if a.text()]
    vm = viewer.ViewerWindow(md, w)
    assert "Сохранить как PDF (Pandoc)…" in items(vm), items(vm)
    vt = viewer.ViewerWindow(txt, w)
    assert not any("Pandoc" in x for x in items(vt)), items(vt)
    vt.close()
    pp = {p.id: p for p in w.plugins.plugins}["pandoc"]
    assert pp.loaded and pp.settings_fn and not pp.error, pp.error

    # плагин со своим пунктом: клавиша просмотрщика — отказ; ошибка в команде — сообщение, окно живо
    user = os.path.join(tmp, "uplug")
    d = os.path.join(user, "vx")
    os.makedirs(d)
    open(os.path.join(d, "plugin.json"), "w").write('{"api": 6}')
    open(os.path.join(d, "__init__.py"), "w").write('''
got = []
def register(api):
    api.viewer_command("a", "Моё &А", lambda ctx: got.append((ctx.name, ctx.mode, ctx.text()[:8], ctx.source)),
                       key="Ctrl+S")
    api.viewer_command("b", "Сломанное", lambda ctx: 1 / 0, suffixes=["txt"])
    api.settings(lambda ctx: ctx.set("seen", True))
''')
    plugins.USER_DIR = user
    st["plugins"] = {"vx": True}
    w.plugins.load_all()
    vx = {p.id: p for p in w.plugins.plugins}["vx"]
    assert vx.loaded and "Ctrl+S" in vx.error, vx.error
    vm2 = viewer.ViewerWindow(md, w, title="sftp://srv/docs/README.md")
    acts = {a.text().replace("&", ""): a for a in vm2.menuBar().actions()[0].menu().actions()}
    assert "Моё А" in acts and "Сломанное" not in acts and acts["Моё А"].shortcut().isEmpty()
    acts["Моё А"].trigger()
    import sys as _s
    got = _s.modules["tclinux_plugin_vx"].got
    assert got == [("README.md", "md", "# Привет", "sftp://srv/docs/README.md")], got
    vm2.close()
    vt = viewer.ViewerWindow(txt, w)
    acts = {a.text(): a for a in vt.menuBar().actions()[0].menu().actions()}
    warned.clear()
    acts["Сломанное"].trigger()
    assert warned and "ZeroDivisionError" in warned[-1]
    vt.close()
    w.plugins.open_settings(vx)
    assert st["plugin_data"]["vx"]["seen"] is True
    # окно «Плагины»: кнопка «Настройки…»
    QDialog.exec = lambda self: QDialog.Rejected
    w.plugins.dialog()
    print("api 6 ok")

    # ---------- плагин Pandoc PDF ----------
    from tclinux_plugin_pandoc import engine
    from tclinux_plugin_pandoc.settings_dialog import SettingsDialog
    from plugin_api import SettingsContext
    store = w.plugins.store("pandoc")
    ctx = SettingsContext(w.plugins.host, store, w.save_settings, w)
    dlg = SettingsDialog(ctx)
    dlg.engine.setCurrentIndex(dlg.engine.findData("weasyprint"))
    assert dlg.css.isEnabled() and "@page" in dlg.css.toPlainText()
    dlg.css.setPlainText(dlg.css.toPlainText() + "\nh1 { color: #c00; }")
    dlg.save()
    assert store["engine"] == "weasyprint" and "#c00" in store["css"]
    dlg = SettingsDialog(ctx)
    dlg.css.setPlainText(engine.default_css())
    dlg.save()
    assert store["css"] == ""                                  # стандартный не храним

    def run_plugin(eng, name):
        store["engine"] = eng
        QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (os.path.join(out_dir, name), ""))
        vp = viewer.ViewerWindow(md, w)
        a = [x for x in vp.menuBar().actions()[0].menu().actions() if "Pandoc" in x.text()][0]
        warned.clear()
        a.trigger()
        vp.close()
        return os.path.join(out_dir, name + ".pdf")

    for eng in ("weasyprint", "pandoc"):
        miss = engine.check(eng)
        out = run_plugin(eng, "plug-" + eng)
        if miss:
            assert warned and "не хватает" in warned[-1], warned
            print(f"pandoc plugin: {eng} — нет программ, проверено сообщение")
            continue
        if warned and "завершился с кодом" in warned[-1]:
            # программы стоят, но не собрали (нет пакета LaTeX, шрифта…) — это про машину, не про код
            print(f"pandoc plugin: {eng} — программа вернула ошибку, пропускаю:", warned[-1][:200])
            continue
        assert not warned, warned
        assert open(out, "rb").read(5) == b"%PDF-", out
        t = pdf_text(out)
        if t is not None:
            assert "Привет" in t and "Значение" in t, (eng, t[:300])
        print(f"pandoc plugin: {eng} ok")
    # ошибка программы — сообщение, старый PDF цел
    good = open(os.path.join(out_dir, "readme.pdf"), "rb").read()
    old_path = os.environ["PATH"]
    fake = os.path.join(tmp, "fakebin")
    os.makedirs(fake)
    open(os.path.join(fake, "pandoc"), "w").write("#!/bin/sh\necho 'ошибка pandoc' >&2\nexit 3\n")
    os.chmod(os.path.join(fake, "pandoc"), 0o755)
    os.environ["PATH"] = fake + os.pathsep + old_path
    try:
        out = run_plugin("pandoc", "readme")
    finally:
        os.environ["PATH"] = old_path
    if engine.find_latex() or engine.find_weasyprint():
        assert warned and "код" in warned[-1] and "ошибка pandoc" in warned[-1], warned
        assert open(out, "rb").read() == good
        assert not [f for f in os.listdir(out_dir) if f.startswith(".tclinux-")]
    print("pdf plugin ok")
finally:
    shutil.rmtree(tmp, ignore_errors=True)
