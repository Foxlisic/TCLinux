"""Миграции Laravel: точный Blueprint где можно, точные команды где нет; обратные операции; PHP-экранирование."""
import datetime, os, shutil, subprocess, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import dbddl, laravel as L
from dbddl import ColumnSpec as C

assert L.php("it's \\ ok") == "'it\\'s \\\\ ok'"
assert L.column_call("mysql", C("email", "varchar", "255")) == "$table->string('email', 255)"
assert L.column_call("mysql", C("p", "decimal", "10,2")) == "$table->decimal('p', 10, 2)"
assert L.column_call("mysql", C("n", "int", "11")) == "$table->integer('n')"           # ширина отображения не важна
assert L.column_call("mysql", C("d", "decimal", "")) is None                              # умолчания разные — не угадываем
assert L.column_call("mysql", C("b", "bit", "1")) is None and L.column_call("mysql", C("v", "varbinary", "16")) is None
assert L.column_call("postgres", C("t", "timestamp with time zone")) == "$table->timestampTz('t')"
assert L.column_call("postgres", C("s", "character varying", "")) is None

ddl = ("CREATE TABLE `users` (\n  `id` int unsigned NOT NULL AUTO_INCREMENT,\n"
       "  `name` varchar(64) NOT NULL DEFAULT 'it''s' COMMENT 'имя',\n  `bio` text,\n  PRIMARY KEY (`id`),\n  KEY `ix_name` (`name`)\n)")
info = dict(ddl=ddl, pk=["id"],
            columns=[dict(name="id", type="int unsigned", null=False), dict(name="name", type="varchar(64)", null=False),
                     dict(name="bio", type="text", null=True)],
            indexes=[dict(name="PRIMARY", columns=["id"], unique=True, primary=True),
                     dict(name="ix_name", columns=["name"], unique=False, primary=False)])

name, up, down = L.build("mysql", "add", "users", spec=C("email", "varchar", "255", True, "UNIQUE"), after="name")
assert name == "add_email_to_users_table"
assert "            $table->string('email', 255)->nullable()->after('name');" in up
assert "            $table->unique('email', 'uq_users_email');" in up
assert down[1:3] == ["            $table->dropUnique('uq_users_email');", "            $table->dropColumn('email');"]
# тип без точного Blueprint — точная команда, БЕЗ имени базы (на другом окружении база может зваться иначе)
_, up, _ = L.build("mysql", "add", "users", spec=C("flag", "bit", "1", False))
assert up == ["        DB::statement('ALTER TABLE `users` ADD COLUMN `flag` bit(1) NOT NULL');"]
# удаление: down возвращает поле по старому описанию, на старое место, с экранированием кавычек
_, up, down = L.build("mysql", "drop", "users", info=info, col="name")
assert up[1] == "            $table->dropColumn('name');"
assert down[-1] == ("        DB::statement('ALTER TABLE `users` ADD COLUMN `name` varchar(64) NOT NULL "
                    "DEFAULT \\'it\\'\\'s\\' COMMENT \\'имя\\' AFTER `id`');")
# правка: up и down — точные команды; down возвращает и тип, и имя, и индекс
_, up, down = L.build("mysql", "modify", "users", info=info, old="name", spec=C("title", "varchar", "128", True, ""))
assert "CHANGE COLUMN `name` `title` varchar(128) NULL DEFAULT \\'it\\'\\'s\\' COMMENT \\'имя\\', DROP INDEX `ix_name`" in up[-1]
assert "LOCK=NONE" not in up[-1]                                                      # в файле миграции — без LOCK
assert down == ["        DB::statement('ALTER TABLE `users` CHANGE COLUMN `title` `name` varchar(64) NOT NULL "
                "DEFAULT \\'it\\'\\'s\\' COMMENT \\'имя\\', ADD INDEX `ix_name` (`name`)');"]
# составной ключ
n, up, down = L.build("mysql", "key", "users", kind="UNIQUE", cols=["name", "bio"])
assert up[1].strip() == "$table->unique(['name', 'bio'], 'uq_users_name_bio');" and down[1].strip() == "$table->dropUnique('uq_users_name_bio');"
assert n == "add_unique_name_bio_to_users_table"
n, up, down = L.build("postgres", "key", "audit.log", kind="PRIMARY", cols=["a", "b"])
assert up[0] == "        Schema::table('audit.log', function (Blueprint $table) {" and down[1].strip() == "$table->dropPrimary();"

# PostgreSQL: обратные команды правки
pinfo = dict(ddl=None, pk=["id"], columns=[dict(name="id", type="bigint", null=False),
                                           dict(name="code", type="character varying(10)", null=True)],
             indexes=[dict(name="log_code_key", columns=["code"], unique=True, primary=False, constraint="log_code_key")])
rev = dbddl.reverse_modify_sql("postgres", '"audit"."log"', "audit.log", pinfo, "code",
                               C("kod", "character varying", "20", False, ""))
assert rev == ['ALTER TABLE "audit"."log" RENAME COLUMN "kod" TO "code"',
               'ALTER TABLE "audit"."log" ALTER COLUMN "code" TYPE character varying(10), ALTER COLUMN "code" DROP NOT NULL',
               'ALTER TABLE "audit"."log" ADD CONSTRAINT "log_code_key" UNIQUE ("code")']
assert dbddl.readd_column_sql("postgres", '"t"', pinfo, "code") == 'ALTER TABLE "t" ADD COLUMN "code" character varying(10)'

# имя файла и сам файл
assert L.file_name("add Email to users!", datetime.datetime(2026, 12, 8, 7, 54, 3)) == "2026_12_08_075403_add_email_to_users.php"
src = L.render(*L.build("mysql", "add", "users", spec=C("email", "varchar", "255"))[1:], header="TCLinux: тест\nвторая строка")
assert src.startswith("<?php\n") and "return new class extends Migration" in src and "// второй строка" not in src
assert "// TCLinux: тест\n// вторая строка" in src and src.rstrip().endswith("};")
php_bin = shutil.which("php")
if php_bin:                                                                              # если есть PHP — проверим синтаксис
    variants = [L.build("mysql", "add", "users", spec=C("email", "varchar", "255", True, "UNIQUE"), after="name"),
                L.build("mysql", "add", "users", spec=C("flag", "bit", "1", False)),
                L.build("mysql", "drop", "users", info=info, col="name"),
                L.build("mysql", "modify", "users", info=info, old="name", spec=C("title", "varchar", "128", True, "")),
                L.build("mysql", "key", "users", kind="UNIQUE", cols=["name", "bio"]),
                L.build("postgres", "modify", "audit.log", info=pinfo, old="code", spec=C("kod", "character varying", "20", False, "")),
                L.build("mysql", "add", "we'ird\\t", spec=C("it's", "int"))]
    for _n, up, down in variants:
        with tempfile.NamedTemporaryFile("w", suffix=".php", delete=False) as f:
            f.write(L.render(up, down, header="TCLinux: проверка ' кавычек */ и комментариев"))
        r = subprocess.run([php_bin, "-l", f.name], capture_output=True, text=True); os.unlink(f.name)
        assert r.returncode == 0, r.stdout + r.stderr
    print(f"php -l ok: {len(variants)} миграций")
print("laravel ok")
