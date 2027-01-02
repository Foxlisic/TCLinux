"""Настройки TCLinux: ~/.config/tclinux/settings.json (с учётом $XDG_CONFIG_HOME).

Модуль без Qt — его можно тестировать отдельно. Неизвестные ключи и значения
не того типа из файла игнорируются, вместо них берутся умолчания.
"""
import copy
import json
import os
import shlex
import shutil


def config_path() -> str:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "tclinux", "settings.json")


DEFAULTS = {
    "editor": "",                    # пусто — автоопределение
    "editor_terminal": False,        # для vim/nano/micro — запускать в терминале
    "terminal": "",                  # F2; пусто — автоопределение
    "console_lines": 10000,          # консоль: сколько строк вывода помнить
    "plugins_in_console": True,      # make, git pull/push — в консоли, а не в отдельном терминале
    "console_font_size": 0,          # 0 — как в панелях
    "panel_font": "DejaVu Sans Mono",
    "panel_font_size": 10,
    "viewer_font": "",               # пусто — системный моноширинный
    "viewer_font_size": 12,
    "player": {"volume": 80, "next": False},   # музыка в F3: громкость, играть ли подряд
    "show_hidden": False,
    "log_name": "",                  # подпись в журнале изменений структуры БД (кто сделал)
    "splitter": 0.5,                 # доля ширины левой панели
    "last_host": "",                 # последний SFTP-хост — первым в списке
    "minimize_to_tray": True,        # «Свернуть» прячет в системный трей
    "theme": "system",               # оформление: system — как в системе, light, dark
    "icons": "theme",                # theme — системная тема, badges — цветные метки
    "window": {"maximized": False, "width": 1100, "height": 700},
    "bookmarks": [],                 # [{"name": ..., "path": ...}]
    "plugins": {},                   # {id: включён ли} — нет записи: встроенный включён, свой выключен
    "plugin_data": {},               # {id: {…}} — настройки плагинов (Context.get/set)
    "multirename": {},
    "sync": {},                      # синхронизация каталогов: исключения, маски, направление               # Ctrl+M: последние маски, поиск/замена, счётчик
    "pack_format": ".zip",           # Alt+F5: формат по умолчанию (последний выбранный)
    "search": {"masks_history": [], "text_history": [], "exclude": ".git;node_modules", "subdirs": True,
               "case": False, "regex": False, "hidden": True, "binary": False,
               "list_dir": ""},          # Alt+F7; list_dir — куда сохранять списки (.list.csv)
    # вкладки: name "" — имя берётся из каталога и меняется вместе с ним
    "tabs": {"left": [], "right": [], "left_current": 0, "right_current": 0},
}

GUI_EDITORS = ["code", "subl", "gnome-text-editor", "gedit", "kate", "kwrite",
               "mousepad", "xed", "pluma", "featherpad", "geany"]

# [команда, аргументы перед командой, которую терминал должен выполнить]
TERMINALS = [["x-terminal-emulator", "-e"], ["gnome-terminal", "--"], ["konsole", "-e"],
             ["xfce4-terminal", "-x"], ["kitty"], ["alacritty", "-e"], ["wezterm", "start", "--"],
             ["tilix", "-e"], ["terminator", "-x"], ["foot"], ["xterm", "-e"]]
EXEC_ARGS = {t[0]: t[1:] for t in TERMINALS}


class Settings(dict):
    def __init__(self, path: str | None = None):
        super().__init__(copy.deepcopy(DEFAULTS))
        self.path = path or config_path()
        self.load()

    def load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            return                      # битый файл — молча живём на умолчаниях
        if not isinstance(data, dict):
            return
        for k, default in DEFAULTS.items():
            v = data.get(k)
            if k == "plugins" and isinstance(v, dict):          # свободные словари: ключи — id плагинов
                self[k] = {str(i): bool(on) for i, on in v.items() if isinstance(on, bool)}
            elif k == "plugin_data" and isinstance(v, dict):
                self[k] = {str(i): d for i, d in v.items() if isinstance(d, dict)}
            elif isinstance(default, dict) and isinstance(v, dict):
                for kk, dd in default.items():
                    if type(v.get(kk)) is type(dd):
                        self[k][kk] = v[kk]
            elif type(v) is type(default):
                self[k] = v

    def save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)      # атомарно: при сбое старый файл цел


