"""Git в панели: цветные метки статусов, ветка в заголовке и команды (F12).

Здесь только интерфейс: какие команды есть, что спросить у пользователя, куда показать вывод.
Всё, что касается git (командная строка, запуск, разбор, метки), — в gitcore.py (GIT.md §0).
Qt импортируется внутри диалогов: без него работают и команды, и panel_status (удобно тестам).
"""
import os
import posixpath

from plugin_api import STATUS_TAGS, Cancelled, PluginError, shell_join

from . import gitcore as gc

# ------------------------------------------------------------------ общее для команд
def _status_of(root):
    """Свежий разобранный status репозитория (или None)."""
    return gc.read_status(root)


def _fail(res, what):
    raise PluginError(f"{what}:\n\n{gc.err_text(res)}")


def _repo_for(ctx, local_only=True):
    """Корень репозитория для активной панели; если его нет — сообщение и None (GIT.md §4)."""
    if ctx.kind == "archive" or ctx.kind == "db":
        ctx.status("Git работает с обычными папками — не внутри архива или базы данных")
        return None
    if local_only and ctx.kind != "local":
        ctx.status("Git работает только с локальными папками")
        return None
    root = gc.find_root(ctx.path)
    if root is None:
        ctx.status("Здесь нет git-репозитория")
    return root


def _selected(ctx, root):
    """Выбранное (или файл под курсором) путями относительно корня репозитория (GIT.md §4)."""
    out, parent = [], posixpath.dirname(ctx.path.rstrip("/"))
    for p in ctx.selected:
        if not p or p == ".." or p == parent:                 # «..» — это родительская папка
            continue
        rel = gc.rel_to_root(root, p)
        if not rel or rel == "." or rel == ".git" or rel.startswith(".git/"):
            continue
        if rel not in out:
            out.append(rel)
    return out


def _cursor(ctx, root):
    """Файл под курсором относительно корня репозитория ('' — курсор на «..» или пусто)."""
    p = ctx.current
    if not p or p == ".." or p == posixpath.dirname(ctx.path.rstrip("/")):
        return ""
    rel = gc.rel_to_root(root, p)
    return "" if rel in (".", ".git") or rel.startswith(".git/") else rel


def _changed(ctx, root):
    """Обновить обе панели после команды, которая что-то изменила (пометки пересчитаются)."""
    ctx.reload(both=True)


# ------------------------------------------------------------------ команды
def cmd_diff(ctx):
    root = _repo_for(ctx)
    if root is None:
        return
    sel = _selected(ctx, root)
    base = ("diff", "--no-ext-diff", "--no-textconv")
    st = _status_of(root)
    if st is not None and st.initial:                 # коммитов ещё нет — сравниваем с индексом
        parts = [gc.run_git(root, *base, "--cached", *(["--"] + sel if sel else [])),
                 gc.run_git(root, *base, *(["--"] + sel if sel else []))]
    else:
        parts = [gc.run_git(root, *base, "HEAD", *(["--"] + sel if sel else []))]
    for p in parts:
        if p is None or p.returncode:
            _fail(p, "git diff")
    text = "\n".join(gc.decode(p.stdout) for p in parts).strip()
    if not text:
        ctx.status("Изменений нет")
        return
    where = ", ".join(sel) if sel else posixpath.basename(root) or root
    ctx.view_text(f"git diff — {where}", text, "diff")


def cmd_add(ctx):
    root = _repo_for(ctx)
    if root is None:
        return
    sel = _selected(ctx, root)
    if not sel:
        ctx.status("Ничего не выбрано")
        return
    res = gc.run_git(root, "add", "--", *sel, readonly=False, timeout=gc.WRITE_TIMEOUT)
    if res is None or res.returncode:
        _fail(res, "git add")
    _changed(ctx, root)
    ctx.status(f"Добавлено: {len(sel)}")


def cmd_commit(ctx):
    root = _repo_for(ctx)
    if root is None:
        return
    st = _status_of(root)
    if st is None:
        ctx.status("Не удалось прочитать состояние репозитория")
        return
    rows = _commit_rows(st, False)
    if st.initial and not rows:
        ctx.status("Нечего коммитить: файлы не добавлены в индекс")
        return
    message = _commit_dialog(ctx, st, gc.hooks_note(root))
    if message is None:
        return
    args = ["commit", "-F", "-"]
    if message[1]:                                    # «сначала добавить все изменения»
        args.insert(1, "-a")
    body = message[0]
    res = gc.run_git(root, *args, readonly=False,
                     input=(body + "\n").encode("utf-8", "surrogateescape"), timeout=gc.WRITE_TIMEOUT)
    if res is None or res.returncode:
        _fail(res, "git commit")
    _changed(ctx, root)
    short = gc.run_git(root, "rev-parse", "--short", "HEAD")
    commit = (gc.decode(short.stdout).strip() if short is not None else "") or "?"
    ctx.status(f"Коммит {commit}")


