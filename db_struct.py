"""Изменение структуры таблицы из панели базы: Insert — добавить поле, Enter — изменить,
Del — удалить, F4 — составной ключ из помеченных (пробел) полей.

Всё — только для таблиц, где запись разрешена вручную (Insert в списке таблиц), и только
после окна предпросмотра: точный SQL и миграция Laravel, предупреждения, «Выполнить» не по умолчанию.
Удаление поля — ещё и с вводом его имени: данные уходят безвозвратно.
Выполняется ТОЛЬКО через журнал tclinux_ddl_log (ddllog.apply): кто, когда, что; если в базе
есть migrations (Laravel) — ещё и файл миграции + строка в migrations.
Отдельным коротким соединением; основной сеанс — только чтение.
"""
import datetime
import os
import posixpath
from PySide6.QtCore import Qt
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFormLayout, QHBoxLayout, QInputDialog, QLabel,
                               QLineEdit, QListWidget, QMessageBox, QPlainTextEdit, QPushButton, QTabWidget,
                               QVBoxLayout)

import dbconf
import dbddl
import dbdrv
import ddllog
import laravel
import syntax
from bg import run_bg
from version import __version__
from viewer import TokenHighlighter
from theme import C

BIG_ROWS = 1_000_000
BIG_BYTES = 1 << 30


# ---------- общее ----------
def table_ctx(panel):
    """(fs, база, таблица) для панели на уровне структуры таблицы."""
    parts = [p for p in panel.path.split("/") if p]
    return panel.fs, parts[0], parts[1]


def supported(main, fs):
    """Изменение структуры есть только для MySQL/PostgreSQL (у файлов баз — SQLite — пока нет)."""
    if fs.conf.kind in dbddl.TYPES:
        return True
    main.statusBar().showMessage(f"Изменение структуры для {getattr(fs, 'title', fs.conf.kind)} пока не "
                                 "поддерживается — только данные (F3) и схема (F1)", 7000)
    return False


def allowed(main, panel):
    fs, db, table = table_ctx(panel)
    if not supported(main, fs):
        return False
    if f"{db}.{table}" in fs.writable:
        return True
    main.statusBar().showMessage(f"🔒 Изменение структуры {db}.{table} не разрешено — вернись в список таблиц "
                                 "и нажми Insert на этой таблице", 7000)
    return False


def load_info(main, panel):
    fs, db, table = table_ctx(panel)
    try:
        return run_bg(main, "Схема таблицы", lambda ui: fs.describe(db, table), delay=0.3, abandon=True)
    except Exception as e:
        QMessageBox.warning(main, "TCLinux", f"Не удалось прочитать схему:\n\n{e}")
        return None


def _mono(main):
    f = QFontDatabase.systemFont(QFontDatabase.FixedFont)
    f.setPointSize(main.settings["viewer_font_size"])
    return f


