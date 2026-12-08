#!/usr/bin/env bash
# Собирает RPM для Fedora.
#
#   packaging/build-rpm.sh            на Fedora (нужен rpm-build: sudo dnf install rpm-build python3)
#   packaging/build-rpm.sh --podman   на любом Linux: сборка в контейнере fedora:latest (нужен podman или docker)
#   FEDORA=41 packaging/build-rpm.sh --podman   под конкретную версию Fedora
#
# RPMBUILD_OPTS=--nodeps — собрать там, где rpm не знает о системных пакетах (не Fedora).
#
# Результат: dist/tclinux-<версия>-1.fc<NN>.noarch.rpm и .src.rpm
# Установка: sudo dnf install ./dist/tclinux-*.noarch.rpm   (зависимости dnf подтянет сам)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$ROOT/version.py")"
[[ -n "$VERSION" ]] || { echo "Не нашёл __version__ в version.py"; exit 1; }
OUT="$ROOT/dist"
mkdir -p "$OUT"

if [[ "${1:-}" == "--podman" ]]; then
    ENGINE="$(command -v podman || command -v docker || true)"
    [[ -n "$ENGINE" ]] || { echo "Нужен podman или docker"; exit 1; }
    # :Z — метка SELinux для каталога (на Fedora/RHEL без неё контейнер не увидит файлы)
    exec "$ENGINE" run --rm -v "$ROOT:/src:Z" "registry.fedoraproject.org/fedora:${FEDORA:-latest}" bash -c \
        "dnf -y -q install rpm-build python3 >/dev/null && /src/packaging/build-rpm.sh && chown -R $(id -u):$(id -g) /src/dist"
fi

command -v rpmbuild >/dev/null || { echo "Нет rpmbuild: sudo dnf install rpm-build (или запусти с --podman)"; exit 1; }

TOP="$(mktemp -d)"
trap 'rm -rf "$TOP"' EXIT
mkdir -p "$TOP"/{SOURCES,SPECS,BUILD,RPMS,SRPMS}

# архив исходников: только то, что нужно программе и тестам, без кэшей и dist/
tar -C "$ROOT" --transform "s,^\.,tclinux-$VERSION," \
    --exclude='./dist' --exclude='./packaging' --exclude='__pycache__' --exclude='*.pyc' --exclude='./.git' --exclude='./INTERNALS.md' --exclude='./JOURNAL.md' --exclude='./MEMORY.md' \
    -czf "$TOP/SOURCES/tclinux-$VERSION.tar.gz" .
cp "$ROOT/packaging/tclinux.spec" "$TOP/SPECS/"

rpmbuild -ba "$TOP/SPECS/tclinux.spec" ${RPMBUILD_OPTS:-} \
    --define "_topdir $TOP" \
    --define "tcl_version $VERSION" \
    --define "tcl_date $(LC_ALL=C date '+%a %b %d %Y')"

find "$TOP/RPMS" "$TOP/SRPMS" -name '*.rpm' -exec cp {} "$OUT/" \;
echo
echo "Готово:"
ls -1 "$OUT"/tclinux-"$VERSION"-*.rpm
