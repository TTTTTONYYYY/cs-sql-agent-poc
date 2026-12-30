"""Small SQL scanners shared by the redline checker and the dialect translator."""
import re

KEYWORDS = {
    "SELECT", "FROM", "WHERE", "GROUP", "BY", "ORDER", "HAVING", "LIMIT", "OFFSET",
    "AS", "AND", "OR", "NOT", "IN", "IS", "NULL", "TRUE", "FALSE", "CASE", "WHEN",
    "THEN", "ELSE", "END", "JOIN", "LEFT", "RIGHT", "FULL", "INNER", "OUTER", "CROSS",
    "ON", "USING", "WITH", "DISTINCT", "UNION", "ALL", "EXISTS", "BETWEEN", "LIKE",
    "RLIKE", "ASC", "DESC", "OVER", "PARTITION", "ROWS", "RANGE", "UNBOUNDED",
    "PRECEDING", "FOLLOWING", "CURRENT", "ROW", "ONLY", "INSERT", "UPDATE", "DELETE",
    "DROP", "CREATE", "ALTER", "TABLE", "INTO", "VALUES", "SET", "INDEX", "VIEW",
    "IF", "CAST", "COALESCE", "NULLIF", "COUNT", "SUM", "AVG", "MIN", "MAX",
    "ROW_NUMBER", "RANK", "DENSE_RANK", "UNIX_TIMESTAMP", "DATE", "INTERVAL", "DAY",
    "HOUR", "MONTH", "YEAR", "QUALIFY", "LATERAL", "FILTER", "WITHIN", "IGNORE",
    "RESPECT", "NULLS", "TEXT", "STRING", "INT", "INTEGER", "DOUBLE", "FLOAT",
    "DECIMAL", "TIMESTAMP", "BOOLEAN", "JOIN", "NATURAL", "WINDOW", "EXCEPT",
    "INTERSECT", "RECURSIVE",
}


def strip_comments(sql):
    """Remove line and block comments. String literals are preserved."""
    text = re.sub(r"/\*.*?\*/", " ", sql or "", flags=re.DOTALL)
    return re.sub(r"--[^\n]*", " ", text)


def mask_strings(sql):
    """Replace single-quoted literals so words inside them are not identifiers."""
    return re.sub(r"'(?:''|[^'])*'", "''", sql or "")


def match_paren(text, open_index):
    """Return the index of the closing parenthesis matching text[open_index]."""
    if open_index >= len(text) or text[open_index] != "(":
        raise ValueError("expected '('")
    depth = 0
    in_string = False
    i = open_index
    while i < len(text):
        ch = text[i]
        if in_string:
            if ch == "'":
                if i + 1 < len(text) and text[i + 1] == "'":
                    i += 2
                    continue
                in_string = False
            i += 1
            continue
        if ch == "'":
            in_string = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise ValueError("unbalanced parenthesis")


def split_top_level(text, separator):
    """Split on a comma or a keyword separator that is outside quotes and parentheses."""
    parts = []
    buf = []
    depth = 0
    in_string = False
    sep = separator.upper()
    i = 0
    while i < len(text):
        ch = text[i]
        if in_string:
            buf.append(ch)
            if ch == "'":
                if i + 1 < len(text) and text[i + 1] == "'":
                    buf.append("'")
                    i += 2
                    continue
                in_string = False
            i += 1
            continue
        if ch == "'":
            in_string = True
            buf.append(ch)
            i += 1
            continue
        if ch == "(":
            depth += 1
            buf.append(ch)
            i += 1
            continue
        if ch == ")":
            depth = max(0, depth - 1)
            buf.append(ch)
            i += 1
            continue
        if depth == 0 and _separator_at(text, i, sep):
            parts.append("".join(buf))
            buf = []
            i += len(separator)
            continue
        buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return parts


def _separator_at(text, index, sep_upper):
    if text[index : index + len(sep_upper)].upper() != sep_upper:
        return False
    if sep_upper.isalpha():
        before = text[index - 1] if index > 0 else " "
        after_at = index + len(sep_upper)
        after = text[after_at] if after_at < len(text) else " "
        if before.isalnum() or before == "_" or after.isalnum() or after == "_":
            return False
    return True


def _select_list(body):
    match = re.search(r"\bSELECT\b", body, flags=re.IGNORECASE)
    if not match:
        return ""
    i = match.end()
    depth = 0
    in_string = False
    j = i
    upper = body.upper()
    while j < len(body):
        ch = body[j]
        if in_string:
            if ch == "'":
                if j + 1 < len(body) and body[j + 1] == "'":
                    j += 2
                    continue
                in_string = False
            j += 1
            continue
        if ch == "'":
            in_string = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif depth == 0 and upper.startswith("FROM", j) and _separator_at(body, j, "FROM"):
            break
        j += 1
    return body[i:j]


def select_outputs(body):
    """Column names produced by the first SELECT list of a CTE or subquery."""
    outputs = set()
    for part in split_top_level(_select_list(body), ","):
        alias = re.search(r"\bAS\s+([A-Za-z_][\w]*)\s*$", part.strip(), flags=re.IGNORECASE)
        if alias:
            outputs.add(alias.group(1).lower())
            continue
        idents = [
            item for item in re.findall(r"[A-Za-z_][\w]*", part)
            if item.upper() not in KEYWORDS
        ]
        if idents:
            outputs.add(idents[-1].lower())
    return outputs


def parse_ctes(sql):
    """Map CTE name to the set of output column names."""
    ctes = {}
    for match in re.finditer(r"\b([A-Za-z_][\w]*)\s+AS\s*\(", sql, flags=re.IGNORECASE):
        name = match.group(1)
        if name.upper() in KEYWORDS:
            continue
        open_at = match.end() - 1
        try:
            close_at = match_paren(sql, open_at)
        except ValueError:
            continue
        ctes[name.lower()] = select_outputs(sql[open_at + 1 : close_at])
    return ctes


def referenced_sources(sql):
    """Return (base_tables, alias_map) from FROM and JOIN clauses.

    alias_map values are ('table', name) or ('cte', name).
    """
    ctes = parse_ctes(sql)
    alias_map = {}
    base_tables = []
    # A bare FROM source must not consume the following JOIN as its alias.
    pattern = re.compile(
        r"\b(?:FROM|JOIN)\s+([A-Za-z_][\w]*)(?:\s+(?:AS\s+)?(?!JOIN\b)([A-Za-z_][\w]*))?",
        flags=re.IGNORECASE,
    )
    for match in pattern.finditer(sql):
        name = match.group(1)
        alias = match.group(2)
        if alias and alias.upper() in KEYWORDS:
            alias = None
        key = name.lower()
        if key in ctes:
            kind = "cte"
        else:
            kind = "table"
            base_tables.append(name)
        alias_map[key] = (kind, key)
        if alias:
            alias_map[alias.lower()] = (kind, key)
    return base_tables, alias_map, ctes
