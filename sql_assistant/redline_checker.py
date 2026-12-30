"""Static redline scan driven by metadata. Violations are human-review alerts only."""
import re

from .sql_ast import (
    check_sql_syntax,
    find_zero_fill_expressions,
    predicate_holds_equivalent,
)
from .sql_scan import (
    KEYWORDS,
    find_unknown_references,
    mask_strings,
    split_top_level,
    strip_comments,
)

_PREDICATE = re.compile(
    r"""
    ^\s*
    (?:[A-Za-z_][\w]*\.)?
    (?P<col>[A-Za-z_][\w]*)
    \s*
    (?:
        NOT\s+IN\s*\((?P<not_in>[^)]*)\)
      | IN\s*\((?P<in_list>[^)]*)\)
      | IS\s+(?P<is>NOT\s+NULL|NULL)
      | (?P<op>>=|<=|<>|!=|=|>|<)\s*(?P<val>'(?:''|[^'])*'|-?\d+(?:\.\d+)?)
    )
    \s*$
    """,
    re.IGNORECASE | re.VERBOSE,
)

_DIV_PATTERN = re.compile(r"/\s*([^\s,;)]+)")


def check_sql_redlines(sql, joins=None, tables=None):
    """Inspect SQL text against metadata red lines.

    Returns (violations, warnings). Violations are shown to the analyst for
    review. They do not trigger another model call or an automatic rewrite.
    """
    warnings = []
    raw = (sql or "").strip()
    if not raw:
        return ["SQL 内容为空"], warnings

    commented = strip_comments(raw)
    masked = mask_strings(commented)
    upper = masked.upper().strip()
    violations = []

    if not (upper.startswith("SELECT") or upper.startswith("WITH")):
        violations.append("红线拦截：仅允许生成 SELECT 或 WITH 查询语句。")
    if re.search(
        r"\b(DROP|DELETE|UPDATE|INSERT|ALTER|TRUNCATE|CREATE|REPLACE|MERGE|GRANT|REVOKE)\b",
        masked,
        flags=re.IGNORECASE,
    ):
        violations.append("红线拦截：检测到写操作或 DDL 关键字（如 DROP/DELETE/UPDATE/INSERT/ALTER），已禁止。")

    violations.extend(check_sql_syntax(raw))
    violations.extend(_duration_violations(commented, tables or {}))
    violations.extend(_join_violations(commented, joins or []))
    violations.extend(_filter_violations(commented, tables or {}))
    violations.extend(_snapshot_violations(commented, tables or {}))
    violations.extend(_metadata_name_violations(raw, tables or {}))
    violations.extend(_division_violations(masked))

    if (
        re.search(r"\bSUM\s*\([^)]+\)\s*/\s*NULLIF", masked, flags=re.IGNORECASE)
        and "* 1.0" not in masked
        and "CAST(" not in upper
    ):
        warnings.append("提示：部分 SQL 引擎（如 Hive/SQLite）整数相除可能截断，建议分子乘以 1.0。")

    return violations, warnings


def _duration_columns(tables):
    banned = []
    for info in (tables or {}).values():
        for col in info.get("columns") or []:
            if not isinstance(col, dict) or not col.get("name"):
                continue
            if col.get("duration_sensitive") and not col.get("allow_zero_fill"):
                banned.append(str(col["name"]).lower())
    return banned


def _duration_violations(sql, tables):
    banned = _duration_columns(tables)
    if not banned:
        return []
    violations = []
    for func_name, expr in find_zero_fill_expressions(sql):
        lowered = expr.lower()
        hit = next((name for name in banned if re.search(rf"\b{re.escape(name)}\b", lowered)), None)
        if not hit:
            continue
        snippet = " ".join(expr.split())
        violations.append(
            f"红线 3 违规：耗时字段禁止 {func_name}(..., 0)，空值填 0 会拉低平均耗时。"
            f"命中字段 `{hit}`。相关 SQL：{func_name}({snippet[:120]}, 0)"
        )
    return violations


