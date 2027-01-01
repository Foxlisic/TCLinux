#!/usr/bin/env bash
# Собирает .deb для Debian 13+ / Ubuntu 24.04+ (и производных: Mint, Pop!_OS…).
#
#   packaging/build-deb.sh        нужен только dpkg-deb (есть в любом Debian/Ubuntu), сборка без root
#   packaging/build-deb.sh --pip  то же, но БЕЗ зависимости от python3-pyside6.* — для систем, где
#                                 в apt его нет (Ubuntu 22.04/24.04, Mint 21/22): PySide6 ставится
#                                 через pip (--user или в ~/.venvs/tclinux), запускалка его найдёт
#
# Результат: dist/tclinux_<версия>_all.deb (--pip: tclinux_<версия>+pip_all.deb)
# Установка: sudo apt install ./dist/tclinux_*_all.deb   (зависимости apt подтянет сам)
# Удаление:  sudo apt remove tclinux
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$ROOT/version.py")"
[[ -n "$VERSION" ]] || { echo "Не нашёл __version__ в version.py"; exit 1; }
REV="${DEB_REVISION:-1}"
PIP=0
for a in "$@"; do
    case "$a" in
        --pip) PIP=1 ;;
        -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
        *) echo "Неизвестный параметр: $a (есть --pip)"; exit 1 ;;
    esac
done
if [[ $PIP == 1 ]]; then
    REV="$REV+pip"
    DEPENDS="python3 (>= 3.10)"
    RECOMMENDS="python3-pygments, python3-paramiko, python3-keyring, libglib2.0-bin, universal-ctags"
else
    DEPENDS="python3 (>= 3.10), python3-pyside6.qtcore, python3-pyside6.qtgui, python3-pyside6.qtwidgets"
    RECOMMENDS="python3-pygments, python3-paramiko, python3-keyring, qt6-svg-plugins, qt6-image-formats-plugins, python3-pyside6.qtmultimedia, libglib2.0-bin, universal-ctags"
fi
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

# запускалка: первый python3, который видит PySide6 — свой ($TCLINUX_PYTHON), системный (apt или
# pip --user), venv ~/.venvs/tclinux. Проверка — find_spec (без загрузки Qt, ~30 мс)
cat > "$PKG/usr/bin/tclinux" <<'EOF'
#!/bin/sh
APP=/usr/share/tclinux/tclinux.py
for py in "${TCLINUX_PYTHON:-}" /usr/bin/python3 "$HOME/.venvs/tclinux/bin/python"; do
    [ -n "$py" ] && [ -x "$py" ] || continue
    if "$py" -c 'import importlib.util as u, sys; sys.exit(u.find_spec("PySide6") is None)' 2>/dev/null; then
        exec "$py" "$APP" "$@"
    fi
done
msg="Не найден PySide6. Поставь одно из:
  sudo apt install python3-pyside6.qtwidgets        (Debian 13+, Ubuntu 25.04+)
  python3 -m venv ~/.venvs/tclinux && ~/.venvs/tclinux/bin/pip install PySide6
  pip install --user --break-system-packages PySide6
или укажи свой python: TCLINUX_PYTHON=/путь/к/python tclinux"
echo "TCLinux: $msg" >&2
if [ ! -t 2 ]; then                       # запуск из меню — терминала нет, покажем окном
    if command -v zenity >/dev/null 2>&1; then zenity --error --title=TCLinux --no-wrap --text="$msg"
    elif command -v notify-send >/dev/null 2>&1; then notify-send -u critical TCLinux "$msg"
    fi
fi
exit 1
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
Depends: $DEPENDS
Recommends: $RECOMMENDS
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
