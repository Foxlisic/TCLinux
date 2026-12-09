"""Markdown → PDF внешними программами. Без Qt — только поиск программ, командные строки и запуск.

pandoc   — pandoc → LaTeX (xelatex / lualatex: умеют кириллицу и системные шрифты); LaTeX нет, а
           weasyprint есть — pandoc печатает через него (--pdf-engine=weasyprint, тот же CSS).
weasyprint — markdown → HTML (модуль markdown, а нет его — pandoc), потом weasyprint с CSS.

Программы запускаются списком аргументов (без shell), вход и выход — во временных файлах,
PDF подменяет старый только целиком записанным.
"""
import html
import os
import shutil
import subprocess
import sys
import tempfile
import time
import importlib.util

from plugin_api import Cancelled, PluginError

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINES = {"pandoc": "pandoc (LaTeX)", "weasyprint": "weasyprint (HTML + CSS)"}
LATEX = ("xelatex", "lualatex")
DEFAULT_FONT = "DejaVu Serif"
TIMEOUT = 300                                    # с, на один PDF

INSTALL = {
    "pandoc": "pandoc: sudo apt install pandoc (Fedora: sudo dnf install pandoc)",
    "latex": "LaTeX для pandoc: sudo apt install texlive-xetex texlive-lang-cyrillic "
             "(Fedora: sudo dnf install texlive-xetex texlive-collection-langcyrillic)",
    "weasyprint": "weasyprint: sudo apt install weasyprint (или pip install weasyprint)",
}


def default_css() -> str:
    with open(os.path.join(HERE, "default.css"), encoding="utf-8") as f:
        return f.read()


def find_pandoc():
    return shutil.which("pandoc")


def find_latex():
    for x in LATEX:
        if shutil.which(x):
            return x
    return None


def find_weasyprint():
    """Команда weasyprint (список) или None: программа в PATH, иначе модуль этого же Python."""
    w = shutil.which("weasyprint")
    if w:
        return [w]
    if importlib.util.find_spec("weasyprint") is not None:
        return [sys.executable, "-m", "weasyprint"]
    return None


