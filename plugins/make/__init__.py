"""Make: F9 — make в каталоге активной панели (локально или на SFTP-сервере по ssh).

Одна цель — сразу запуск. Несколько — окно: цель (по умолчанию — последняя запускавшаяся
в этом каталоге, иначе цель по умолчанию из Makefile), аргументы, «Запустить».
"""
import shlex

from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit,
                               QVBoxLayout)

from plugin_api import PluginError, shell_join

from .makefile_parser import NAMES, parse_targets


def register(api):
    api.command("run", "&Make…", run, key="F9")


def find_makefile(ctx):
    names = set(ctx.listdir())
    for n in NAMES:
        if n in names:
            return ctx.join(n)
    return None


def build_command(target: str, args: str) -> str:
    """make [цель] [аргументы] — аргументы разбираются как в оболочке и заново экранируются:
    `VAR="a b" -j4` → make build 'VAR=a b' -j4. Подстановки и ; | не проходят."""
    try:
        extra = shlex.split(args)
    except ValueError as e:
        raise PluginError(f"Аргументы: {e} (непарная кавычка?)") from None
    return shell_join(["make"] + ([target] if target else []) + extra)


class MakeDialog(QDialog):
    def __init__(self, parent, where, makefile, targets, default, args):
        super().__init__(parent)
        self.setWindowTitle("Make")
        self.setMinimumWidth(460)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(f"{makefile}\nв {where}"))
        form = QFormLayout()
        self.target = QComboBox()
        for name, hint in targets:
            self.target.addItem(f"{name}  —  {hint}" if hint else name, name)
        i = self.target.findData(default)
        self.target.setCurrentIndex(max(0, i))
        form.addRow("&Цель:", self.target)
        self.args = QLineEdit(args)
        self.args.setPlaceholderText("например: -j8 ENV=prod")
        form.addRow("&Аргументы:", self.args)
        lay.addLayout(form)
        bb = QDialogButtonBox(QDialogButtonBox.Cancel)
        run = bb.addButton("&Запустить", QDialogButtonBox.AcceptRole)
        run.setDefault(True)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.target.setFocus()


def run(ctx):
    if ctx.kind not in ("local", "sftp"):
        ctx.status("Make запускается в обычном каталоге — не внутри архива")
        return
    makefile = find_makefile(ctx)
    if not makefile:
        ctx.status(f"В {ctx.uri} нет Makefile")
        return
    targets, default = parse_targets(ctx.read_text(makefile))
    memory = ctx.get("last", {})                      # {каталог: [цель, аргументы]}
    last_target, last_args = memory.get(ctx.uri, [None, ""])
    if len(targets) <= 1:                             # одна цель (или ни одной явной) — сразу
        target, args = (targets[0][0] if targets else ""), ""
    else:
        dlg = MakeDialog(ctx.window, ctx.uri, makefile.rsplit("/", 1)[-1], targets,
                         last_target if any(t == last_target for t, _ in targets) else default, last_args)
        if dlg.exec() != QDialog.Accepted:
            return
        target, args = dlg.target.currentData(), dlg.args.text().strip()
    command = build_command(target, args)
    memory[ctx.uri] = [target, args]
    if len(memory) > 50:                              # не копить бесконечно
        memory.pop(next(iter(memory)))
    ctx.set("last", memory)
    ctx.run_in_terminal(command)
    ctx.status(f"Запущено: {command}")
