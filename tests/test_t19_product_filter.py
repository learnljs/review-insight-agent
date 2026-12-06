"""T19 回归：商品名 `contains` 过滤 + 差评榜样本门槛 `min_total`。

验三件事：
1. 工具层：`contains` / `min_total` 的正常、非法、特殊字符；值全部走占位符，不拼 SQL。
2. 真库：门槛 50 之后差评榜首是 318699 / 169459；不加门槛确实是 1 条评分的商品刷榜；
   「吹风机」要换成「吹风」才查得到飞利浦。
3. 规划器：点了商品名的问题带上 `contains`；没点的不带；差评榜才带 `min_total`。

命名约定：方法名带 `db` 的要读真实 `metrics.db`，缺库自动跳过（`pytest -k "not db"`）。
运行：python tests/test_t19_product_filter.py ｜ pytest tests/test_t19_product_filter.py -q
"""

import json
import sqlite3
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from src.tools.query_metrics import query_metrics, QueryMetricsError, METRICS_DB, MAX_MIN_TOTAL
from src.agent.planner import LocalPlanner, PRODUCT_NAME_TERMS, NEG_RANK_MIN_TOTAL
from src.agent.tool_specs import TOOL_SPECS, OPENAI_TOOLS

SAMPLE_FLOOR = 50
HAIR_DRYER = "吹风机"
YOGURT = "酸奶机"
POWER_BANK = "移动电源"


def require(*paths):
    """缺库就跳过，不让没数据的环境红一片。"""
    missing = [str(p) for p in paths if not p.exists()]
    if missing:
        raise unittest.SkipTest("缺少数据文件：" + "、".join(missing))


def first_metric(calls):
    """第一条 query_metrics 调用的参数。"""
    got = [c for c in calls if c["tool"] == "query_metrics"]
    assert got, f"没有派 query_metrics：{calls}"
    return got[0]["params"]


# ---- 1. 纯校验（不连库）-----------------------------------------------------
class TestContainsValidation(unittest.TestCase):

    def test_not_a_dict(self):
        for bad in ("吹风", ["吹风"], 5):
            with self.subTest(contains=bad), self.assertRaises(QueryMetricsError):
                query_metrics("product_rank_metrics", contains=bad)

    def test_illegal_column_identifier(self):
        for col in ("product_name; DROP TABLE x", "1abc", "", "a b"):
            with self.subTest(column=col), self.assertRaises(QueryMetricsError):
                query_metrics("product_rank_metrics", contains={col: "吹风"})

    def test_value_must_be_non_empty_string(self):
        for bad in ("", "   ", 5, None, ["吹风"], "x" * 101):
            with self.subTest(value=bad), self.assertRaises(QueryMetricsError):
                query_metrics("product_rank_metrics", contains={"product_name": bad})

    def test_min_total_range_and_type(self):
        for bad in (0, -1, MAX_MIN_TOTAL + 1, True, False, "50", 2.5, None.__class__):
            with self.subTest(min_total=bad), self.assertRaises(QueryMetricsError):
                query_metrics("product_rank_metrics", min_total=bad)
        self.assertEqual(MAX_MIN_TOTAL, 1_000_000)


