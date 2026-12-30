"""AST-assisted SQL syntax, zero-fill, and predicate equivalence checks."""
import re

from .sql_scan import mask_strings, match_paren, split_top_level, strip_comments

try:
    import sqlglot
    from sqlglot import exp
except ImportError:  # pragma: no cover - optional dependency fallback
    sqlglot = None
    exp = None

_ZERO_RE = re.compile(r"^\s*0(?:\.0+)?\s*$")
_FLIP_OP = {
    "=": "=",
    "<>": "<>",
    "!=": "!=",
    ">": "<",
    "<": ">",
    ">=": "<=",
    "<=": ">=",
}


def has_sqlglot():
    """Return whether sqlglot is available in the current environment."""
    return sqlglot is not None


def check_sql_syntax(sql):
    """Validate basic SQL lexical balance, single-statement safety, and Hive syntax."""
    raw = (sql or "").strip()
    if not raw:
        return []

    commented = strip_comments(raw)
    if _has_unbalanced_single_quotes(commented):
        return ["红线语法拦截：检测到未闭合的单引号字符串。"]

    masked = mask_strings(commented)
    if _has_unbalanced_parens(masked):
        return ["红线语法拦截：检测到括号未成对闭合。"]

    if _has_multiple_statements(masked):
        return ["红线拦截：检测到多条 SQL 语句（分号后存在多余语句），禁止执行多语句拼接。"]

    if sqlglot is not None:
        try:
            parsed = sqlglot.parse(commented.rstrip().rstrip(";"), read="hive")
        except sqlglot.errors.ParseError as exc:
            detail = str(exc).splitlines()[0][:140]
            return [f"红线语法拦截：SQL 语法解析失败（{detail}）。"]
        if len([stmt for stmt in parsed if stmt is not None]) > 1:
            return ["红线拦截：检测到多条 SQL 语句，仅允许单条查询。"]
    return []


def find_zero_fill_expressions(sql):
    """Return (func_name, inner_expr) for COALESCE/IFNULL/NVL(..., 0) calls."""
    text = strip_comments(sql or "")
    upper = text.upper()
    found = []
    for token in ("COALESCE", "IFNULL", "NVL"):
        cursor = 0
        while True:
            at = upper.find(token, cursor)
            if at < 0:
                break
            if at > 0 and (text[at - 1].isalnum() or text[at - 1] == "_"):
                cursor = at + len(token)
                continue
            open_at = at + len(token)
            while open_at < len(text) and text[open_at].isspace():
                open_at += 1
            if open_at >= len(text) or text[open_at] != "(":
                cursor = open_at
                continue
            try:
                close_at = match_paren(text, open_at)
            except ValueError:
                break
            inner = text[open_at + 1 : close_at]
            args = split_top_level(inner, ",")
            if len(args) >= 2 and _ZERO_RE.match(args[-1] or ""):
                non_zero = ", ".join(part.strip() for part in args[:-1] if part.strip())
                found.append((token, non_zero))
            cursor = close_at + 1
    return found


def predicate_holds_equivalent(sql, pred):
    """Check reversed comparisons and De Morgan equivalents for mandatory filters."""
    commented = strip_comments(sql or "")
    column = pred["col"]
    if pred.get("not_in") is not None:
        required = _literal_set(pred["not_in"])
        if not required:
            return False
        if _ast_not_in_holds(commented, column, required):
            return True
        return _regex_not_in_equivalent(commented, column, required)

    if pred.get("in_list") is not None:
        required = _literal_set(pred["in_list"])
        if not required:
            return False
        if _ast_in_holds(commented, column, required):
            return True
        return any(_has_reversed_comparison(commented, column, "=", val) for val in required)

    if pred.get("is"):
        return _ast_is_holds(commented, column, pred["is"])

    op = pred.get("op")
    val = _norm_literal(pred.get("val") or "")
    if _ast_comparison_holds(commented, column, op, val):
        return True
    return _has_reversed_comparison(commented, column, op, val)


def _has_unbalanced_single_quotes(text):
    in_string = False
    i = 0
    while i < len(text):
        if text[i] == "'":
            if in_string and i + 1 < len(text) and text[i + 1] == "'":
                i += 2
                continue
            in_string = not in_string
        i += 1
    return in_string


def _has_unbalanced_parens(masked_sql):
    depth = 0
    for ch in masked_sql:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                return True
    return depth != 0


def _has_multiple_statements(masked_sql):
    stripped = masked_sql.strip()
    if ";" not in stripped:
        return False
    head, tail = stripped.split(";", 1)
    if not head.strip():
        return True
    return bool(tail.strip())


def _norm_literal(token):
    text = str(token).strip()
    if len(text) >= 2 and text[0] == "'" and text[-1] == "'":
        return ("str", text[1:-1].replace("''", "'"))
    try:
        return ("num", float(text))
    except ValueError:
        return ("raw", text.lower())


def _literal_set(text):
    values = set()
    for part in split_top_level(text, ","):
        if part.strip():
            values.add(_norm_literal(part))
    return values


def _value_pattern(value):
    kind, raw = value
    if kind == "str":
        return "'" + re.escape(raw) + "'"
    if kind == "num" and float(raw).is_integer():
        return rf"{int(raw)}(?:\.0+)?\b"
    return re.escape(str(raw))


