"""Read-only metadata inspection and static SQL redline tools for Function Calling."""
import json

from .loader import _format_joins, _format_metrics, _format_tables
from .redline_checker import check_sql_redlines as run_redline_check
from .retriever import _expand_tokens, _metric_text, _score_overlap, _table_text, _tokenize

AGENT_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "search_catalog",
            "description": (
                "按关键词检索数仓元数据的表目录与指标概览（只返回表名、业务域、表含义和粒度，不返回字段细节）。"
                "用于不确定该查哪张表、有哪些相关表或指标时。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "keyword": {
                        "type": "string",
                        "description": "中文或英文检索关键词（如 '退货 审核'、'工单 好评率'、'维修 备件'）。留空则返回全量精简目录。",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "最多返回的表或指标条数，默认 8。",
                    },
                },
                "required": ["keyword"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_table_details",
            "description": (
                "展开指定一张或多张表的完整元数据：字段清单、类型、枚举值、必加过滤条件、分区规则、注意事项，"
                "以及这些表涉及的关联血缘与 1:N 去重 SQL 规范（joins.yaml）。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "table_names": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "需要查看完整结构的精确表名列表，例如 ['dwd_return_apply', 'dwd_return_order']。",
                    }
                },
                "required": ["table_names"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_metric_definition",
            "description": (
                "查询官方业务指标字典（metrics.yaml）的完整口径：公式、统计时间轴（date_axis）、依赖表、必加条件及避坑提示。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "指标名称、指标 ID 或业务关键词（如 '解决率'、'im_solve_rate'、'净闭环时长'）。留空则列出全部指标索引。",
                    }
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "check_sql_redlines",
            "description": (
                "对已编写的 SQL 草稿执行本地静态红线扫描（只读限制、写/DDL 拦截、1:N 假去重、耗时字段填 0、必加过滤遗漏、表/字段幻觉、语法检查）。"
                "生成最终 status='ok' 输出前务必调用本工具自检。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "sql": {
                        "type": "string",
                        "description": "待检查的完整 SQL 语句。",
                    }
                },
                "required": ["sql"],
            },
        },
    },
]


def _compact_directory(bundle):
    tables = bundle.get("tables") or {}
    metrics = bundle.get("metrics") or []
    by_domain = {}
    for name, info in tables.items():
        domain = str(info.get("domain") or "未分类")
        by_domain.setdefault(domain, []).append(f"{name}（{info.get('business_meaning', '')}）")
    lines = [f"### 全量表目录概览（共 {len(tables)} 张表）"]
    for domain, items in by_domain.items():
        lines.append(f"- {domain}：{'；'.join(items)}")
    if metrics:
        metric_summary = "；".join(
            f"{m.get('id', '')}:{m.get('name', '')}" for m in metrics
        )
        lines.append(f"\n### 官方指标索引（共 {len(metrics)} 个）\n- {metric_summary}")
    return "\n".join(lines)


def _search_catalog(args, bundle):
    keyword = str(args.get("keyword") or "").strip()
    try:
        limit = max(1, min(20, int(args.get("limit") or 8)))
    except (TypeError, ValueError):
        limit = 8

    all_tables = bundle.get("tables") or {}
    all_metrics = bundle.get("metrics") or []
    if not keyword:
        return _compact_directory(bundle)

    query_tokens = _expand_tokens(keyword)
    table_hits = []
    for idx, (name, info) in enumerate(all_tables.items()):
        doc_tokens = _tokenize(_table_text(name, info))
        score = _score_overlap(query_tokens, doc_tokens, exact_text=name, query_text=keyword)
        domain = str(info.get("domain") or "")
        if domain and domain.lower() in keyword.lower():
            score += 3.0
        if score > 0:
            table_hits.append((score, -idx, name, info))

    metric_hits = []
    for idx, metric in enumerate(all_metrics):
        doc_tokens = _tokenize(_metric_text(metric))
        score = _score_overlap(
            query_tokens,
            doc_tokens,
            exact_text=str(metric.get("name") or ""),
            query_text=keyword,
        )
        mid = str(metric.get("id") or "").lower()
        if mid and mid in keyword.lower():
            score += 5.0
        if score > 0:
            metric_hits.append((score, -idx, metric))

    table_hits.sort(key=lambda item: (item[0], item[1]), reverse=True)
    metric_hits.sort(key=lambda item: (item[0], item[1]), reverse=True)

    if not table_hits and not metric_hits:
        return (
            f"未检索到与「{keyword}」直接匹配的元数据表或官方指标。"
            "如果用户所需业务对象不在下方全量目录中，请勿编造表或字段，可直接返回 status='unsupported'。\n\n"
            + _compact_directory(bundle)
        )

    sections = []
    if table_hits:
        lines = [f"### 匹配表目录（关键词：{keyword}，展示前 {min(limit, len(table_hits))} 张）"]
        for _score, _neg, name, info in table_hits[:limit]:
            lines.append(
                f"- `{name}`（域：{info.get('domain', '')} | 粒度：{info.get('grain', '')}）："
                f"{info.get('business_meaning', '')}"
            )
        sections.append("\n".join(lines))
    if metric_hits:
        lines = [f"### 匹配官方指标（展示前 {min(limit, len(metric_hits))} 个）"]
        for _score, _neg, metric in metric_hits[:limit]:
            deps = ", ".join(metric.get("dependent_tables") or [])
            lines.append(
                f"- `{metric.get('id', '')}` | **{metric.get('name', '')}**（域：{metric.get('domain', '')} | 依赖表：{deps}）"
            )
        sections.append("\n".join(lines))
    sections.append("提示：调用 `get_table_details` 展开字段与 JOIN 规范；调用 `get_metric_definition` 获取官方公式与时间轴。")
    return "\n\n".join(sections)


