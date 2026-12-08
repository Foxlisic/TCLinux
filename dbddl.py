"""Построитель DDL для изменения структуры таблицы из панели. Без Qt.

Пользовательский SQL сюда не попадает: запросы собираются из формы. Поэтому:
  * имена — только через quote_ident, проверенные validate_name;
  * тип — только из белого списка TYPES, длина — только цифры «n» или «n,m»;
  * значения (DEFAULT и т.п.) не поддерживаются вовсе — нечего экранировать.

Особенности СУБД, ради которых здесь столько кода:
  * MySQL: MODIFY/CHANGE COLUMN заменяет описание поля ЦЕЛИКОМ — DEFAULT, COMMENT,
    AUTO_INCREMENT, кодировка молча пропадут, если их не повторить. Поэтому берём точное
    описание поля из SHOW CREATE TABLE и меняем в нём только тип и NULL/NOT NULL.
  * MySQL: ALTER не откатывается. «LOCK=NONE» — если без блокировки таблицы нельзя, сервер
    откажет, а не заблокирует таблицу на время перестройки.
  * PostgreSQL: ALTER TABLE транзакционный; индексы — CREATE INDEX CONCURRENTLY (не блокирует
    запись, но не может быть в транзакции); позиции поля нет — новое поле всегда в конце.
"""
import re
from dataclasses import dataclass, field

from sqlguard import quote_ident

TYPES = {
    "mysql": ["int", "bigint", "smallint", "tinyint", "mediumint", "decimal", "float", "double",
              "varchar", "char", "tinytext", "text", "mediumtext", "longtext", "date", "datetime",
              "timestamp", "time", "year", "json", "varbinary", "binary", "blob", "mediumblob",
              "longblob", "bit"],
    "postgres": ["integer", "bigint", "smallint", "numeric", "real", "double precision", "boolean",
                 "character varying", "character", "text", "date", "timestamp without time zone",
                 "timestamp with time zone", "time without time zone", "interval", "uuid", "json",
                 "jsonb", "bytea", "inet"],
}
# длина: обязательна / можно «n,m» / можно «n»
LEN_REQUIRED = {"mysql": {"varchar", "char", "varbinary", "binary"}, "postgres": set()}
LEN_PAIR = {"mysql": {"decimal"}, "postgres": {"numeric"}}
LEN_ONE = {"mysql": {"int", "bigint", "smallint", "tinyint", "mediumint", "bit", "datetime", "timestamp",
                     "time", "varchar", "char", "varbinary", "binary"},
           "postgres": {"character varying", "character"}}
KEYS = ["", "PRIMARY", "UNIQUE", "INDEX"]
MAX_NAME = {"mysql": 64, "postgres": 63}


class DdlError(ValueError):
    pass


@dataclass
class ColumnSpec:
    name: str
    type: str
    length: str = ""
    nullable: bool = True
    key: str = ""                 # "", PRIMARY, UNIQUE, INDEX


@dataclass
class Plan:
    """statements: [(sql, transactional)] — по порядку; warnings — что показать перед выполнением."""
    statements: list = field(default_factory=list)
    warnings: list = field(default_factory=list)

    @property
    def sql(self):
        return ";\n".join(s for s, _ in self.statements) + (";" if self.statements else "")


def validate_name(dialect, name, what="имя"):
    n = (name or "").strip()
    if not n:
        raise DdlError(f"Пустое {what}")
    if len(n) > MAX_NAME[dialect]:
        raise DdlError(f"Слишком длинное {what} (больше {MAX_NAME[dialect]})")
    if any(c in n for c in "\x00\r\n\t") or n != name:
        raise DdlError(f"Недопустимые символы или пробелы по краям: {what}")
    return n


def type_sql(dialect, base, length=""):
    """Тип из списка + длина -> SQL. Только белый список и цифры."""
    b = (base or "").strip().lower()
    if b not in TYPES[dialect]:
        raise DdlError(f"Тип «{base}» не из списка")
    ln = (length or "").replace(" ", "")
    if not ln:
        if b in LEN_REQUIRED[dialect]:
            raise DdlError(f"Для {b} нужна длина")
        return b
    if b in LEN_PAIR[dialect]:
        if not re.fullmatch(r"\d{1,3}(,\d{1,3})?", ln):
            raise DdlError(f"Длина для {b}: «точность» или «точность,масштаб», например 10,2")
    elif b in LEN_ONE[dialect]:
        if not re.fullmatch(r"\d{1,5}", ln):
            raise DdlError(f"Длина для {b}: число")
    else:
        raise DdlError(f"У типа {b} длины не бывает")
    return f"{b}({ln})"