def cmd_restore(ctx):
    root = _repo_for(ctx)
    if root is None:
        return
    sel = _selected(ctx, root)
    if not sel:
        ctx.status("Ничего не выбрано")
        return
    st = _status_of(root)
    if st is None:
        ctx.status("Не удалось прочитать состояние репозитория")
        return
    take, skip = gc.restorable(st, sel)
    why = {gc.UNTRACKED: "не отслеживается — нечем вернуть", gc.ADDED: "новый, ещё не в коммите — "
           "вернуть значило бы удалить", gc.RENAMED: "переименован — вернуть значило бы удалить",
           gc.CONFLICT: "конфликт — его решают, а не откатывают"}
    skipped = "\n".join(f"  {p}  ({why.get(t, t)})" for p, t in skip[:10])
    if len(skip) > 10:
        skipped += f"\n  … и ещё {len(skip) - 10}"
    if not take:
        if skip:
            ctx.info("Вернуть нечего. Не трогаем:\n" + skipped)
        else:
            ctx.status("В выбранном нет изменений")
        return
    text = f"Изменения в этих файлах ({len(take)}) будут потеряны — вернётся версия из последнего коммита:\n"
    text += "\n".join(f"  {p}" for p in take[:25])
    if len(take) > 25:
        text += f"\n  … и ещё {len(take) - 25}"
    if skip:
        text += "\n\nНе трогаем:\n" + skipped
    if not ctx.ask(text):
        return
    res = gc.run_git(root, "restore", "--worktree", "--source=HEAD", "--", *take,
                     readonly=False, timeout=gc.WRITE_TIMEOUT)
    if res is None or res.returncode:
        _fail(res, "git restore")
    _changed(ctx, root)
    ctx.status(f"Возвращено из последнего коммита: {len(take)}")


def cmd_branch(ctx):
    root = _repo_for(ctx)
    if root is None:
        return
    res = gc.run_git(root, "branch", "--format=%(refname:short)")
    if res is None or res.returncode:
        _fail(res, "git branch")
    names = [n for n in gc.decode(res.stdout).split("\n") if n.strip()]
    if not names:
        ctx.status("В репозитории нет локальных веток")
        return
    st = _status_of(root)
    current = "" if st is None or st.detached else st.branch
    name = _branch_dialog(ctx, names, current)
    if not name or name == current:
        return
    res = gc.run_git(root, "switch", name, readonly=False, timeout=gc.WRITE_TIMEOUT)
    if res is None or res.returncode:                   # ошибку git показываем как есть
        _fail(res, "git switch")
    _changed(ctx, root)
    ctx.status(f"Ветка: {name}")


def cmd_log(ctx):
    root = _repo_for(ctx)
    if root is None:
        return
    rel = _cursor(ctx, root)
    args = ["log", "--no-ext-diff", "--no-textconv", "--date=short",
            "--format=%h %ad %an  %s", "-n", "300"]
    if rel:
        args += ["--", rel]
    res = gc.run_git(root, *args)
    if res is None or res.returncode:
        _fail(res, "git log")
    text = gc.decode(res.stdout).rstrip()
    if not text:
        ctx.status("История пуста")
        return
    ctx.view_text(f"git log — {rel or (posixpath.basename(root) or root)}", text)


def cmd_pull(ctx):
    if not _remote_ok(ctx):
        return
    ctx.run_in_terminal(shell_join(["git", *_SAFE, "pull", "--ff-only"]))
    ctx.status("Запущено: git pull --ff-only")


def cmd_push(ctx):
    if not _remote_ok(ctx):
        return
    ctx.run_in_terminal(shell_join(["git", *_SAFE, "push"]))
    ctx.status("Запущено: git push")


# pull/push идут в терминале (пароли, ключи), но fsmonitor из чужого .git/config — всё равно нет
_SAFE = ("-c", "core.fsmonitor=false")