def _col_pattern(column):
    return rf"(?:\b\w+\.)?{re.escape(column)}\b"


def _has_reversed_comparison(sql, column, op, value):
    flipped = _FLIP_OP.get(op)
    if not flipped:
        return False
    col = _col_pattern(column)
    val_re = _value_pattern(value)
    if flipped in ("<>", "!="):
        ops = [r"<>", r"!="]
    elif flipped == ">":
        ops = [r">(?!=)"]
    elif flipped == "<":
        ops = [r"<(?![=>])"]
    elif flipped == "=":
        ops = [r"(?<![<>!])=(?!=)"]
    else:
        ops = [re.escape(flipped)]
    return any(re.search(rf"{val_re}\s*{operator}\s*{col}", sql, flags=re.IGNORECASE) for operator in ops)


def _regex_not_in_equivalent(sql, column, required):
    col = _col_pattern(column)
    # Check NOT (col IN (...)) or NOT col IN (...)
    for match in re.finditer(rf"\bNOT\s*\(?\s*{col}\s+IN\s*\(([^)]*)\)\s*\)?", sql, flags=re.IGNORECASE):
        found = _literal_set(match.group(1))
        if required.issubset(found):
            return True

    # Check De Morgan conjunction: col <> v1 AND col != v2 ...
    all_excluded = True
    for value in required:
        val_re = _value_pattern(value)
        forward = re.search(rf"{col}\s*(?:<>|!=)\s*{val_re}", sql, flags=re.IGNORECASE)
        backward = re.search(rf"{val_re}\s*(?:<>|!=)\s*{col}", sql, flags=re.IGNORECASE)
        if not (forward or backward):
            all_excluded = False
            break
    return all_excluded


def _parse_ast(sql):
    if sqlglot is None:
        return None
    try:
        return sqlglot.parse_one(sql.rstrip().rstrip(";"), read="hive")
    except Exception:
        return None


def _expr_col_name(node):
    if isinstance(node, exp.Column):
        return (node.name or "").lower()
    return ""


def _expr_literal(node):
    if isinstance(node, exp.Literal):
        if node.is_string:
            return ("str", str(node.this))
        try:
            return ("num", float(node.this))
        except ValueError:
            return ("raw", str(node.this).lower())
    if isinstance(node, exp.Neg) and isinstance(node.this, exp.Literal):
        try:
            return ("num", -float(node.this.this))
        except ValueError:
            return None
    return None


def _ast_comparison_holds(sql, column, op, value):
    tree = _parse_ast(sql)
    if tree is None:
        return False
    target_col = column.lower()
    cmp_map = {
        exp.EQ: "=",
        exp.NEQ: "<>",
        exp.GT: ">",
        exp.GTE: ">=",
        exp.LT: "<",
        exp.LTE: "<=",
    }
    norm_op = "<>" if op in ("<>", "!=") else op
    for node_type, node_op in cmp_map.items():
        for node in tree.find_all(node_type):
            left_col = _expr_col_name(node.this)
            right_col = _expr_col_name(node.expression)
            left_val = _expr_literal(node.this)
            right_val = _expr_literal(node.expression)
            if left_col == target_col and right_val == value and node_op == norm_op:
                return True
            if right_col == target_col and left_val == value and _FLIP_OP.get(node_op) == norm_op:
                return True
    return False


def _ast_in_holds(sql, column, required):
    tree = _parse_ast(sql)
    if tree is None:
        return False
    target_col = column.lower()
    for node in tree.find_all(exp.In):
        if _is_negated(node):
            continue
        if _expr_col_name(node.this) != target_col:
            continue
        values = {_expr_literal(item) for item in (node.expressions or [])}
        values.discard(None)
        if values and values.issubset(required):
            return True
    return False


def _ast_not_in_holds(sql, column, required):
    tree = _parse_ast(sql)
    if tree is None:
        return False
    target_col = column.lower()
    for node in tree.find_all(exp.In):
        if not _is_negated(node):
            continue
        if _expr_col_name(node.this) != target_col:
            continue
        values = {_expr_literal(item) for item in (node.expressions or [])}
        values.discard(None)
        if required.issubset(values):
            return True
    excluded = set()
    for node in tree.find_all(exp.NEQ):
        left_col = _expr_col_name(node.this)
        right_col = _expr_col_name(node.expression)
        left_val = _expr_literal(node.this)
        right_val = _expr_literal(node.expression)
        if left_col == target_col and right_val is not None:
            excluded.add(right_val)
        elif right_col == target_col and left_val is not None:
            excluded.add(left_val)
    return required.issubset(excluded)


def _ast_is_holds(sql, column, is_kind):
    tree = _parse_ast(sql)
    if tree is None:
        return False
    target_col = column.lower()
    want_not_null = "NOT" in str(is_kind).upper()
    for node in tree.find_all(exp.Is):
        if _expr_col_name(node.this) != target_col:
            continue
        if not isinstance(node.expression, exp.Null):
            continue
        negated = _is_negated(node)
        if negated == want_not_null:
            return True
    return False


def _is_negated(node):
    negated = False
    cur = node.parent
    while cur is not None:
        if isinstance(cur, exp.Not):
            negated = not negated
        cur = cur.parent
    return negated
