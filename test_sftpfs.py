"""SftpFS поверх поддельного SFTPClient (локальный диск с тем же API, что у paramiko).
Проверяет наш слой и fileops, а не сам paramiko и сеть. Запускается и без paramiko."""
import errno, os, sys, tempfile, types
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

if "paramiko" not in sys.modules:                 # заглушка, если paramiko не установлен
    try:
        import paramiko  # noqa
    except ImportError:
        pm = types.ModuleType("paramiko")
        class SSHException(Exception): pass
        class MissingHostKeyPolicy: pass
        pm.SSHException, pm.MissingHostKeyPolicy = SSHException, MissingHostKeyPolicy
        sys.modules["paramiko"] = pm
import paramiko
import fileops as fo
from vfs import LOCAL, Registry
from sftpfs import SftpFS, parse_target

class Attr:
    def __init__(s, name, r): s.filename=name; s.st_mode=r.st_mode; s.st_size=r.st_size; s.st_mtime=int(r.st_mtime); s.st_atime=int(r.st_atime)

class FakeFile:
    def __init__(s, f): s.f=f; s.pipelined=s.prefetched=False
    def prefetch(s): s.prefetched=True
    def set_pipelined(s, v): s.pipelined=v
    def read(s, n): return s.f.read(n)
    def write(s, b): s.f.write(b)
    def close(s): s.f.close()
    def __enter__(s): return s
    def __exit__(s, *a): s.close()

class FakeSFTP:
    """Как paramiko: пути серверные, ошибки без errno для «безликого» FAILURE."""
    def __init__(s, root, cross_mount=None): s.root=root; s.cross=cross_mount; s.files=[]; s.drop=False
    def _r(s, p): return s.root + p
    def _chk(s):
        if s.drop: raise paramiko.SSHException("Socket is closed")
    def listdir_attr(s, p): s._chk(); return [Attr(n, os.lstat(os.path.join(s._r(p), n))) for n in os.listdir(s._r(p))]
    def stat(s, p): s._chk(); return Attr(os.path.basename(p), os.stat(s._r(p)))
    def lstat(s, p): s._chk(); return Attr(os.path.basename(p), os.lstat(s._r(p)))
    def readlink(s, p): return os.readlink(s._r(p))
    def open(s, p, mode):
        s._chk()
        if mode == "rb": f = FakeFile(open(s._r(p), "rb"))
        elif mode == "wxb": f = FakeFile(open(s._r(p), "xb"))
        else: raise ValueError(mode)
        s.files.append(f); return f
    def mkdir(s, p): os.mkdir(s._r(p))
    def rename(s, a, b):
        if s.cross and (a.startswith(s.cross) != b.startswith(s.cross)):
            raise IOError("Failure")           # как у SFTP: без errno
        if os.path.lexists(s._r(b)): raise IOError("Failure")
        os.rename(s._r(a), s._r(b))
    def posix_rename(s, a, b): os.replace(s._r(a), s._r(b))
    def remove(s, p): os.unlink(s._r(p))
    def rmdir(s, p): os.rmdir(s._r(p))
    def symlink(s, target, p): os.symlink(target, s._r(p))
    def chmod(s, p, m): os.chmod(s._r(p), m)
    def utime(s, p, t): os.utime(s._r(p), t)

class UI(fo.NullUI):
    def __init__(s, ans=()): s.ans=list(ans); s.last=None
    def ask_overwrite(s, *a): return s.ans.pop(0)
    def progress(s, l, d, t): s.last=(d,t)

assert parse_target("prod") == ("prod", None, None)
assert parse_target("me@1.2.3.4:2222") == ("1.2.3.4", "me", 2222)

