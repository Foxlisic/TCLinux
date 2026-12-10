"""SFTP-файловая система на paramiko.

Подключение берёт всё из ~/.ssh/config (HostName, User, Port, IdentityFile,
ProxyCommand, ProxyJump), ключи — из ssh-agent и ~/.ssh/id_*. Ключ сервера
проверяется по ~/.ssh/known_hosts; незнакомый — спрашиваем пользователя и
дописываем строку в known_hosts, как это делает ssh. Изменившийся ключ — отказ.

Адрес панели: sftp://<alias>/<путь>, где alias — имя хоста, как его набрали
(prod, user@1.2.3.4:2222). По этому префиксу FS регистрируется в vfs.REGISTRY.
"""
import base64
import errno
import functools
import getpass
import hashlib
import os
import posixpath
import socket
import stat as st
import threading

import paramiko

from vfs import FS, Entry

SSH_CONFIG = os.path.expanduser("~/.ssh/config")
KNOWN_HOSTS = os.path.expanduser("~/.ssh/known_hosts")


def _net(fn):
    """Обрыв связи у paramiko — SSHException/EOFError/socket.error, а не OSError.
    fileops ловит только OSError, поэтому переводим: операция запишет ошибку, а не упадёт.
    Заодно все вызовы к одному серверу идут по очереди (lock): фоновый поток и GUI не столкнутся."""
    @functools.wraps(fn)
    def wrap(self, *a, **kw):
        try:
            with self.lock:        # SFTPClient нельзя дёргать из двух потоков одновременно
                return fn(self, *a, **kw)
        except OSError:
            raise
        except (paramiko.SSHException, EOFError, socket.error) as e:
            raise ConnectionError(errno.ECONNRESET, f"связь с сервером потеряна: {e}") from e
    return wrap


class SftpFS(FS):
    local = False
    scheme = "sftp"

    def __init__(self, alias: str, client, sftp, home: str = "/"):
        self.alias, self.client, self.sftp, self.home = alias, client, sftp, home
        self.lock = threading.RLock()
        self.prefix = f"sftp://{alias}"

    def uri(self, path):
        return self.prefix + path

    @staticmethod
    def _entry(path, a, is_link=False):
        return Entry(posixpath.basename(path) or "/", path, a.st_mode or 0, a.st_size or 0,
                     a.st_mtime or 0, a.st_atime or 0, is_link)

    def open_walker(self):
        """Отдельный SFTP-канал того же соединения — для долгих обходов (размер папки):
        не держит self.lock, GUI и копирование в это время работают. Закрыть — .close()."""
        with self.lock:
            return self.client.open_sftp()

    # --- чтение ---
    @_net
    def listdir(self, path):
        res = []
        for a in self.sftp.listdir_attr(path):       # сервер отдаёт lstat — симлинки дорезолвим сами
            p = posixpath.join(path, a.filename)
            if st.S_ISLNK(a.st_mode or 0):
                try:
                    res.append(self._entry(p, self.sftp.stat(p), True))
                except OSError:
                    res.append(self._entry(p, a, True))   # битый симлинк
            else:
                res.append(self._entry(p, a))
        return res

    @_net
    def stat(self, path):
        return self._entry(path, self.sftp.stat(path))

    @_net
    def lstat(self, path):
        a = self.sftp.lstat(path)
        return self._entry(path, a, st.S_ISLNK(a.st_mode or 0))

    @_net
    def readlink(self, path):
        return self.sftp.readlink(path)

    @_net
    def open_read(self, path):
        f = self.sftp.open(path, "rb")
        try:
            f.prefetch()        # запросы блоков летят пачкой, а не «спросил-дождался» — в разы быстрее
        except Exception:
            pass
        return f

    # --- запись ---
    @_net
    def open_write(self, path):
        f = self.sftp.open(path, "wxb")   # x — O_EXCL: файла быть не должно
        f.set_pipelined(True)              # не ждём подтверждения каждого блока
        return f

    @_net
    def mkdir(self, path):
        self.sftp.mkdir(path)

    @_net
    def rename(self, src, dst):
        try:
            self.sftp.rename(src, dst)
        except OSError as e:
            if e.errno is None:
                # SFTP отвечает безликим FAILURE, в т.ч. при переносе между разделами сервера.
                # Говорим «другой раздел» — Transfer тогда перейдёт на копию+удаление,
                # а настоящая причина (права и т.п.) всплывёт уже там с понятной ошибкой.
                raise OSError(errno.EXDEV, str(e)) from e
            raise

    @_net
    def replace(self, src, dst):
        try:
            self.sftp.posix_rename(src, dst)   # расширение OpenSSH: атомарно с перезаписью
        except OSError as e:
            if e.errno is not None:
                raise
            self.sftp.remove(dst)              # сервер без расширения — по-простому
            self.sftp.rename(src, dst)

    @_net
    def remove(self, path):
        self.sftp.remove(path)

    @_net
    def rmdir(self, path):
        self.sftp.rmdir(path)

    @_net
    def symlink(self, target, path):
        self.sftp.symlink(target, path)

    @_net
    def set_attrs(self, path, src):
        self.sftp.chmod(path, st.S_IMODE(src.mode))
        self.sftp.utime(path, (src.atime or src.mtime, src.mtime))

    def close(self):
        for x in (self.sftp, self.client):
            try:
                x.close()
            except Exception:
                pass


