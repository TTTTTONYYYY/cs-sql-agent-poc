"""Plain-text rendering shared by the CLI simulator and Feishu cards."""


def render_ok(result):
    lines = [
        f"口径说明：{result.get('rule_summary', '')}",
        "",
        "SQL：",
        result.get("sql", "").rstrip(),
    ]
    checklist = result.get("review_checklist") or []
    if checklist:
        lines.append("")
        lines.append("复核清单：")
        for index, item in enumerate(checklist, 1):
            lines.append(f"{index}. {item}")
    alerts = result.get("redline_alerts") or []
    if alerts:
        lines.append("")
        lines.append("红线提示（请对照下面摘出的 SQL 复核，不会自动改写）：")
        for alert in alerts:
            lines.append(f"- {alert}")
    metrics = result.get("metrics") or []
    if metrics:
        lines.append("")
        lines.append("本次指标口径：")
        for metric in metrics:
            updated = metric.get("updated_at") or "元数据未标注更新时间"
            source = "指标配置" if metric.get("updated_at_source") == "metric" else "依赖表"
            if not metric.get("updated_at"):
                source = "无"
            lines.append(f"- {metric.get('name', '')}（{metric.get('id', '')}）最近更新：{updated}（{source}）")
            lines.append(f"  时间轴：{metric.get('date_axis', '')}")
            lines.append(f"  公式：{metric.get('formula', '')}")
            if metric.get("pitfall_note"):
                lines.append(f"  避坑：{metric['pitfall_note']}")
    lines.append("")
    lines.append("请分析师复核后再复制到数仓执行。")
    return "\n".join(lines)


def render_clarify(question, options):
    lines = [question.strip(), "", "可以直接点选，也可以打字回复。"]
    if options:
        lines.append("可选项：")
        lines.extend(f"- {option}" for option in options)
    return "\n".join(lines)
