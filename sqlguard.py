"""Проверка SQL перед выполнением в консоли (F3 по таблице). Без Qt.

Чтение — всегда; запись — только INSERT/UPDATE/DELETE/REPLACE в ОДНУ таблицу, которой
пользователь вручную разрешил запись на этот сеанс. DDL (DROP/ALTER/TRUNCATE…) — никогда.

Для чтения: Принцип — белый список: запрос должен начинаться с
SELECT / WITH / SHOW / DESCRIBE / DESC / EXPLAIN / TABLE / VALUES, и в нём (вне строк и
комментариев) не должно быть ни одного «пишущего» слова и ни одной опасной функции.
Сомневаемся (незакрытая кавычка, несколько запросов) — отказ.

Это лишь первый рубеж: сеанс и так открыт в режиме «только чтение», а после каждого
запроса режим проверяется заново (dbdrv.Session.run_user).
"""
import re

READ_FIRST = {"SELECT", "WITH", "SHOW", "DESCRIBE", "DESC", "EXPLAIN", "TABLE", "VALUES"}
WRITE_FIRST = {"INSERT", "UPDATE", "DELETE", "REPLACE"}
IDENT = "\x00IDENT"         # токен «идентификатор в кавычках» (`x` в MySQL, "x" в PostgreSQL, [x] в SQLite)
PAGEABLE = {"SELECT", "WITH"}
SHOW_LIKE = {"SHOW", "DESCRIBE", "DESC"}       # к ним можно приписать LIMIT/OFFSET для подгрузки порциями

# «Пишущие» и управляющие слова. Если сразу за словом идёт «(», это вызов функции
# (у MySQL есть строковые REPLACE() и INSERT()) — тогда слово не считается командой.
FORBIDDEN_WORDS = {
    "INSERT", "UPDATE", "DELETE", "REPLACE", "MERGE", "UPSERT", "CREATE", "ALTER", "DROP",
    "TRUNCATE", "RENAME", "GRANT", "REVOKE", "SET", "RESET", "LOCK", "UNLOCK", "CALL", "DO",
    "HANDLER", "LOAD", "IMPORT", "COPY", "INTO", "OUTFILE", "DUMPFILE", "COMMIT", "ROLLBACK",
    "BEGIN", "START", "SAVEPOINT", "RELEASE", "PREPARE", "EXECUTE", "DEALLOCATE", "LISTEN",
    "NOTIFY", "UNLISTEN", "REFRESH", "CLUSTER", "REINDEX", "VACUUM", "DISCARD", "COMMENT",
    "SECURITY", "KILL", "SHUTDOWN", "FLUSH", "PURGE", "INSTALL", "UNINSTALL", "OPTIMIZE",
    "REPAIR", "CHECKPOINT", "USE",
}
# Функции с побочными эффектами или снимающие защиту (вызов — имя и сразу «(»)
FORBIDDEN_FUNCS = {
    "SET_CONFIG", "PG_TERMINATE_BACKEND", "PG_CANCEL_BACKEND", "PG_RELOAD_CONF", "PG_ROTATE_LOGFILE",
    "LO_IMPORT", "LO_EXPORT", "LO_UNLINK", "LO_CREATE", "LO_PUT", "LO_FROM_BYTEA",
    "PG_READ_FILE", "PG_READ_BINARY_FILE", "PG_LS_DIR", "PG_STAT_FILE", "PG_FILE_WRITE",
    "DBLINK", "DBLINK_EXEC", "DBLINK_CONNECT", "NEXTVAL", "SETVAL",
    "PG_ADVISORY_LOCK", "PG_ADVISORY_XACT_LOCK", "PG_TRY_ADVISORY_LOCK", "PG_TRY_ADVISORY_XACT_LOCK",
    "PG_SWITCH_WAL", "PG_CREATE_RESTORE_POINT", "PG_SLEEP", "PG_SLEEP_FOR", "PG_SLEEP_UNTIL",
    "GET_LOCK", "RELEASE_LOCK", "RELEASE_ALL_LOCKS", "LOAD_FILE", "SLEEP", "BENCHMARK",
    "SYS_EXEC", "SYS_EVAL",
}
# SQLite: подключить другой файл (ATTACH создаёт его, если нет), PRAGMA — настройки, в т.ч. query_only;
# расширения — чужой код. Сверх того SQLite сам спрашивает разрешение у драйвера (authorizer).
SQLITE_WORDS = {"ATTACH", "DETACH", "PRAGMA", "ANALYZE", "ABORT", "FAIL", "IGNORE"}
SQLITE_FUNCS = {"LOAD_EXTENSION", "READFILE", "WRITEFILE", "EDIT", "FTS3_TOKENIZER"}
SQLITE_CONFLICT = {"ROLLBACK", "ABORT", "REPLACE", "FAIL", "IGNORE"}   # INSERT OR … / UPDATE OR …