def split_type(full: str):
    """'varchar(64)' -> ('varchar', '64', ''); 'int(10) unsigned' -> ('int', '10', 'unsigned');
    'int unsigned' -> ('int', '', 'unsigned'); 'timestamp without time zone' -> (целиком, '', '')."""
    s = (full or "").strip()
    m = re.match(r"^([^(]*?)\s*\(([^)]*)\)\s*(.*)$", s)
    if m:
        return m.group(1).strip(), m.group(2).strip(), m.group(3).strip()
    m = re.match(r"^(.*?)\s+((?:unsigned|zerofill)(?:\s+zerofill)?)$", s, re.I)
    if m:
        return m.group(1).strip(), "", m.group(2).strip()
    return s, "", ""


def index_name(dialect, prefix, table, cols):
    base = f"{prefix}_{table.split('.')[-1]}_{'_'.join(cols)}"
    return base[:MAX_NAME[dialect]]


# ---------- описание поля MySQL ----------
def mysql_column_def(ddl: str, name: str):
    """Описание поля из SHOW CREATE TABLE (всё после имени, без запятой в конце) или None."""
    quoted = "`" + name.replace("`", "``") + "`"
    for line in (ddl or "").splitlines():
        s = line.strip()
        if s.startswith(quoted + " "):
            return s[len(quoted) + 1:].rstrip(",").strip()
    return None


_STOP = ["CHARACTER SET", "CHARSET", "COLLATE", "NOT NULL", "NULL", "DEFAULT", "AUTO_INCREMENT", "COMMENT",
         "GENERATED", "ON UPDATE", "VISIBLE", "INVISIBLE", "SRID", "STORAGE", "COLUMN_FORMAT", "PRIMARY",
         "UNIQUE", "KEY", "CHECK", "REFERENCES", "AS"]


def _top_level(text):
    """Маска: True там, где символ вне кавычек и скобок (там ищем ключевые слова)."""
    mask, depth, q, i = [False] * len(text), 0, None, 0
    while i < len(text):
        c = text[i]
        if q:
            if c == "\\":
                i += 2
                continue
            if c == q:
                if i + 1 < len(text) and text[i + 1] == q:
                    i += 2
                    continue
                q = None
        elif c in "'\"`":
            q = c
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        else:
            mask[i] = depth == 0
        i += 1
    return mask


def _find_kw(text, kw, mask, start=0):
    for m in re.finditer(r"(?<![A-Za-z0-9_])" + kw.replace(" ", r"\s+") + r"(?![A-Za-z0-9_])", text, re.I):
        if m.start() >= start and mask[m.start()]:
            return m
    return None


def rewrite_mysql_def(old_def: str, new_type: str | None, nullable: bool | None):
    """Поменять в описании поля только тип и/или NULL/NOT NULL; остальное (DEFAULT, COMMENT,
    AUTO_INCREMENT, COLLATE…) — как было."""
    d = old_def
    mask = _top_level(d)
    stops = [m.start() for kw in _STOP if (m := _find_kw(d, kw, mask))]
    tend = min(stops) if stops else len(d)
    if new_type is not None:
        d = new_type + (" " + d[tend:].lstrip() if d[tend:].strip() else "")
        mask = _top_level(d)
        tend = len(new_type)
    if nullable is None:
        return d.strip()
    nn = _find_kw(d, "NOT NULL", mask)
    # «NULL» сам по себе, но не «DEFAULT NULL»
    plain = None
    for m in re.finditer(r"(?<![A-Za-z0-9_])NULL(?![A-Za-z0-9_])", d, re.I):
        if mask[m.start()] and not re.search(r"(DEFAULT|NOT)\s+$", d[:m.start()], re.I):
            plain = m
            break
    if nullable:
        if nn:
            d = d[:nn.start()] + "NULL" + d[nn.end():]
        elif not plain:
            d = d[:tend].rstrip() + " NULL " + d[tend:].lstrip()
    else:
        if plain:
            d = d[:plain.start()] + "NOT NULL" + d[plain.end():]
        elif not nn:
            d = d[:tend].rstrip() + " NOT NULL " + d[tend:].lstrip()
        # NOT NULL и DEFAULT NULL несовместимы — DEFAULT NULL убрать
        mask = _top_level(d)
        dn = _find_kw(d, "DEFAULT NULL", mask)
        if dn:
            d = d[:dn.start()].rstrip() + " " + d[dn.end():].lstrip()
    return re.sub(r"\s+", " ", d).strip()