# ---- 2. 真库 -----------------------------------------------------------------
class TestContainsOnDb(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        require(METRICS_DB)

    def test_db_contains_returns_only_matching_rows(self):
        res = query_metrics("product_rank_metrics", order_by="rank_score", desc=True,
                            limit=20, contains={"product_name": HAIR_DRYER})
        self.assertTrue(res["row_count"] > 0)
        self.assertEqual(res["contains"], {"product_name": HAIR_DRYER})
        self.assertIsNone(res["min_total"])
        for row in res["rows"]:
            self.assertIn(HAIR_DRYER, row["product_name"])
            self.assertIn("product_id", row)          # 编号原样带回，可回查

    def test_db_hair_dryer_term_beats_literal(self):
        # 数据集写「电吹风」：按原词「吹风机」榜首是奔腾，换成「吹风」才是飞利浦 HP8203
        lit = query_metrics("product_rank_metrics", order_by="rank_score", desc=True, limit=1,
                            contains={"product_name": HAIR_DRYER})["rows"][0]
        term = query_metrics("product_rank_metrics", order_by="rank_score", desc=True, limit=1,
                            contains={"product_name": PRODUCT_NAME_TERMS[HAIR_DRYER]})["rows"][0]
        self.assertEqual(lit["product_id"], "1859")
        self.assertEqual(term["product_id"], "155001")
        self.assertIn("飞利浦", term["product_name"])
        self.assertEqual(term["total"], 2333)

    def test_db_yogurt_maker_top_is_bear(self):
        row = query_metrics("product_rank_metrics", order_by="rank_score", desc=True, limit=1,
                            contains={"product_name": YOGURT})["rows"][0]
        self.assertEqual(row["product_id"], "480639")
        self.assertIn("Bear小熊", row["product_name"])

    def test_db_unknown_column_rejected(self):
        with self.assertRaises(QueryMetricsError):
            query_metrics("product_rank_metrics", contains={"no_such_col": "x"})

    def test_db_percent_and_underscore_are_literal(self):
        # 不走 LIKE：contains='%' 只回名字里真有 % 的行，不是「全部」
        conn = sqlite3.connect(str(METRICS_DB))
        try:
            for ch in ("%", "_"):
                n_lit = conn.execute(
                    "SELECT count(*) FROM product_rank_metrics WHERE instr(product_name, ?) > 0",
                    (ch,)).fetchone()[0]
                n_all = conn.execute("SELECT count(*) FROM product_rank_metrics").fetchone()[0]
                rows = query_metrics("product_rank_metrics", limit=100,
                                     contains={"product_name": ch})["rows"]
                self.assertTrue(rows, f"库里应当有含 {ch!r} 的商品名（用来验证字面匹配）")
                self.assertLess(n_lit, n_all)
                for row in rows:
                    self.assertIn(ch, row["product_name"])
        finally:
            conn.close()

    def test_db_injection_value_is_literal(self):
        for attack in ("x' OR 1=1 --", "' OR '1'='1", "%' OR name LIKE '%"):
            with self.subTest(value=attack):
                rows = query_metrics("product_rank_metrics", limit=100,
                                     contains={"product_name": attack})["rows"]
                self.assertEqual(rows, [])      # 按字面找，找不到就是 0 行，不是整张表

    def test_db_min_total_negative_rank_top(self):
        for cat, pid, total in (("手机/数码", "318699", 54), ("图书音像", "169459", 57)):
            with self.subTest(cat_l1=cat):
                res = query_metrics("product_rank_metrics", order_by="negative_rate", desc=True,
                                    limit=5, extra_filters={"cat_l1": cat},
                                    min_total=SAMPLE_FLOOR)
                self.assertEqual(res["min_total"], SAMPLE_FLOOR)
                top = res["rows"][0]
                self.assertEqual(top["product_id"], pid)
                self.assertEqual(top["total"], total)
                self.assertTrue(all(r["total"] >= SAMPLE_FLOOR for r in res["rows"]))

    def test_db_without_min_total_single_review_ranks_first(self):
        # 证明噪声真实存在：不设门槛，差评率榜首是 1 条评分、差评率 1.0 的商品
        top = query_metrics("product_rank_metrics", order_by="negative_rate", desc=True,
                            limit=1, extra_filters={"cat_l1": "手机/数码"})["rows"][0]
        self.assertEqual(top["product_id"], "397591")
        self.assertEqual((top["total"], top["negative_rate"]), (1, 1.0))

    def test_db_sample_ok_would_be_the_wrong_gate(self):
        # 318699 有文字评论只有 21 条（sample_ok=0）：拿 sample_ok 当门槛会把它误删
        conn = sqlite3.connect(str(METRICS_DB))
        try:
            row = conn.execute(
                "SELECT with_comment, sample_ok FROM product_rank_metrics WHERE product_id = ?",
                ("318699",)).fetchone()
        finally:
            conn.close()
        self.assertEqual(row, (21, 0))
        res = query_metrics("product_rank_metrics", order_by="negative_rate", desc=True,
                            limit=100, extra_filters={"cat_l1": "手机/数码", "sample_ok": 1},
                            min_total=SAMPLE_FLOOR)
        self.assertNotIn("318699", [r["product_id"] for r in res["rows"]])

    def test_db_min_total_needs_total_column(self):
        with self.assertRaises(QueryMetricsError):
            query_metrics("user_loyalty_metrics", min_total=SAMPLE_FLOOR)

    def test_db_min_total_bounds_accepted(self):
        # 上下界本身合法：不报「min_total 必须是…」，而是过了校验、正常出行
        for ok in (1, MAX_MIN_TOTAL):
            with self.subTest(min_total=ok):
                res = query_metrics("product_rank_metrics", limit=1, min_total=ok)
                self.assertEqual(res["min_total"], ok)

    def test_db_contains_cat_l3_still_needs_l1(self):
        with self.assertRaises(QueryMetricsError):
            query_metrics("product_rank_metrics", contains={"cat_l3": "少儿"})


# ---- 3. 规划器 ---------------------------------------------------------------
class TestPlannerUsesNameFilter(unittest.TestCase):

    def setUp(self):
        self.planner = LocalPlanner()

    def test_named_product_gets_contains_without_min_total(self):
        cases = [
            ("吹风机哪个牌子口碑最好", "家用电器", PRODUCT_NAME_TERMS[HAIR_DRYER]),
            ("酸奶机值得买吗", "家用电器", YOGURT),
            ("移动电源哪款口碑好", "手机/数码", POWER_BANK),
            ("我想买个噪音小的吹风机，哪款口碑好", "家用电器", PRODUCT_NAME_TERMS[HAIR_DRYER]),
        ]
        for question, cat, term in cases:
            with self.subTest(question=question):
                p = first_metric(self.planner.plan(question))
                self.assertEqual(p["table"], "product_rank_metrics")
                self.assertEqual(p["order_by"], "rank_score")
                self.assertTrue(p["desc"])
                self.assertEqual(p["extra_filters"], {"cat_l1": cat})
                self.assertEqual(p["contains"], {"product_name": term})
                self.assertNotIn("min_total", p)       # 口碑榜不加门槛

    def test_named_product_negative_rank_gets_min_total(self):
        p = first_metric(self.planner.plan("吹风机差评最多的是哪款"))
        self.assertEqual(p["order_by"], "negative_rate")
        self.assertTrue(p["desc"])
        self.assertEqual(p["min_total"], NEG_RANK_MIN_TOTAL)
        self.assertEqual(NEG_RANK_MIN_TOTAL, SAMPLE_FLOOR)
        self.assertEqual(p["contains"], {"product_name": PRODUCT_NAME_TERMS[HAIR_DRYER]})

    def test_category_words_are_not_name_filters(self):
        # 「手机 / 图书」既是类目名又可能是商品名：按它过滤会把整类榜缩成名字带该词的商品
        for question in ("手机数码哪款商品口碑最好", "图书音像评分最高的商品是哪款",
                         "家用电器口碑最好的产品", "手机数码差评率最高的商品",
                         "图书音像差评最多的商品"):
            with self.subTest(question=question):
                p = first_metric(self.planner.plan(question))
                self.assertEqual(p["table"], "product_rank_metrics")
                self.assertNotIn("contains", p)

    def test_evidence_search_uses_product_name(self):
        # 证据也找这款商品的，不是整个类目的泛泛评论
        calls = self.planner.plan("吹风机哪个牌子口碑最好")
        self.assertEqual([c["tool"] for c in calls], ["query_metrics", "search_reviews"])
        self.assertEqual(calls[1]["params"]["query"], PRODUCT_NAME_TERMS[HAIR_DRYER])
        self.assertEqual(calls[1]["params"]["cat_l1"], "家用电器")

    def test_planned_call_runs_and_top_matches_acceptance(self):
        require(METRICS_DB)
        for question, pid in (("吹风机哪个牌子口碑最好", "155001"), ("酸奶机值得买吗", "480639"),
                              ("手机数码差评率最高的商品", "318699"),
                              ("图书音像差评最多的商品", "169459")):
            with self.subTest(question=question):
                p = first_metric(self.planner.plan(question))
                res = query_metrics(**p)
                self.assertEqual(res["rows"][0]["product_id"], pid)


# ---- 4. 说明书与工具层一致 -----------------------------------------------------
class TestToolSpecs(unittest.TestCase):

    def test_both_specs_list_new_params(self):
        text = json.dumps(TOOL_SPECS, ensure_ascii=False) + json.dumps(OPENAI_TOOLS)
        self.assertIn("contains", text)
        self.assertIn("min_total", text)

    def test_openai_schema_bounds_match_tool(self):
        fn = next(t["function"] for t in OPENAI_TOOLS if t["function"]["name"] == "query_metrics")
        props = fn["parameters"]["properties"]
        self.assertEqual(props["min_total"]["minimum"], 1)
        self.assertEqual(props["min_total"]["maximum"], MAX_MIN_TOTAL)
        self.assertEqual(props["contains"]["additionalProperties"]["maxLength"], 100)
        self.assertIn("差评榜", props["min_total"]["description"])   # 写明只用于差评榜


if __name__ == "__main__":
    unittest.main()
