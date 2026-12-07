#!/usr/bin/env bash
# Ставит TCLinux в меню приложений и ярлыком на рабочий стол.
#
#   ./install.sh              меню + ярлык на рабочем столе
#   ./install.sh --default    то же + файловый менеджер по умолчанию («Открыть папку» из других программ)
#   ./install.sh --uninstall  убрать ярлыки (и вернуть прежний менеджер, если ставили --default)
#
# Python берётся тот, что в PATH; другой (например из venv): PYTHON=~/venv/bin/python ./install.sh
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="${PYTHON:-$(command -v python3)}"
APPS="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || echo "$HOME/Desktop")"
NAME=tclinux.desktop
PREV="${XDG_CONFIG_HOME:-$HOME/.config}/tclinux/previous-file-manager"

if [[ "${1:-}" == "--uninstall" ]]; then
    rm -f "$APPS/$NAME" "$DESKTOP_DIR/$NAME"
    if [[ -f "$PREV" ]]; then
        xdg-mime default "$(cat "$PREV")" inode/directory && rm -f "$PREV"
        echo "Файловый менеджер по умолчанию возвращён: $(xdg-mime query default inode/directory)"
    fi
    update-desktop-database "$APPS" 2>/dev/null || true
    echo "Ярлыки удалены."
    exit 0
fi

if ! "$PY" -c "import PySide6" 2>/dev/null; then
    echo "Для $PY не найден PySide6."
    echo "Поставь: $PY -m pip install --user PySide6   (или: sudo apt install python3-pyside6.qtwidgets)"
    echo "Либо укажи другой python: PYTHON=/путь/к/python ./install.sh"
    exit 1
fi
case "$DIR$PY" in
    *[\"\`\$\\]*) echo "В пути есть символы \" \` \$ \\ — .desktop их не переварит, перенеси папку."; exit 1 ;;
esac

chmod +x "$DIR/tclinux.py"
mkdir -p "$APPS"
cat > "$APPS/$NAME" <<EOF
[Desktop Entry]
Type=Application
Name=TCLinux
GenericName=Файловый менеджер
Comment=Двухпанельный файловый менеджер в духе Total Commander
Exec="$PY" "$DIR/tclinux.py" %f
Path=$HOME
Icon=$DIR/tclinux.svg
Terminal=false
Categories=System;FileTools;FileManager;
MimeType=inode/directory;
Keywords=files;commander;tc;
EOF
update-desktop-database "$APPS" 2>/dev/null || true
echo "Меню приложений: $APPS/$NAME"

if [[ -d "$DESKTOP_DIR" ]]; then
    cp "$APPS/$NAME" "$DESKTOP_DIR/$NAME"
    chmod +x "$DESKTOP_DIR/$NAME"
    # «Доверенный» ярлык: GNOME (Desktop Icons NG) и XFCE иначе спросят или откроют как текст
    gio set "$DESKTOP_DIR/$NAME" metadata::trusted true 2>/dev/null || true
    gio set "$DESKTOP_DIR/$NAME" metadata::xfce-exe-checksum \
        "$(sha256sum "$DESKTOP_DIR/$NAME" | cut -d' ' -f1)" 2>/dev/null || true
    echo "Рабочий стол:     $DESKTOP_DIR/$NAME"
fi

if [[ "${1:-}" == "--default" ]]; then
    cur="$(xdg-mime query default inode/directory || true)"
    if [[ -n "$cur" && "$cur" != "$NAME" ]]; then
        mkdir -p "$(dirname "$PREV")"
        echo "$cur" > "$PREV"
    fi
    xdg-mime default "$NAME" inode/directory
    echo "Файловый менеджер по умолчанию: TCLinux (было: ${cur:-не задан}; вернуть — ./install.sh --uninstall)"
fi