# ---------- ключи ----------
def column_key(info, col):
    """Ключ, держащийся на ОДНОМ этом поле: (вид, индекс) — вид: PRIMARY/UNIQUE/INDEX/""."""
    found = [ix for ix in info["indexes"] if ix["columns"] == [col]]
    for kind, pred in (("PRIMARY", lambda ix: ix["primary"]), ("UNIQUE", lambda ix: ix["unique"]),
                       ("INDEX", lambda ix: True)):
        for ix in found:
            if pred(ix):
                return kind, ix
    return "", None


def _add_key_mysql(kind, name, cols, q):
    cl = ", ".join(q(c) for c in cols)
    if kind == "PRIMARY":
        return f"ADD PRIMARY KEY ({cl})"
    return f"ADD {'UNIQUE ' if kind == 'UNIQUE' else ''}INDEX {q(name)} ({cl})"


def _add_key_pg(kind, name, cols, ref, q):
    cl = ", ".join(q(c) for c in cols)
    if kind == "PRIMARY":
        return (f"ALTER TABLE {ref} ADD PRIMARY KEY ({cl})", True)
    return (f"CREATE {'UNIQUE ' if kind == 'UNIQUE' else ''}INDEX CONCURRENTLY {q(name)} ON {ref} ({cl})", False)


def _drop_key_pg(ix, schema, ref, q):
    if ix.get("constraint"):
        return (f"ALTER TABLE {ref} DROP CONSTRAINT {q(ix['constraint'])}", True)
    return (f"DROP INDEX CONCURRENTLY {q(schema)}.{q(ix['name'])}", False)


def _lock(dialect, online):
    return ", LOCK=NONE" if dialect == "mysql" and online else ""


# ---------- операции ----------
def add_column(dialect, ref, table, spec: ColumnSpec, after=None, first=False, online=True):
    q = lambda c: quote_ident(dialect, c)
    name = validate_name(dialect, spec.name, "имя поля")
    t = type_sql(dialect, spec.type, spec.length)
    if spec.key not in KEYS:
        raise DdlError("Неизвестный вид ключа")
    plan = Plan()
    if dialect == "mysql":
        pos = " FIRST" if first else (f" AFTER {q(after)}" if after else "")
        parts = [f"ADD COLUMN {q(name)} {t} {'NULL' if spec.nullable else 'NOT NULL'}{pos}"]
        if spec.key:
            parts.append(_add_key_mysql(spec.key, index_name(dialect, "uq" if spec.key == "UNIQUE" else "idx",
                                                             table, [name]), [name], q))
        plan.statements.append((f"ALTER TABLE {ref} " + ", ".join(parts) + _lock(dialect, online), False))
        if not spec.nullable:
            plan.warnings.append("NOT NULL: в существующих строках поле получит пустое значение типа (0, '', …)")
    else:
        plan.statements.append((f"ALTER TABLE {ref} ADD COLUMN {q(name)} {t}{'' if spec.nullable else ' NOT NULL'}", True))
        if spec.key:
            plan.statements.append(_add_key_pg(spec.key, index_name(dialect, "uq" if spec.key == "UNIQUE" else "idx",
                                                                    table, [name]), [name], ref, q))
        if after or first:
            plan.warnings.append("В PostgreSQL нет позиции поля — оно будет добавлено в конец таблицы")
        if not spec.nullable:
            plan.warnings.append("PostgreSQL не добавит NOT NULL без значения по умолчанию в непустую таблицу")
    return plan


