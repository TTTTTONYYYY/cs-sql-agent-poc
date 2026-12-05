"""Publish a complete authorized snapshot from normalized UTF-8 CSV exports."""
import argparse
import csv
import math
import os
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime
from pathlib import Path
from .service import CATALOG, SAMPLE

def convert(field, kind, value):
    if not value:
        return None
    if kind == "INTEGER":
        return int(value)
    if kind == "REAL":
        amount = float(value)
        if not math.isfinite(amount):
            raise ValueError("金额须为有限数值")
        return amount
    if field.endswith(("_at","_day")):
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo:
            raise ValueError("请先将时间统一到业务时区，输出无时区 ISO 时间")
        return stamp.isoformat(sep=" ",timespec="seconds")
    if field == "market" and value not in ("domestic","overseas"):
        raise ValueError("market 枚举无效")
    return value

def publish(folder, output):
    if output.resolve()==SAMPLE.resolve():
        raise ValueError("企业快照路径与合成库路径必须分开")
    fd,name=tempfile.mkstemp(dir=output.parent,suffix=".db.tmp")
    os.close(fd)
    try:
        with closing(sqlite3.connect(name)) as db:
            for table,board in CATALOG.items():
                fields=board["fields"]
                db.execute(f"CREATE TABLE {table} (record_key TEXT PRIMARY KEY NOT NULL,"+
                           ",".join(f"{k} {v}" for k,v in fields.items())+")")
                with (folder/(table+".csv")).open(encoding="utf-8-sig",newline="") as stream:
                    reader=csv.DictReader(stream)
                    expected=["record_key",*fields]
                    if sorted(reader.fieldnames or [])!=sorted(expected):
                        raise ValueError(f"{table} CSV 表头与指标目录不一致")
                    insert=f"INSERT INTO {table} VALUES ("+",".join("?" for _ in expected)+")"
                    for row in reader:
                        try:
                            if None in row or any(v is None for v in row.values()) or not row["record_key"].strip():
                                raise ValueError("缺少唯一键或行宽错误")
                            values=[convert(k,kind,row[k]) for k,kind in fields.items()]
                            db.execute(insert,[row["record_key"],*values])
                        except (ValueError,sqlite3.Error) as exc:
                            raise ValueError(f"{table} 第 {reader.line_num} 行未通过校验") from exc
                for day in {m["date"] for m in board["metrics"].values()}:
                    db.execute(f"CREATE INDEX ix_{table}_{day} ON {table}({day})")
            db.commit()
        os.replace(name,output)
    finally:
        Path(name).unlink(missing_ok=True)

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv_folder",type=Path)
    parser.add_argument("snapshot",type=Path)
    args=parser.parse_args()
    try:
        publish(args.csv_folder,args.snapshot)
        print("快照已发布",args.snapshot)
    except (OSError,ValueError,sqlite3.Error) as error:
        parser.exit(1,f"快照发布失败：{error}\n")