def auto_editor() -> str:
    for e in GUI_EDITORS:
        if shutil.which(e):
            return e
    return "xdg-open"


def find_terminal() -> list[str] | None:
    for t in TERMINALS:
        if shutil.which(t[0]):
            return list(t)
    return None


def editor_command(settings: dict, path: str) -> list[str]:
    """Команда для F4. Путь подставляется вместо {file}, а если его нет — дописывается в конец."""
    cmd = settings["editor"].strip() or auto_editor()
    args = shlex.split(cmd)
    if not args:
        raise ValueError("пустая команда редактора")
    if "{file}" in cmd:
        args = [a.replace("{file}", path) for a in args]
    else:
        args.append(path)
    if settings["editor_terminal"]:
        term = find_terminal()
        if not term:
            raise ValueError("не найден эмулятор терминала")
        args = term + args
    return args


def _clean(items) -> list[dict]:
    out = []
    if not isinstance(items, list):
        return out
    for it in items:
        if isinstance(it, dict) and isinstance(it.get("path"), str) and it["path"]:
            name = it.get("name")
            out.append({"path": it["path"], "name": name if isinstance(name, str) else ""})
    return out


def clean_tabs(items) -> list[dict]:
    """Вкладки; console — вкладка-консоль в этом каталоге; fold — открыта группа свёрнутых файлов;
    pinned — закреплена."""
    res = _clean(items)
    src = [it for it in items if isinstance(it, dict) and isinstance(it.get("path"), str) and it["path"]] \
        if isinstance(items, list) else []
    for t, it in zip(res, src):
        if it.get("console") is True:
            t["console"] = True
        if isinstance(it.get("fold"), str) and it["fold"]:
            t["fold"] = it["fold"]
        if it.get("pinned") is True:
            t["pinned"] = True
    return res


def clean_bookmarks(items) -> list[dict]:
    """У закладки имя обязательно: пустое — берём имя каталога."""
    res = _clean(items)
    for b in res:
        if not b["name"].strip():
            b["name"] = os.path.basename(b["path"].rstrip("/")) or "/"
    return res


def terminal_command(settings: dict, run: list[str] | None = None) -> list[str]:
    """Терминал для Ctrl+C. run — что выполнить внутри (для сервера — ssh), иначе просто оболочка.
    Свой терминал из настроек: «как выполнить команду» берём по имени программы из EXEC_ARGS."""
    custom = settings.get("terminal", "").strip()
    if custom:
        base = shlex.split(custom)
        exec_args = EXEC_ARGS.get(os.path.basename(base[0]), ["-e"])
    else:
        t = find_terminal()
        if not t:
            raise ValueError("не найден эмулятор терминала — укажи его в Настройках")
        base, exec_args = t[:1], t[1:]
    return base + exec_args + run if run else base


def ssh_shell_command(alias: str, path: str, token: str = "") -> list[str]:
    """ssh на тот же хост, что у панели, сразу в её каталог. alias — как в ~/.ssh/config или user@host:port;
    ssh сам дочитает HostName/User/Port/ProxyJump из конфига.
    token — для нашей консоли: bash перед каждым приглашением шлёт невидимую метку с текущим каталогом
    (отсюда его не узнать). Метка со случайным token, чтобы её не подделал вывод какого-нибудь файла."""
    host, port = alias, None
    if host.count(":") == 1:                 # user@host:2222 — порт отдельным ключом
        host, p = host.split(":")
        port = p
    cmd = ["ssh", "-t"] + (["-p", port] if port else []) + [host]
    # внутри — оболочка сервера: перейти в каталог и остаться в интерактивной оболочке
    mark = f"export PROMPT_COMMAND='printf \"\\033]7777;{token};%s\\007\" \"$PWD\"'; " if token else ""
    return cmd + [f"cd {shlex.quote(path)} 2>/dev/null; {mark}exec \"$SHELL\" -l"]
