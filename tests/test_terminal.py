"""Сборка команды терминала (кнопка «Терминал» на панели инструментов) — локально и для панели на сервере."""
import os, shlex, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import settings as S

S.find_terminal = lambda: ["gnome-terminal", "--"]
assert S.terminal_command({"terminal": ""}) == ["gnome-terminal"]                       # локально — просто окно
assert S.terminal_command({"terminal": "konsole --hide-menubar"}, ["ls"]) == ["konsole", "--hide-menubar", "-e", "ls"]
assert S.terminal_command({"terminal": "/usr/bin/wezterm"}, ["ls"]) == ["/usr/bin/wezterm", "start", "--", "ls"]
assert S.terminal_command({"terminal": "my-term"}, ["ls"]) == ["my-term", "-e", "ls"]     # неизвестный — по умолчанию -e

ssh = S.ssh_shell_command("prod", "/var/www/my site")
assert ssh[:3] == ["ssh", "-t", "prod"]
assert ssh[3] == "cd '/var/www/my site' 2>/dev/null; exec \"$SHELL\" -l"
assert S.ssh_shell_command("me@1.2.3.4:2222", "/")[:5] == ["ssh", "-t", "-p", "2222", "me@1.2.3.4"]
# путь с кавычкой не ломает команду на сервере
q = S.ssh_shell_command("h", "/tmp/it's")[3]
assert shlex.split(q.split(";")[0])[1] == "/tmp/it's"

S.find_terminal = lambda: None
try:
    S.terminal_command({"terminal": ""}); assert 0
except ValueError:
    pass
print("terminal ok")