class PlanDialog(QDialog):
    """Предпросмотр: точный SQL + предупреждения. build(online) -> Plan (перестраивается по галке).
    confirm_name — для удаления: кнопка активна, только когда имя вписано точно."""

    def __init__(self, main, title, build, dialect, info, confirm_name=None, php=None, author=""):
        super().__init__(main)
        self.setWindowTitle(title)
        self.build, self.plan = build, None
        self.sql = QPlainTextEdit(readOnly=True)
        self.sql.setFont(_mono(main))
        self.php = None
        if php:
            self.php = QPlainTextEdit(readOnly=True)
            self.php.setFont(_mono(main))
            self.php.setPlainText(php)
            lx = syntax.lexer_for("m.php", "")
            if lx:
                self._hl_php = TokenHighlighter(self.php.document(), syntax.token_spans(php, lx), syntax.style_table())
        self.warn = QLabel()
        self.warn.setWordWrap(True)
        self.warn.setStyleSheet(f"color:{C.ERROR.name()};")
        self.online = None
        lay = QVBoxLayout(self)
        size = []
        if info.get("rows") is not None:
            size.append(f"≈ {info['rows']:,} строк".replace(",", " "))
        if info.get("size"):
            size.append(f"{info['size'] / (1 << 20):,.1f} МБ".replace(",", " "))
        head = QLabel("Будет выполнено" + (f" (таблица: {', '.join(size)})" if size else "") + ":")
        lay.addWidget(head)
        if self.php:
            tabs = QTabWidget()
            tabs.addTab(self.sql, "SQL")
            tabs.addTab(self.php, "Миграция Laravel")
            lay.addWidget(tabs, 1)
        else:
            lay.addWidget(self.sql, 1)
        who = QLabel(f"📝 Будет записано в журнал {ddllog.LOG}: «{author}» + пользователь БД, время сервера.")
        who.setWordWrap(True)
        lay.addWidget(who)
        lay.addWidget(self.warn)
        if dialect == "mysql":
            self.online = QCheckBox("Не блокировать таблицу (LOCK=NONE) — если без блокировки нельзя, MySQL откажет")
            self.online.setChecked(True)
            self.online.toggled.connect(self._rebuild)
            lay.addWidget(self.online)
            note = QLabel("В MySQL изменение структуры не откатывается.")
        else:
            note = QLabel("PostgreSQL: ожидание блокировки — не дольше 5 с; ALTER — в транзакции.")
        note.setStyleSheet("color:gray;")
        lay.addWidget(note)
        self.confirm = None
        if confirm_name:
            self.confirm_name = confirm_name
            lay.addWidget(QLabel(f"Чтобы удалить, впиши имя поля: <b>{confirm_name}</b>"))
            self.confirm = QLineEdit()
            self.confirm.textChanged.connect(self._enable)
            lay.addWidget(self.confirm)
        row = QHBoxLayout()
        row.addStretch(1)
        cancel = QPushButton("Отмена")
        cancel.clicked.connect(self.reject)
        cancel.setDefault(True)                 # Enter — отмена, а не выполнение
        self.go = QPushButton("Выполнить")
        self.go.setAutoDefault(False)
        self.go.clicked.connect(self.accept)
        row.addWidget(cancel)
        row.addWidget(self.go)
        lay.addLayout(row)
        self.big = (info.get("rows") or 0) >= BIG_ROWS or (info.get("size") or 0) >= BIG_BYTES
        self._rebuild()
        self.resize(820, 520)
        (self.confirm or cancel).setFocus()

    def _rebuild(self):
        try:
            self.plan = self.build(self.online.isChecked() if self.online else True)
        except dbddl.DdlError as e:
            self.plan = None
            self.sql.setPlainText("")
            self.warn.setText(str(e))
            self._enable()
            return
        self.sql.setPlainText(self.plan.sql or "-- изменений нет")
        lx = syntax.lexer_for("x.sql", "")
        if lx and self.plan.sql:
            self._hl = TokenHighlighter(self.sql.document(), syntax.token_spans(self.plan.sql, lx), syntax.style_table())
        warns = list(self.plan.warnings)
        if self.big:
            warns.append("Большая таблица — изменение может идти долго и нагружать сервер")
        self.warn.setText("\n".join("⚠ " + w for w in warns))
        self._enable()

    def _enable(self):
        ok = bool(self.plan and self.plan.statements)
        if self.confirm is not None:
            ok = ok and self.confirm.text() == self.confirm_name
        self.go.setEnabled(ok)


def ensure_author(main):
    """Подпись для журнала: из настроек; нет — спросить один раз и сохранить."""
    name = (main.settings.get("log_name") or "").strip()
    if name:
        return name
    name, ok = QInputDialog.getText(main, "Подпись в журнале",
                                    "Как подписывать изменения структуры в журнале БД?\n"
                                    "(потом можно поменять: Конфигурация → Настройки)")
    name = name.strip() if ok else ""
    if name:
        main.settings["log_name"] = name
        main.save_settings()
    return name or None


def migration_php(fs, table, info, mig_op):
    """Текст миграции Laravel (для предпросмотра и журнала) или None, если описать нельзя."""
    try:
        name, up, down = laravel.build(fs.conf.kind, mig_op["op"], table, info=info,
                                       **{k: v for k, v in mig_op.items() if k != "op"})
    except Exception:                       # не смогли описать — без миграции (при Laravel изменение не выполнится)
        return None, None
    return name, (up, down)


def _php_preview(fs, table, info, mig_op):
    _name, body = migration_php(fs, table, info, mig_op)
    return laravel.render(*body) if body else None