def _remote_ok(ctx):
    """pull/push работают и на SFTP (git там же, на сервере): только архив и базы данных — нет."""
    if ctx.kind in ("archive", "db"):
        ctx.status("Git работает с обычными папками — не внутри архива или базы данных")
        return False
    if ctx.kind == "local" and gc.find_root(ctx.path) is None:
        ctx.status("Здесь нет git-репозитория")
        return False
    return True


def cmd_state(ctx):
    """Окно «Состояние»: три группы с галочками, «Добавить в коммит», «Коммит…».
    На SFTP окна нет (git там на сервере) — Ctrl+I там делает pull."""
    if ctx.kind == "sftp":
        return cmd_pull(ctx)
    root = _repo_for(ctx)
    if root is None:
        return
    from .state_dialog import StateDialog
    dlg = StateDialog(ctx, root)
    dlg.exec()
    ctx.reload(both=True)
    if dlg.go_commit:
        cmd_commit(ctx)


def cmd_export(ctx):
    """Экспорт изменений веток: файлы, добавленные/изменённые на текущей ветке относительно другой,
    — в папку со структурой каталогов (для выкладки, ревью, переноса)."""
    root = _repo_for(ctx)
    if root is None:
        return
    st = _status_of(root)
    if st is None:
        ctx.status("Не удалось прочитать состояние репозитория")
        return
    if st.initial:
        ctx.status("В репозитории ещё нет коммитов")
        return
    current = f"detached {st.head_oid[:7]}" if st.detached else st.branch
    try:
        local, remote = gc.branch_refs(root)
    except ValueError as e:
        raise PluginError(f"git for-each-ref:\n\n{e}")
    names = [n for n in local + remote if n != st.branch]
    if not names:
        ctx.status("Сравнивать не с чем: других веток нет")
        return
    base = gc.default_base(names, st.branch, ctx.get("export_base", ""))
    target = ctx.get("export_dir", "")
    if not target and ctx.other_path and os.path.isdir(ctx.other_path) and not gc.export_target_error(root, ctx.other_path):
        target = ctx.other_path                          # как копирование в TC — в соседнюю панель
    from .export_dialog import ExportDialog
    dlg = ExportDialog(ctx, root, current, names, base, target,
                       ctx.get("export_since_fork", True), ctx.get("export_worktree", False))
    if not dlg.exec():
        return
    ctx.set("export_base", dlg.base)
    ctx.set("export_dir", dlg.target)
    ctx.set("export_since_fork", dlg.since_fork)
    ctx.set("export_worktree", dlg.worktree)

    items, target = dlg.items, dlg.target
    existing = gc.export_existing(items, target) if os.path.isdir(target) else []
    if existing:
        text = f"В папке {target} уже есть файлы ({len(existing)}) — они будут перезаписаны:\n"
        text += "\n".join(f"  {p}" for p in existing[:20])
        if len(existing) > 20:
            text += f"\n  … и ещё {len(existing) - 20}"
        if not ctx.ask(text):
            return

    def work(p):
        def step(label, done, total):
            p.progress(label, done, total)
        p.begin("Экспорт изменений", sum(1 for e in items if e.take))
        return gc.export_files(root, items, target, dlg.worktree, step)

    try:
        n = ctx.run_bg("Экспорт изменений веток", work, progress=True)
    except Cancelled:
        ctx.reload(both=True)
        ctx.status("Экспорт прерван — часть файлов уже выгружена")
        return
    except (ValueError, OSError) as e:
        ctx.reload(both=True)
        raise PluginError(f"Экспорт не завершён:\n\n{e}")
    ctx.reload(both=True)
    ctx.status(f"Выгружено: {n} — в {target}", 8000)
    gone = [e.path for e in items if e.letter == "D"]
    skipped = [f"{e.path}  ({e.why})" for e in items if not e.take and e.letter != "D"]
    if gone or skipped:
        text = f"Выгружено файлов: {n} — в {target}"
        if gone:
            text += f"\n\nУдалены на ветке (не выгружались, на сервере их убрать руками) — {len(gone)}:\n"
            text += "\n".join(f"  {p}" for p in gone[:30]) + (f"\n  … и ещё {len(gone) - 30}" if len(gone) > 30 else "")
        if skipped:
            text += "\n\nПропущены:\n" + "\n".join(f"  {s}" for s in skipped[:30])
        ctx.info(text)


def _patch_roots(ctx, patch_dir):
    """Куда применять: репозиторий панели (где лежит патч), потом — соседней панели."""
    roots = []
    for d in (patch_dir, ctx.other_path):
        r = gc.find_root(d) if d else None
        if r and r not in roots:
            roots.append(r)
    return roots


