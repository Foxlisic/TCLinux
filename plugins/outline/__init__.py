"""Структура кода в просмотре F3: классы, методы, функции… деревом справа (F8 — показать/спрятать).

Цепочка разборщиков — первый, кто справился:
  Python — ast (стандартная библиотека, точно), файл с ошибкой — дальше по цепочке;
  universal-ctags — если установлен (точно, 100+ языков);
  токены Pygments — всегда есть (приблизительно: ключевые слова + скобки / begin…end).
Ассемблер (NASM, GNU as) — ctags или свой разбор по строкам, дерево — в asm.py.
Всё — чистые функции (path, text) -> дерево: их зовут в фоновом потоке (API 7).
"""
import os

from . import asm, ctags, pyast, scan

PY = [".py", ".pyw", ".pyi"]
PHP = [".php", ".phtml", ".php5", ".php7", ".php8", ".inc"]
JS = [".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".cts", ".tsx"]
C = [".c", ".h", ".cc", ".cpp", ".cxx", ".c++", ".hh", ".hpp", ".hxx", ".h++", ".ino", ".cu", ".cuh"]
VERILOG = [".v", ".vh", ".sv", ".svh"]
ASM = [".asm", ".nasm", ".s", ".S"]              # .inc — смотрим внутрь: <?php — PHP, иначе NASM


def symbols(path, text):
    ext = os.path.splitext(path)[1].lower()
    if ext in (".asm", ".nasm", ".s") or (ext == ".inc" and not asm.is_php(text)):
        gas = ext == ".s"
        tags = ctags.run(path, "Asm")
        flat, funcs = asm.scan(text, gas)        # .type f, @function / PROC — знает только свой разбор
        if tags:
            flat = asm.from_ctags(tags) or flat
        return asm.tree(flat, funcs)
    if ext in PY:
        tree = pyast.parse(text)
        if tree is not None:
            return tree
    tree = ctags.parse(path, text)
    if tree is not None:
        return tree
    return scan.parse(path, text)


def register(api):
    api.viewer_outline(symbols, PY + PHP + JS + C + VERILOG + ASM)
