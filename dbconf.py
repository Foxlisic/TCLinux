"""Подключения к базам данных: описание, хранение, пароли. Без Qt.

Где что лежит:
  ~/.config/tclinux/databases.json   — подключения БЕЗ паролей, права 0600
  системное хранилище (keyring)      — пароли, если пользователь попросил запомнить
  память процесса                    — пароль на сеанс, если хранилища нет или «не запоминать»

Безопасность заложена в саму модель: у подключения НЕТ флага «разрешить запись».
Любой сеанс открывается только на чтение; запись (шаг 4) включается вручную и по одной
таблице, только на текущий сеанс и не сохраняется на диск.
"""
import json
import os
import re
import uuid
from dataclasses import asdict, dataclass, field

KINDS = {"mysql": ("MySQL / MariaDB", 3306), "postgres": ("PostgreSQL", 5432)}
NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")   # имя идёт в адрес db://<имя>/…
KEYRING_SERVICE = "tclinux-db"


def config_path() -> str:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "tclinux", "databases.json")


@dataclass
class DbConn:
    name: str = ""
    kind: str = "mysql"
    host: str = "127.0.0.1"         # как база видна С SSH-СЕРВЕРА (если ssh задан) или отсюда
    port: int = 3306
    user: str = ""
    database: str = ""              # пусто — показать все доступные базы
    ssh: str = ""                   # alias из ~/.ssh/config / user@host[:port]; пусто — напрямую
    migrations_dir: str = ""        # каталог миграций Laravel (database/migrations): путь или sftp://…
    save_password: bool = False
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])

    def validate(self) -> list[str]:
        errs = []
        if not NAME_RE.match(self.name):
            errs.append("Имя: латиница, цифры, «_ . -», до 64 символов (оно станет частью адреса db://имя/)")
        if self.kind not in KINDS:
            errs.append(f"Неизвестный тип базы: {self.kind}")
        if not self.host.strip():
            errs.append("Не указан хост")
        if not (0 < int(self.port) < 65536):
            errs.append("Порт должен быть от 1 до 65535")
        if not self.user.strip():
            errs.append("Не указан пользователь")
        return errs

    def where(self) -> str:
        """Человеческое описание: куда подключаемся и через что."""
        target = f"{self.user}@{self.host}:{self.port}" + (f"/{self.database}" if self.database else "")
        return f"{target} через ssh {self.ssh}" if self.ssh else target


_FIELDS = {f for f in DbConn.__dataclass_fields__}


def load(path: str | None = None) -> list[DbConn]:
    path = path or config_path()
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    res, names = [], set()
    for item in data if isinstance(data, list) else []:
        if not isinstance(item, dict):
            continue
        c = DbConn(**{k: v for k, v in item.items() if k in _FIELDS})
        try:
            c.port = int(c.port)
        except (TypeError, ValueError):
            continue
        if c.validate() or c.name in names:   # битые и дубли имён пропускаем, а не падаем
            continue
        names.add(c.name)
        res.append(c)
    return res


def save(conns: list[DbConn], path: str | None = None):
    path = path or config_path()
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tmp = path + ".tmp"
    # 0600 с момента создания: хосты и логины — тоже не для чужих глаз
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump([asdict(c) for c in conns], f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def check_unique(conns: list[DbConn]) -> list[str]:
    seen, errs = set(), []
    for c in conns:
        if c.name in seen:
            errs.append(f"Имя «{c.name}» встречается дважды")
        seen.add(c.name)
    return errs


# ---------- пароли ----------
class Secrets:
    """Пароли: keyring (GNOME Keyring / KWallet через Secret Service) или только память процесса."""

    def __init__(self):
        self.mem: dict[str, str] = {}
        self.kr = None
        try:
            import keyring
            from keyring.backends import fail
            backend = keyring.get_keyring()
            # «fail»-бэкенд и бэкенды с приоритетом < 1 (plaintext и т.п.) не годятся
            if not isinstance(backend, fail.Keyring) and getattr(backend, "priority", 0) >= 1:
                self.kr = keyring
        except Exception:
            self.kr = None

    @property
    def available(self) -> bool:
        return self.kr is not None

    def get(self, conn: DbConn) -> str | None:
        if conn.id in self.mem:
            return self.mem[conn.id]
        if conn.save_password and self.kr:
            try:
                return self.kr.get_password(KEYRING_SERVICE, conn.id)
            except Exception:
                return None
        return None

    def put(self, conn: DbConn, password: str):
        self.mem[conn.id] = password
        if conn.save_password and self.kr:
            try:
                self.kr.set_password(KEYRING_SERVICE, conn.id, password)
            except Exception:
                pass                       # не смогли сохранить — останется на сеанс

    def forget(self, conn: DbConn):
        self.mem.pop(conn.id, None)
        if self.kr:
            try:
                self.kr.delete_password(KEYRING_SERVICE, conn.id)
            except Exception:
                pass