def _write_text(mfs, path, text):
    fo = mfs.open_write(path)                   # эксклюзивно: чужой файл не перезапишем
    with fo:
        fo.write(text.encode("utf-8"))


def _migrations_dir(main, fs):
    """(FS, каталог) для файлов миграций; не задан — спросить и сохранить в подключении."""
    conf = next((c for c in main.db_conns if c.id == fs.conf.id), fs.conf)
    loc = (conf.migrations_dir or "").strip()
    if not loc:
        loc, ok = QInputDialog.getText(main, "Каталог миграций Laravel",
                                       f"В базе есть таблица migrations (Laravel).\n"
                                       f"Где каталог database/migrations проекта для подключения «{conf.name}»?\n"
                                       "Путь или sftp://хост/путь:")
        loc = loc.strip() if ok else ""
        if not loc:
            return None
        conf.migrations_dir = fs.conf.migrations_dir = loc
        dbconf.save(main.db_conns)
    got = main.resolve(loc)
    if not got:
        return None
    mfs, mdir = got
    if getattr(mfs, "scheme", "") == "db" or not mfs.isdir(mdir):
        QMessageBox.warning(main, "Миграции", f"Каталог миграций не найден:\n{loc}\n\n"
                            "Поправь его в «Сеть → Базы данных…» (поле «Миграции Laravel»).")
        return None
    return mfs, mdir


def execute(main, panel, plan, what, action, info, mig_op, author):
    """Выполнить план ТОЛЬКО через журнал; если в базе Laravel — с файлом миграции."""
    fs, db, table = table_ctx(panel)
    s = fs.session(db)
    try:
        st = run_bg(main, "Проверка журнала", lambda ui: ddllog.status(s, db), delay=0.3, abandon=True)
    except Exception as e:
        QMessageBox.warning(main, "Журнал", f"Не удалось проверить таблицы журнала:\n\n{e}")
        return False
    need = set()
    if not st["log"]:
        if QMessageBox.question(main, "Журнал изменений",
                                f"В базе {db} нет журнала {ddllog.LOG}.\n\nБез журнала изменения структуры "
                                "не выполняются. Создать его? (нужно право CREATE)") != QMessageBox.Yes:
            return False
        need.add("log")
    mig = st["migrations"]
    if mig is None:
        box = QMessageBox(QMessageBox.Question, "Миграции Laravel",
                          f"В базе {db} нет таблицы migrations.\n\nСоздать её (как «php artisan migrate:install»)? "
                          "Тогда к каждому изменению будет файл миграции Laravel и строка в migrations.",
                          parent=main)
        create = box.addButton("Создать migrations", QMessageBox.AcceptRole)
        only = box.addButton("Только журнал", QMessageBox.RejectRole)
        box.addButton(QMessageBox.Cancel)
        box.setDefaultButton(only)
        box.exec()
        if box.clickedButton() is create:
            need.add("migrations")
            mig = "laravel"
        elif box.clickedButton() is not only:
            return False
    elif mig == "foreign":
        main.statusBar().showMessage("Таблица migrations не похожа на Laravel — её не трогаем, пишем только журнал", 8000)
    if need:
        try:
            run_bg(main, "Создание журнала", lambda ui: ddllog.create_tables(s, db, need, author), delay=0.3)
        except Exception as e:
            QMessageBox.warning(main, "Журнал", f"Не удалось создать {', '.join(sorted(need))}:\n\n{e}\n\n"
                                "Изменение структуры НЕ выполнено.")
            return False

    snake, body = migration_php(fs, table, info, mig_op)
    now = datetime.datetime.now()
    header = (f"Создано TCLinux {__version__}: {author}, {now:%Y-%m-%d %H:%M:%S}, {fs.uri('/' + db + '/' + table)}.\n"
              "На этом сервере изменение уже выполнено и записано в migrations.")
    php = laravel.render(*body, header=header) if body else None
    migration = None
    if mig == "laravel":
        if not php:
            QMessageBox.warning(main, "Миграции", "Не удалось составить миграцию Laravel — изменение НЕ выполнено.")
            return False
        where = _migrations_dir(main, fs)
        if not where:
            return False
        mfs, mdir = where
        fname = laravel.file_name(snake, now)
        path = posixpath.join(mdir, fname)
        if mfs.lexists(path):
            QMessageBox.warning(main, "Миграции", f"Файл уже существует:\n{mfs.uri(path)}")
            return False
        migration = {"name": fname[:-4], "write": lambda: _write_text(mfs, path, php),
                     "remove": lambda: mfs.remove(path)}
    try:
        # DDL нельзя «бросить» посередине — ждём, пока сервер закончит (abandon=False)
        log_id, warn = run_bg(main, what, lambda ui: ddllog.apply(s, db, table, action, plan, author,
                                                                  eloquent=php, migration=migration), delay=0.3)
    except ddllog.LogUnavailable as e:
        QMessageBox.warning(main, "Изменение структуры", f"{what}: не выполнено.\n\n{e}")
        return False
    except dbdrv.DdlFailed as e:
        msg = f"{what}: не выполнено.\n\n{e}"
        if e.done:
            msg += "\n\nУже выполнено до ошибки (записано в журнал как partial):\n" + ";\n".join(e.done)
        if "CONCURRENTLY" in str(plan.sql) and fs.conf.kind == "postgres":
            msg += ("\n\nЕсли не удалось CREATE INDEX CONCURRENTLY, PostgreSQL оставляет недействительный "
                    "индекс (INVALID) — его стоит удалить.")
        QMessageBox.warning(main, "Изменение структуры", msg)
        panel.reload()
        return False
    except Exception as e:
        QMessageBox.warning(main, "Изменение структуры", f"{what}: ошибка.\n\n{e}")
        return False
    panel.marked.clear()
    panel.reload()
    done = f"✔ {what}: выполнено, журнал #{log_id}" + (f", миграция {migration['name']}" if migration else "")
    if warn:
        QMessageBox.warning(main, "Изменение структуры", f"{done}\n\n⚠ {warn}")
    main.statusBar().showMessage(done, 8000)
    return True


