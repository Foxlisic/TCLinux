import os, sys, tempfile, shutil
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import fileops as fo

class UI(fo.NullUI):
    def __init__(s, answers=()): s.answers=list(answers); s.asked=[]; s.last=None
    def ask_overwrite(s, src, dst, *_): s.asked.append(dst); return s.answers.pop(0)
    def progress(s, label, done, total): s.last=(done,total)

def mk(root):
    os.makedirs(f"{root}/src/sub/deep")
    open(f"{root}/src/a.txt","w").write("A"*3_000_000)
    open(f"{root}/src/sub/b.txt","w").write("B")
    open(f"{root}/src/sub/deep/c.txt","w").write("C")
    os.symlink("a.txt", f"{root}/src/link")
    os.makedirs(f"{root}/dst")

def run(base):
  with tempfile.TemporaryDirectory(dir=base) as r:
    mk(r)
    # 1. копирование каталога в другую панель
    ui=UI(); errs=fo.Transfer(ui,False).run(fo.resolve_targets([f"{r}/src"], f"{r}/dst", r))
    assert not errs, errs
    assert open(f"{r}/dst/src/a.txt").read()=="A"*3_000_000
    assert os.path.islink(f"{r}/dst/src/link") and os.readlink(f"{r}/dst/src/link")=="a.txt"
    assert ui.last[0]==ui.last[1], ui.last
    # 2. повтор: конфликты — заменить один, затем пропустить все
    open(f"{r}/dst/src/sub/b.txt","w").write("OLD")
    ui=UI([fo.OVERWRITE, fo.SKIP_ALL]); errs=fo.Transfer(ui,False).run(fo.resolve_targets([f"{r}/src"], f"{r}/dst", r))
    assert not errs, errs
    assert len(ui.asked)==2, ui.asked   # a.txt(overwrite), link(skip all), остальные молча skip
    # 3. внутрь себя
    errs=fo.Transfer(UI(),False).run(fo.resolve_targets([f"{r}/src"], f"{r}/src/sub", r))
    assert "внутрь" in errs[0], errs
    # 4. копия под новым именем (один источник, несуществующая цель)
    fo.Transfer(UI(),False).run(fo.resolve_targets([f"{r}/src/a.txt"], "copy.txt", f"{r}/src"))
    assert os.path.getsize(f"{r}/src/copy.txt")==3_000_000
    # 5. несколько источников в несуществующий каталог — ошибка
    try: fo.resolve_targets([f"{r}/src/a.txt", f"{r}/src/copy.txt"], "nope", r); assert 0
    except fo.OpError: pass
    # 6. перемещение (rename) и слияние каталогов при перемещении
    errs=fo.Transfer(UI([fo.OVERWRITE_ALL]),True).run(fo.resolve_targets([f"{r}/src"], f"{r}/dst", r))
    assert not errs, errs
    assert not os.path.exists(f"{r}/src") and os.path.exists(f"{r}/dst/src/copy.txt")
    # 7. отмена посреди большого файла — огрызок убран
    class C(UI):
        def progress(s,l,d,t):
            if d>0: raise fo.Cancelled
    errs=fo.Transfer(C(),False).run([(f"{r}/dst/src/a.txt", f"{r}/big.txt")])
    assert errs==["Операция прервана"] and not os.path.exists(f"{r}/big.txt")
    # 8. перезапись: старый сохраняется при отмене
    open(f"{r}/keep.txt","w").write("KEEP")
    fo.Transfer(type("X",(C,),{"ask_overwrite":lambda s,a,b,*_: fo.OVERWRITE})(),False).run([(f"{r}/dst/src/a.txt", f"{r}/keep.txt")])
    assert open(f"{r}/keep.txt").read()=="KEEP" and not os.path.exists(f"{r}/keep.txt.tclinux-tmp")
    # 9. удаление
    errs=fo.Remover(UI()).run([f"{r}/dst/src", f"{r}/keep.txt"])
    assert not errs and os.listdir(f"{r}/dst")==[]
    print("ok", base)

run(tempfile.gettempdir())
# 10. перемещение между разделами (EXDEV), если /dev/shm на другом fs
HOME_TMP = os.path.dirname(os.path.abspath(__file__))
if os.path.isdir("/dev/shm") and os.stat("/dev/shm").st_dev != os.stat(HOME_TMP).st_dev:
    with tempfile.TemporaryDirectory(dir=HOME_TMP) as r, tempfile.TemporaryDirectory(dir="/dev/shm") as t:
        mk(r)
        errs=fo.Transfer(UI(),True).run(fo.resolve_targets([f"{r}/src"], t, r))
        assert not errs, errs
        assert not os.path.exists(f"{r}/src") and os.path.islink(f"{t}/src/link") and os.path.getsize(f"{t}/src/a.txt")==3_000_000
        print("ok EXDEV")