def _join_violations(sql, joins):
    violations = []
    for item in joins or []:
        if "1:N" not in str(item.get("relation", "")):
            continue
        left_t = item.get("left_table") or ""
        right_t = item.get("right_table") or ""
        if not left_t or not right_t:
            continue
        if not _has_word(sql, left_t) or not _has_word(sql, right_t):
            continue
        if _join_is_deduped(sql, item):
            continue
        rule = " ".join(str(item.get("sql_rule") or "").split())
        excerpt = _line_with(sql, right_t) or _line_with(sql, left_t)
        detail = f"规则要求：{rule}" if rule else "需要按关联键做 ROW_NUMBER() 或预聚合。"
        suffix = f"相关 SQL：{excerpt}" if excerpt else ""
        violations.append(
            f"红线 2 违规：`{left_t}` 与 `{right_t}` 是 1:N，未按 joins.yaml 完成去重。"
            "仅出现 DISTINCT、MIN 或 MAX 不能视为已去重。"
            f"{detail} {suffix}".strip()
        )
    return violations


def _join_is_deduped(sql, item):
    rule = str(item.get("sql_rule") or "")
    join_key = str(item.get("join_key") or "").lower()
    partition_cols = _partition_columns(rule)
    keys = set(partition_cols or ([join_key] if join_key else []))
    allow_group = bool(re.search(r"预聚合|GROUP\s+BY", rule, flags=re.IGNORECASE))
    for columns, filtered in _row_number_hits(sql):
        if filtered and keys and (keys & columns or (join_key and join_key in columns)):
            return True
    if allow_group and join_key:
        for grouped in _group_by_sets(sql):
            if grouped and grouped.issubset({join_key}):
                return True
    return False


def _partition_columns(rule):
    columns = []
    for match in re.finditer(
        r"PARTITION\s+BY\s+(.+?)(?:\s+ORDER\s+BY|\))",
        rule,
        flags=re.IGNORECASE | re.DOTALL,
    ):
        idents = [
            item.lower()
            for item in re.findall(r"(?:\w+\.)?([A-Za-z_][\w]*)", match.group(1))
            if item.upper() not in KEYWORDS
        ]
        if idents:
            columns.append(idents[-1])
    return columns


def _row_number_hits(sql):
    hits = []
    pattern = re.compile(
        r"ROW_NUMBER\s*\(\s*\)\s*OVER\s*\((.*?)\)\s*(?:AS\s+([A-Za-z_][\w]*))?",
        flags=re.IGNORECASE | re.DOTALL,
    )
    for match in pattern.finditer(sql):
        inside = match.group(1)
        alias = (match.group(2) or "").lower()
        part = re.search(
            r"PARTITION\s+BY\s+(.+?)(?:\s+ORDER\s+BY|$)",
            inside,
            flags=re.IGNORECASE | re.DOTALL,
        )
        columns = set()
        if part:
            columns = {
                item.lower()
                for item in re.findall(r"(?:\w+\.)?([A-Za-z_][\w]*)", part.group(1))
                if item.upper() not in KEYWORDS
            }
        filtered = False
        if alias and re.search(rf"\b{re.escape(alias)}\s*=\s*1\b", sql, flags=re.IGNORECASE):
            filtered = True
        if re.match(r"\s*=\s*1\b", sql[match.end() : match.end() + 12]):
            filtered = True
        hits.append((columns, filtered))
    return hits


def _group_by_sets(sql):
    sets = []
    pattern = re.compile(
        r"\bGROUP\s+BY\s+(.*?)(?=\bHAVING\b|\bORDER\b|\bLIMIT\b|\bWINDOW\b|\bUNION\b|\)|;|$)",
        flags=re.IGNORECASE | re.DOTALL,
    )
    for match in pattern.finditer(sql):
        columns = {
            item.lower()
            for item in re.findall(r"(?:\w+\.)?([A-Za-z_][\w]*)", match.group(1))
            if item.upper() not in KEYWORDS
        }
        if columns:
            sets.append(columns)
    return sets


