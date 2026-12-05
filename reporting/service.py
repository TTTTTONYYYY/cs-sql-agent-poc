"""Read-only semantic reporting over an explicitly selected analytics snapshot."""
import sqlite3
import time
from contextlib import closing
from datetime import date
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CATALOG = yaml.safe_load((ROOT / "reporting/catalog.yaml").read_text(encoding="utf-8"))
SAMPLE = ROOT / "data/reporting_sample.db"
PERIOD = {
    "day": "date(event_at)",
    "week": "date(event_at,'-6 days','weekday 1')",
    "month": "strftime('%Y-%m',event_at)",
}

ALLOWED_FUNCTIONS = {
    "count", "sum", "avg", "min", "max", "total", "nullif", "round",
    "coalesce", "ifnull", "abs", "date", "datetime", "strftime",
    "julianday", "row_number", "rank", "dense_rank", "like", "lower",
    "upper", "substr", "substring", "trim", "ltrim", "rtrim", "length",
    "instr", "replace",
}


def connect(path):
    """Open an existing SQLite snapshot strictly in read-only mode."""
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    db.execute("PRAGMA trusted_schema=OFF")
    return db


def install_query_policy(db, tables):
    """Restrict SQLite execution to read-only SELECT on authorized tables and safe functions."""
    def authorize(action, first, second, database, source):
        allowed = (
            action == sqlite3.SQLITE_SELECT
            or (action == sqlite3.SQLITE_READ and first in tables)
            or (action == sqlite3.SQLITE_FUNCTION and (second or "").lower() in ALLOWED_FUNCTIONS)
        )
        return sqlite3.SQLITE_OK if allowed else sqlite3.SQLITE_DENY

    db.set_authorizer(authorize)
    deadline = time.monotonic() + 2
    db.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)


def validate(db, table):
    """Verify table existence and declared column types against the catalog."""
    fields = CATALOG[table]["fields"]
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
        raise ValueError(f"缺少授权分析表 {table}")
    actual = {row[1]: row[2].upper() for row in db.execute(f"PRAGMA table_info({table})")}
    missing = [name for name, kind in fields.items() if actual.get(name) != kind]
    if missing:
        raise ValueError(f"{table} 字段缺失或类型不匹配：" + ", ".join(missing))


def select_metric(metric_id):
    """Resolve `table.metric` identifier from catalog.yaml."""
    table, sep, key = metric_id.partition(".")
    if not sep or table not in CATALOG or key not in CATALOG[table]["metrics"]:
        raise ValueError("未知指标：" + metric_id)
    return table, CATALOG[table]["metrics"][key]


def validate_result_sanity(metric, columns, data):
    """Guard against silent semantic errors such as rate values outside [0, 1]."""
    if metric.get("kind") != "rate" or not data:
        return
    skip_names = {"numerator", "sample_size", "count", "total", "分子", "分母", "样本数", "n", "d"}
    rate_indices = [
        idx for idx, name in enumerate(columns)
        if name.lower() not in skip_names and (
            any(tok in name.lower() for tok in ("value", "rate", "ratio", "pct", "比例", "率"))
            or idx == len(columns) - 1
        )
    ]
    for row in data:
        for idx in rate_indices:
            val = row[idx]
            if isinstance(val, (int, float)) and (val < -1e-9 or val > 1 + 1e-9):
                raise ValueError(
                    "比率计算结果超出 0~1 合理区间，请检查聚合公式是否正确使用 1.0*SUM(n)/NULLIF(SUM(d),0)"
                )


def run(path, metric_id, start, end, region, build_sql):
    """Materialize scoped metric_rows into an isolated in-memory DB and run the summary SQL."""
    table, metric = select_metric(metric_id)
    if date.fromisoformat(start) >= date.fromisoformat(end):
        raise ValueError("结束日期应晚于开始日期")
    if region not in ("all", "domestic", "overseas"):
        raise ValueError("未知地区")
    dims = CATALOG[table]["dimensions"]
    # Scope is materialized by trusted code BEFORE executing any generated SQL.
    columns = [metric["date"] + " AS event_at", *dims, metric["numerator"] + " AS n", "1 AS d"]
    params = [start, end]
    extract = (
        f"SELECT {', '.join(columns)} FROM {table} WHERE ({metric['filter']}) "
        f"AND {metric['date']} >= ? AND {metric['date']} < ?"
    )
    if region != "all":
        extract += " AND market = ?"
        params.append(region)
    with closing(connect(path)) as source, closing(sqlite3.connect(":memory:")) as scoped:
        validate(source, table)
        deadline = time.monotonic() + 15
        source.set_progress_handler(lambda: int(time.monotonic() > deadline), 5000)
        rows = source.execute(extract, params)
        scoped.execute("PRAGMA trusted_schema=OFF")
        scoped.execute("CREATE TABLE metric_rows(event_at TEXT," + ",".join(dims) + ",n NUMERIC,d INTEGER)")
        insert = "INSERT INTO metric_rows VALUES (" + ",".join("?" for _ in columns) + ")"
        total = 0
        while True:
            chunk = rows.fetchmany(2048)
            if not chunk:
                break
            total += len(chunk)
            if total > 200000:
                raise ValueError("范围超过 20 万行，请缩短统计区间")
            scoped.executemany(insert, chunk)
        formula = (
            "1.0*SUM(n)/NULLIF(SUM(d),0)"
            if metric.get("kind") in ("rate", "avg") or "denominator" in metric
            else "COALESCE(SUM(n),0)"
        )
        sql = build_sql(dims, formula)
        scoped.execute("PRAGMA query_only=ON")
        install_query_policy(scoped, {"metric_rows"})
        result = scoped.execute(sql)
        if not result.description:
            raise ValueError("需要返回结果集")
        data = result.fetchmany(501)
        if len(data) > 500:
            raise ValueError("结果超过 500 行，请缩小范围或提高汇总粒度")
        out_cols = [c[0] for c in result.description]
        validate_result_sanity(metric, out_cols, data)
        rule_summary = f"时间字段 {metric['date']}；过滤条件 {metric['filter']}"
        return dict(
            metric=metric_id,
            name=metric["name"],
            kind=metric.get("kind", ""),
            grain=CATALOG[table]["grain"],
            rule_summary=rule_summary,
            start=start,
            end_exclusive=end,
            region=region,
            eligible_rows=total,
            source_sql=extract,
            parameters=params,
            sql=sql,
            columns=out_cols,
            rows=data,
        )


def grouped(dim, period):
    """Build deterministic grouped summary SQL over materialized metric_rows."""
    def build(dims, formula):
        if dim and dim not in dims:
            raise ValueError("此指标支持的分组：" + ", ".join(dims))
        groups = []
        if period:
            groups.append(PERIOD[period] + " AS period")
        if dim:
            groups.append(dim)
        fields = groups + ["SUM(n) AS numerator", "COUNT(*) AS sample_size", formula + " AS value"]
        sql = "SELECT " + ", ".join(fields) + " FROM metric_rows"
        if groups:
            positions = ", ".join(str(i + 1) for i in range(len(groups)))
            sql += " GROUP BY " + positions + " ORDER BY " + positions
        return sql
    return build