def _get_table_details(args, bundle):
    raw_names = args.get("table_names")
    if isinstance(raw_names, str):
        requested = [item.strip() for item in raw_names.split(",") if item.strip()]
    elif isinstance(raw_names, list):
        requested = [str(item).strip() for item in raw_names if str(item).strip()]
    else:
        requested = []

    if not requested:
        return "参数错误：请提供至少一个表名（table_names）。", {"inspected_tables": []}

    all_tables = bundle.get("tables") or {}
    lower_lookup = {name.lower(): name for name in all_tables}
    matched = {}
    missing = []
    for req in requested:
        canonical = req if req in all_tables else lower_lookup.get(req.lower())
        if canonical:
            if canonical not in matched:
                matched[canonical] = all_tables[canonical]
        else:
            missing.append(req)

    if not matched:
        return (
            f"未找到以下表：{', '.join(missing)}。请先用 `search_catalog` 确认真实表名；"
            "若确认元数据结构缺失，请返回 status='unsupported'。",
            {"inspected_tables": []},
        )

    matched_set = set(matched)
    sections = [_format_tables(matched)]

    related_joins = [
        item
        for item in (bundle.get("joins") or [])
        if item.get("left_table") in matched_set or item.get("right_table") in matched_set
    ]
    if related_joins:
        sections.append(_format_joins(related_joins))

    related_metrics = [
        metric
        for metric in (bundle.get("metrics") or [])
        if matched_set & set(metric.get("dependent_tables") or [])
    ]
    if related_metrics:
        hints = [
            f"- `{m.get('id', '')}`：**{m.get('name', '')}**（依赖表：{', '.join(m.get('dependent_tables') or [])}）"
            for m in related_metrics
        ]
        sections.append("## 关联官方指标索引（可用 get_metric_definition 查完整公式）\n" + "\n".join(hints))

    if missing:
        sections.append(f"注意：以下请求的表名在当前元数据中不存在，严禁编造使用：{', '.join(missing)}")

    return "\n\n".join(sections), {"inspected_tables": list(matched.keys())}


def _get_metric_definition(args, bundle):
    query = str(args.get("query") or "").strip()
    all_metrics = bundle.get("metrics") or []
    if not all_metrics:
        return "当前元数据未登记任何官方指标。"

    if not query:
        lines = [f"### 官方指标索引（共 {len(all_metrics)} 个）"]
        for metric in all_metrics:
            deps = ", ".join(metric.get("dependent_tables") or [])
            lines.append(
                f"- `{metric.get('id', '')}` | **{metric.get('name', '')}**（域：{metric.get('domain', '')} | 依赖表：{deps}）"
            )
        return "\n".join(lines)

    q_lower = query.lower()
    query_tokens = _expand_tokens(query)
    scored = []
    for idx, metric in enumerate(all_metrics):
        mid = str(metric.get("id") or "")
        mname = str(metric.get("name") or "")
        doc_tokens = _tokenize(_metric_text(metric))
        score = _score_overlap(query_tokens, doc_tokens, exact_text=mname, query_text=query)
        if mid and mid.lower() == q_lower:
            score += 20.0
        elif mid and mid.lower() in q_lower:
            score += 8.0
        if mname and mname.lower() == q_lower:
            score += 20.0
        if score > 0:
            scored.append((score, -idx, metric))

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    if not scored:
        index_lines = [f"- `{m.get('id', '')}`：{m.get('name', '')}" for m in all_metrics]
        return (
            f"未找到与「{query}」匹配的官方指标。可查全部指标索引：\n"
            + "\n".join(index_lines)
        )

    matched = [item[2] for item in scored[:6]]
    return _format_metrics(matched)


def _check_sql_redlines(args, bundle):
    sql = str(args.get("sql") or "")
    violations, warnings = run_redline_check(
        sql,
        joins=bundle.get("joins") or [],
        tables=bundle.get("tables") or {},
    )
    payload = {
        "passed": len(violations) == 0,
        "violations": violations,
        "warnings": warnings,
    }
    return json.dumps(payload, ensure_ascii=False)


def execute_tool(name, raw_arguments, bundle):
    """Execute one read-only SQL assistant tool and return (result_text, meta)."""
    if isinstance(raw_arguments, dict):
        args = raw_arguments
    else:
        text = str(raw_arguments or "").strip() or "{}"
        try:
            args = json.loads(text)
        except json.JSONDecodeError as exc:
            return f"工具参数 JSON 解析失败（{exc}）。请严格传入合法 JSON 对象。", {}
        if not isinstance(args, dict):
            return "工具参数必须是 JSON 对象。", {}

    if name == "search_catalog":
        return _search_catalog(args, bundle), {}
    if name == "get_table_details":
        return _get_table_details(args, bundle)
    if name == "get_metric_definition":
        return _get_metric_definition(args, bundle), {}
    if name == "check_sql_redlines":
        return _check_sql_redlines(args, bundle), {}
    return f"未知工具 `{name}`。可用工具：search_catalog、get_table_details、get_metric_definition、check_sql_redlines。", {}