def open_patch(ctx, path):
    """Enter на .patch / .diff: окно «Применить патч». Не локально — пусть откроется как обычно."""
    if ctx.kind != "local":
        return False
    if not gc.git_available():
        raise PluginError("Не найден git")
    roots = _patch_roots(ctx, ctx.path)
    if not roots:
        raise PluginError("Патч применяется к git-репозиторию, а ни эта, ни соседняя панель не в репозитории.\n\n"
                          "Открой репозиторий в соседней панели и нажми Enter на патче ещё раз "
                          "(посмотреть патч — F3).")
    from .patch_dialog import PatchDialog
    dlg = PatchDialog(ctx, path, roots)
    if dlg.exec() and dlg.applied:
        ctx.reload(both=True)
        ctx.status(f"Патч применён: {posixpath.basename(path)} — файлов: {dlg.applied} ({dlg.root})", 8000)
    return True


def cmd_patch(ctx):
    p = ctx.current or ""
    if not any(p.lower().endswith(s) for s in gc.PATCH_SUFFIXES):
        ctx.status("Встань на файл .patch или .diff")
        return
    open_patch(ctx, p)


def _on_patch(ctx):
    return ctx.kind == "local" and any((ctx.current or "").lower().endswith(s) for s in gc.PATCH_SUFFIXES)


def cmd_choose(ctx):
    root = _repo_for(ctx)
    if root is None:
        return
    st = _status_of(root)
    branch = "detached" if st is None or st.detached else st.branch
    titles = [t for _, t, _ in _COMMANDS]
    last = ctx.get("last_command", "")
    chosen = _choose_dialog(ctx, f"Git — {branch}", titles, last)
    if not chosen:
        return
    ctx.set("last_command", chosen)
    for cid, title, fn in _COMMANDS:
        if title == chosen:
            fn(ctx)
            return


# ------------------------------------------------------------------ что попадёт в коммит
def _commit_rows(st, all_changes):
    """Список (путь, что с ним) для диалога коммита (GIT.md §4)."""
    rows = []
    for e in st.entries:
        if e.tag in (gc.UNTRACKED, gc.IGNORED):
            continue                                    # -a их не берёт, add мы уже сделали
        if e.tag == gc.CONFLICT:
            rows.append((e.path, STATUS_TAGS[gc.CONFLICT]))
        elif all_changes or e.staged:
            rows.append((e.path, STATUS_TAGS[e.tag]))
    return rows


# ------------------------------------------------------------------ диалоги (Qt подгружается здесь)
def _plain(title):
    """Заголовок без '&': сам символ не показываем, буква остаётся."""
    return title.replace("&&", "\x00").replace("&", "").replace("\x00", "&")


def _mnemonic_pos(title):
    """Позиция мнемонической буквы в тексте без '&' (GIT.md §4: подчёркнутая буква)."""
    t, out, pos, i = title.replace("&&", "\x00"), "", None, 0
    while i < len(t):
        c = t[i]
        if c == "&" and i + 1 < len(t) and t[i + 1].isalnum():
            if pos is None:
                pos = len(out)
            out += t[i + 1]
            i += 2
            continue
        out += c
        i += 1
    return pos


