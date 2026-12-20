# Журнал

## 2025-12-08: плагин trdarc — образы TR-DOS (.trd/.scl) как папки
- Добавлено: `plugins/trdarc/{plugin.json,__init__.py,trdos.py}` (api 2, только чтение) и `tests/test_trdos.py`.
- `TrdReader`: проверка (размер 0x900..2 MiB + байт 0x8E7 == 0x10), каталог 128 записей по 16 байт,
  длина данных по типу (B → p1, прочее → p2, не больше sectors*256), имена `name.T` (ZX-набор:
  0x60→£, 0x7F→©, прочее→_, `/` и `\`→_), дубликаты `name~2.T`, удалённые (0x01) и записи после
  терминатора 0x00 скрываются, вне образа / sector>15 → kind="other".
- `open()` каждый раз заново открывает файл и отдаёт `SectionReader` (io.RawIOBase, читает ровно
  size байт от start) — потокобезопасно и «врёт» о размере не вытащит соседние данные.
- `SclReader`: подпись SINCLAIR, заголовки 14 байт, данные подряд, контрольная сумма не фатальна;
  если данных не хватает под заголовки — ValueError «образ TR-DOS (.scl) оборван».
- Ядро не менялось. Тесты: `python3 tests/test_trdos.py` → `trdos ok`; остальные тесты как раньше
  (test_struct_log.py требует PySide6 — в песочнице без Qt падает и до изменений).
## 2025-12-17: Терминал на F2 (версия 1.20.2)
- `tclinux.py`, `_build_menu()`: `add(m, "&Терминал", self.op_terminal, "F2", own=True)` — own=True, чтобы не дублировать через `_shortcut` и не получить двойное срабатывание. Подсказка кнопки тулбара теперь упоминает F2.
- `plugin_api.py`: в `RESERVED_KEYS` добавлен `"F2"` — плагины её больше не занимают (`plugins.py::_add`).
- `settings.py`, `settings_dialog.py`: подсказки «Ctrl+C» → «F2» в настройке терминала.
- `PLUGIN.md`: F2 убрана из «free and recommended», внесена в занятые; `README.md`: у строки «Терминал…» появилась клавиша F2. `CHANGELOG.md` 1.20.2 + `version.py` → 1.20.2.
- Конфликта не было: ни keyPressEvent, ни QShortcut на F2 в проекте не висело; viewer/db_viewer F2 не берут. Тесты в песочнице (без PySide6) прошли как раньше; test_outline.py и test_struct_log.py падали и до правок (нет PySide6/ctags).
