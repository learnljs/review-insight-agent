"""计划器回归：15 个类目对齐 + 四类问法的工具与关键参数。

这组测试盯的是「问句 → 工具调用」的契约，不评价回答写得好不好（那是
`scripts/run_eval_v2.py` 的 50 题评测）。T08 评测暴露的排序方向问题在
`test_category_rank_*` 里被钉住，一旦 planner 改方向，这里会先响。

运行：python tests/test_planner.py ｜ pytest tests/test_planner.py -q
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from src.agent.planner import LocalPlanner, L1_ALIASES, ASPECTS, detect_l1

METRICS_DB = REPO / "outputs" / "large" / "query" / "metrics.db"


def require(*paths):
    missing = [str(p) for p in paths if not p.exists()]
    if missing:
        raise unittest.SkipTest("缺少数据文件：" + "、".join(missing))


def plan(question):
    return LocalPlanner().plan(question)


def call_of(calls, tool):
    got = [c for c in calls if c["tool"] == tool]
    return got[0] if got else None


class TestCategories(unittest.TestCase):
    def test_alias_table_covers_fifteen(self):
        self.assertEqual(len(L1_ALIASES), 15, "一级类目必须是 15 个")
        self.assertIn("其他", L1_ALIASES)

    def test_db_alias_keys_equal_db_categories(self):
        require(METRICS_DB)
        import sqlite3
        conn = sqlite3.connect(str(METRICS_DB))
        try:
            rows = sorted(r[0] for r in conn.execute(
                "SELECT DISTINCT cat_l1 FROM category_l1_metrics"))
        finally:
            conn.close()
        self.assertEqual(sorted(L1_ALIASES), rows)

    def test_generic_word_not_matched_as_category(self):
        # 「其他」是泛词：只有「其他类目/品类/类」才算类目，别把「其他方面」吞掉
        for q in ("其他方面怎么样", "还有没有其他", "其他的问题呢"):
            with self.subTest(question=q):
                self.assertIsNone(detect_l1(q))
        self.assertEqual(detect_l1("其他类目的差评"), "其他")


class TestQuestionRouting(unittest.TestCase):
    def test_evidence_by_source_id(self):
        calls = plan("yf_amazon:4:790802 这条评论说了什么")
        self.assertEqual([c["tool"] for c in calls], ["get_evidence"])
        self.assertEqual(calls[0]["params"]["review_ids"], ["yf_amazon:4:790802"])

    def test_product_rank_positive(self):
        calls = plan("手机数码哪款商品口碑最好")
        q = call_of(calls, "query_metrics")
        self.assertIsNotNone(q)
        self.assertEqual(q["params"]["table"], "product_rank_metrics")
        self.assertEqual(q["params"]["order_by"], "rank_score")
        self.assertTrue(q["params"]["desc"])
        self.assertEqual(q["params"]["extra_filters"], {"cat_l1": "手机/数码"})

    def test_aspect_structure_for_category(self):
        calls = plan("手机/数码的差评集中在哪些方面")
        q = call_of(calls, "query_metrics")
        self.assertIsNotNone(q)
        self.assertEqual(q["params"]["table"], "aspect_l1_metrics")
        self.assertEqual(q["params"]["order_by"], "negative_rate")
        self.assertTrue(q["params"]["desc"])
        self.assertEqual(q["params"]["extra_filters"], {"cat_l1": "手机/数码"})

    def test_db_category_rank_worst_first(self):
        require(METRICS_DB)
        calls = plan("哪个品类差评最多")
        q = call_of(calls, "query_metrics")
        self.assertIsNotNone(q)
        self.assertEqual(q["params"]["table"], "category_l1_metrics")
        self.assertEqual(q["params"]["order_by"], "positive_rate")
        # 差评最多 = 好评率最低 = 升序
        self.assertFalse(q["params"]["desc"])

    def test_planner_adds_one_search_with_negative_filter(self):
        calls = plan("手机数码的差评都在骂什么")
        searches = [c for c in calls if c["tool"] == "search_reviews"]
        self.assertEqual(len(searches), 1, "每个问题只补一次检索，不重复召回")
        p = searches[0]["params"]
        self.assertEqual(p.get("label"), 0, "负面问题必须在检索层过滤 label=0")
        self.assertEqual(p.get("cat_l1"), "手机/数码")

    def test_aspect_constraint_goes_to_search_params(self):
        calls = plan("服务售后的差评原话")
        p = [c for c in calls if c["tool"] == "search_reviews"][0]["params"]
        self.assertEqual(p.get("aspect"), "服务售后")
        self.assertIn(p["aspect"], ASPECTS)

    def test_empty_question_does_not_crash(self):
        calls = plan("")
        # 空问题不该抛异常，也不该凭空造指标调用；检索层会以「query 不能为空」拒
        self.assertEqual([c["tool"] for c in calls], ["search_reviews"])

    def test_only_whitelisted_tools_emitted(self):
        for q in ("哪个品类差评最多", "手机数码哪款商品口碑最好", "物流差评的原话",
                  "yf_amazon:1:1 的原话", "五星评论占多大比例"):
            with self.subTest(question=q):
                for c in plan(q):
                    self.assertIn(c["tool"], {"query_metrics", "search_reviews", "get_evidence"})
                    self.assertIsInstance(c["params"], dict)


if __name__ == "__main__":
    unittest.main(verbosity=2)