def modify_column(dialect, ref, table, info, old: str, spec: ColumnSpec, online=True):
    """Изменить поле old по форме spec. info — describe(); для MySQL нужен info['ddl']."""
    q = lambda c: quote_ident(dialect, c)
    cols = {c["name"]: c for c in info["columns"]}
    if old not in cols:
        raise DdlError(f"Поля «{old}» нет в таблице")
    name = validate_name(dialect, spec.name, "имя поля")
    if name != old and name in cols:
        raise DdlError(f"Поле «{name}» уже есть")
    base, length, suffix = split_type(cols[old]["type"])
    type_changed = (spec.type.lower(), spec.length.replace(" ", "")) != (base.lower(), length.replace(" ", ""))
    new_t = type_sql(dialect, spec.type, spec.length) if type_changed else None
    if new_t and suffix and dialect == "mysql":
        new_t += " " + suffix if suffix.lower() in ("unsigned", "unsigned zerofill", "zerofill") else ""
    null_changed = spec.nullable != cols[old]["null"]
    old_key, old_ix = column_key(info, old)
    key_changed = spec.key != old_key
    if spec.key not in KEYS:
        raise DdlError("Неизвестный вид ключа")
    if key_changed and old_key and old_ix is None:
        raise DdlError("Не удалось определить индекс для удаления")
    if spec.key == "PRIMARY" and key_changed and info["pk"]:
        raise DdlError("У таблицы уже есть первичный ключ — второй не добавить")
    plan = Plan()
    idx = index_name(dialect, "uq" if spec.key == "UNIQUE" else "idx", table, [name])

    if dialect == "mysql":
        parts = []
        if type_changed or null_changed or name != old:
            od = mysql_column_def(info.get("ddl") or "", old)
            if od is None:
                raise DdlError("Не найдено описание поля в SHOW CREATE TABLE — изменить безопасно нельзя")
            nd = rewrite_mysql_def(od, new_t, spec.nullable if null_changed else None)
            parts.append(f"CHANGE COLUMN {q(old)} {q(name)} {nd}" if name != old else f"MODIFY COLUMN {q(old)} {nd}")
            if type_changed:
                plan.warnings.append(f"Смена типа {cols[old]['type']} → {new_t}: данные будут преобразованы, "
                                     "таблица перестраивается")
        if key_changed:
            if old_key:
                parts.append("DROP PRIMARY KEY" if old_key == "PRIMARY" else f"DROP INDEX {q(old_ix['name'])}")
                plan.warnings.append(f"Будет удалён индекс {old_ix['name']} ({old_key})")
            if spec.key:
                parts.append(_add_key_mysql(spec.key, idx, [name], q))
        if parts:
            plan.statements.append((f"ALTER TABLE {ref} " + ", ".join(parts) + _lock(dialect, online), False))
        return plan

    schema = table.split(".", 1)[0] if "." in table else "public"
    sub = []
    if type_changed:
        sub.append(f"ALTER COLUMN {q(old)} TYPE {new_t}")
        plan.warnings.append(f"Смена типа {cols[old]['type']} → {new_t}: таблица может перезаписываться "
                             "целиком под блокировкой")
    if null_changed:
        sub.append(f"ALTER COLUMN {q(old)} {'DROP' if spec.nullable else 'SET'} NOT NULL")
    if sub:
        plan.statements.append((f"ALTER TABLE {ref} " + ", ".join(sub), True))
    if key_changed and old_key:
        plan.statements.append(_drop_key_pg(old_ix, schema, ref, q))
        plan.warnings.append(f"Будет удалён индекс {old_ix['name']} ({old_key})")
    if name != old:
        plan.statements.append((f"ALTER TABLE {ref} RENAME COLUMN {q(old)} TO {q(name)}", True))
    if key_changed and spec.key:
        plan.statements.append(_add_key_pg(spec.key, idx, [name], ref, q))
    return plan


def drop_column(dialect, ref, info, col, online=True):
    q = lambda c: quote_ident(dialect, c)
    names = [c["name"] for c in info["columns"]]
    if col not in names:
        raise DdlError(f"Поля «{col}» нет в таблице")
    if len(names) == 1:
        raise DdlError("Нельзя удалить единственное поле таблицы")
    plan = Plan([(f"ALTER TABLE {ref} DROP COLUMN {q(col)}" + _lock(dialect, online), dialect != "mysql")])
    plan.warnings.append(f"Все данные поля «{col}» будут удалены безвозвратно")
    used = [ix["name"] for ix in info["indexes"] if col in ix["columns"]]
    if used:
        plan.warnings.append("Поле входит в индексы: " + ", ".join(used) + " — они изменятся или будут удалены")
    return plan