# ---------- поле ----------
class ColumnDialog(QDialog):
    def __init__(self, main, title, dialect, col=None, where="", readonly=False):
        super().__init__(main)
        self.setWindowTitle(title)
        self.dialect = dialect
        base, length, _suffix = dbddl.split_type(col["type"]) if col else ("", "", "")
        self.f_name = QLineEdit(col["name"] if col else "")
        self.f_type = QComboBox()
        types = list(dbddl.TYPES[dialect])
        if base and base.lower() not in types:
            types.insert(0, base)               # тип не из списка (enum, geometry…) — показываем, но менять на него нельзя
        self.f_type.addItems(types)
        self.f_type.setCurrentText(base or ("varchar" if dialect == "mysql" else "text"))
        self.f_len = QLineEdit(length)
        self.f_len.setPlaceholderText("например 255 или 10,2")
        self.f_null = QCheckBox("допускается NULL")
        self.f_null.setChecked(col["null"] if col else True)
        self.f_key = QComboBox()
        for k, title_ in zip(dbddl.KEYS, ["нет", "первичный (PRIMARY)", "уникальный (UNIQUE)", "индекс (INDEX)"]):
            self.f_key.addItem(title_, k)
        form = QFormLayout()
        if where:
            form.addRow("", QLabel(where))
        form.addRow("Имя:", self.f_name)
        form.addRow("Тип:", self.f_type)
        form.addRow("Размер:", self.f_len)
        form.addRow("", self.f_null)
        form.addRow("Ключ:", self.f_key)
        if col and col.get("comment"):
            cm = QLabel(col["comment"])
            cm.setWordWrap(True)
            form.addRow("Комментарий:", cm)
        note = None
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("Закрыть" if readonly else "Отмена")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        if readonly:
            for w in (self.f_name, self.f_type, self.f_len, self.f_null, self.f_key):
                w.setEnabled(False)
            # подпись с переносом — НЕ в QFormLayout: он плохо считает высоту переносимого текста и обрезает её
            note = QLabel("🔒 Только просмотр — изменение структуры не разрешено. "
                          "Разрешить: Insert на этой таблице в списке таблиц.")
            note.setStyleSheet("color:gray;")
            note.setWordWrap(True)
        else:
            ok = QPushButton("Дальше…")
            ok.setDefault(True)
            ok.clicked.connect(self.accept)
            buttons.addWidget(ok)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        if note:
            lay.addWidget(note)
        lay.addLayout(buttons)
        self.setMinimumWidth(480)
        self.adjustSize()                       # высота — по содержимому, с учётом переносов

    def set_key(self, key):
        self.f_key.setCurrentIndex(max(0, self.f_key.findData(key)))

    def spec(self):
        return dbddl.ColumnSpec(self.f_name.text(), self.f_type.currentText(), self.f_len.text().strip(),
                                self.f_null.isChecked(), self.f_key.currentData())


