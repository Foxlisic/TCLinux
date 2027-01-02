"""Примонтированные диски — для меню на строке пути. Без Qt и внешних программ: /proc/self/mountinfo.

Показываем то, куда ходят за файлами: разделы, флешки, сетевые папки. Служебное (proc, tmpfs, snap, /boot,
слои docker, подтома btrfs вроде /var/log) — нет.
"""
import os
import re
from typing import NamedTuple

NETWORK = {"nfs", "nfs4", "cifs", "smb3", "smbfs", "9p", "ceph", "glusterfs", "afs", "davfs", "virtiofs", "vboxsf"}
NOT_DISKS = {"fuse.gvfsd-fuse", "fuse.portal", "fuse.lxcfs", "fuse.snapfuse", "fuse.squashfuse", "squashfs",
             "fuse.fuse-overlayfs", "overlay", "fuse.appimagelauncherfs"}
HIDDEN = ("/boot", "/efi", "/snap", "/var/snap", "/var/lib", "/proc", "/sys", "/dev", "/etc", "/usr", "/run", "/tmp/.mount_")
SHOWN = ("/run/media",)
REMOVABLE = ("/media", "/run/media")


class Disk(NamedTuple):
    path: str
    name: str                     # метка тома, иначе имя каталога
    kind: str                     # "disk", "removable", "network"
    free: int | None              # None — не спрашивали (сеть: мёртвый сервер повесил бы окно) или не узнать
    total: int | None


def _under(path, roots):
    return any(path == r or path.startswith(r + "/") or r.endswith("_") and path.startswith(r) for r in roots)


def _unescape(s):
    """В mountinfo пробел и табуляция записаны как \\040, \\011; имена — байты."""
    raw = re.sub(rb"\\([0-7]{3})", lambda m: bytes([int(m[1], 8) & 255]), os.fsencode(s))
    return os.fsdecode(raw)


def parse(text: str):
    """-> [(куда примонтировано, что, тип, корень внутри тома)] — только то, что стоит показать, «/» первым."""
    found = {}
    for line in text.splitlines():
        left, sep, right = line.partition(" - ")
        a, b = left.split(" "), right.split(" ")
        if not sep or len(a) < 6 or len(b) < 2:
            continue
        found[_unescape(a[4])] = (_unescape(b[1]), b[0], _unescape(a[3]))     # поверх примонтировали ещё — видно последнее
    res, seen = [], set()
    for path, (src, kind, root) in sorted(found.items(), key=lambda x: (x[0] != "/", x[0])):
        network = kind in NETWORK or kind.startswith("fuse.") and not src.startswith("/dev/")
        if path != "/":
            if kind in NOT_DISKS or _under(path, HIDDEN) and not _under(path, SHOWN):
                continue
            if not (network or src.startswith("/dev/") or kind == "zfs"):
                continue
            if not network and src in seen and path != "/home":               # подтом или bind того же диска
                continue
        seen.add(src)
        res.append((path, src, kind, root))
    return res


def _labels(folder="/dev/disk/by-label"):
    """{устройство: метка тома}"""
    res = {}
    try:
        for n in os.listdir(folder):
            raw = re.sub(rb"\\x([0-9a-f]{2})", lambda m: bytes([int(m[1], 16)]), os.fsencode(n))
            res[os.path.realpath(os.path.join(folder, n))] = raw.decode("utf-8", "replace")
    except OSError:
        pass
    return res


def _removable(src):
    """Флаг ядра: у раздела он записан у самого диска — каталогом выше."""
    d = os.path.realpath(f"/sys/class/block/{os.path.basename(os.path.realpath(src))}")
    for p in (d, os.path.dirname(d)):
        try:
            with open(os.path.join(p, "removable")) as f:
                return f.read().strip() == "1"
        except OSError:
            continue
    return False


def mounted(mountinfo="/proc/self/mountinfo"):
    """-> [Disk]"""
    try:
        with open(mountinfo, encoding="utf-8", errors="surrogateescape") as f:
            rows = parse(f.read())
    except OSError:
        rows = [("/", "", "", "/")]
    labels, res = _labels(), []
    for path, src, kind, _root in rows:
        network = kind in NETWORK or kind.startswith("fuse.") and not src.startswith("/dev/")
        free = total = None
        if not network:
            try:
                st = os.statvfs(path)
                free, total = st.f_bavail * st.f_frsize, st.f_blocks * st.f_frsize
            except OSError:
                pass
        label = labels.get(os.path.realpath(src)) if src.startswith("/dev/") else None
        res.append(Disk(path, label or os.path.basename(path) or "Система",
                        "network" if network else
                        "removable" if _under(path, REMOVABLE) or src.startswith("/dev/") and _removable(src) else "disk",
                        free, total or None))
    return res


def holding(disks, path):
    """На каком из дисков лежит path."""
    return max((d for d in disks if d.path == "/" or _under(path, (d.path,))), key=lambda d: len(d.path), default=None)
