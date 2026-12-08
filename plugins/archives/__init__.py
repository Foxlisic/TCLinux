"""Архивы как папки: Enter — внутрь, «..» — обратно, F3 — просмотр, F5 — скопировать наружу.

Только чтение: ни создать, ни удалить внутри архива нельзя (это обеспечивает программа).
Сам плагин — только форматы: readers.py.
"""
from .readers import SingleReader, TarReader, ZipReader

TAR = [".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tbz", ".tar.xz", ".txz"]


def register(api):
    api.archive(TAR, TarReader, "tar")
    api.archive([".zip"], ZipReader, "ZIP")
    for suffix, title in ((".gz", "gzip"), (".bz2", "bzip2"), (".xz", "xz")):
        api.archive([suffix], lambda path, s=suffix: SingleReader(path, s), title)
