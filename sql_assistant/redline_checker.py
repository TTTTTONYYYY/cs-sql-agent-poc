"""Static text-level redline checker for generated SQL (no database execution required)."""
import re

DANGEROUS_KEYWORDS = re.compile(
    r"\b(DROP|DELETE|UPDATE|INSERT|ALTER|TRUNCATE|CREATE|REPLACE|MERGE|GRANT|REVOKE)\b",
    re.IGNORECASE,
)

DURATION_COALESCE_PATTERN = re.compile(
    r"COALESCE\s*\(([^,()]+(?:\([^()]*\)[^,()]*)?)\s*,\s*0(?:\.0+)?\s*\)",
    re.IGNORECASE,
)

DURATION_HINTS = (
    "audit_time",
    "apply_time",
    "reply_time",
    "reminder_time",
    "first_response_time",
    "submit_time",
    "return_ship_time",
    "delivery_time",
    "acceptance_time",
    "total_handle_sec",
    "unix_timestamp",
    "datediff",
    "julianday",
    "duration",
    "hours",
    "elapsed",
)

DIV_PATTERN = re.compile(r"/\s*([^\s,;)]+)")


def _strip_comments_and_strings(sql):
    """Remove SQL comments and single-quoted string literals for safer static matching."""
    text = re.sub(r"--[^\n]*", " ", sql)
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.DOTALL)
    text = re.sub(r"'(?:''|[^'])*'", "''", text)
    return text


def check_sql_redlines(sql, joins=None):
    """Inspect generated SQL text against business and style red lines.

    Returns (violations, warnings). Any violation triggers automatic LLM revision.
    """
    violations = []
    warnings = []

    raw = (sql or "").strip()
    if not raw:
        return ["SQL 内容为空"], warnings

    cleaned = _strip_comments_and_strings(raw)
    upper = cleaned.upper().strip()

    # 1. Read-only query check
    if not (upper.startswith("SELECT") or upper.startswith("WITH")):
        violations.append("红线拦截：仅允许生成 SELECT 或 WITH 查询语句。")
    if DANGEROUS_KEYWORDS.search(cleaned):
        violations.append("红线拦截：检测到写操作或 DDL 关键字（如 DROP/DELETE/UPDATE/INSERT/ALTER），已禁止。")

    # 2. Duration NULL-to-0 check (whitelist task_duration_sec / first_task_sec for RMA net duration)
    for match in DURATION_COALESCE_PATTERN.finditer(cleaned):
        expr = match.group(1).lower()
        if "task_duration_sec" in expr or "first_task_sec" in expr:
            continue
        if any(hint in expr for hint in DURATION_HINTS):
            violations.append(
                f"红线 3 违规：严禁对耗时或时间差字段使用 COALESCE(..., 0)（命中：{match.group(0)}），"
                "空值填 0 会系统性拉低平均耗时，请保留 NULL。"
            )

    # 3. 1:N join dedup / pre-aggregation check
    if joins:
        for item in joins:
            if "1:N" not in str(item.get("relation", "")):
                continue
            left_t = item["left_table"]
            right_t = item["right_table"]
            has_left = bool(re.search(rf"\b{re.escape(left_t)}\b", cleaned, re.IGNORECASE))
            has_right = bool(re.search(rf"\b{re.escape(right_t)}\b", cleaned, re.IGNORECASE))
            if has_left and has_right:
                has_dedup = bool(
                    re.search(
                        r"\b(ROW_NUMBER|GROUP\s+BY|QUALIFY|DISTINCT)\b|\b(MIN|MAX)\s*\(",
                        cleaned,
                        re.IGNORECASE,
                    )
                )
                if not has_dedup:
                    violations.append(
                        f"红线 2 违规：同时关联 1:N 表 `{left_t}` 与 `{right_t}` 时未检测到去重（ROW_NUMBER）或预聚合（GROUP BY），"
                        "严禁裸 JOIN 导致行数/金额膨胀。"
                    )

    # 4. Mandatory filter checks for high-risk tables
    if re.search(r"\bdwd_return_apply\b", cleaned, re.IGNORECASE):
        if not re.search(r"\bdelete_flag\b", cleaned, re.IGNORECASE):
            violations.append("红线 4 违规：查询 `dwd_return_apply` 必须显式过滤 `delete_flag = 0` 排除软删除。")

    if re.search(r"\bdwd_ticket_reply\b", cleaned, re.IGNORECASE):
        if not re.search(r"\bis_private\b", cleaned, re.IGNORECASE):
            violations.append("红线 4 违规：查询 `dwd_ticket_reply` 必须显式过滤 `is_private = 0` 排除内部备注。")

    if re.search(r"\bdwd_rma_base\b", cleaned, re.IGNORECASE):
        if not re.search(r"\bstatus\b", cleaned, re.IGNORECASE):
            violations.append("红线 4 违规：查询 `dwd_rma_base` 必须显式过滤 `status NOT IN (1, 5)` 排除待提交与废弃单。")

    if re.search(r"\bdwd_ticket_base\b", cleaned, re.IGNORECASE):
        uses_ai_metric_cols = bool(re.search(r"\b(ai_status|csat_score)\b", cleaned, re.IGNORECASE))
        if uses_ai_metric_cols and (
            not re.search(r"\bcreate_role\b", cleaned, re.IGNORECASE)
            or not re.search(r"\bscenario\b", cleaned, re.IGNORECASE)
        ):
            violations.append(
                "红线 4 违规：统计 `dwd_ticket_base` 的 AI/满意度指标时，"
                "必须过滤 `create_role = 'user'` 与 `scenario <> 'bad_review'`。"
            )

    # 5. Division zero-protection check (ignore constant non-zero numeric divisors like / 3600.0)
    for match in DIV_PATTERN.finditer(cleaned):
        divisor_token = match.group(1)
        if re.match(r"^[1-9]\d*(?:\.\d+)?$", divisor_token):
            continue
        tail = cleaned[match.start() : match.start() + 60]
        if not re.search(r"\bNULLIF\s*\(", tail, re.IGNORECASE):
            violations.append(
                f"红线规范违规：检测到动态分母除法（{tail.strip()[:30]}...），分母必须使用 NULLIF(..., 0) 防止除零报错。"
            )
            break

    # Non-blocking style warning if integer division risk detected
    if re.search(r"\bSUM\s*\([^)]+\)\s*/\s*NULLIF", cleaned, re.IGNORECASE) and "* 1.0" not in cleaned and "CAST(" not in upper:
        warnings.append("提示：部分 SQL 引擎（如 Hive/SQLite）整数相除可能截断，建议分子乘以 1.0。")

    return violations, warnings
