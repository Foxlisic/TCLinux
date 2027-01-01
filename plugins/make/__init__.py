"""Make: F9 — make в каталоге активной панели (локально или на SFTP-сервере по ssh).

Ctrl+F9 — сразу `make -jN`, без вопросов: цель по умолчанию, N — физические ядра той машины, где сборка.

F9: одна цель — сразу запуск. Несколько — окно: цель (по умолчанию — последняя запускавшаяся
в этом каталоге, иначе цель по умолчанию из Makefile), аргументы, «Запустить».
"""
import os
import shlex

from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit,
                               QVBoxLayout)

from plugin_api import PluginError, shell_join

from .makefile_parser import NAMES, parse_targets


def register(api):
    api.command("run", "&Make…", run, key="F9")
    api.command("fast", "Make на все &ядра (-j)", run_fast, key="Ctrl+F9")


def find_makefile(ctx):
    names = set(ctx.listdir())
    for n in NAMES:
        if n in names:
            return ctx.join(n)
    return None


def physical_cores(cpuinfo: str) -> int:
    """Физические ядра по /proc/cpuinfo: два потока одного ядра — это одно ядро. Ядра не описаны (ARM,
    часть виртуалок) — считаем процессоры. 0 — не разобрать."""
    cores, cpus = set(), 0
    for block in cpuinfo.split("\n\n"):
        f = {k.strip(): v.strip() for k, _, v in (line.partition(":") for line in block.splitlines())}
        if f.get("processor", "").isdigit():
            cpus += 1
            if "core id" in f:
                cores.add((f.get("physical id", "0"), f["core id"]))
    return len(cores) or cpus


_cores = {}                                           # сервер (None — эта машина) -> ядра


def cores(ctx) -> int:
    if ctx.host not in _cores:
        def read():
            try:
                return physical_cores(ctx.read_text("/proc/cpuinfo"))
            except (OSError, PluginError):
                return 0
        n = read() if ctx.is_local else ctx.run_bg("Сколько ядер на сервере", read)
        if not n:
            return (os.cpu_count() or 1) if ctx.is_local else 0
        _cores[ctx.host] = n
    return _cores[ctx.host]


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


def makefile_here(ctx):
    if ctx.kind not in ("local", "sftp"):
        ctx.status("Make запускается в обычном каталоге — не внутри архива")
        return None
    makefile = find_makefile(ctx)
    if not makefile:
        ctx.status(f"В {ctx.uri} нет Makefile")
    return makefile


def run_fast(ctx):
    if not makefile_here(ctx):
        return
    n = cores(ctx)
    if not n:
        ctx.status("Не удалось узнать число ядер на сервере — запусти через F9 с -j в аргументах")
        return
    command = f"make -j{n}"
    ctx.run_in_terminal(command)
    ctx.status(f"Запущено: {command}")


def run(ctx):
    makefile = makefile_here(ctx)
    if not makefile:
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
