"""Translate the small Hive/Spark subset we generate into SQLite for local grading."""
import re

from .sql_scan import match_paren


def hive_to_sqlite(sql):
    """Rewrite Hive functions used by this project so SQLite can execute the SQL.

    UNIX_TIMESTAMP(expr) becomes a numeric epoch second. Differences between two
    timestamps stay the same, which is all the sample-library grader needs.
    """
    text = (sql or "").strip()
    if text.endswith(";"):
        text = text[:-1].strip()
    text = text.replace("`", "")
    previous = None
    while previous != text:
        previous = text
        text = _replace_unix_timestamp(text)
    text = re.sub(
        r"\bCAST\s*\((.*?)\s+AS\s+STRING\s*\)",
        r"CAST(\1 AS TEXT)",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    return text


def _replace_unix_timestamp(sql):
    upper = sql.upper()
    token = "UNIX_TIMESTAMP"
    pieces = []
    cursor = 0
    while True:
        at = upper.find(token, cursor)
        if at < 0:
            pieces.append(sql[cursor:])
            break
        if at > 0 and (sql[at - 1].isalnum() or sql[at - 1] == "_"):
            pieces.append(sql[cursor : at + len(token)])
            cursor = at + len(token)
            continue
        open_at = at + len(token)
        while open_at < len(sql) and sql[open_at].isspace():
            open_at += 1
        if open_at >= len(sql) or sql[open_at] != "(":
            pieces.append(sql[cursor:open_at])
            cursor = open_at
            continue
        close_at = match_paren(sql, open_at)
        inner = sql[open_at + 1 : close_at].strip()
        pieces.append(sql[cursor:at])
        pieces.append(f"CAST(strftime('%s', {inner}) AS INTEGER)")
        cursor = close_at + 1
    return "".join(pieces)
