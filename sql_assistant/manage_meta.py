"""Business-friendly CLI tool to maintain tables, joins, and metrics YAML configs."""
from datetime import date
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_META_DIR = ROOT / "metadata"


def _load_yaml(path):
    if not path.is_file():
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def _save_yaml(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    rendered = yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=100)
    path.write_text(rendered, encoding="utf-8")


def add_table(
    table_name,
    domain,
    business_meaning,
    grain,
    refresh_mode,
    has_duplicates=False,
    dedup_note="",
    mandatory_filters=None,
    pitfalls=None,
    columns=None,
    meta_dir=None,
):
    """Add or replace a table entry in metadata/tables.yaml."""
    mdir = Path(meta_dir) if meta_dir else DEFAULT_META_DIR
    tpath = mdir / "tables.yaml"
    data = _load_yaml(tpath)
    tables = data.setdefault("tables", {})
    tables[table_name] = {
        "domain": domain,
        "business_meaning": business_meaning,
        "grain": grain,
        "refresh_mode": refresh_mode,
        "updated_at": date.today().isoformat(),
        "has_duplicates": bool(has_duplicates),
        "dedup_note": dedup_note or ("无主键重复" if not has_duplicates else "需先去重"),
        "mandatory_filters": list(mandatory_filters or []),
        "pitfalls": list(pitfalls or []),
        "columns": list(columns or []),
    }
    _save_yaml(tpath, data)
    return tables[table_name]


def upsert_column(table_name, col_name, col_type, meaning, enums="", note="", meta_dir=None):
    """Add a new column or update an existing column in metadata/tables.yaml."""
    mdir = Path(meta_dir) if meta_dir else DEFAULT_META_DIR
    tpath = mdir / "tables.yaml"
    data = _load_yaml(tpath)
    tables = data.get("tables", {})
    if table_name not in tables:
        raise ValueError(f"表 {table_name} 不存在，请先新增数据表。")
    cols = tables[table_name].setdefault("columns", [])
    entry = {"name": col_name, "type": col_type.upper(), "meaning": meaning}
    if enums:
        entry["enums"] = enums
    if note:
        entry["note"] = note

    for idx, existing in enumerate(cols):
        if existing.get("name") == col_name:
            cols[idx] = entry
            break
    else:
        cols.append(entry)

    tables[table_name]["updated_at"] = date.today().isoformat()
    _save_yaml(tpath, data)
    return entry


def add_join(join_id, left_table, right_table, join_key, relation, business_meaning, sql_rule, meta_dir=None):
    """Add or update a join lineage rule in metadata/joins.yaml."""
    mdir = Path(meta_dir) if meta_dir else DEFAULT_META_DIR
    jpath = mdir / "joins.yaml"
    data = _load_yaml(jpath)
    joins = data.setdefault("joins", [])
    entry = {
        "id": join_id,
        "left_table": left_table,
        "right_table": right_table,
        "join_key": join_key,
        "relation": relation,
        "business_meaning": business_meaning,
        "sql_rule": sql_rule,
    }
    for idx, existing in enumerate(joins):
        if existing.get("id") == join_id:
            joins[idx] = entry
            break
    else:
        joins.append(entry)
    _save_yaml(jpath, data)
    return entry


def upsert_metric(
    metric_id,
    name,
    domain,
    dependent_tables,
    date_axis,
    formula,
    mandatory_conditions=None,
    pitfall_note="",
    meta_dir=None,
):
    """Add or update a metric definition in metadata/metrics.yaml."""
    mdir = Path(meta_dir) if meta_dir else DEFAULT_META_DIR
    mpath = mdir / "metrics.yaml"
    data = _load_yaml(mpath)
    metrics = data.setdefault("metrics", [])
    metric_id = metric_id.strip()
    if not metric_id:
        raise ValueError("指标 ID 不能为空。")
    matches = [item for item in metrics if item["id"].strip().casefold() == metric_id.casefold()]
    if len(matches) > 1:
        raise ValueError("指标 ID 重复，请先整理指标文件。")
    if matches:
        metric_id = matches[0]["id"]
    entry = {
        "id": metric_id,
        "name": name,
        "domain": domain,
        "dependent_tables": list(dependent_tables),
        "date_axis": date_axis,
        "formula": formula,
        "mandatory_conditions": list(mandatory_conditions or []),
        "pitfall_note": pitfall_note,
    }
    for idx, existing in enumerate(metrics):
        if existing.get("id") == metric_id:
            metrics[idx] = entry
            break
    else:
        metrics.append(entry)
    _save_yaml(mpath, data)
    return entry


