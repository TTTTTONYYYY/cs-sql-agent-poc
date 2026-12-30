"""Lightweight read-only guard for SQL drafts."""
import re

from .sql_scan import match_paren

_TOKEN = re.compile(
    r"(?P<line>--[^\r\n]*)|(?P<block>/\*.*?\*/)|"
    r"(?P<quoted>'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|\x60(?:\x60\x60|[^\x60])*\x60)|"
    r"(?P<unknown>['\"\x60\\\x00#]|/\*|\*/)",
    re.DOTALL,
)
_RISK = re.compile(
    r"\b(?:INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE|MERGE|REPLACE|"
    r"GRANT|REVOKE|CALL|EXEC|EXECUTE|LOAD|INTO|OUTFILE|DUMPFILE|EXPORT|"
    r"IMPORT|COPY|ATTACH|DETACH|PRAGMA|VACUUM|TRANSFORM|SCRIPT|SET|"
    r"ADD|MSCK|REPAIR|DFS|LOCK|UNLOCK|LOAD_EXTENSION|WRITEFILE)\b",
    re.IGNORECASE,
)
_CTE = re.compile(r"\s*\w+\s+AS\s*\(", re.IGNORECASE)


def _mask(token):
    if token.lastgroup == "unknown":
        raise ValueError("引号、注释或转义无法识别")
    if token.lastgroup == "quoted":
        if "\\" in token.group():
            raise ValueError("无法判断转义边界")
        return " literal "
    if token.lastgroup == "block" and ("/*" in token.group()[2:] or token.group().startswith(("/*!", "/*+"))):
        raise ValueError("无法判断嵌套或可执行注释")
    return " "


def _main_query(text):
    if not re.match(r"WITH\b", text, re.I):
        return text
    rest = text[4:]
    while True:
        cte = _CTE.match(rest)
        if not cte:
            raise ValueError("无法识别 WITH 子句")
        end = match_paren(rest, cte.end() - 1)
        if not re.match(r"\s*SELECT\b", rest[cte.end():end], re.I):
            raise ValueError("无法确认子查询为 SELECT")
        rest = rest[end + 1:].lstrip()
        if not rest.startswith(","):
            return rest
        rest = rest[1:]


def check_sql_redlines(sql):
    """Return (pass/risk/unknown, reason) without exposing a blocked draft."""
    if not isinstance(sql, str):
        return "unknown", "SQL 格式异常"
    try:
        text = _TOKEN.sub(_mask, sql).strip().removesuffix(";").strip()
        if ";" in text:
            return "risk", "检测到多条语句"
        hit = _RISK.search(text)
        if hit:
            return "risk", f"检测到高风险关键字 {hit.group().upper()}"
        if not re.match(r"SELECT\b\s*\S", _main_query(text), re.I):
            return "unknown", "无法确认主查询为 SELECT"
        depth = 0
        for char in text:
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth < 0:
                    return "unknown", "括号不匹配"
        if depth:
            return "unknown", "括号不匹配"
        return "pass", ""
    except ValueError as exc:
        return "unknown", str(exc)