def _column_entries(panel):
    """Поля в порядке панели: [(имя, путь)] — без [..]."""
    res = []
    for i in range(panel.tree.topLevelItemCount()):
        it = panel.tree.topLevelItem(i)
        p = it.data(0, Qt.UserRole)               # ROLE_PATH панели
        if p and len([x for x in p.split("/") if x]) == 3:
            res.append((p.rsplit("/", 1)[1], p))
    return res


def current_column(panel):
    it = panel.tree.currentItem()
    p = it.data(0, Qt.UserRole) if it else None
    if p and len([x for x in p.split("/") if x]) == 3:
        return p.rsplit("/", 1)[1]
    return None


def add_field(main, panel):
    if not allowed(main, panel):
        return
    author = ensure_author(main)
    if not author:
        return
    fs, db, table = table_ctx(panel)
    info = load_info(main, panel)
    if not info:
        return
    after = current_column(panel)
    where = f"после поля «{after}»" if after else "в начало таблицы"
    dlg = ColumnDialog(main, f"Новое поле — {fs.uri(panel.path)}", fs.conf.kind, where=where)
    while dlg.exec() == QDialog.Accepted:
        spec = dlg.spec()
        ref = fs.ref(db, table)
        mig_op = dict(op="add", spec=spec, after=after, first=after is None)
        pd = PlanDialog(main, "Добавить поле", lambda online: dbddl.add_column(
            fs.conf.kind, ref, table, spec, after=after, first=after is None, online=online), fs.conf.kind, info,
            php=_php_preview(fs, table, info, mig_op), author=author)
        if pd.plan is None:                     # ошибка в форме — показать и вернуться к форме
            QMessageBox.warning(main, "Добавить поле", pd.warn.text())
            continue
        if pd.exec() == QDialog.Accepted:
            execute(main, panel, pd.plan, f"Добавить поле {spec.name}", "add_column", info, mig_op, author)
        return


def edit_field(main, panel):
    col = current_column(panel)
    if not col:
        return
    fs, db, table = table_ctx(panel)
    info = load_info(main, panel)
    if not info:
        return
    c = next((x for x in info["columns"] if x["name"] == col), None)
    if not c:
        return
    if fs.conf.kind not in dbddl.TYPES:          # SQLite: показать поле — и всё
        bits = [c["type"] or "без типа", "NULL" if c["null"] else "NOT NULL"]
        if c["default"] is not None:
            bits.append(f"по умолчанию {c['default']}")
        bits += [x for x in (c["key"] and "первичный ключ", c["extra"]) if x]
        main.statusBar().showMessage(f"{col}: {', '.join(bits)}. Изменение структуры для "
                                     f"{getattr(fs, 'title', fs.conf.kind)} пока не поддерживается; F1 — схема", 10000)
        return
    writable = f"{db}.{table}" in fs.writable
    author = ensure_author(main) if writable else ""
    if writable and not author:
        return
    dlg = ColumnDialog(main, f"Поле {col} — {fs.uri(panel.path)}", fs.conf.kind, col=c, readonly=not writable)
    dlg.set_key(dbddl.column_key(info, col)[0])
    while dlg.exec() == QDialog.Accepted:
        spec = dlg.spec()
        ref = fs.ref(db, table)
        mig_op = dict(op="modify", old=col, spec=spec)
        pd = PlanDialog(main, f"Изменить поле {col}", lambda online: dbddl.modify_column(
            fs.conf.kind, ref, table, info, col, spec, online=online), fs.conf.kind, info,
            php=_php_preview(fs, table, info, mig_op), author=author)
        if pd.plan is None:                     # ошибка в форме — показать и вернуться к форме
            QMessageBox.warning(main, "Изменить поле", pd.warn.text())
            continue
        if pd.exec() == QDialog.Accepted:
            execute(main, panel, pd.plan, f"Изменить поле {col}", "modify_column", info, mig_op, author)
        return