with tempfile.TemporaryDirectory() as base:
    loc, root = f"{base}/loc", f"{base}/srv"
    os.makedirs(f"{loc}/site/css"); os.makedirs(f"{root}/var/www"); os.makedirs(f"{root}/mnt/other")
    open(f"{loc}/site/index.html","w").write("X"*3_000_000); open(f"{loc}/site/css/a.css","w").write("c")
    os.symlink("index.html", f"{loc}/site/home.html"); os.chmod(f"{loc}/site/index.html", 0o600)
    sftp = FakeSFTP(root, cross_mount="/mnt/")
    srv = SftpFS("prod", None, sftp, "/var/www")
    reg = Registry(); reg.add(srv.prefix, srv)

    # адреса
    assert srv.uri("/var/www") == "sftp://prod/var/www"
    assert reg.parse("sftp://prod/var/www") == (srv, "/var/www")
    assert reg.find("sftp://prod") is srv and reg.find("sftp://x") is None

    # upload (F5 из локальной панели на сервер)
    dfs, pairs = fo.resolve([f"{loc}/site"], "sftp://prod/var/www/", loc, LOCAL, reg)
    ui = UI(); errs = fo.Transfer(ui, False, LOCAL, dfs).run(pairs)
    assert not errs, errs
    assert open(f"{root}/var/www/site/index.html").read() == "X"*3_000_000
    assert os.readlink(f"{root}/var/www/site/home.html") == "index.html"
    assert os.stat(f"{root}/var/www/site/index.html").st_mode & 0o777 == 0o600
    assert all(f.pipelined for f in sftp.files), "запись без pipelining"
    assert ui.last[0] == ui.last[1]

    # listdir: симлинк дорезолвлен, но помечен как ссылка
    names = {e.name: e for e in srv.listdir("/var/www/site")}
    assert names["home.html"].is_link and names["home.html"].is_reg and names["css"].is_dir

    # download с prefetch
    os.makedirs(f"{loc}/back"); sftp.files.clear()
    errs = fo.Transfer(UI(), False, srv, LOCAL).run([("/var/www/site", f"{loc}/back/site")])
    assert not errs and os.path.getsize(f"{loc}/back/site/index.html") == 3_000_000
    assert any(f.prefetched for f in sftp.files), "чтение без prefetch"

    # перезапись на сервере — через posix_rename временного файла
    errs = fo.Transfer(UI([fo.OVERWRITE_ALL]), False, LOCAL, srv).run([(f"{loc}/site/css/a.css", "/var/www/site/css/a.css")])
    assert not errs and not os.path.exists(f"{root}/var/www/site/css/a.css.tclinux-tmp")

    # move внутри сервера: обычный rename
    errs = fo.Transfer(UI(), True, srv, srv).run(fo.resolve(["/var/www/site/css"], "styles", "/var/www/site", srv, reg)[1])
    assert not errs and os.path.isdir(f"{root}/var/www/site/styles")

    # move между разделами сервера: FAILURE -> EXDEV -> копия+удаление
    errs = fo.Transfer(UI(), True, srv, srv).run([("/var/www/site/styles", "/mnt/other/styles")])
    assert not errs, errs
    assert os.path.exists(f"{root}/mnt/other/styles/a.css") and not os.path.exists(f"{root}/var/www/site/styles")

    # makedirs и existing_dir — из базового FS, через методы SftpFS
    srv.makedirs("/var/www/a/b/c"); assert os.path.isdir(f"{root}/var/www/a/b/c")
    assert srv.existing_dir("/var/www/nope/deeper") == "/var/www"

    # удаление на сервере
    errs = fo.Remover(UI(), srv).run(["/var/www/site", "/var/www/a"])
    assert not errs and os.listdir(f"{root}/var/www") == []

    # обрыв связи: не падаем, а пишем ошибку
    open(f"{loc}/x.txt","w").write("x")
    sftp.drop = True
    errs = fo.Transfer(UI(), False, LOCAL, srv).run([(f"{loc}/x.txt", "/var/www/x.txt")])
    assert errs and "связь" in errs[0], errs
    try:
        srv.listdir("/"); assert 0
    except ConnectionError:
        pass
    sftp.drop = False

    # F3/F4: скачать во временный файл (через симлинк — содержимое цели) и залить обратно
    os.makedirs(f"{root}/etc"); open(f"{root}/etc/app.conf","w").write("v=1\n"); os.chmod(f"{root}/etc/app.conf", 0o640)
    os.symlink("app.conf", f"{root}/etc/current.conf")
    tmp = f"{base}/tmp/prod/etc/current.conf"
    e = fo.download(UI(), srv, "/etc/current.conf", tmp)
    assert open(tmp).read() == "v=1\n" and e.size == 4 and not os.path.exists(tmp + ".part")
    open(tmp, "w").write("v=2\n")
    e2 = fo.upload_replace(UI(), tmp, srv, "/etc/app.conf", e.mode)
    assert open(f"{root}/etc/app.conf").read() == "v=2\n" and e2.size == 4
    assert os.stat(f"{root}/etc/app.conf").st_mode & 0o777 == 0o640
    assert not os.path.exists(f"{root}/etc/app.conf.tclinux-tmp")

    # заливка оборвалась посередине — на сервере старая версия, огрызка нет
    open(tmp, "w").write("Z" * 3_000_000)
    class Boom(UI):
        def progress(s, l, d, t):
            if d: raise fo.Cancelled
    try:
        fo.upload_replace(Boom(), tmp, srv, "/etc/app.conf", e.mode); assert 0
    except fo.Cancelled:
        pass
    assert open(f"{root}/etc/app.conf").read() == "v=2\n" and not os.path.exists(f"{root}/etc/app.conf.tclinux-tmp")
    assert hasattr(srv, "lock")
print("sftpfs ok")
