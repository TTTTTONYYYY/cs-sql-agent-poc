"""Execute Hive-style SQL on the fictional SQLite sample and compare result sets."""
import sqlite3
from itertools import combinations

from sql_assistant.dialect import hive_to_sqlite
from sql_assistant.sql_scan import strip_comments


def execute_query(conn, sql):
    """Run one translated SELECT and return (column_names, rows)."""
    statement = hive_to_sqlite(sql)
    head = strip_comments(statement).lstrip().upper()
    if not (head.startswith("SELECT") or head.startswith("WITH")):
        raise sqlite3.Error("样例库只执行 SELECT 或 WITH")
    cursor = conn.execute(statement)
    names = [item[0] for item in cursor.description] if cursor.description else []
    return names, cursor.fetchall()


def compare_queries(conn, generated_sql, gold_sql):
    """Return (matched, detail). Gold SQL errors are raised; generated SQL errors do not."""
    try:
        gold_names, gold_rows = execute_query(conn, gold_sql)
    except Exception as exc:
        raise RuntimeError(f"标准 SQL 无法在样例库执行：{exc}") from exc
    try:
        gen_names, gen_rows = execute_query(conn, generated_sql)
    except Exception as exc:
        return False, f"生成 SQL 执行失败：{exc}"
    if results_match(gold_names, gold_rows, gen_names, gen_rows):
        return True, ""
    return False, _preview(gold_names, gold_rows, gen_names, gen_rows)


def results_match(gold_names, gold_rows, gen_names, gen_rows):
    """Match unordered rows. Extra generated columns are ignored when values still line up."""
    if not gold_rows and not gen_rows:
        return True
    if not gold_rows or not gen_rows:
        return False
    gold_norm = _normalize_rows(gold_rows)
    named = _project_by_name(gold_names, gen_names, gen_rows)
    if named is not None and _normalize_rows(named) == gold_norm:
        return True
    gen_width = len(gen_rows[0])
    gold_width = len(gold_rows[0])
    if gen_width == gold_width and _normalize_rows(gen_rows) == gold_norm:
        return True
    if gen_width < gold_width or gen_width > 8:
        return False
    for indexes in combinations(range(gen_width), gold_width):
        projected = [tuple(row[index] for index in indexes) for row in gen_rows]
        if _normalize_rows(projected) == gold_norm:
            return True
    return False


def _project_by_name(gold_names, gen_names, gen_rows):
    if not gold_names:
        return None
    index = {name.lower(): pos for pos, name in enumerate(gen_names)}
    if any(name.lower() not in index for name in gold_names):
        return None
    chosen = [index[name.lower()] for name in gold_names]
    return [tuple(row[pos] for pos in chosen) for row in gen_rows]


def _normalize_rows(rows):
    return sorted(tuple(_normalize_value(value) for value in row) for row in rows)


def _normalize_value(value):
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        number = float(value)
        if abs(number - round(number)) < 1e-6:
            return int(round(number))
        return round(number, 6)
    if isinstance(value, str):
        return value.strip()
    return value


def _preview(gold_names, gold_rows, gen_names, gen_rows):
    return (
        f"标准结果 {gold_names}: {_normalize_rows(gold_rows)[:8]}\n"
        f"生成结果 {gen_names}: {_normalize_rows(gen_rows)[:8]}"
    )
