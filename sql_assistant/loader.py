"""Load metadata YAML configs and prompt templates into a pure-text LLM context."""
from datetime import date
from pathlib import Path

import yaml

from .dates import previous_month, previous_week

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
    """Load tables, joins, metrics, system prompt, and few-shot examples from disk."""
    mdir = Path(metadata_dir) if metadata_dir else METADATA_DIR
    pdir = Path(prompts_dir) if prompts_dir else PROMPTS_DIR

    tables = (yaml.safe_load((mdir / "tables.yaml").read_text(encoding="utf-8")) or {}).get("tables", {})
    joins = (yaml.safe_load((mdir / "joins.yaml").read_text(encoding="utf-8")) or {}).get("joins", [])
    metrics = (yaml.safe_load((mdir / "metrics.yaml").read_text(encoding="utf-8")) or {}).get("metrics", [])
    system_prompt = (pdir / "system_prompt.md").read_text(encoding="utf-8").strip()
    examples = (yaml.safe_load((pdir / "few_shot_examples.yaml").read_text(encoding="utf-8")) or {}).get("examples", [])

    return {
        "tables": tables,
        "joins": joins,
        "metrics": metrics,
        "system_prompt": system_prompt,
        "examples": examples,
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


def _format_examples(examples):
    lines = ["## 标准 SQL 代码风格范例（Few-Shot）"]
    for idx, ex in enumerate(examples, 1):
        lines.append(
            f"\n### 范例 {idx}：{ex.get('title', '')}\n"
            f"- 提问：{ex.get('question', '')}\n"
            f"- 类型：{ex.get('query_type', '')} | 口径说明：{ex.get('rule_summary', '')}\n"
            f"```sql\n{ex.get('sql', '').strip()}\n```"
        )
    return "\n".join(lines)


def build_system_prompt(today=None, bundle=None):
    """Assemble the complete text-only system prompt (zero warehouse rows included)."""
    current_bundle = bundle or load_bundle()
    ref = today or date.today()
    month_start, month_end = previous_month(ref)
    week_start, week_end = previous_week(ref)
    sections = [
        current_bundle["system_prompt"],
        (
            "\n---\n\n## 当前业务基准日\n"
            f"- 今日日期为 `{ref.isoformat()}`。相对时间一律使用左闭右开区间。\n"
            f"- 上个月：`{month_start.isoformat()}` ≤ 日期 < `{month_end.isoformat()}`。\n"
            f"- 上周：上一个自然周（周一至周日）`{week_start.isoformat()}` ≤ 日期 < `{week_end.isoformat()}`。\n"
            f"- 本月：`{ref.replace(day=1).isoformat()}` ≤ 日期 < 下月 1 日。"
        ),
        _format_tables(current_bundle["tables"]),
        _format_joins(current_bundle["joins"]),
        _format_metrics(current_bundle["metrics"]),
        _format_examples(current_bundle["examples"]),
    ]
    return "\n\n".join(sections)


def inspect_prompt(today=None):
    """Return the exact text context sent to the LLM for transparency inspection."""
    return build_system_prompt(today=today)
