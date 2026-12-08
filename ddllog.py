"""Журнал изменений структуры БД из TCLinux + интеграция с миграциями Laravel. Без Qt.

Изменение структуры выполняется ТОЛЬКО через журнал (таблица tclinux_ddl_log в той же базе):
  1. строка журнала «started»: кто (подпись из настроек + пользователь БД — его пишет сама база),
     когда (время сервера), что (SQL и код миграции Laravel);    не записалась — изменения нет;
  2. файл миграции Laravel (если в базе есть migrations);         не записался — изменения нет;
  3. сам ALTER;          не прошёл — файл миграции удаляется, в журнале «failed» и текст ошибки;
  4. строка в migrations (batch = последний + 1), в журнале «done».
Если часть команд прошла, а часть нет (PostgreSQL: поле добавлено, CONCURRENTLY-индекс — нет) —
«partial»: в журнале видно, что именно выполнено; файл миграции не оставляем.
"""
from dbdrv import DdlFailed, DbError, exec_ddl
from version import __version__

LOG = "tclinux_ddl_log"


class LogUnavailable(DbError):
    """Без журнала изменения структуры не выполняются."""


def _ref(kind, name):
    return f"`{name}`" if kind == "mysql" else f'"public"."{name}"'


def create_log_sql(kind):
    if kind == "mysql":
        return (f"CREATE TABLE IF NOT EXISTS `{LOG}` ("
                "`id` bigint unsigned NOT NULL AUTO_INCREMENT, "
                "`created_at` datetime NOT NULL, `finished_at` datetime NULL, "
                "`author` varchar(255) NOT NULL COMMENT 'подпись из настроек TCLinux', "
                "`db_user` varchar(255) NOT NULL COMMENT 'CURRENT_USER() — пишет сама база', "
                "`table_name` varchar(255) NOT NULL, `action` varchar(64) NOT NULL, "
                "`sql_text` mediumtext NOT NULL, `eloquent` mediumtext NULL, `migration` varchar(255) NULL, "
                "`status` varchar(16) NOT NULL COMMENT 'started / done / failed / partial', "
                "`error` text NULL, `app_version` varchar(32) NOT NULL, "
                "PRIMARY KEY (`id`), KEY `ix_tclinux_ddl_log_table` (`table_name`, `created_at`)"
                ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='Журнал изменений структуры из TCLinux'")
    return (f'CREATE TABLE IF NOT EXISTS "public"."{LOG}" ('
            "id bigserial PRIMARY KEY, created_at timestamptz NOT NULL, finished_at timestamptz, "
            "author varchar(255) NOT NULL, db_user varchar(255) NOT NULL, table_name varchar(255) NOT NULL, "
            "action varchar(64) NOT NULL, sql_text text NOT NULL, eloquent text, migration varchar(255), "
            "status varchar(16) NOT NULL, error text, app_version varchar(32) NOT NULL)")


def create_migrations_sql(kind):
    """Как `php artisan migrate:install`."""
    if kind == "mysql":
        return ("CREATE TABLE `migrations` (`id` int unsigned NOT NULL AUTO_INCREMENT PRIMARY KEY, "
                "`migration` varchar(255) NOT NULL, `batch` int NOT NULL) "
                "DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci")
    return ('CREATE TABLE "public"."migrations" (id serial PRIMARY KEY, '
            "migration varchar(255) NOT NULL, batch integer NOT NULL)")


def status(session, db):
    """{'log': есть ли журнал, 'migrations': 'laravel' | 'foreign' | None}. Только чтение."""
    kind = session.conf.kind
    if kind == "mysql":
        _, rows = session.query("SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA = %s "
                                f"AND TABLE_NAME IN ('migrations', '{LOG}')", (db,))
        names = {r[0] for r in rows}
        cols = set()
        if "migrations" in names:
            _, cr = session.query("SELECT COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = %s "
                                  "AND TABLE_NAME = 'migrations'", (db,))
            cols = {r[0] for r in cr}
    else:
        _, rows = session.query(f"SELECT to_regclass('public.migrations') IS NOT NULL, "
                                f"to_regclass('public.{LOG}') IS NOT NULL")
        has_m, has_l = rows[0]
        names = ({"migrations"} if has_m else set()) | ({LOG} if has_l else set())
        cols = set()
        if has_m:
            _, cr = session.query("SELECT column_name FROM information_schema.columns "
                                  "WHERE table_schema = 'public' AND table_name = 'migrations'")
            cols = {r[0] for r in cr}
    mig = None
    if "migrations" in names:
        # чужая таблица migrations (не Laravel) — не трогаем
        mig = "laravel" if {"migration", "batch"} <= cols else "foreign"
    return {"log": LOG in names, "migrations": mig}


def _insert_log(cur, kind, author, table, action, sql_text, eloquent, migration, status_):
    who = "CURRENT_USER()" if kind == "mysql" else "current_user"
    cur.execute(f"INSERT INTO {_ref(kind, LOG)} (created_at, author, db_user, table_name, action, sql_text, "
                f"eloquent, migration, status, app_version) VALUES (CURRENT_TIMESTAMP, %s, {who}, %s, %s, %s, %s, "
                f"%s, %s, %s)" + ("" if kind == "mysql" else " RETURNING id"),
                (author, table, action, sql_text, eloquent, migration, status_, __version__))
    return cur.lastrowid if kind == "mysql" else cur.fetchone()[0]


def create_tables(session, db, which, author):
    """Создать журнал и/или migrations ({'log', 'migrations'}); каждое создание — тоже в журнал."""
    kind = session.conf.kind

    def work(c):
        cur = c.cursor()
        made = []
        if "log" in which:
            exec_ddl(cur, kind, [(create_log_sql(kind), True)])
            made.append(("create_log_table", create_log_sql(kind)))
        if "migrations" in which:
            exec_ddl(cur, kind, [(create_migrations_sql(kind), True)])
            made.append(("create_migrations_table", create_migrations_sql(kind)))
        for action, sql in made:
            _insert_log(cur, kind, author, f"{db}.{'migrations' if 'migrations' in action else LOG}",
                        action, sql, None, None, "done")
        return [a for a, _ in made]
    return session.with_rw(work, use_db=db if kind == "mysql" else None)


def apply(session, db, table, action, plan, author, eloquent=None, migration=None):
    """Выполнить план изменения структуры через журнал (см. шаги в описании модуля).
    migration — None или {'name': имя без .php, 'write': fn(), 'remove': fn()}.
    -> (id записи журнала, предупреждение или None)."""
    kind = session.conf.kind
    if not author or not author.strip():
        raise LogUnavailable("не задана подпись для журнала (Настройки → «Подпись в журнале изменений БД»)")
    T = _ref(kind, LOG)

    def work(c):
        cur = c.cursor()
        try:
            log_id = _insert_log(cur, kind, author, f"{db}.{table}", action, plan.sql, eloquent,
                                 migration and migration["name"], "started")
        except Exception as e:
            raise LogUnavailable(f"не удалось записать в журнал {LOG} — изменение НЕ выполнено: {e}") from e

        def finish(st, error=None):
            try:
                cur.execute(f"UPDATE {T} SET status = %s, error = %s, finished_at = CURRENT_TIMESTAMP WHERE id = %s",
                            (st, error, log_id))
                return True
            except Exception:
                return False

        if migration:
            try:
                migration["write"]()
            except Exception as e:
                finish("failed", f"файл миграции не записан: {e}")
                raise LogUnavailable(f"файл миграции не записан — изменение НЕ выполнено: {e}") from e
        try:
            exec_ddl(cur, kind, plan.statements)
        except DdlFailed as e:
            finish("partial" if e.done else "failed",
                   str(e) + (("\nвыполнено: " + "; ".join(e.done)) if e.done else ""))
            if migration:                       # файл описывал бы то, чего в базе нет (или есть не целиком)
                try:
                    migration["remove"]()
                except Exception:
                    pass
            raise
        warn = None
        if migration:
            M = _ref(kind, "migrations")
            try:
                cur.execute(f"INSERT INTO {M} (migration, batch) SELECT %s, COALESCE(MAX(batch), 0) + 1 FROM {M}",
                            (migration["name"],))
            except Exception as e:
                warn = f"изменение выполнено, но строка в migrations не добавлена: {e}"
        if not finish("done", warn):
            warn = (warn + "; " if warn else "") + f"изменение выполнено, но статус в журнале не обновлён (id {log_id})"
        return log_id, warn
    return session.with_rw(work, use_db=db if kind == "mysql" else None)