def add_composite_key(dialect, ref, table, info, cols, kind, name=None, online=True):
    q = lambda c: quote_ident(dialect, c)
    names = {c["name"] for c in info["columns"]}
    if len(cols) < 2:
        raise DdlError("Для составного ключа нужно хотя бы два поля (одно — через форму поля)")
    if len(set(cols)) != len(cols) or any(c not in names for c in cols):
        raise DdlError("Поля ключа повторяются или их нет в таблице")
    if kind not in ("PRIMARY", "UNIQUE", "INDEX"):
        raise DdlError("Неизвестный вид ключа")
    if kind == "PRIMARY" and info["pk"]:
        raise DdlError("У таблицы уже есть первичный ключ")
    nm = validate_name(dialect, name or index_name(dialect, "uq" if kind == "UNIQUE" else "idx", table, cols),
                       "имя индекса")
    if any(ix["name"] == nm for ix in info["indexes"]):
        raise DdlError(f"Индекс «{nm}» уже есть")
    if dialect == "mysql":
        return Plan([(f"ALTER TABLE {ref} {_add_key_mysql(kind, nm, cols, q)}" + _lock(dialect, online), False)])
    return Plan([_add_key_pg(kind, nm, cols, ref, q)])


# ---------- обратные операции (для down() миграции Laravel) ----------
def readd_column_sql(dialect, ref, info, col):
    """Вернуть удалённое поле — БЕЗ данных (их не вернуть). MySQL — по старому описанию и на прежнее место."""
    q = lambda c: quote_ident(dialect, c)
    names = [c["name"] for c in info["columns"]]
    c = next(x for x in info["columns"] if x["name"] == col)
    if dialect == "mysql":
        od = mysql_column_def(info.get("ddl") or "", col) or f"{c['type']} {'NULL' if c['null'] else 'NOT NULL'}"
        i = names.index(col)
        pos = f" AFTER {q(names[i - 1])}" if i > 0 else " FIRST"
        return f"ALTER TABLE {ref} ADD COLUMN {q(col)} {od}{pos}"
    return f"ALTER TABLE {ref} ADD COLUMN {q(col)} {c['type']}"   # NOT NULL без данных не вернуть — поле с NULL


def reverse_modify_sql(dialect, ref, table, info, old, spec):
    """Команды, отменяющие modify_column(old -> spec)."""
    q = lambda c: quote_ident(dialect, c)
    cols = {c["name"]: c for c in info["columns"]}
    base, length, _suffix = split_type(cols[old]["type"])
    type_changed = (spec.type.lower(), spec.length.replace(" ", "")) != (base.lower(), length.replace(" ", ""))
    null_changed = spec.nullable != cols[old]["null"]
    renamed = spec.name != old
    old_key, old_ix = column_key(info, old)
    key_changed = spec.key != old_key
    new_idx = index_name(dialect, "uq" if spec.key == "UNIQUE" else "idx", table, [spec.name])
    if dialect == "mysql":
        parts = []
        if type_changed or null_changed or renamed:
            od = mysql_column_def(info.get("ddl") or "", old)
            parts.append(f"CHANGE COLUMN {q(spec.name)} {q(old)} {od}" if renamed else f"MODIFY COLUMN {q(old)} {od}")
        if key_changed:
            if spec.key:
                parts.append("DROP PRIMARY KEY" if spec.key == "PRIMARY" else f"DROP INDEX {q(new_idx)}")
            if old_key:
                parts.append(_add_key_mysql(old_key, old_ix["name"], [old], q))
        return [f"ALTER TABLE {ref} " + ", ".join(parts)] if parts else []
    schema = table.split(".", 1)[0] if "." in table else "public"
    res = []
    if key_changed and spec.key:
        if spec.key == "PRIMARY":
            res.append(f"ALTER TABLE {ref} DROP CONSTRAINT {q(table.split('.')[-1] + '_pkey')}")
        else:
            res.append(f"DROP INDEX {q(schema)}.{q(new_idx)}")
    if renamed:
        res.append(f"ALTER TABLE {ref} RENAME COLUMN {q(spec.name)} TO {q(old)}")
    sub = []
    if type_changed:
        sub.append(f"ALTER COLUMN {q(old)} TYPE {cols[old]['type']}")
    if null_changed:
        sub.append(f"ALTER COLUMN {q(old)} {'DROP' if cols[old]['null'] else 'SET'} NOT NULL")
    if sub:
        res.append(f"ALTER TABLE {ref} " + ", ".join(sub))
    if key_changed and old_key:
        if old_ix.get("constraint"):
            kind = "PRIMARY KEY" if old_key == "PRIMARY" else "UNIQUE"
            res.append(f"ALTER TABLE {ref} ADD CONSTRAINT {q(old_ix['constraint'])} {kind} ({q(old)})")
        else:
            res.append(f"CREATE {'UNIQUE ' if old_key == 'UNIQUE' else ''}INDEX {q(old_ix['name'])} ON {ref} ({q(old)})")
    return res