def _mnemonic_delegate(lst):
    """Делегат QListWidget: рисуем строку и подчёркиваем мнемоническую букву."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QFontMetrics, QPalette
    from PySide6.QtWidgets import QApplication, QStyle, QStyleOptionViewItem, QStyledItemDelegate

    class MnemonicDelegate(QStyledItemDelegate):
        def paint(self, painter, option, index):
            raw = index.data(Qt.UserRole) or index.data(Qt.DisplayRole) or ""
            text, pos = _plain(raw), _mnemonic_pos(raw)
            opt = QStyleOptionViewItem(option)
            self.initStyleOption(opt, index)
            opt.text = ""
            style = (opt.widget or QApplication.instance()).style()
            style.drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)
            rect = style.subElementRect(QStyle.SE_ItemViewItemText, opt, opt.widget)
            if rect.isNull() or not text:
                return
            font = opt.font
            painter.save()
            painter.setFont(font)
            selected = bool(opt.state & QStyle.State_Selected)
            group = opt.palette.currentColorGroup()
            color = opt.palette.color(group, QPalette.HighlightedText if selected else QPalette.Text)
            painter.setPen(color)
            fm = QFontMetrics(font)
            x = rect.left()
            baseline = rect.center().y() + (fm.ascent() - fm.descent()) // 2
            for i, ch in enumerate(text):
                adv = fm.horizontalAdvance(ch)
                painter.drawText(x, baseline, ch)
                if i == pos:
                    painter.drawLine(x, baseline + fm.descent(), x + max(adv - 1, 1), baseline + fm.descent())
                x += adv
            painter.restore()

    return MnemonicDelegate(lst)


def _choose_dialog(ctx, title, titles, last):
    """Небольшой выбор команд: стрелки + Enter или подчёркнутая буква — выполнить, Esc — закрыть."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QDialog, QDialogButtonBox, QListWidget, QListWidgetItem, QVBoxLayout

    letters = {}
    for t in titles:
        pos = _mnemonic_pos(t)
        if pos is not None:
            letters.setdefault(_plain(t)[pos].lower(), t)

    dlg = QDialog(ctx.window)

    class Commands(QListWidget):
        def keyPressEvent(self, ev):
            hit = letters.get(ev.text().lower()) if ev.text() else None
            if hit and not ev.modifiers() & (Qt.ControlModifier | Qt.AltModifier):
                for i in range(self.count()):
                    if self.item(i).data(Qt.UserRole) == hit:
                        self.setCurrentRow(i)
                dlg.accept()
                return
            super().keyPressEvent(ev)

    dlg.setWindowTitle(title)
    dlg.resize(320, 300)
    lay = QVBoxLayout(dlg)
    lst = Commands()
    lst.setItemDelegate(_mnemonic_delegate(lst))
    row = 0
    for i, t in enumerate(titles):
        item = QListWidgetItem(_plain(t))
        item.setData(Qt.UserRole, t)
        lst.addItem(item)
        if t == last:
            row = i
    lst.setCurrentRow(row)
    lst.itemActivated.connect(lambda _item: dlg.accept())
    bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    bb.button(QDialogButtonBox.Ok).setText("Выполнить")
    bb.button(QDialogButtonBox.Ok).setDefault(True)
    bb.accepted.connect(dlg.accept)
    bb.rejected.connect(dlg.reject)
    lay.addWidget(lst)
    lay.addWidget(bb)
    if dlg.exec() != QDialog.Accepted:
        return None
    item = lst.currentItem()                      # что выбрано В МОМЕНТ закрытия, а не при открытии
    return item.data(Qt.UserRole) if item else None


def _commit_dialog(ctx, st, hook_note):
    """Диалог коммита: сообщение, «добавить все изменения (-a)», что попадёт в коммит, хуки."""
    from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QLabel, QListWidget,
                                   QPlainTextEdit, QVBoxLayout)

    dlg = QDialog(ctx.window)
    dlg.setWindowTitle("Коммит")
    dlg.resize(520, 460)
    lay = QVBoxLayout(dlg)

    msg = QPlainTextEdit()
    msg.setPlaceholderText("Сообщение коммита")
    msg.setMinimumHeight(110)
    lay.addWidget(msg)

    all_cb = QCheckBox("Сначала добавить все изменения (-a)")
    lay.addWidget(all_cb)

    lay.addWidget(QLabel("Попадёт в коммит:"))
    lst = QListWidget()
    lst.setMaximumHeight(150)
    lay.addWidget(lst)

    def fill(_=None):
        lst.clear()
        for path, what in _commit_rows(st, all_cb.isChecked()):
            lst.addItem(f"{path}  —  {what}")
        if not lst.count():
            lst.addItem("—")

    all_cb.toggled.connect(fill)
    fill()

    if hook_note:
        lay.addWidget(QLabel(hook_note))

    bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    ok = bb.button(QDialogButtonBox.Ok)
    ok.setText("Коммит  (Ctrl+Enter)")
    ok.setDefault(True)
    ok.setEnabled(False)
    msg.textChanged.connect(lambda: ok.setEnabled(bool(msg.toPlainText().strip())))
    bb.accepted.connect(dlg.accept)
    bb.rejected.connect(dlg.reject)
    lay.addWidget(bb)
    ctrl_enter(dlg, lambda: ok.isEnabled() and dlg.accept())   # Enter в сообщении — новая строка

    if dlg.exec() != QDialog.Accepted:
        return None
    text = msg.toPlainText().strip()
    return (text, all_cb.isChecked()) if text else None


