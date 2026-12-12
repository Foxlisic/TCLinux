"""SQLite-файлы как базы данных: Enter по файлу — панель базы (как Ctrl+B для MySQL/PostgreSQL).

Только чтение; запись в таблицу — вручную, клавишей Insert на ней, на этот сеанс, каждый запрос —
в транзакции с подтверждением (это обеспечивает программа). Изменение структуры — пока нет.
Сам плагин — драйвер: driver.py (без Qt).
"""
from .driver import open_database, probe

SUFFIXES = [".sqlite", ".sqlite3", ".db", ".db3", ".s3db", ".sl3", ".sqlitedb", ".gpkg", ".mbtiles"]


def register(api):
    api.database(SUFFIXES, open_database, "SQLite", probe=probe)