class Verdict:
    def __init__(self, ok, reason="", first="", has_limit=False, sql="", write=None, target=None,
                 has_where=False):
        self.ok, self.reason, self.first, self.has_limit, self.sql = ok, reason, first, has_limit, sql
        self.write = write            # None — чтение; иначе INSERT/UPDATE/DELETE/REPLACE
        self.target = target          # «база.таблица», куда пишет запрос
        self.has_where = has_where

    @property
    def pageable(self):
        return self.ok and self.first in PAGEABLE and not self.has_limit


def _tokens(sql: str, dialect: str):
    """Слова и значимые символы вне строк/комментариев: [(TEXT, depth, next_char, original)].
    Идентификаторы в кавычках — токен IDENT (это имена, а не ключевые слова).
    Бросает ValueError на незакрытую кавычку/комментарий и на исполняемый комментарий MySQL."""
    out, i, n, depth = [], 0, len(sql), 0
    while i < n:
        c = sql[i]
        if c.isspace():
            i += 1
        elif sql.startswith("--", i) or (c == "#" and dialect == "mysql"):
            j = sql.find("\n", i)
            i = n if j < 0 else j + 1
        elif sql.startswith("/*", i):
            if dialect == "mysql" and sql.startswith("/*!", i):
                raise ValueError("исполняемые комментарии /*! … */ запрещены")
            j = sql.find("*/", i + 2)
            if j < 0:
                raise ValueError("незакрытый комментарий /* …")
            i = j + 2
        elif c == "[" and dialect == "sqlite":          # [имя] — идентификатор в SQLite
            j = sql.find("]", i + 1)
            if j < 0:
                raise ValueError("незакрытая скобка [")
            k = j + 1
            while k < n and sql[k].isspace():
                k += 1
            out.append((IDENT, depth, sql[k] if k < n else "", sql[i + 1:j]))
            i = j + 1
        elif c in "'\"`":
            ident = c == "`" or (c == '"' and dialect in ("postgres", "sqlite"))
            esc = not ident and (dialect == "mysql" or (c == "'" and i > 0 and sql[i - 1] in "eE"
                                                        and dialect == "postgres"))
            j = i + 1
            while True:
                if j >= n:
                    raise ValueError(f"незакрытая кавычка {c}")
                if esc and sql[j] == "\\":
                    j += 2
                    continue
                if sql[j] == c:
                    if j + 1 < n and sql[j + 1] == c:   # удвоенная кавычка внутри
                        j += 2
                        continue
                    break
                j += 1
            if ident:
                k = j + 1
                while k < n and sql[k].isspace():
                    k += 1
                out.append((IDENT, depth, sql[k] if k < n else "", sql[i + 1:j].replace(c + c, c)))
            i = j + 1
        elif c == "$" and dialect == "postgres" and re.match(r"\$[A-Za-z_]*\$", sql[i:]):
            tag = re.match(r"\$[A-Za-z_]*\$", sql[i:]).group(0)
            j = sql.find(tag, i + len(tag))
            if j < 0:
                raise ValueError("незакрытая строка $…$")
            i = j + len(tag)
        elif c.isalpha() or c == "_":
            j = i
            while j < n and (sql[j].isalnum() or sql[j] in "_$"):
                j += 1
            k = j
            while k < n and sql[k].isspace():
                k += 1
            out.append((sql[i:j].upper(), depth, sql[k] if k < n else "", sql[i:j]))
            i = j
        else:
            if c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
            out.append((c, depth, "", c))
            i += 1
    return out