def font_installed(name: str) -> bool:
    if not name or not shutil.which("fc-list"):
        return False
    try:
        out = subprocess.run(["fc-list", name], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return bool(out.strip())


def check(engine: str):
    """Что не так с выбранным движком -> текст (для сообщения) или None — всё есть."""
    if engine == "weasyprint":
        miss = []
        if not find_weasyprint():
            miss.append(INSTALL["weasyprint"])
        if not _has_markdown() and not find_pandoc():
            miss.append("markdown → HTML: sudo apt install python3-markdown (или pandoc)")
        return "\n".join(miss) or None
    miss = []
    if not find_pandoc():
        miss.append(INSTALL["pandoc"])
    if not find_latex() and not find_weasyprint():
        miss.append(INSTALL["latex"] + "\n— или weasyprint: " + INSTALL["weasyprint"].split(": ", 1)[1])
    return "\n".join(miss) or None


def _has_markdown():
    return importlib.util.find_spec("markdown") is not None


# ---------- HTML для weasyprint ----------
def md_to_html(text: str, title: str, css: str) -> str:
    if _has_markdown():
        import markdown
        body = markdown.markdown(text, extensions=["extra", "sane_lists", "codehilite"],
                                 extension_configs={"codehilite": {"guess_lang": False, "css_class": "hl"}},
                                 output_format="html")
        css = css + "\n" + _pygments_css()
    else:
        pandoc = find_pandoc()
        if not pandoc:
            raise PluginError("Нечем перевести markdown в HTML: нужен python3-markdown или pandoc")
        r = subprocess.run([pandoc, "-f", READER, "-t", "html5"], input=text, capture_output=True,
                           text=True, timeout=TIMEOUT)
        if r.returncode:
            raise PluginError("pandoc → HTML:\n" + _tail(r.stderr))
        body = r.stdout
    return (f"<!DOCTYPE html>\n<html><head><meta charset=\"utf-8\"><title>{html.escape(title)}</title>"
            f"<style>\n{css}\n</style></head><body>\n{body}\n</body></html>\n")


def _pygments_css():
    try:
        from pygments.formatters import HtmlFormatter
        return HtmlFormatter(style="default").get_style_defs(".hl")
    except ImportError:
        return ""


# ---------- команды ----------
# длинные строки кода в LaTeX не переносятся сами — fvextra переносит (если пакет установлен)
WRAP_CODE_TEX = r"""\usepackage{fvextra}
\DefineVerbatimEnvironment{Highlighting}{Verbatim}{breaklines,commandchars=\\\{\}}
"""
# markdown pandoc (а не gfm): у него таблицы с длинными ячейками получают ширины колонок и переносятся;
# raw_tex выключен — кусок LaTeX в чужом .md не выполнится
READER = "markdown-raw_tex-raw_attribute+lists_without_preceding_blankline"


def latex_has(package: str) -> bool:
    k = shutil.which("kpsewhich")
    if not k:
        return False
    try:
        return bool(subprocess.run([k, package], capture_output=True, text=True, timeout=10).stdout.strip())
    except (OSError, subprocess.SubprocessError):
        return False


def pandoc_command(src_md, out_pdf, folder, css_file=None, font=DEFAULT_FONT, work=None):
    pandoc = find_pandoc()
    latex = find_latex()
    cmd = [pandoc, "-f", READER, "--standalone", "--columns=60", f"--resource-path={folder}", "-o", out_pdf]
    if latex:
        cmd += [f"--pdf-engine={latex}", "-V", "geometry:margin=2cm", "-V", "colorlinks=true"]
        if work and latex_has("fvextra.sty"):
            head = os.path.join(work, "head.tex")
            with open(head, "w", encoding="utf-8") as f:
                f.write(WRAP_CODE_TEX)
            cmd += ["-H", head]
        if font and font_installed(font):
            cmd += ["-V", f"mainfont={font}"]
        if font_installed("DejaVu Sans Mono"):
            cmd += ["-V", "monofont=DejaVu Sans Mono"]
    else:                                         # LaTeX нет — pandoc печатает через weasyprint
        cmd += ["--pdf-engine=weasyprint"]
        if css_file:
            cmd += [f"--css={css_file}"]
    cmd += ["--", src_md]
    return cmd, latex or "weasyprint"


def weasyprint_command(html_file, out_pdf, folder):
    return find_weasyprint() + ["--base-url", folder.rstrip("/") + "/", "--", html_file, out_pdf]


# ---------- запуск ----------
def make_pdf(engine, text, title, folder, out, css="", font=DEFAULT_FONT, progress=None):
    """Собрать PDF в out (локальный путь). progress — plugin_api.Progress (для «Отмены») или None.
    -> чем собрано ("xelatex", "weasyprint")."""
    css = css or default_css()
    out_dir = os.path.dirname(os.path.abspath(out))
    work = tempfile.mkdtemp(prefix="tclinux-pdf-")
    fd, tmp_out = tempfile.mkstemp(prefix=".tclinux-", suffix=".pdf", dir=out_dir)
    os.close(fd)
    try:
        if engine == "weasyprint":
            page = os.path.join(work, "page.html")
            with open(page, "w", encoding="utf-8") as f:
                f.write(md_to_html(text, title, css))
            cmd, used = weasyprint_command(page, tmp_out, folder), "weasyprint"
        else:
            src = os.path.join(work, "doc.md")
            with open(src, "w", encoding="utf-8") as f:
                f.write(text)
            css_file = os.path.join(work, "style.css")
            with open(css_file, "w", encoding="utf-8") as f:
                f.write(css)
            cmd, used = pandoc_command(src, tmp_out, folder, css_file, font, work)
        _run(cmd, work, progress)
        if os.path.getsize(tmp_out) == 0:
            raise PluginError(f"{used} не записал PDF")
        um = os.umask(0)
        os.umask(um)
        os.chmod(tmp_out, 0o666 & ~um)
        os.replace(tmp_out, out)
        tmp_out = None
        return used
    finally:
        if tmp_out:
            try:
                os.unlink(tmp_out)
            except OSError:
                pass
        shutil.rmtree(work, ignore_errors=True)


def _run(cmd, cwd, progress):
    if progress:
        progress.begin(f"PDF: {os.path.basename(cmd[0])}", 0)
    p = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, start_new_session=True)
    t0 = time.monotonic()
    try:
        while True:
            try:
                out, err = p.communicate(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                if progress and progress.cancelled:
                    raise Cancelled
                if time.monotonic() - t0 > TIMEOUT:
                    raise PluginError(f"{os.path.basename(cmd[0])}: дольше {TIMEOUT} с — остановлен")
    except BaseException:
        p.kill()
        p.wait()
        raise
    if p.returncode:
        raise PluginError(f"{os.path.basename(cmd[0])} завершился с кодом {p.returncode}:\n\n"
                          + _tail(err.decode("utf-8", "replace") or out.decode("utf-8", "replace")))


def _tail(s, n=25):
    lines = [x for x in s.strip().splitlines() if x.strip()]
    return "\n".join(lines[-n:]) or "(без сообщений)"