# ---------- подключение ----------
def _ssh_config():
    if os.path.exists(SSH_CONFIG):
        return paramiko.SSHConfig.from_path(SSH_CONFIG)
    return paramiko.SSHConfig()


def config_hosts() -> list[str]:
    """Хосты из ~/.ssh/config без масок (* ? !) — для списка в диалоге."""
    return sorted(h for h in _ssh_config().get_hostnames() if not any(c in h for c in "*?!"))


def parse_target(text: str) -> tuple[str, str | None, int | None]:
    """'prod' | 'user@host' | 'user@host:2222' -> (host, user, port)."""
    user = port = None
    host = text.strip()
    if "@" in host:
        user, host = host.rsplit("@", 1)
    if host.count(":") == 1:
        host, p = host.split(":")
        port = int(p)
    return host, user, port


def fingerprint(key) -> str:
    """Как показывает ssh: SHA256:base64 без хвостовых '='."""
    return "SHA256:" + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip("=")


class AskHostKey(paramiko.MissingHostKeyPolicy):
    """Незнакомый сервер: спросить через ask(host, keytype, fp) и, если да, запомнить в known_hosts."""

    def __init__(self, ask):
        self.ask = ask

    def missing_host_key(self, client, hostname, key):
        # hostname тут уже в формате known_hosts: «host» или «[host]:port»
        if not self.ask(hostname, key.get_name(), fingerprint(key)):
            raise paramiko.SSHException("ключ сервера не принят")
        client.get_host_keys().add(hostname, key.get_name(), key)
        try:
            os.makedirs(os.path.dirname(KNOWN_HOSTS), mode=0o700, exist_ok=True)
            with open(KNOWN_HOSTS, "a") as f:     # дописываем, а не переписываем: чужие строки не трогаем
                f.write(f"{hostname} {key.get_name()} {key.get_base64()}\n")
        except OSError:
            pass                                   # не смогли запомнить — спросим в следующий раз


def connect(alias: str, ask_hostkey, timeout: float = 15) -> SftpFS:
    host, user, port = parse_target(alias)
    c = _ssh_config().lookup(host)
    hostname = c.get("hostname", host)
    user = user or c.get("user") or getpass.getuser()
    port = int(port or c.get("port", 22))
    keys = [p for p in (os.path.expanduser(k) for k in c.get("identityfile", [])) if os.path.exists(p)]

    sock = None
    if c.get("proxycommand"):
        sock = paramiko.ProxyCommand(c["proxycommand"])
    elif c.get("proxyjump"):
        sock = paramiko.ProxyCommand(f"ssh -W {hostname}:{port} {c['proxyjump']}")

    client = paramiko.SSHClient()
    client.load_system_host_keys()                 # ~/.ssh/known_hosts (в т.ч. хешированные строки)
    if os.path.exists("/etc/ssh/ssh_known_hosts"):
        client.load_system_host_keys("/etc/ssh/ssh_known_hosts")
    client.set_missing_host_key_policy(AskHostKey(ask_hostkey))
    client.connect(hostname, port=port, username=user, key_filename=keys or None,
                   allow_agent=True, look_for_keys=True, sock=sock,
                   timeout=timeout, banner_timeout=timeout, auth_timeout=timeout)
    client.get_transport().set_keepalive(30)       # чтобы NAT/фаервол не рвали простаивающее соединение
    sftp = client.open_sftp()
    return SftpFS(alias, client, sftp, sftp.normalize("."))
