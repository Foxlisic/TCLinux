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
## 2027-01-01: клик по вкладке активирует панель (версия 1.20.3)
- `tclinux.py`, `PanelSide.eventFilter`: левая кнопка по вкладке → `set_active` + фокус в список этой стороны до переключения вкладки. `_on_current` не менялся: он общий с программным переключением, которое активную сторону менять не должно.
- Добавлен `tests/test_tabs.py`; `CHANGELOG.md`, `version.py` → 1.20.3.

## 2027-01-01: удаление из архива (версия 1.21.0)
- `arcwrite.py`: `Deleter(Packer)` — та же пересборка с подменой; из `Packer.run` выделены `_changes()` и `_dropped()`. Жёсткие ссылки tar на выкинутое имя: первая становится файлом с данными, остальные ссылаются на неё (касается и замены при добавлении).
- `tclinux.py`: `delete_in_archive()`, общий `rewrite_archive()` для добавления и удаления; `remount_archive` сохраняет курсор. `ArchiveFS.readonly` остаётся True: F4/F6/F7 в архиве по-прежнему запрещены.
- `plugins/archives/readers.py`: пустой tar (только нулевые блоки) — не ошибка.
- Тесты: `test_arcwrite.py`, `test_pack.py`; в `test_context_menu.py` «Удалить» в zip/tar теперь доступно.

## 2027-01-01: Shift+F6 и F7 внутри архива (версия 1.22.0)
- `arcwrite.py`: `Renamer` и `DirMaker` — наследники `Packer`; имена старых элементов проходят через `_new_name()`. В tar меняется и цель жёстких ссылок; симлинки не трогаем, как и на диске.
- `tclinux.py`: `in_archive()`, `change_archive()`; ветки в `op_rename` и `op_mkdir`. `ArchiveFS` по-прежнему readonly: F4, F6 и Ctrl+M в архиве не работают.
- Тесты: `test_arcwrite.py`, `test_pack.py`; в `test_archives.py` и `test_multirename.py` — новые тексты запретов.

## 2027-01-01: F4 внутри архива (версия 1.23.0)
- `arcwrite.py`: `Updater` заменяет содержимое одного элемента на его месте; сравнивает sha256 прежнего содержимого с тем, что открывали на правку (по дате нельзя: у zip точность 2 с).
- `tclinux.py`: слежение (`watches`) для файла из архива держит внешнюю ФС, путь архива и `inner`, а не `ArchiveFS` — тот закрывается и переоткрывается. Запись — `save_to_archive()`. При открытом модальном окне или меню сохранение откладывается: оно переоткрывает архив в панелях.
- Тесты: `test_arcwrite.py`, новый `test_arcedit.py`.

## 2027-01-01: музыка в F3 (версия 1.24.0)
- `audioview.py`: `AudioView` на `QMediaPlayer`; QtMultimedia импортируется только на первом музыкальном файле и необязателен (`available()`). Ошибка открытия приходит асинхронно сигналом `failed` — просмотрщик уходит в hex.
- `viewer.py`: вид `audio` на той же клавише `4`; листание картинок и треков — общий `_step()`. `settings.py`: `player`.
- Упаковка: QtMultimedia в рекомендуемых. Тест: `tests/test_audioview.py` (играет WAV и без звуковой карты).

## 2027-01-01: Shift+F4 внутри архива (версия 1.25.0)
- `arcwrite.py`: `FileMaker` (наследник `DirMaker`) кладёт пустой файл; `tclinux.py`: ветка в `op_new_file`, дальше — обычный `open_remote` со слежением. `change_archive()` возвращает успех.
- Ctrl+M в архиве не делаем: пользователю не нужно.

## 2027-01-01: F6 с архивами (версия 1.26.0)
- Из архива: `fileops.RemoveLater` подставляется в `Transfer` вместо `ArchiveFS` и запоминает, что перенесено; затем `Deleter(exact=True)`. В архив: `Packer.packed` → `fileops.remove_packed()` после `saved`. Внутри архива: `Renamer` со списком пар.
- `exact` нужен, чтобы вместе с папкой не удалить ссылки и спецфайлы, которых панель не показывает и `Transfer` не копирует.
- Тест: `tests/test_arcmove.py`.
