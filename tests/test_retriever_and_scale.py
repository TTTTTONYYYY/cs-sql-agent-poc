"""Scale tests for on-demand metadata retrieval."""
import json
import sys
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sql_assistant.loader import _format_tables, build_agent_system_prompt, load_bundle  # noqa: E402
from sql_assistant.tools import execute_tool  # noqa: E402

AS_OF = date(2026, 12, 6)


def _synthetic_65_table_bundle():
    bundle = load_bundle()
    tables = dict(bundle["tables"])
    domains = [
        ("仓储履约", "warehouse_inv", "仓库库存与出入库流水"),
        ("供应链采购", "supply_po", "供应商采购订单与入库质检"),
        ("支付结算", "finance_pay", "支付通道对账与结算流水"),
        ("会员营销", "crm_campaign", "优惠券发放与会员积分明细"),
        ("物流承运", "carrier_waybill", "国际干线与末端派送轨迹"),
        ("硬件质检", "device_qc", "序列号出厂检验与固件激活"),
    ]
    idx = 0
    while len(tables) < 65:
        domain, prefix, desc = domains[idx % len(domains)]
        idx += 1
        tname = f"dwd_{prefix}_{idx:02d}"
        tables[tname] = {
            "domain": domain,
            "business_meaning": f"{desc}明细表 #{idx}",
            "grain": "一行一条记录",
            "refresh_mode": "T-1 增量表",
            "updated_at": "2026-12-06",
            "has_duplicates": False,
            "dedup_note": "主键唯一",
            "mandatory_filters": [],
            "columns": [
                {"name": "id", "type": "STRING", "meaning": f"{desc}唯一主键"},
                {"name": "dt", "type": "STRING", "meaning": "业务发生日期分区（YYYY-MM-DD）"},
                {"name": "site_code", "type": "STRING", "meaning": "业务站点编码", "enums": "US=美国, EU=欧洲, JP=日本"},
                {"name": "warehouse_code", "type": "STRING", "meaning": "仓库编码"},
                {"name": "biz_status", "type": "INT", "meaning": "单据流转状态", "enums": "1=新建, 2=处理中, 3=已完成"},
                {"name": "sku_code", "type": "STRING", "meaning": "商品SKU编码"},
                {"name": "qty", "type": "INT", "meaning": "数量"},
                {"name": "amount", "type": "DECIMAL", "meaning": "记账金额"},
            ],
        }
    scaled = dict(bundle)
    scaled["tables"] = tables
    return scaled


class RetrieverAndScaleTest(unittest.TestCase):
    def test_65_table_catalog_is_compact(self):
        bundle = _synthetic_65_table_bundle()
        prompt = build_agent_system_prompt(today=AS_OF, bundle=bundle)
        self.assertLess(len(prompt), len(_format_tables(bundle["tables"])))
        for name in bundle["tables"]:
            self.assertIn(name, prompt)
        self.assertNotIn("warehouse_code", prompt)
        self.assertIn("CN=国内, OVERSEAS=海外", prompt)
        text, _ = execute_tool("search_catalog", {"keyword": "退货 审核"}, bundle)
        self.assertIn("dwd_return_apply", text)

    def test_unknown_query_lists_directory(self):
        bundle = _synthetic_65_table_bundle()
        text, _ = execute_tool("search_catalog", {"keyword": "zzzzunknown"}, bundle)
        self.assertIn("65 张表", text)

    def test_join_details_preserve_related_tables(self):
        bundle = _synthetic_65_table_bundle()
        text, meta = execute_tool("get_table_details", {"table_names": ["dwd_reminder_record"]}, bundle)
        self.assertIn("dwd_ticket_reply", text)
        self.assertIn("reminder_id", text)
        self.assertEqual(meta["inspected_tables"], ["dwd_reminder_record"])