def _filter_violations(sql, tables):
    violations = []
    for table_name, info in (tables or {}).items():
        if not _has_word(sql, table_name):
            continue
        for item in info.get("mandatory_filters") or []:
            expression, when_columns = _filter_expression(item)
            if not expression:
                continue
            if when_columns and not any(_has_word(sql, column) for column in when_columns):
                continue
            predicates = _parse_predicates(expression)
            if not predicates:
                continue
            missing = [pred for pred in predicates if not _predicate_holds(sql, pred)]
            if not missing:
                continue
            readable = " AND ".join(_predicate_text(pred) for pred in missing)
            excerpt = _line_with(sql, missing[0]["col"]) or _line_with(sql, table_name)
            suffix = f"相关 SQL：{excerpt}" if excerpt else "相关 SQL 中未找到该条件。"
            violations.append(
                f"红线 4 违规：查询 `{table_name}` 必须满足 `{readable}`，当前条件缺失或条件值不符。{suffix}"
            )
    return violations


def _filter_expression(item):
    if isinstance(item, str):
        return item.split("#", 1)[0].strip(), []
    if not isinstance(item, dict):
        return "", []
    when = item.get("when_any_column") or []
    if isinstance(when, str):
        when = [when]
    return str(item.get("expression") or "").strip(), [str(col) for col in when]


def _parse_predicates(expression):
    predicates = []
    for part in split_top_level(expression, " AND "):
        match = _PREDICATE.match(part.strip())
        if not match:
            return []
        predicates.append(match.groupdict())
    return predicates


def _predicate_holds(sql, pred):
    column = pred["col"]
    if pred.get("not_in") is not None:
        required = _literal_set(pred["not_in"])
        if any(required and required.issubset(found) for found in _not_in_sets(sql, column)):
            return True
        return predicate_holds_equivalent(sql, pred)
    if pred.get("in_list") is not None:
        required = _literal_set(pred["in_list"])
        if any(found and found.issubset(required) for found in _in_sets(sql, column)):
            return True
        if any(_has_comparison(sql, column, "=", value) for value in required):
            return True
        return predicate_holds_equivalent(sql, pred)
    if pred.get("is"):
        kind = re.sub(r"\s+", " ", pred["is"]).upper()
        col = _col_pattern(column)
        if kind == "NOT NULL":
            if re.search(rf"{col}\s+IS\s+NOT\s+NULL", sql, flags=re.IGNORECASE) is not None:
                return True
        elif re.search(rf"{col}\s+IS\s+NULL", sql, flags=re.IGNORECASE) is not None:
            return True
        return predicate_holds_equivalent(sql, pred)
    if _has_comparison(sql, column, pred["op"], _norm_literal(pred["val"])):
        return True
    return predicate_holds_equivalent(sql, pred)


def _predicate_text(pred):
    column = pred["col"]
    if pred.get("not_in") is not None:
        return f"{column} NOT IN ({pred['not_in'].strip()})"
    if pred.get("in_list") is not None:
        return f"{column} IN ({pred['in_list'].strip()})"
    if pred.get("is"):
        return f"{column} IS {re.sub(r'\\s+', ' ', pred['is']).upper()}"
    return f"{column} {pred['op']} {pred['val']}"


def _has_comparison(sql, column, op, value):
    col = _col_pattern(column)
    if op in ("<>", "!="):
        operators = [r"<>", r"!="]
    elif op == ">":
        operators = [r">(?!=)"]
    elif op == "<":
        operators = [r"<(?![=>])"]
    elif op == "=":
        operators = [r"(?<![<>!])=(?!=)"]
    else:
        operators = [re.escape(op)]
    value_re = _value_pattern(value)
    return any(
        re.search(rf"{col}\s*{operator}\s*{value_re}", sql, flags=re.IGNORECASE)
        for operator in operators
    )


def _not_in_sets(sql, column):
    col = _col_pattern(column)
    sets = []
    for match in re.finditer(rf"{col}\s+NOT\s+IN\s*\(([^)]*)\)", sql, flags=re.IGNORECASE):
        sets.append(_literal_set(match.group(1)))
    return sets