def _list_summary(meta_dir=None):
    mdir = Path(meta_dir) if meta_dir else DEFAULT_META_DIR
    tables = _load_yaml(mdir / "tables.yaml").get("tables", {})
    joins = _load_yaml(mdir / "joins.yaml").get("joins", [])
    metrics = _load_yaml(mdir / "metrics.yaml").get("metrics", [])
    print(f"\n当前共配置 {len(tables)} 张表、{len(joins)} 组关联、{len(metrics)} 个指标：")
    print("- 数据表：" + ", ".join(tables.keys()))
    print("- 表关联：" + ", ".join(f"{j['left_table']}↔{j['right_table']}({j['relation']})" for j in joins))
    print("- 业务指标：" + "、".join(m["name"] for m in metrics))


def interactive_cli():
    """Interactive menu for business analysts to maintain metadata without editing raw YAML."""
    print("=== 客服与售后数仓元数据维护工具 ===")
    while True:
        print("\n请选择操作：")
        print("  [1] 查看现有表 / 关联 / 指标")
        print("  [2] 添加新数据表")
        print("  [3] 为已有表新增或修改字段")
        print("  [4] 添加表间关联关系（血缘与去重规则）")
        print("  [5] 新增或修改官方指标口径")
        print("  [0] 退出")
        choice = input("请输入选项编号 > ").strip()

        try:
            if choice == "0":
                break
            if choice == "1":
                _list_summary()
            elif choice == "2":
                name = input("新表英文名（如 dwd_logistics_track）：").strip()
                domain = input("所属业务域（如 售后物流）：").strip()
                meaning = input("表的业务含义：").strip()
                grain = input("表粒度（一行代表什么）：").strip()
                refresh = input("更新模式（如 T-1 增量表 / T-1 快照表 / 全量表）：").strip()
                dup = input("是否存在一对多或重复记录？(y/n)：").strip().lower() == "y"
                dedup_note = input("去重/空值注意事项：").strip()
                filters = [s.strip() for s in input("必加过滤条件（写 SQL 条件，如 delete_flag = 0；多个用 ; 隔开，可空）：").split(";") if s.strip()]
                add_table(name, domain, meaning, grain, refresh, dup, dedup_note, filters)
                print(f"已添加表 {name}，请继续用 [3] 为它补充字段说明。")
            elif choice == "3":
                tname = input("表名：").strip()
                cname = input("字段英文名：").strip()
                ctype = input("字段类型（STRING/INT/DECIMAL/TIMESTAMP）：").strip()
                cmeaning = input("字段中文业务含义：").strip()
                cenums = input("枚举值说明（如 1=成功,0=失败，可空）：").strip()
                cnote = input("字段避坑提醒（可空）：").strip()
                upsert_column(tname, cname, ctype, cmeaning, cenums, cnote)
                print(f"已更新 {tname}.{cname}。")
            elif choice == "4":
                jid = input("关联规则 ID（英文标识）：").strip()
                lt = input("左表名：").strip()
                rt = input("右表名：").strip()
                key = input("关联键（如 apply_id）：").strip()
                rel = input("基数关系（1:1 或 1:N）：").strip()
                meaning = input("关联业务含义：").strip()
                rule = input("强制 SQL 去重/关联规则：").strip()
                add_join(jid, lt, rt, key, rel, meaning, rule)
                print(f"已保存关联规则 {jid}。")
            elif choice == "5":
                mid = input("指标 ID（英文标识）：").strip()
                mname = input("指标中文名：").strip()
                domain = input("所属业务域：").strip()
                deps = [s.strip() for s in input("依赖表名（用逗号隔开）：").split(",") if s.strip()]
                daxis = input("统计日期轴字段：").strip()
                formula = input("标准 SQL 计算公式：").strip()
                conds = [s.strip() for s in input("必加前置条件（多个用 ; 隔开）：").split(";") if s.strip()]
                note = input("避坑提示：").strip()
                upsert_metric(mid, mname, domain, deps, daxis, formula, conds, note)
                print(f"已保存指标 {mname}。")
            else:
                print("无效选项，请重新输入。")
        except (ValueError, OSError) as exc:
            print(f"操作未完成：{exc}")


if __name__ == "__main__":
    interactive_cli()