def check(sql: str, dialect: str, writable=None, db=None) -> Verdict:
    """dialect: 'mysql' | 'postgres' | 'sqlite'. writable — множество «база.таблица», куда запись разрешена
    вручную; db — база, в которой открыта консоль (писать можно только в неё)."""
    text = sql.strip()
    try:
        toks = _tokens(text, dialect)
    except ValueError as e:
        return Verdict(False, str(e))
    # точка с запятой разрешена только последней — несколько запросов за раз не выполняем
    semis = [k for k, t in enumerate(toks) if t[0] == ";"]
    if semis and semis != [len(toks) - 1]:
        return Verdict(False, "несколько запросов за раз выполнять нельзя — по одному")
    if semis:
        toks = toks[:-1]
        text = text[:text.rstrip().rfind(";")].rstrip()
    words = [t for t in toks if t[0][:1].isalpha() or t[0][:1] == "_"]
    if not words:
        return Verdict(False, "пустой запрос")
    first = words[0][0]
    if first in WRITE_FIRST:
        return _check_write(toks, words, first, text, dialect, writable or set(), db)
    if first not in READ_FIRST:
        return Verdict(False, f"{first} — сейчас разрешено только чтение "
                              "(SELECT, WITH, SHOW, DESCRIBE, EXPLAIN)")
    # SHOW / DESCRIBE ничего не умеют менять — «SHOW CREATE TABLE» безопасен, хоть в нём и есть CREATE.
    # EXPLAIN — проверяем строго: EXPLAIN ANALYZE запрос действительно выполняет.
    if dialect == "sqlite" and first in SHOW_LIKE:
        return Verdict(False, f"{first} — в SQLite такого нет; схема таблицы — F1")
    check_words = words if first not in SHOW_LIKE else []
    for w, _depth, nxt, _orig in check_words:
        if dialect == "sqlite" and ((w in SQLITE_FUNCS and nxt == "(") or (w in SQLITE_WORDS and nxt != "(")):
            return Verdict(False, f"{w} — в режиме «только чтение» не разрешено")
        if w in FORBIDDEN_FUNCS and nxt == "(":
            return Verdict(False, f"функция {w.lower()}() запрещена: у неё побочные эффекты")
        if w in FORBIDDEN_WORDS and nxt != "(":
            return Verdict(False, f"{w} — в режиме «только чтение» не разрешено")
    has_limit = any(w in ("LIMIT", "FETCH", "OFFSET") and d == 0 for w, d, _n, _o in words)
    return Verdict(True, "", first, has_limit, text)


# ---------- запись ----------
_MODIFIERS = {"LOW_PRIORITY", "DELAYED", "HIGH_PRIORITY", "IGNORE", "QUICK", "ONLY"}


def _name_at(toks, k, dialect):
    """Имя таблицы с позиции k: ident | ident.ident. -> (части, позиция после имени) или (None, k)."""
    parts = []
    while k < len(toks):
        t = toks[k]
        if t[0] == IDENT:
            parts.append(t[3])                          # в кавычках — как есть
        elif t[0][:1].isalpha() or t[0][:1] == "_":
            parts.append(t[3].lower() if dialect == "postgres" else t[3])   # PG без кавычек — в нижний регистр
        else:
            break
        k += 1
        if k < len(toks) and toks[k][0] == "." and len(parts) < 2:
            k += 1
            continue
        break
    return (parts or None), k


def _check_write(toks, words, first, text, dialect, writable, db):
    W = [t[0] for t in toks]
    k = 1
    conflict = None
    if dialect == "sqlite" and first in ("INSERT", "UPDATE") and k + 1 < len(toks) and W[k] == "OR":
        if W[k + 1] not in SQLITE_CONFLICT:
            return Verdict(False, f"{first} OR {W[k + 1]} — непонятно, что это")
        conflict = W[k + 1]
        k += 2
    while k < len(toks) and W[k] in _MODIFIERS:
        k += 1
    if first == "DELETE":
        if k >= len(toks) or W[k] != "FROM":
            return Verdict(False, "DELETE — только в виде «DELETE FROM таблица …» (одна таблица)")
        k += 1
        while k < len(toks) and W[k] in _MODIFIERS:
            k += 1
    elif first in ("INSERT", "REPLACE") and k < len(toks) and W[k] == "INTO":
        k += 1
    parts, k = _name_at(toks, k, dialect)
    if not parts:
        return Verdict(False, f"{first}: не удалось понять, в какую таблицу запись")

    # одна таблица: никаких JOIN / USING / перечислений таблиц через запятую до SET/WHERE
    if first in ("UPDATE", "DELETE"):
        stop = {"SET"} if first == "UPDATE" else {"WHERE", "RETURNING", "ORDER", "LIMIT"}
        j = k
        while j < len(toks) and not (W[j] in stop and toks[j][1] == 0):
            if W[j] in ("JOIN", "USING", ",") and toks[j][1] == 0:
                return Verdict(False, f"{first} сразу по нескольким таблицам запрещён — только одна таблица")
            j += 1
        if first == "UPDATE" and j >= len(toks):
            return Verdict(False, "UPDATE без SET")

    # прочие пишущие/управляющие слова и опасные функции — как при чтении, кроме грамматики самой команды
    allowed = {first, "SET", "VALUES", "FROM", "IGNORE"}
    seen_dup = seen_conflict = False
    prev = first
    for idx, (w, _d, nxt, _o) in enumerate(words[1:], 1):
        if conflict and idx <= 2 and w in ("OR", conflict):
            prev = w
            continue                                # «INSERT OR REPLACE» — это часть самой команды
        if dialect == "sqlite" and ((w in SQLITE_FUNCS and nxt == "(") or
                                    (w in SQLITE_WORDS - {"IGNORE"} and nxt != "(")):
            return Verdict(False, f"{w} внутри {first} не разрешено")
        if w in FORBIDDEN_FUNCS and nxt == "(":
            return Verdict(False, f"функция {w.lower()}() запрещена: у неё побочные эффекты")
        if w == "DUPLICATE":
            seen_dup = True
        if w == "CONFLICT":
            seen_conflict = True
        ok_here = (w in allowed
                   or (w == "INTO" and first in ("INSERT", "REPLACE") and prev in {first, conflict} | _MODIFIERS)
                   or (w == "UPDATE" and first in ("INSERT", "REPLACE") and (seen_dup and prev == "KEY" or prev == "DO"))
                   or (w == "DO" and first == "INSERT" and seen_conflict))
        if w in FORBIDDEN_WORDS and nxt != "(" and not ok_here:
            return Verdict(False, f"{w} внутри {first} не разрешено")
        prev = w

    # куда пишем — нормализуем к виду, как в панели: «база.таблица»
    if dialect == "mysql":
        if len(parts) == 2 and parts[0] != db:
            return Verdict(False, f"запись только в текущую базу «{db}», а не в «{parts[0]}»")
        name = parts[-1]
    elif dialect == "sqlite":
        if len(parts) == 2 and parts[0].lower() != "main":
            return Verdict(False, f"запись только в базу main, а не в «{parts[0]}»")
        # имена без кавычек в SQLite — без учёта регистра: «users» и «Users» — одна таблица
        name = next((w.split(".", 1)[1] for w in writable
                     if w.startswith(f"{db}.") and w.split(".", 1)[1].lower() == parts[-1].lower()), parts[-1])
    else:
        name = parts[-1] if len(parts) == 1 or parts[0] == "public" else f"{parts[0]}.{parts[1]}"
    target = f"{db}.{name}"
    if target not in writable:
        return Verdict(False, f"запись в «{target}» не разрешена — включи её клавишей Insert на таблице в панели")
    has_where = any(w == "WHERE" and d == 0 for w, d, _n, _o in words)
    return Verdict(True, "", first, False, text, write=first, target=target, has_where=has_where)


