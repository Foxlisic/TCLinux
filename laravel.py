"""Файл миграции Laravel (Eloquent / Schema Builder) для изменения структуры, сделанного в TCLinux. Без Qt.

На том сервере, где изменение сделали из панели, оно уже выполнено — там миграция только
записывается в таблицу migrations. На других окружениях тот же файл применится обычным
`php artisan migrate`, а `migrate:rollback` выполнит down().

Где Blueprint описывает изменение ТОЧНО (новое поле, удаление, ключи) — пишем Blueprint.
Правку поля — точными командами DB::statement: Blueprint ->change() пересоздаёт поле целиком
и теряет DEFAULT/COMMENT (та же ловушка, что у MODIFY в MySQL) — структура разошлась бы.
"""
import re

import dbddl
from sqlguard import table_ref

# тип СУБД -> метод Blueprint (только там, где соответствие точное)
BLUEPRINT = {
    "mysql": {"int": "integer", "bigint": "bigInteger", "smallint": "smallInteger", "tinyint": "tinyInteger",
              "mediumint": "mediumInteger", "float": "float", "double": "double", "varchar": "string",
              "char": "char", "tinytext": "tinyText", "text": "text", "mediumtext": "mediumText",
              "longtext": "longText", "date": "date", "datetime": "dateTime", "timestamp": "timestamp",
              "time": "time", "year": "year", "json": "json", "blob": "binary", "decimal": "decimal"},
    "postgres": {"integer": "integer", "bigint": "bigInteger", "smallint": "smallInteger", "numeric": "decimal",
                 "double precision": "double", "boolean": "boolean", "character varying": "string",
                 "character": "char", "text": "text", "date": "date", "timestamp without time zone": "timestamp",
                 "timestamp with time zone": "timestampTz", "time without time zone": "time", "uuid": "uuid",
                 "json": "json", "jsonb": "jsonb", "bytea": "binary", "inet": "ipAddress"},
}
INT_TYPES = {"integer", "bigInteger", "smallInteger", "tinyInteger", "mediumInteger"}


def php(s: str) -> str:
    """Строка PHP в одинарных кавычках: экранируем только \\ и '."""
    return "'" + s.replace("\\", "\\\\").replace("'", "\\'") + "'"


def column_call(dialect, spec):
    """'$table->string('email', 255)' или None, если Blueprint не опишет тип точно."""
    m = BLUEPRINT[dialect].get(spec.type.lower())
    if not m:
        return None
    args = [php(spec.name)]
    ln = spec.length.replace(" ", "")
    if m in ("string", "char"):
        if not ln:
            return None                      # у Laravel своё умолчание (255) — не то же самое
        args.append(ln)
    elif m == "decimal":
        if not ln:
            return None                      # умолчания decimal у Laravel и у СУБД разные
        p, _, s = ln.partition(",")
        args += [p, s or "0"]
    elif m in ("dateTime", "timestamp", "timestampTz", "time"):
        if ln:
            args.append(ln)                  # точность долей секунды
    elif m in INT_TYPES:
        pass                                 # int(11) — ширина отображения, на хранение не влияет
    elif ln:
        return None
    return f"$table->{m}({', '.join(args)})"


def _key_add(kind, cols, name):
    c = php(cols[0]) if len(cols) == 1 else "[" + ", ".join(php(x) for x in cols) + "]"
    if kind == "PRIMARY":
        return f"$table->primary({c});"
    return f"$table->{'unique' if kind == 'UNIQUE' else 'index'}({c}, {php(name)});"


def _key_drop(kind, name):
    if kind == "PRIMARY":
        return "$table->dropPrimary();"
    return f"$table->{'dropUnique' if kind == 'UNIQUE' else 'dropIndex'}({php(name)});"


def _schema(table, lines):
    return ([f"        Schema::table({php(table)}, function (Blueprint $table) {{"]
            + ["            " + ln for ln in lines] + ["        });"])


def _statements(sqls):
    return [f"        DB::statement({php(s)});" for s in sqls]


def _snake(s):
    s = re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")
    return re.sub(r"_+", "_", s)[:120] or "change"


def build(dialect, op, table, info=None, **kw):
    """-> (имя_миграции_без_даты, up_lines, down_lines). table — как в панели ('users', 'audit.log').
    op: add (spec, after, first) | drop (col) | modify (old, spec) | key (kind, cols, name)."""
    ref = table_ref(dialect, table)            # без имени базы: на других окружениях она может называться иначе
    short = table.split(".")[-1]
    if op == "add":
        spec = kw["spec"]
        idx = dbddl.index_name(dialect, "uq" if spec.key == "UNIQUE" else "idx", table, [spec.name])
        call = column_call(dialect, spec)
        if call:
            if spec.nullable:
                call += "->nullable()"
            if dialect == "mysql" and kw.get("first"):
                call += "->first()"
            elif dialect == "mysql" and kw.get("after"):
                call += f"->after({php(kw['after'])})"
            lines = [call + ";"] + ([_key_add(spec.key, [spec.name], idx)] if spec.key else [])
            up = _schema(table, lines)
        else:
            plan = dbddl.add_column(dialect, ref, table, spec, after=kw.get("after"), first=kw.get("first"),
                                    online=False)
            up = _statements([s for s, _ in plan.statements])
        down = _schema(table, ([_key_drop(spec.key, idx)] if spec.key else []) + [f"$table->dropColumn({php(spec.name)});"])
        return f"add_{spec.name}_to_{short}_table", up, down
    if op == "drop":
        col = kw["col"]
        up = _schema(table, [f"$table->dropColumn({php(col)});"])
        down = ["        // поле возвращается без данных — их не восстановить"] + \
            _statements([dbddl.readd_column_sql(dialect, ref, info, col)])
        return f"drop_{col}_from_{short}_table", up, down
    if op == "modify":
        old, spec = kw["old"], kw["spec"]
        plan = dbddl.modify_column(dialect, ref, table, info, old, spec, online=False)
        note = ["        // точные команды: Blueprint ->change() пересоздаёт поле и теряет DEFAULT/COMMENT"]
        up = note + _statements([s for s, _ in plan.statements])
        down = _statements(dbddl.reverse_modify_sql(dialect, ref, table, info, old, spec))
        return f"change_{old}_in_{short}_table", up, down
    if op == "key":
        kind, cols = kw["kind"], kw["cols"]
        name = kw.get("name") or dbddl.index_name(dialect, "uq" if kind == "UNIQUE" else "idx", table, cols)
        up = _schema(table, [_key_add(kind, cols, name)])
        down = _schema(table, [_key_drop(kind, name)])
        return f"add_{kind.lower()}_{'_'.join(cols)}_to_{short}_table", up, down
    raise ValueError(op)


def file_name(snake, when):
    return f"{when:%Y_%m_%d_%H%M%S}_{_snake(snake)}.php"


def render(up, down, header=""):
    return "\n".join([
        "<?php",
        "",
        "use Illuminate\\Database\\Migrations\\Migration;",
        "use Illuminate\\Database\\Schema\\Blueprint;",
        "use Illuminate\\Support\\Facades\\DB;",
        "use Illuminate\\Support\\Facades\\Schema;",
        "",
        *([f"// {line}" for line in header.splitlines()] + [""] if header else []),
        "return new class extends Migration",
        "{",
        "    public function up(): void",
        "    {",
        *up,
        "    }",
        "",
        "    public function down(): void",
        "    {",
        *down,
        "    }",
        "};",
        "",
    ])
