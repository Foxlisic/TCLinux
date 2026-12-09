#!/usr/bin/env bash
# Собирает .deb для Debian 13+ / Ubuntu 24.04+ (и производных: Mint, Pop!_OS…).
#
#   packaging/build-deb.sh        нужен только dpkg-deb (есть в любом Debian/Ubuntu), сборка без root
#
# Результат: dist/tclinux_<версия>_all.deb
# Установка: sudo apt install ./dist/tclinux_*_all.deb   (зависимости apt подтянет сам)
# Удаление:  sudo apt remove tclinux
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$ROOT/version.py")"
[[ -n "$VERSION" ]] || { echo "Не нашёл __version__ в version.py"; exit 1; }
REV="${DEB_REVISION:-1}"
OUT="$ROOT/dist"
command -v dpkg-deb >/dev/null || { echo "Нет dpkg-deb — собирай на Debian/Ubuntu"; exit 1; }

# тесты — до сборки: сломанное не пакуем. Вывод тестов (в т.ч. нарочно сломанных плагинов и
# предупреждения Qt offscreen) — в журнал; на экран — только итог, а при ошибке — хвост журнала.
LOG="$(mktemp)"
for t in "$ROOT"/tests/test_*.py; do
    [[ "$t" == */test_struct_log.py ]] && continue
    if ! QT_QPA_PLATFORM=offscreen python3 "$t" >"$LOG" 2>&1; then
        echo "FAIL: $(basename "$t") — пакет не собран. Конец вывода теста:"
        tail -n 30 "$LOG"
        rm -f "$LOG"
        exit 1
    fi
done
rm -f "$LOG"
echo "Тесты: ok"

PKG="$(mktemp -d)"
trap 'rm -rf "$PKG"' EXIT
chmod 0755 "$PKG"                      # mktemp -d даёт 0700 — это стало бы правами корня в пакете
APP="$PKG/usr/share/tclinux"
DOC="$PKG/usr/share/doc/tclinux"
mkdir -p "$APP" "$DOC" "$PKG/usr/bin" "$PKG/usr/share/applications" \
         "$PKG/usr/share/icons/hicolor/scalable/apps" "$PKG/DEBIAN"

install -m 0644 "$ROOT"/*.py "$ROOT"/tclinux.svg "$ROOT"/README.md "$ROOT"/PLUGIN.md "$ROOT"/requirements.txt "$APP/"
cp -r "$ROOT/plugins" "$APP/"                        # встроенные плагины
find "$APP/plugins" -name __pycache__ -prune -exec rm -rf {} +
find "$APP/plugins" -type d -exec chmod 0755 {} + -o -type f -exec chmod 0644 {} +
install -m 0644 "$ROOT"/tclinux.svg "$PKG/usr/share/icons/hicolor/scalable/apps/tclinux.svg"
install -m 0644 "$ROOT"/README.md "$ROOT"/PLUGIN.md "$DOC/"
gzip -9n < "$ROOT/CHANGELOG.md" > "$DOC/changelog.gz"
cat > "$DOC/copyright" <<'EOF'
Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/
Upstream-Name: TCLinux

Files: *
License: Proprietary
EOF

cat > "$PKG/usr/bin/tclinux" <<'EOF'
#!/bin/sh
exec /usr/bin/python3 /usr/share/tclinux/tclinux.py "$@"
EOF
chmod 0755 "$PKG/usr/bin/tclinux"

cat > "$PKG/usr/share/applications/tclinux.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=TCLinux
GenericName=File Manager
GenericName[ru]=Файловый менеджер
Comment=Two-panel file manager in the spirit of Total Commander
Comment[ru]=Двухпанельный файловый менеджер в духе Total Commander
Exec=tclinux %f
Icon=tclinux
Terminal=false
Categories=System;FileTools;FileManager;
MimeType=inode/directory;
Keywords=files;commander;tc;
EOF

# Байткод не кладём в пакет (правило Debian): компилируем при установке под тот python3,
# что стоит у пользователя, и убираем при удалении — иначе dpkg оставит мусор в /usr/share/tclinux.
cat > "$PKG/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e
if [ "$1" = "configure" ]; then
    python3 -m compileall -q /usr/share/tclinux >/dev/null 2>&1 || true
fi
EOF
cat > "$PKG/DEBIAN/prerm" <<'EOF'
#!/bin/sh
set -e
find /usr/share/tclinux -name __pycache__ -type d -prune -exec rm -rf {} + 2>/dev/null || true
EOF
chmod 0755 "$PKG/DEBIAN/postinst" "$PKG/DEBIAN/prerm"

SIZE="$(du -sk --exclude=DEBIAN "$PKG" | cut -f1)"
cat > "$PKG/DEBIAN/control" <<EOF
Package: tclinux
Version: $VERSION-$REV
Architecture: all
Maintainer: TCLinux <tclinux@localhost>
Installed-Size: $SIZE
Section: utils
Priority: optional
Depends: python3 (>= 3.10), python3-pyside6.qtcore, python3-pyside6.qtgui, python3-pyside6.qtwidgets
Recommends: python3-pygments, python3-paramiko, python3-keyring, qt6-svg-plugins, libglib2.0-bin
Suggests: python3-pymysql, python3-psycopg, pandoc, texlive-xetex, texlive-lang-cyrillic, weasyprint, python3-markdown
Description: Two-panel file manager in the spirit of Total Commander
 TCLinux (PySide6/Qt6): local files and SFTP in the same panels, tabs and
 bookmarks, viewer with markdown and syntax highlighting, read-only-by-default
 MySQL/PostgreSQL browsing with a DDL change journal.
EOF

mkdir -p "$OUT"
DEB="$OUT/tclinux_${VERSION}-${REV}_all.deb"
dpkg-deb --root-owner-group -Zxz --build "$PKG" "$DEB" >/dev/null
echo "Готово: $DEB"
