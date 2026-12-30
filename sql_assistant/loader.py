"""Load metadata YAML configs and prompt templates into a pure-text LLM context."""
from collections import Counter
from datetime import date
from pathlib import Path

import yaml

from .dates import previous_month, previous_week
from .retriever import _build_catalog_overview

ROOT = Path(__file__).resolve().parents[1]
METADATA_DIR = ROOT / "metadata"
PROMPTS_DIR = ROOT / "prompts"


def _format_filter_item(item):
    if isinstance(item, str):
        return item.strip()
    if not isinstance(item, dict):
        return str(item)
    expression = str(item.get("expression") or "").strip()
    note = str(item.get("note") or "").strip()
    if expression and note:
        return f"{expression}  # {note}"
    return expression or note


def load_bundle(metadata_dir=None, prompts_dir=None):
    """Load tables, joins, metrics, system prompt from disk."""
    mdir = Path(metadata_dir) if metadata_dir else METADATA_DIR
    pdir = Path(prompts_dir) if prompts_dir else PROMPTS_DIR

    tables = (yaml.safe_load((mdir / "tables.yaml").read_text(encoding="utf-8")) or {}).get("tables", {})
    joins = (yaml.safe_load((mdir / "joins.yaml").read_text(encoding="utf-8")) or {}).get("joins", [])
    metrics = (yaml.safe_load((mdir / "metrics.yaml").read_text(encoding="utf-8")) or {}).get("metrics", [])
    ids = [item["id"].strip().casefold() for item in metrics]
    if "" in ids or len(ids) != len(set(ids)):
        raise ValueError("指标 ID 不能为空或重复。")
    system_prompt = (pdir / "system_prompt.md").read_text(encoding="utf-8").strip()

    return {
        "tables": tables,
        "joins": joins,
        "metrics": metrics,
        "system_prompt": system_prompt,
        }


def _format_tables(tables):
    lines = ["## 元数据表结构（tables.yaml）"]
    for table_name, info in tables.items():
        lines.append(f"\n### {table_name}（业务域：{info.get('domain', '')}）")
        lines.append(f"- 业务含义：{info.get('business_meaning', '')}")
        lines.append(f"- 表粒度：{info.get('grain', '')}")
        lines.append(f"- 数据更新模式：{info.get('refresh_mode', '')}")
        lines.append(f"- 最近更新日期：{info.get('updated_at', '')}")
        lines.append(f"- 是否有重复/一对多：{'是' if info.get('has_duplicates') else '否'}（{info.get('dedup_note', '')}）")
        filters = [_format_filter_item(item) for item in info.get("mandatory_filters") or []]
        filters = [item for item in filters if item]
        if filters:
            lines.append("- 必加过滤条件：" + "；".join(filters))
        partition = info.get("partition") or {}
        if partition:
            lines.append(
                f"- 分区规则：字段 `{partition.get('column', '')}`，策略 `{partition.get('strategy', '')}`。"
                f"{partition.get('note', '')} 推荐写法：`{partition.get('predicate', '')}`"
            )
        if info.get("pitfalls"):
            lines.append("- 注意事项：" + "；".join(info["pitfalls"]))
        lines.append("- 字段清单：")
        for col in info.get("columns", []):
            parts = [f"  - `{col['name']}` ({col.get('type', 'STRING')}): {col.get('meaning', '')}"]
            if col.get("enums"):
                parts.append(f" | 枚举: {col['enums']}")
            if col.get("note"):
                parts.append(f" | 避坑: {col['note']}")
            if col.get("duration_sensitive") and not col.get("allow_zero_fill"):
                parts.append(" | 耗时字段：计算均值时禁止把空值填 0")
            if col.get("allow_zero_fill"):
                parts.append(" | 净时长扣减时允许把空值当作 0")
            lines.append("".join(parts))
    return "\n".join(lines)


def _format_joins(joins):
    lines = ["## 表间关联血缘与去重规范（joins.yaml）"]
    for item in joins:
        lines.append(
            f"\n- **{item['left_table']} ↔ {item['right_table']}** "
            f"(关联键: `{item['join_key']}`, 关系: `{item['relation']}`)\n"
            f"  - 业务含义：{item.get('business_meaning', '')}\n"
            f"  - 强制 SQL 规范：{item.get('sql_rule', '').strip()}"
        )
    return "\n".join(lines)


def _format_metrics(metrics):
    lines = ["## 官方业务指标字典（metrics.yaml）"]
    for item in metrics:
        deps = ", ".join(item.get("dependent_tables", []))
        conds = " AND ".join(item.get("mandatory_conditions", []))
        lines.append(
            f"\n- **{item['name']}**（ID: `{item['id']}` | 所属域: {item.get('domain', '')}）\n"
            f"  - 依赖表: `{deps}` | 统计时间轴: `{item.get('date_axis', '')}`\n"
            f"  - 官方公式: `{item.get('formula', '')}`\n"
            f"  - 必加条件: `{conds}`\n"
            f"  - 避坑提示: {item.get('pitfall_note', '')}"
        )
    return "\n".join(lines)


def build_agent_system_prompt(today=None, bundle=None, max_tool_rounds=6):
    """Assemble the slim system prompt for Function Calling agent mode (metadata fetched on demand)."""
    base_bundle = bundle or load_bundle()
    all_tables = base_bundle.get("tables") or {}
    all_metrics = base_bundle.get("metrics") or []
    ref = today or date.today()
    month_start, month_end = previous_month(ref)
    week_start, week_end = previous_week(ref)

    overview = _build_catalog_overview(all_tables, [])
    metric_names = "、".join(
        f"{m.get('name', '')}({m.get('id', '')})" for m in all_metrics if m.get("id")
    )

    # Keep common filter values visible across turns without injecting full schemas.
    enums = Counter(
        (column["name"], column["enums"])
        for table in all_tables.values() for column in table.get("columns", [])
        if isinstance(column.get("enums"), str) and column["enums"]
    )
    common = [f"{name} ({values})" for (name, values), count in enums.items() if count > 1]

    sections = [
        base_bundle["system_prompt"],
        f"每次用户输入最多 {max_tool_rounds} 轮工具调用。每轮可以同时提出多个请求。",
        (
            "\n---\n\n## 当前业务基准日\n"
            f"- 今日日期为 `{ref.isoformat()}`。相对时间一律使用左闭右开区间。\n"
            f"- 上个月：`{month_start.isoformat()}` ≤ 日期 < `{month_end.isoformat()}`。\n"
            f"- 上周：上一个自然周（周一至周日）`{week_start.isoformat()}` ≤ 日期 < `{week_end.isoformat()}`。\n"
            f"- 本月：`{ref.replace(day=1).isoformat()}` ≤ 日期 < 下月 1 日。"
        ),
        (
            "## 元数据目录概览（按需调用工具查看字段与口径）\n"
            f"- 当前数仓共登记 **{len(all_tables)} 张表**、**{len(all_metrics)} 个官方指标**。"
            "下方为表名和指标索引。详细口径和字段可按需查询。\n"
            + (overview or "- （暂无登记表）")
            + (f"\n- 官方指标索引：{metric_names}" if metric_names else "")
        ),
    ]
    if common:
        sections.append("常见枚举（适用范围以具体表为准）：" + "；".join(common))
    return "\n\n".join(sections)


def inspect_prompt(today=None, *, max_tool_rounds=6):
    return build_agent_system_prompt(today=today, max_tool_rounds=max_tool_rounds)
