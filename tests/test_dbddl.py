"""Построитель DDL: правильный SQL под MySQL и PostgreSQL, ничего не теряем, ничего не подсунуть."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import dbddl as D
from dbddl import ColumnSpec as C, DdlError

def err(fn, *a, why=None, **k):
    try: fn(*a, **k); assert 0, "ожидалась ошибка"
    except DdlError as e:
        if why: assert why in str(e), str(e)

# ---------- типы и имена ----------
assert D.type_sql("mysql", "VARCHAR", "64") == "varchar(64)" and D.type_sql("mysql", "decimal", "10, 2") == "decimal(10,2)"
assert D.type_sql("mysql", "int", "") == "int" and D.type_sql("postgres", "character varying", "255") == "character varying(255)"
err(D.type_sql, "mysql", "varchar", "", why="нужна длина")
err(D.type_sql, "mysql", "text", "10", why="не бывает")
err(D.type_sql, "mysql", "varchar", "64) ; DROP TABLE x; --", why="число")          # в длину ничего не подсунуть
err(D.type_sql, "mysql", "int; DROP TABLE x", "", why="не из списка")                # и в тип тоже
err(D.type_sql, "postgres", "varchar", "10", why="не из списка")                      # у PG своё имя типа
err(D.validate_name, "mysql", "", why="Пустое"); err(D.validate_name, "mysql", " a", why="краям")
err(D.validate_name, "mysql", "a" * 65, why="длинное"); err(D.validate_name, "mysql", "a\nb", why="Недопустимые")
assert D.split_type("int(10) unsigned") == ("int", "10", "unsigned") and D.split_type("character varying(255)") == ("character varying", "255", "")
assert D.split_type("timestamp without time zone") == ("timestamp without time zone", "", "")

# ---------- MySQL: сохранить всё, кроме изменённого ----------
od = "varchar(64) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'NOT NULL x' COMMENT 'имя, NULL можно'"
assert D.rewrite_mysql_def(od, None, True) == \
    "varchar(64) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NULL DEFAULT 'NOT NULL x' COMMENT 'имя, NULL можно'"
assert D.rewrite_mysql_def(od, "varchar(128)", None).startswith("varchar(128) CHARACTER SET utf8mb4")   # тип — только он
assert "COMMENT 'имя, NULL можно'" in D.rewrite_mysql_def(od, "varchar(128)", True)                   # «NULL» в комментарии не тронут
assert D.rewrite_mysql_def("int DEFAULT NULL COMMENT 'x'", None, False) == "int NOT NULL COMMENT 'x'"  # DEFAULT NULL убран
assert D.rewrite_mysql_def("int unsigned NOT NULL AUTO_INCREMENT", "bigint unsigned", None) == "bigint unsigned NOT NULL AUTO_INCREMENT"
assert D.rewrite_mysql_def("datetime NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP", None, True) == \
    "datetime NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"
assert D.rewrite_mysql_def("text", None, False) == "text NOT NULL"
assert D.rewrite_mysql_def("enum('NULL','x') DEFAULT 'x'", None, False) == "enum('NULL','x') NOT NULL DEFAULT 'x'"
ddl = "CREATE TABLE `users` (\n  `id` int unsigned NOT NULL AUTO_INCREMENT,\n  `we``ird` text,\n  `name` " + od + ",\n  PRIMARY KEY (`id`)\n)"
assert D.mysql_column_def(ddl, "name") == od and D.mysql_column_def(ddl, "we`ird") == "text" and D.mysql_column_def(ddl, "nope") is None

info_my = dict(ddl=ddl, pk=["id"],
               columns=[dict(name="id", type="int unsigned", null=False), dict(name="we`ird", type="text", null=True),
                        dict(name="name", type="varchar(64)", null=False)],
               indexes=[dict(name="PRIMARY", columns=["id"], unique=True, primary=True),
                        dict(name="ix_name", columns=["name"], unique=False, primary=False),
                        dict(name="ix_two", columns=["name", "we`ird"], unique=False, primary=False)])
R = "`app`.`users`"

# добавить
p = D.add_column("mysql", R, "users", C("email", "varchar", "255", False, "UNIQUE"), after="name")
assert p.statements == [("ALTER TABLE `app`.`users` ADD COLUMN `email` varchar(255) NOT NULL AFTER `name`, "
                         "ADD UNIQUE INDEX `uq_users_email` (`email`), LOCK=NONE", False)]
assert "FIRST" in D.add_column("mysql", R, "users", C("a", "int"), first=True).statements[0][0]
assert "LOCK=NONE" not in D.add_column("mysql", R, "users", C("a", "int"), online=False).statements[0][0]
err(D.add_column, "mysql", R, "users", C(" a", "int"), why="краям")
err(D.add_column, "mysql", R, "users", C("a", "int", "", True, "FOREIGN"), why="ключа")
p = D.add_column("mysql", R, "users", C("x`y", "int")); assert "`x``y` int NULL" in p.statements[0][0]   # имя экранировано
# изменить: только тип — DEFAULT/COMMENT/COLLATE на месте
p = D.modify_column("mysql", R, "users", info_my, "name", C("name", "varchar", "128", False, "INDEX"))
assert p.statements[0][0] == ("ALTER TABLE `app`.`users` MODIFY COLUMN `name` varchar(128) CHARACTER SET utf8mb4 "
                              "COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'NOT NULL x' COMMENT 'имя, NULL можно', LOCK=NONE")
assert any("Смена типа" in w for w in p.warnings)
# переименовать — CHANGE с полным старым описанием
p = D.modify_column("mysql", R, "users", info_my, "id", C("uid", "int", "", False, "PRIMARY"))
assert p.statements[0][0] == "ALTER TABLE `app`.`users` CHANGE COLUMN `id` `uid` int unsigned NOT NULL AUTO_INCREMENT, LOCK=NONE"
# ключ: снять одиночный индекс; ничего не изменилось — пустой план
p = D.modify_column("mysql", R, "users", info_my, "name", C("name", "varchar", "64", False, ""))
assert p.statements[0][0] == "ALTER TABLE `app`.`users` DROP INDEX `ix_name`, LOCK=NONE" and any("удалён" in w for w in p.warnings)
assert D.modify_column("mysql", R, "users", info_my, "name", C("name", "varchar", "64", False, "INDEX")).statements == []
err(D.modify_column, "mysql", R, "users", info_my, "name", C("name", "varchar", "64", False, "PRIMARY"), why="уже есть первичный")
err(D.modify_column, "mysql", R, "users", info_my, "name", C("id", "varchar", "64", False, "INDEX"), why="уже есть")
err(D.modify_column, "mysql", R, "users", dict(info_my, ddl=""), "name", C("name", "varchar", "99", False, "INDEX"),
    why="SHOW CREATE")                                                     # без точного описания — не трогаем
# удалить
p = D.drop_column("mysql", R, info_my, "name")
assert p.statements == [("ALTER TABLE `app`.`users` DROP COLUMN `name`, LOCK=NONE", False)]
assert any("безвозвратно" in w for w in p.warnings) and any("ix_name" in w and "ix_two" in w for w in p.warnings)
err(D.drop_column, "mysql", R, dict(info_my, columns=info_my["columns"][:1]), "id", why="единственное")
# составной ключ
p = D.add_composite_key("mysql", R, "users", info_my, ["name", "we`ird"], "UNIQUE")
assert p.statements[0][0] == "ALTER TABLE `app`.`users` ADD UNIQUE INDEX `uq_users_name_we``ird` (`name`, `we``ird`), LOCK=NONE"
err(D.add_composite_key, "mysql", R, "users", info_my, ["name"], "INDEX", why="два поля")
err(D.add_composite_key, "mysql", R, "users", info_my, ["name", "name"], "INDEX", why="повторяются")
err(D.add_composite_key, "mysql", R, "users", info_my, ["name", "id"], "PRIMARY", why="первичный")
err(D.add_composite_key, "mysql", R, "users", info_my, ["name", "id"], "INDEX", name="ix_two", why="уже есть")

# ---------- PostgreSQL ----------
info_pg = dict(ddl=None, pk=["id"],
               columns=[dict(name="id", type="bigint", null=False), dict(name="msg", type="text", null=True),
                        dict(name="code", type="character varying(10)", null=True)],
               indexes=[dict(name="log_pkey", columns=["id"], unique=True, primary=True, constraint="log_pkey"),
                        dict(name="log_code_key", columns=["code"], unique=True, primary=False, constraint="log_code_key"),
                        dict(name="ix_msg", columns=["msg"], unique=False, primary=False, constraint=None)])
P = '"audit"."log"'
p = D.add_column("postgres", P, "audit.log", C("Note", "text", "", True, "INDEX"), after="msg")
assert p.statements == [('ALTER TABLE "audit"."log" ADD COLUMN "Note" text', True),
                        ('CREATE INDEX CONCURRENTLY "idx_log_Note" ON "audit"."log" ("Note")', False)]   # не в транзакции
assert any("в конец" in w for w in p.warnings)
p = D.modify_column("postgres", P, "audit.log", info_pg, "code", C("kod", "character varying", "20", False, ""))
assert p.statements == [('ALTER TABLE "audit"."log" ALTER COLUMN "code" TYPE character varying(20), ALTER COLUMN "code" SET NOT NULL', True),
                        ('ALTER TABLE "audit"."log" DROP CONSTRAINT "log_code_key"', True),         # UNIQUE-ограничение
                        ('ALTER TABLE "audit"."log" RENAME COLUMN "code" TO "kod"', True)]           # переименование — последним
p = D.modify_column("postgres", P, "audit.log", info_pg, "msg", C("msg", "text", "", True, ""))
assert p.statements == [('DROP INDEX CONCURRENTLY "audit"."ix_msg"', False)]                        # обычный индекс — по схеме
p = D.drop_column("postgres", P, info_pg, "msg"); assert p.statements == [('ALTER TABLE "audit"."log" DROP COLUMN "msg"', True)]
p = D.add_composite_key("postgres", P, "audit.log", info_pg, ["msg", "code"], "INDEX")
assert p.statements == [('CREATE INDEX CONCURRENTLY "idx_log_msg_code" ON "audit"."log" ("msg", "code")', False)]
assert D.Plan([("A", True), ("B", False)]).sql == "A;\nB;"
print("dbddl ok")