def drop_field(main, panel):
    col = current_column(panel)
    if not col or not allowed(main, panel):
        return
    author = ensure_author(main)
    if not author:
        return
    fs, db, table = table_ctx(panel)
    info = load_info(main, panel)
    if not info:
        return
    ref = fs.ref(db, table)
    mig_op = dict(op="drop", col=col)
    pd = PlanDialog(main, f"Удалить поле {col}", lambda online: dbddl.drop_column(
        fs.conf.kind, ref, info, col, online=online), fs.conf.kind, info, confirm_name=col,
        php=_php_preview(fs, table, info, mig_op), author=author)
    if pd.exec() == QDialog.Accepted:
        execute(main, panel, pd.plan, f"Удалить поле {col}", "drop_column", info, mig_op, author)


# ---------- составной ключ ----------
class KeyDialog(QDialog):
    def __init__(self, main, title, dialect, table, cols):
        super().__init__(main)
        self.setWindowTitle(title)
        self.dialect, self.table = dialect, table
        self.kind = QComboBox()
        for k, t in (("INDEX", "индекс (INDEX)"), ("UNIQUE", "уникальный (UNIQUE)"), ("PRIMARY", "первичный (PRIMARY)")):
            self.kind.addItem(t, k)
        self.kind.currentIndexChanged.connect(self._auto_name)
        self.order = QListWidget()
        self.order.addItems(cols)
        up, down = QPushButton("Выше"), QPushButton("Ниже")
        up.clicked.connect(lambda: self._move(-1))
        down.clicked.connect(lambda: self._move(1))
        self.name = QLineEdit()
        self._auto_name()
        form = QFormLayout()
        form.addRow("Вид:", self.kind)
        side = QVBoxLayout()
        side.addWidget(up)
        side.addWidget(down)
        side.addStretch(1)
        row = QHBoxLayout()
        row.addWidget(self.order, 1)
        row.addLayout(side)
        form.addRow("Поля (порядок важен):", row)
        form.addRow("Имя индекса:", self.name)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("Отмена")
        cancel.clicked.connect(self.reject)
        ok = QPushButton("Дальше…")
        ok.setDefault(True)
        ok.clicked.connect(self.accept)
        buttons.addWidget(cancel)
        buttons.addWidget(ok)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addLayout(buttons)
        self.resize(460, 0)

    def cols(self):
        return [self.order.item(i).text() for i in range(self.order.count())]

    def _move(self, d):
        r = self.order.currentRow()
        t = r + d
        if r < 0 or not 0 <= t < self.order.count():
            return
        it = self.order.takeItem(r)
        self.order.insertItem(t, it)
        self.order.setCurrentRow(t)
        self._auto_name()

    def _auto_name(self):
        k = self.kind.currentData()
        self.name.setEnabled(k != "PRIMARY")
        self.name.setText("" if k == "PRIMARY" else
                          dbddl.index_name(self.dialect, "uq" if k == "UNIQUE" else "idx", self.table, self.cols()))


def composite_key(main, panel):
    if not allowed(main, panel):
        return
    author = ensure_author(main)
    if not author:
        return
    fs, db, table = table_ctx(panel)
    marked = [name for name, path in _column_entries(panel) if path in panel.marked]
    if len(marked) < 2:
        main.statusBar().showMessage("Составной ключ: пометь пробелом два поля или больше и нажми F4", 6000)
        return
    info = load_info(main, panel)
    if not info:
        return
    dlg = KeyDialog(main, f"Составной ключ — {fs.uri(panel.path)}", fs.conf.kind, table, marked)
    if dlg.exec() != QDialog.Accepted:
        return
    kind, cols, name = dlg.kind.currentData(), dlg.cols(), dlg.name.text().strip() or None
    ref = fs.ref(db, table)
    mig_op = dict(op="key", kind=kind, cols=cols, name=name)
    pd = PlanDialog(main, "Составной ключ", lambda online: dbddl.add_composite_key(
        fs.conf.kind, ref, table, info, cols, kind, name, online=online), fs.conf.kind, info,
        php=_php_preview(fs, table, info, mig_op), author=author)
    if pd.exec() == QDialog.Accepted:
        execute(main, panel, pd.plan, f"Ключ ({', '.join(cols)})", "add_key", info, mig_op, author)