def paged(v: Verdict, limit: int, offset: int) -> str:
    """Запрос для очередной порции. Свой LIMIT пользователя не трогаем — тогда порция одна."""
    if not v.pageable:
        return v.sql
    return f"{v.sql}\nLIMIT {int(limit)} OFFSET {int(offset)}"   # с новой строки: не попасть в «-- комментарий»


def quote_ident(dialect: str, name: str) -> str:
    if dialect == "mysql":
        return "`" + name.replace("`", "``") + "`"
    return '"' + name.replace('"', '""') + '"'


def table_ref(dialect: str, name: str) -> str:
    """Имя из панели -> безопасная ссылка на таблицу. В PostgreSQL «схема.таблица» (не public);
    в MySQL и SQLite точка — часть имени."""
    if dialect == "postgres" and "." in name:
        schema, rel = name.split(".", 1)
        return f"{quote_ident(dialect, schema)}.{quote_ident(dialect, rel)}"
    return quote_ident(dialect, name)


def single_table_select(sql: str, dialect: str, db: str | None = None):
    """Если запрос — ровно «SELECT * FROM таблица [WHERE …] [ORDER BY …] [LIMIT …]» по одной таблице,
    вернуть её имя (как в панели), иначе None. Только для таких результатов разрешена правка строки:
    тогда колонки результата — гарантированно настоящие колонки этой таблицы."""
    try:
        toks = _tokens(sql.strip().rstrip(";"), dialect)
    except ValueError:
        return None
    W = [t[0] for t in toks]
    if W[:3] != ["SELECT", "*", "FROM"]:
        return None
    parts, k = _name_at(toks, 3, dialect)
    if not parts:
        return None
    if k < len(toks) and not (W[k] in ("WHERE", "ORDER", "LIMIT") and toks[k][1] == 0):
        return None                                   # алиас, JOIN, запятая — уже не «одна таблица как есть»
    if any(w in ("JOIN", "UNION", ",", "GROUP", "HAVING", "INTERSECT", "EXCEPT") and d == 0
           for w, d, _n, _o in toks[k:]):
        return None
    if dialect == "mysql":
        if len(parts) == 2 and parts[0] != db:
            return None
        return parts[-1]
    if dialect == "sqlite":
        return None if len(parts) == 2 and parts[0].lower() != "main" else parts[-1]
    return parts[-1] if len(parts) == 1 or parts[0] == "public" else f"{parts[0]}.{parts[1]}"
