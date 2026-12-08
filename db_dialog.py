"""Сеть -> Базы: список подключений к БД и их правка."""
import dataclasses

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
                               QHBoxLayout, QLabel, QLineEdit, QListWidget, QMessageBox,
                               QPushButton, QSpinBox, QVBoxLayout, QWidget)

from dbconf import KINDS, DbConn, check_unique
from theme import C

NO_SSH = "(напрямую, без SSH)"


class DbConnectionsDialog(QDialog):
    """conns — список DbConn (правим копии; наружу — только по OK).
    test(conn, password) -> текст отчёта или исключение (подключение делает главное окно)."""

    def __init__(self, conns, secrets, ssh_hosts, test, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Подключения к базам данных")
        self.resize(820, 520)
        self.secrets, self.test = secrets, test
        self.conns = [dataclasses.replace(c) for c in conns]
        self.passwords: dict[str, str] = {}       # введённые здесь пароли: id -> пароль
        self.forget: set[str] = set()             # id, чьи пароли убрать из хранилища
        self.removed: list[DbConn] = []
        self.cur = None

        banner = QLabel("🔒 Все подключения открываются <b>только на чтение</b> — это проверяет сама база. "
                        "Запись можно будет включить вручную, по одной таблице и только до конца сеанса.")
        banner.setWordWrap(True)
        banner.setStyleSheet(f"background:{C.BANNER_BG.name()}; border:1px solid {C.BANNER_BORDER.name()}; padding:6px;")

        # --- список ---
        self.list = QListWidget()
        self.list.currentRowChanged.connect(self._select)
        add, rm = QPushButton("Добавить"), QPushButton("Удалить")
        add.clicked.connect(self._add)
        rm.clicked.connect(self._remove)
        lcol = QVBoxLayout()
        lcol.addWidget(self.list, 1)
        row = QHBoxLayout()
        row.addWidget(add)
        row.addWidget(rm)
        lcol.addLayout(row)

        # --- форма ---
        self.f_name = QLineEdit()
        self.f_kind = QComboBox()
        for k, (title, _port) in KINDS.items():
            self.f_kind.addItem(title, k)
        self.f_kind.currentIndexChanged.connect(self._kind_changed)
        self.f_ssh = QComboBox()
        self.f_ssh.setEditable(True)
        self.f_ssh.addItems([NO_SSH] + list(ssh_hosts))
        self.f_host = QLineEdit()
        self.f_port = QSpinBox()
        self.f_port.setRange(1, 65535)
        self.f_user = QLineEdit()
        self.f_pass = QLineEdit()
        self.f_pass.setEchoMode(QLineEdit.Password)
        self.f_save = QCheckBox("Запомнить в системном хранилище паролей")
        if not secrets.available:
            self.f_save.setEnabled(False)
            self.f_save.setToolTip("Хранилище недоступно (pip install keyring + GNOME Keyring/KWallet). "
                                   "Пароль будет спрошен при подключении и забыт при выходе.")
        self.f_mig = QLineEdit()
        self.f_mig.setPlaceholderText("~/proj/database/migrations или sftp://prod/var/www/app/database/migrations")
        self.f_db = QLineEdit()
        self.f_db.setPlaceholderText("пусто — показать все доступные базы")
        hint = QLabel("Хост и порт — как база видна <b>с SSH-сервера</b> (обычно 127.0.0.1), "
                      "если подключение через SSH; иначе — отсюда.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color:gray;")
        test = QPushButton("Проверить подключение")
        test.clicked.connect(self._test)

        form = QFormLayout()
        form.addRow("Имя (в адресе db://…):", self.f_name)
        form.addRow("Тип:", self.f_kind)
        form.addRow("Через SSH:", self.f_ssh)
        form.addRow("Хост:", self.f_host)
        form.addRow("Порт:", self.f_port)
        form.addRow("Пользователь:", self.f_user)
        form.addRow("Пароль:", self.f_pass)
        form.addRow("", self.f_save)
        form.addRow("База:", self.f_db)
        form.addRow("Миграции Laravel:", self.f_mig)
        form.addRow("", hint)
        form.addRow("", test)
        self.formw = QWidget()
        self.formw.setLayout(form)

        body = QHBoxLayout()
        body.addLayout(lcol, 1)
        body.addWidget(self.formw, 2)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._ok)
        buttons.rejected.connect(self.reject)

        lay = QVBoxLayout(self)
        lay.addWidget(banner)
        lay.addLayout(body, 1)
        lay.addWidget(buttons)

        for c in self.conns:
            self.list.addItem(c.name)
        if self.conns:
            self.list.setCurrentRow(0)
        else:
            self.formw.setEnabled(False)

    # ---------- форма <-> объект ----------
    def _store(self):
        """Забрать значения формы в текущий объект."""
        c = self.cur
        if c is None:
            return
        c.name = self.f_name.text().strip()
        c.kind = self.f_kind.currentData()
        ssh = self.f_ssh.currentText().strip()
        c.ssh = "" if ssh in ("", NO_SSH) else ssh
        c.host = self.f_host.text().strip()
        c.port = self.f_port.value()
        c.user = self.f_user.text().strip()
        c.database = self.f_db.text().strip()
        c.migrations_dir = self.f_mig.text().strip()
        was_saved = c.save_password
        c.save_password = self.f_save.isChecked() and self.f_save.isEnabled()
        if was_saved and not c.save_password:
            self.forget.add(c.id)                 # сняли галку — убрать пароль из хранилища
        if self.f_pass.text():
            self.passwords[c.id] = self.f_pass.text()
        row = self.conns.index(c)
        self.list.item(row).setText(c.name or "(без имени)")

    def _load(self, c: DbConn):
        self.f_name.setText(c.name)
        self.f_kind.blockSignals(True)
        self.f_kind.setCurrentIndex(max(0, self.f_kind.findData(c.kind)))
        self.f_kind.blockSignals(False)
        self.f_ssh.setCurrentText(c.ssh or NO_SSH)
        self.f_host.setText(c.host)
        self.f_port.setValue(c.port)
        self.f_user.setText(c.user)
        self.f_db.setText(c.database)
        self.f_mig.setText(c.migrations_dir)
        self.f_save.setChecked(c.save_password)
        self.f_pass.clear()
        known = c.id in self.passwords or self.secrets.get(c) is not None
        self.f_pass.setPlaceholderText("сохранён — оставь пустым, чтобы не менять" if known else "")

    def _select(self, row):
        self._store()
        self.cur = self.conns[row] if 0 <= row < len(self.conns) else None
        self.formw.setEnabled(self.cur is not None)
        if self.cur:
            self._load(self.cur)

    def _kind_changed(self):
        # порт по умолчанию меняем, только если в поле стоит порт по умолчанию другого типа
        defaults = {p for _t, p in KINDS.values()}
        if self.f_port.value() in defaults:
            self.f_port.setValue(KINDS[self.f_kind.currentData()][1])

    def _add(self):
        self._store()
        c = DbConn(name=f"db{len(self.conns) + 1}")
        self.conns.append(c)
        self.list.addItem(c.name)
        self.list.setCurrentRow(len(self.conns) - 1)
        self.f_name.setFocus()
        self.f_name.selectAll()

    def _remove(self):
        row = self.list.currentRow()
        if row < 0:
            return
        c = self.conns[row]
        if QMessageBox.question(self, "Удаление", f"Удалить подключение «{c.name}»?") != QMessageBox.Yes:
            return
        self.cur = None                           # не сохранять форму в удаляемый объект
        self.removed.append(c)
        del self.conns[row]
        self.list.takeItem(row)

    # ---------- проверка и OK ----------
    def _password_for(self, c):
        return self.passwords.get(c.id) or self.secrets.get(c)

    def _test(self):
        self._store()
        c = self.cur
        errs = c.validate()
        if errs:
            QMessageBox.warning(self, "Проверка", "\n".join(errs))
            return
        try:
            report = self.test(c, self._password_for(c))
        except Exception as e:
            QMessageBox.warning(self, "Проверка не прошла", f"{c.where()}\n\n{e or type(e).__name__}")
            return
        if report:
            QMessageBox.information(self, "Проверка подключения", report)

    def _ok(self):
        self._store()
        errs = []
        for c in self.conns:
            errs += [f"{c.name or '(без имени)'}: {e}" for e in c.validate()]
        errs += check_unique(self.conns)
        if errs:
            QMessageBox.warning(self, "Подключения", "\n".join(errs))
            return
        self.accept()
