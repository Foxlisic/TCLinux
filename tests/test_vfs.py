import os, sys, tempfile, posixpath
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import fileops as fo, vfs
from vfs import LocalFS, LOCAL, Registry

class RootedFS(LocalFS):
    """«Сервер»: свои пути, '/' = каталог root на диске. rename наружу невозможен."""
    local = False
    def __init__(s, root): s.root = root
    def uri(s, p): return "fake://srv" + p
    def _r(s, p): return s.root + p
    def _back(s, e):
        e.path = e.path[len(s.root):] or "/"; return e
for name in ["listdir","stat","lstat","readlink","open_read","open_write","mkdir","remove","rmdir","set_attrs"]:
    def mk(n):
        def f(s, p, *a):
            r = getattr(LocalFS, n)(s, s._r(p), *a)
            if n == "listdir": return [s._back(e) for e in r]
            if n in ("stat","lstat"): return s._back(r)
            return r
        return f
    setattr(RootedFS, name, mk(name))
RootedFS.rename  = lambda s,a,b: os.rename(s._r(a), s._r(b))
RootedFS.replace = lambda s,a,b: os.replace(s._r(a), s._r(b))
RootedFS.symlink = lambda s,t,p: os.symlink(t, s._r(p))

class UI(fo.NullUI):
    def __init__(s, ans=()): s.ans=list(ans); s.asked=[]; s.last=None
    def ask_overwrite(s, a, b, *_): s.asked.append(b); return s.ans.pop(0)
    def progress(s, l, d, t): s.last=(d,t)

with tempfile.TemporaryDirectory() as base:
    base=os.path.abspath(base)
    loc, srvroot = f"{base}/local", f"{base}/srv"
    os.makedirs(f"{loc}/proj/sub"); os.makedirs(f"{srvroot}/www")
    open(f"{loc}/proj/a.txt","w").write("A"*2_500_000); open(f"{loc}/proj/sub/b.txt","w").write("B")
    os.symlink("a.txt", f"{loc}/proj/link"); os.chmod(f"{loc}/proj/a.txt", 0o640)
    srv = RootedFS(srvroot)
    reg = Registry(); reg.add("fake://srv", srv)

    # 1. адреса
    assert reg.parse("fake://srv/www", LOCAL, "/") == (srv, "/www")
    assert reg.parse("fake://srv", LOCAL, "/") == (srv, "/")
    assert reg.parse("/etc/../tmp", srv, "/www") == (LOCAL, "/tmp")            # абсолютный без схемы — локальный
    assert reg.parse("new.txt", srv, "/www") == (srv, "/www/new.txt")         # относительный — в FS панели
    assert reg.parse("file:///opt", srv, "/") == (LOCAL, "/opt")
    try: reg.parse("sftp://nohost/x"); assert 0
    except vfs.LocationError: pass

    # 2. upload: локальный каталог -> «сервер»
    dfs, pairs = fo.resolve([f"{loc}/proj"], "fake://srv/www/", loc, LOCAL, reg)
    assert dfs is srv and pairs == [(f"{loc}/proj", "/www/proj")]
    ui = UI(); errs = fo.Transfer(ui, False, LOCAL, srv).run(pairs)
    assert not errs, errs
    assert open(f"{srvroot}/www/proj/a.txt").read() == "A"*2_500_000
    assert os.readlink(f"{srvroot}/www/proj/link") == "a.txt"
    assert oct(os.stat(f"{srvroot}/www/proj/a.txt").st_mode & 0o777) == "0o640"
    assert int(os.stat(f"{srvroot}/www/proj/a.txt").st_mtime) == int(os.stat(f"{loc}/proj/a.txt").st_mtime)
    assert ui.last[0] == ui.last[1] == 2_500_001, ui.last

    # 3. одинаковые пути в разных FS — это НЕ «источник = цель»
    os.makedirs(f"{srvroot}{loc}/proj/sub")   # на «сервере» есть такой же путь
    errs = fo.Transfer(UI([fo.SKIP_ALL]), False, LOCAL, srv).run([(f"{loc}/proj/sub/b.txt", f"{loc}/proj/sub/b.txt")])
    assert not errs and open(f"{srvroot}{loc}/proj/sub/b.txt").read() == "B"

    # 4. конфликт при upload: заменить
    open(f"{srvroot}/www/proj/sub/b.txt","w").write("OLD")
    ui = UI([fo.OVERWRITE, fo.SKIP_ALL])
    errs = fo.Transfer(ui, False, LOCAL, srv).run([(f"{loc}/proj", "/www/proj")])
    assert not errs and ui.asked[0] == "fake://srv/www/proj/a.txt", ui.asked   # в вопросе — адрес со схемой

    # 5. move с «сервера» в локальный (rename между FS невозможен — копия + удаление)
    os.makedirs(f"{loc}/down")
    errs = fo.Transfer(UI(), True, srv, LOCAL).run([("/www/proj", f"{loc}/down/proj")])
    assert not errs, errs
    assert not os.path.exists(f"{srvroot}/www/proj") and os.path.getsize(f"{loc}/down/proj/a.txt") == 2_500_000

    # 6. rename внутри «сервера» — мгновенный, без копирования
    os.makedirs(f"{srvroot}/www/x"); open(f"{srvroot}/www/x/f","w").write("F")
    errs = fo.Transfer(UI(), True, srv, srv).run(fo.resolve(["/www/x"], "y", "/www", srv, reg)[1])
    assert not errs and os.path.exists(f"{srvroot}/www/y/f")

    # 7. внутрь себя — в той же FS ловится
    errs = fo.Transfer(UI(), False, srv, srv).run([("/www", "/www/y/www")])
    assert "внутрь" in errs[0]

    # 8. удаление на «сервере»
    errs = fo.Remover(UI(), srv).run(["/www"])
    assert not errs and os.listdir(srvroot) == [base.lstrip("/").split("/")[0]] or not os.path.exists(f"{srvroot}/www")
    print("vfs ok")
