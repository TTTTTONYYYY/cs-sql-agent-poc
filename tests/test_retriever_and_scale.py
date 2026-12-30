"""Scale tests for hybrid graph-aware schema routing and dynamic few-shot selection."""
import json
import sys
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sql_assistant.loader import _format_tables, build_system_prompt, load_bundle  # noqa: E402
from sql_assistant.retriever import select_context  # noqa: E402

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
    def test_65_table_routing_reduces_prompt_and_preserves_100pct_recall(self):
        scaled = _synthetic_65_table_bundle()
        self.assertEqual(len(scaled["tables"]), 65)

        suite = json.loads((ROOT / "eval" / "test_cases.json").read_text(encoding="utf-8"))
        full_prompt = build_system_prompt(today=AS_OF, bundle=scaled)

        for case in suite["sql_cases"]:
            res = select_context(case["question"], scaled, max_tables=6)
            self.assertTrue(res["routed"], case["id"])
            selected = set(res["selected_tables"])
            expected = set(case["expected_tables"])
            self.assertTrue(
                expected.issubset(selected),
                f"{case['id']} 选表遗漏：expected={expected}, selected={selected}",
            )
            self.assertLessEqual(len(selected), 8, f"{case['id']} 选表过多：{selected}")
            self.assertIn("仓储履约", res["catalog_overview"])

            routed_prompt = build_system_prompt(today=AS_OF, bundle=scaled, query=case["question"], max_tables=6)
            ratio = len(routed_prompt) / len(full_prompt)
            self.assertLess(ratio, 0.55, f"{case['id']} Prompt 体积未大幅缩减: {ratio:.2%}")
            schema_ratio = len(_format_tables(res["bundle"]["tables"])) / len(_format_tables(scaled["tables"]))
            self.assertLess(schema_ratio, 0.25, f"{case['id']} 表结构文本未大幅缩减: {schema_ratio:.2%}")
            self.assertIn("其他业务域表概览", routed_prompt)

    def test_join_closure_prevents_orphaned_one_to_n_tables(self):
        scaled = _synthetic_65_table_bundle()
        res = select_context(
            "拉一下 2026 年 11 月各区域退货申请总退款金额",
            scaled,
            max_tables=4,
            force_route=True,
        )
        selected = set(res["selected_tables"])
        self.assertIn("dwd_return_apply", selected)
        self.assertIn("dwd_return_order", selected)
        join_ids = {item["id"] for item in res["bundle"]["joins"]}
        self.assertIn("return_apply_to_order", join_ids)

    def test_unknown_query_falls_back_safely_without_dropping_tables(self):
        bundle = load_bundle()
        res = select_context(
            "统计上个月各仓库的备件库存周转天数",
            bundle,
            force_route=True,
            max_tables=4,
        )
        self.assertFalse(res["routed"])
        self.assertEqual(len(res["selected_tables"]), len(bundle["tables"]))

    def test_dynamic_few_shot_prefers_relevant_example(self):
        bundle = load_bundle()
        res = select_context(
            "统计 2026 年 11 月智能工单 AI 好评率",
            bundle,
            max_examples=1,
            force_route=True,
        )
        self.assertEqual(len(res["bundle"]["examples"]), 1)
        self.assertIn("好评率", res["bundle"]["examples"][0]["title"])


if __name__ == "__main__":
    unittest.main()