def _in_sets(sql, column):
    col = _col_pattern(column)
    sets = []
    for match in re.finditer(rf"{col}\s+IN\s*\(([^)]*)\)", sql, flags=re.IGNORECASE):
        sets.append(_literal_set(match.group(1)))
    return sets


def _literal_set(text):
    values = set()
    for part in split_top_level(text, ","):
        if part.strip():
            values.add(_norm_literal(part))
    return values


def _norm_literal(token):
    text = token.strip()
    if len(text) >= 2 and text[0] == "'" and text[-1] == "'":
        return ("str", text[1:-1].replace("''", "'"))
    try:
        return ("num", float(text))
    except ValueError:
        return ("raw", text.lower())


def _value_pattern(value):
    kind, raw = value
    if kind == "str":
        return "'" + re.escape(raw) + "'"
    if kind == "num" and float(raw).is_integer():
        return rf"{int(raw)}(?:\.0+)?\b"
    return re.escape(str(raw))


def _col_pattern(column):
    return rf"(?:\b\w+\.)?{re.escape(column)}\b"


def _snapshot_violations(sql, tables):
    violations = []
    for table_name, info in (tables or {}).items():
        partition = info.get("partition") or {}
        if partition.get("strategy") != "latest_snapshot":
            continue
        if not _has_word(sql, table_name):
            continue
        column = str(partition.get("column") or "")
        if not column:
            continue
        literal = re.search(
            rf"(?:\b\w+\.)?{re.escape(column)}\s*=\s*'\d{{4}}-\d{{2}}-\d{{2}}'",
            sql,
            flags=re.IGNORECASE,
        )
        predicate = partition.get("predicate") or f"{column} = (SELECT MAX({column}) FROM {table_name})"
        if literal:
            violations.append(
                f"红线 4 违规：`{table_name}` 是快照表，不要把分区写死为日期。"
                f"应使用 `{predicate}`。相关 SQL：{literal.group(0)}"
            )
            continue
        has_max = re.search(
            rf"\bMAX\s*\(\s*(?:\w+\.)?{re.escape(column)}\s*\)",
            sql,
            flags=re.IGNORECASE,
        )
        if not has_max:
            violations.append(
                f"红线 4 违规：查询快照表 `{table_name}` 必须取最新分区 `{predicate}`。"
            )
    return violations


def _metadata_name_violations(sql, tables):
    if not tables:
        return []
    violations = []
    unknown_tables, unknown_columns = find_unknown_references(sql, tables)
    for name in unknown_tables:
        violations.append(f"红线 1 违规：表 `{name}` 不在元数据中，禁止编造表名。相关 SQL：{_line_with(sql, name)}")
    for owner, column, excerpt in unknown_columns:
        where = f"`{owner}.{column}`" if owner else f"`{column}`"
        suffix = f"相关 SQL：{excerpt}" if excerpt else ""
        violations.append(f"红线 1 违规：字段 {where} 不在元数据中，禁止编造字段。{suffix}".strip())
    return violations


def _division_violations(masked_sql):
    for match in _DIV_PATTERN.finditer(masked_sql):
        token = match.group(1)
        if re.match(r"^[1-9]\d*(?:\.\d+)?$", token):
            continue
        tail = masked_sql[match.start() : match.start() + 60]
        if re.search(r"\bNULLIF\s*\(", tail, flags=re.IGNORECASE):
            continue
        return [
            f"红线规范违规：检测到动态分母除法（{tail.strip()[:30]}...），分母必须使用 NULLIF(..., 0) 防止除零报错。"
        ]
    return []


def _has_word(sql, word):
    return re.search(rf"\b{re.escape(word)}\b", sql or "", flags=re.IGNORECASE) is not None


def _line_with(sql, needle):
    if not needle:
        return ""
    for line in (sql or "").splitlines():
        if re.search(rf"\b{re.escape(needle)}\b", line, flags=re.IGNORECASE):
            return line.strip()[:180]
    return ""