def ctrl_enter(widget, fn):
    """Ctrl+Enter (и на цифровом блоке) в окне — fn(). Работает и из поля ввода."""
    from PySide6.QtGui import QKeySequence, QShortcut
    from PySide6.QtCore import Qt
    for key in ("Ctrl+Return", "Ctrl+Enter"):
        sc = QShortcut(QKeySequence(key), widget)
        sc.setContext(Qt.WindowShortcut)
        sc.activated.connect(fn)


def _branch_dialog(ctx, names, current):
    """Диалог веток: список локальных, текущая выбрана, Enter — переключить (GIT.md §4)."""
    from PySide6.QtWidgets import QDialog, QDialogButtonBox, QListWidget, QVBoxLayout

    dlg = QDialog(ctx.window)
    dlg.setWindowTitle("Ветка")
    dlg.resize(320, 300)
    lay = QVBoxLayout(dlg)
    lst = QListWidget()
    row = 0
    for i, name in enumerate(names):
        lst.addItem(name)
        if name == current:
            row = i
    lst.setCurrentRow(row)
    lst.itemActivated.connect(lambda _item: dlg.accept())
    bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    bb.button(QDialogButtonBox.Ok).setText("Переключить")
    bb.button(QDialogButtonBox.Ok).setDefault(True)
    bb.accepted.connect(dlg.accept)
    bb.rejected.connect(dlg.reject)
    lay.addWidget(lst)
    lay.addWidget(bb)
    if dlg.exec() != QDialog.Accepted:
        return None
    item = lst.currentItem()
    return item.text() if item else None


# ------------------------------------------------------------------ регистрация
_COMMANDS = [
    ("state", "&Состояние…", cmd_state),
    ("diff", "&Изменения (diff)", cmd_diff),
    ("add", "&Добавить в индекс", cmd_add),
    ("commit", "&Коммит…", cmd_commit),
    ("restore", "&Вернуть файлы…", cmd_restore),
    ("branch", "В&етка…", cmd_branch),
    ("log", "&Журнал", cmd_log),
    ("export", "&Экспорт изменений веток…", cmd_export),
    ("pull", "&Получить (pull)", cmd_pull),
    ("push", "&Отправить (push)", cmd_push),
]


def _panel_status(path):
    """Ответ для api.panel_status: None вне репозитория (GIT.md §3)."""
    return gc.compute_for(path)


MENU = "G&IT"                                  # своё меню в главной строке, перед «Плагины»
# эти команды есть и в меню правой кнопки — когда панель в git-репозитории
_IN_CONTEXT = {"state", "diff", "add", "restore", "log"}
# Ctrl+I — «Состояние» (на SSH-хосте его нет — там Ctrl+I делает pull), Ctrl+P — push
_KEYS = {"state": "Ctrl+I", "push": "Ctrl+P"}


def _in_repo(ctx):
    """Для меню правой кнопки: мгновенно, без процессов — только поиск .git вверх."""
    return ctx.kind == "local" and gc.find_root(ctx.path) is not None


def _remote_visible(ctx):
    """pull/push: в локальном репозитории или на SFTP (там git на сервере; проверить без процессов нельзя)."""
    return ctx.kind == "sftp" or _in_repo(ctx)


# кнопки на панели инструментов: команда -> (значок, подсказка, когда доступна)
_TOOLBAR = {
    "pull": ("icons/pull.svg", "git pull — получить изменения (в терминале; на SSH-хосте — Ctrl+I)",
             _remote_visible),
    "push": ("icons/push.svg", "git push — отправить коммиты (в терминале) — Ctrl+P", _remote_visible),
    "diff": ("icons/diff.svg", "git diff — изменения выделенного или всего репозитория", _in_repo),
}


def register(api):
    for cid, title, fn in _COMMANDS:
        icon, tip, vis = _TOOLBAR.get(cid, (None, None, None))
        if vis is None and cid in _IN_CONTEXT:
            vis = _in_repo
        api.command(cid, title, fn, where="files", menu=MENU, key=_KEYS.get(cid),
                    context=cid in _IN_CONTEXT, visible=vis,
                    toolbar=cid in _TOOLBAR, icon=icon, tooltip=tip)
    api.command("git", "Все команды…", cmd_choose, key="F12", where="files", menu=MENU)
    api.command("patch", "Применить &патч…", cmd_patch, where="files", menu=MENU, context=True,
                visible=_on_patch)
    api.on_open(open_patch, gc.PATCH_SUFFIXES)
    api.panel_status(_panel_status)
