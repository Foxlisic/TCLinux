"""Примонтированные диски: разбор mountinfo, меню на строке пути, переход."""
import os, shutil, sys, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import disks

INFO = r"""22 29 0:21 / /proc rw - proc proc rw
29 1 259:2 /@ / rw,relatime shared:1 - btrfs /dev/nvme0n1p2 rw
30 29 259:2 /@home /home rw - btrfs /dev/nvme0n1p2 rw
31 29 259:2 /@log /var/log rw - btrfs /dev/nvme0n1p2 rw
32 29 259:2 /@srv /srv rw - btrfs /dev/nvme0n1p2 rw
33 29 259:1 / /boot/efi rw - vfat /dev/nvme0n1p1 rw
34 29 7:1 / /snap/core/1 ro - squashfs /dev/loop1 ro
35 29 0:40 / /run/user/1000/gvfs rw - fuse.gvfsd-fuse gvfsd-fuse rw
36 29 0:41 / /tmp rw - tmpfs tmpfs rw
37 29 8:17 / /run/media/me/My\040Disk rw - exfat /dev/sdb1 rw
38 29 8:1 / /mnt/data rw - ext4 /dev/sda1 rw
39 29 0:50 / /mnt/nas rw - cifs //nas/share rw
40 29 0:51 / /home/me/srv rw - fuse.sshfs me@host:/ rw
41 29 8:33 / /mnt/win rw - fuseblk /dev/sdc1 rw
42 29 0:52 / /var/lib/docker/overlay2/x/merged rw - overlay overlay rw
43 29 0:53 / /tank rw - zfs tank rw
44 38 8:49 / /mnt/data rw - ext4 /dev/sdd1 rw
сломанная строка
45 29
"""
rows = {p: (s, k) for p, s, k, _r in disks.parse(INFO)}
assert list(rows) == ["/", "/home", "/home/me/srv", "/mnt/data", "/mnt/nas", "/mnt/win", "/run/media/me/My Disk", "/tank"], list(rows)
assert rows["/mnt/data"][0] == "/dev/sdd1"                     # примонтировано поверх — последнее
assert [r[0] for r in disks.parse("29 1 0:5 / / rw - overlay overlay rw\n")] == ["/"]
D = lambda p: disks.Disk(p, "x", "disk", 1, 2)
L = [D("/"), D("/home"), D("/home/me/srv")]
assert disks.holding(L, "/home/me/srv/a").path == "/home/me/srv" and disks.holding(L, "/home/me/srv2").path == "/home"
assert disks.holding(L, "/homeless").path == "/" and disks.holding([], "/x") is None
real = disks.mounted()
assert real[0].path == "/" and real[0].total and real[0].name

tmp = tempfile.mkdtemp()
try:
    with open(os.path.join(tmp, "mi"), "w") as f:
        f.write(INFO)
    asked, sv = [], os.statvfs
    os.statvfs = lambda p: (asked.append(p), sv("/"))[1]
    try:
        kinds = {d.path: d.kind for d in disks.mounted(os.path.join(tmp, "mi"))}
    finally:
        os.statvfs = sv
    assert kinds["/mnt/nas"] == kinds["/home/me/srv"] == "network" and kinds["/run/media/me/My Disk"] == "removable"
    assert "/mnt/nas" not in asked and "/home/me/srv" not in asked and "/mnt/data" in asked      # сеть не трогаем
    assert disks.mounted(os.path.join(tmp, "нет"))[0].path == "/"

    try:
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QApplication, QToolButton
    except ImportError:
        print("disks ok (окно — skip, нет PySide6)")
        sys.exit(0)
    app = QApplication.instance() or QApplication([])
    os.environ["HOME"] = os.path.join(tmp, "home")
    d, usb = os.path.join(tmp, "d"), os.path.join(tmp, "usb")
    for n in (os.environ["HOME"], d, os.path.join(usb, "photos")):
        os.makedirs(n)
    import plugins, tclinux, theme
    from settings import Settings
    theme.apply(app, "light")
    plugins.USER_DIR = os.path.join(tmp, "nouser")
    disks.mounted = lambda: [disks.Disk("/", "Система", "disk", 5 << 30, 10 << 30),
                             disks.Disk(usb, "A&B\tC", "removable", 1 << 30, 2 << 30),
                             disks.Disk("/mnt/nas", "nas", "network", None, None)]
    w = tclinux.MainWindow(d, d, Settings(os.path.join(tmp, "s.json")))
    w.show()
    w.activateWindow()
    QTest.qWaitForWindowActive(w)
    p = w.rside.current()
    m = p.header.disks_menu()
    t = [a.text() for a in m.actions()]
    assert t[0] == "&1  Система   /\t5,0 ГБ свободно из 10,0 ГБ" and t[2] == "&3  nas\tсеть", t
    assert t[1].startswith(f"&2  A&&B C   {usb}\t") and m.defaultAction() is m.actions()[0]
    # щелчок по значку — меню, а не правка пути; панель становится активной
    shown = []
    class Menu:
        def sizeHint(self): return m.sizeHint()
        def exec(self, at): shown.append(at)
    p.header.disks_menu = lambda: Menu()
    w.set_active(w.lside.current())
    b = next(b for b in p.header.findChildren(QToolButton) if b.isVisible())
    assert b.geometry().center().x() > p.header.width() - 40
    QTest.mouseClick(b, Qt.LeftButton)
    assert shown and not p.header.editing and w.active is p
    del p.header.disks_menu
    m.actions()[1].trigger()
    assert p.path == usb and app.focusWidget() is p.tree
    p.header.start_edit()
    assert not b.isVisible()
    p.header.stop_edit()
    assert b.isVisible()
    # в консоли — cd
    c = w.rside.add_tab(d, console=True)
    c.header._go_disk(usb)
    for _ in range(100):
        QTest.qWait(50)
        if c.path == usb:
            break
    assert c.path == usb
    w.rside.close_tab(w.rside.index_of(c), ask=False)
    w.close()
finally:
    shutil.rmtree(tmp, ignore_errors=True)
print("disks ok")
