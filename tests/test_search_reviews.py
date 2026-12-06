"""T18 方面检索分词修复的回归测试。

修的是什么：`search_reviews` 的方面过滤原来只拿「方面名切出来的词」去匹配
（物流配送 → 整词「物流配送」，库里几乎没有这个整词），而指标表统计方面
用的是词典里的词（物流 / 快递 / 发货…）。结果指标表记了 N 条提及，原文一条
都查不到；页面「查看原文」空白。现在过滤条件 = 词典词 ∪ 方面名词，与指标表
用同一本词典。

两层测试：
1. 不依赖数据库：表达式构造、白名单同源、工具层不被拖进 pyspark 依赖；
2. 依赖真实库（库不在自动跳过）：召回、过滤语义、对旧条件是超集。

运行：python -m pytest tests/test_search_reviews.py -q
"""

import sqlite3
import subprocess
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import jieba  # noqa: E402

from src.tools import search_reviews as sr  # noqa: E402
from src.data_layer.aspect_dict import ASPECT_DICT  # noqa: E402

METRICS_DB = REPO / "outputs/large/query/metrics.db"
INDEX_DB = REPO / "outputs/large/query/review_index.db"


def old_name_tokens(aspect):
    """T18 之前的条件：方面名经 jieba.cut 切出来的词（长度 > 1）。"""
    return [t for t in jieba.cut(aspect) if len(t) > 1]


def expr_tokens(expr):
    return expr.split(" OR ")


class TestAspectExprNoDb(unittest.TestCase):
    """不依赖数据库：只看表达式怎么构造。"""

    def test_whitelist_is_the_dictionary(self):
        # 方面白名单只有一份来源：词典的键。两边分别手抄就会漂移。
        self.assertEqual(set(sr.ALLOWED_ASPECTS), set(ASPECT_DICT))
        self.assertEqual(len(sr.ALLOWED_ASPECTS), 8)

    def test_expr_contains_every_dictionary_word(self):
        for aspect, words in ASPECT_DICT.items():
            with self.subTest(aspect=aspect):
                toks = expr_tokens(sr._aspect_expr(aspect))
                for w in words:
                    self.assertIn(w, toks, f"{aspect} 的词典词 {w!r} 没进检索条件")

    def test_expr_is_superset_of_old_name_tokens(self):
        # 新条件必须包含旧条件用过的每一个词：以前查得到的，现在不能查不到。
        for aspect in ASPECT_DICT:
            with self.subTest(aspect=aspect):
                toks = expr_tokens(sr._aspect_expr(aspect))
                self.assertTrue(set(old_name_tokens(aspect)) <= set(toks))

    def test_logistics_is_split_into_real_words(self):
        # 这次修的原始症状：库里没有「物流配送」整词，只有「物流」「配送」。
        toks = expr_tokens(sr._aspect_expr("物流配送"))
        self.assertIn("物流", toks)
        self.assertIn("配送", toks)
        self.assertIn("快递", toks)

    def test_expr_tokens_are_unique_and_safe(self):
        for aspect in ASPECT_DICT:
            toks = expr_tokens(sr._aspect_expr(aspect))
            self.assertEqual(len(toks), len(set(toks)))
            for t in toks:
                self.assertRegex(t, r"^[\w\u4e00-\u9fff]+$")

    def test_free_text_query_is_not_expanded(self):
        # 只展开「整条查询就是一个方面名」；自由输入的句子保持原切法，
        # 不把用户的句子改写成别的意思。
        self.assertEqual(sr._fts_expr("物流配送 差评"), "物流配送 OR 差评")
        self.assertEqual(sr._fts_expr("的"), "")

    def test_unknown_aspect_rejected_before_touching_index(self):
        with self.assertRaises(sr.SearchReviewsError):
            sr.search_reviews("差评", aspect="物流")     # 半个方面名不算

    def test_tool_layer_stays_free_of_pyspark(self):
        # 工具层与服务层刻意不依赖 pyspark；词典抽成零依赖模块就是为了这个。
        code = ("import sys; sys.path.insert(0, %r); import src.tools.search_reviews; "
                "import scripts.app_server; sys.exit(1 if 'pyspark' in sys.modules else 0)" % str(REPO))
        r = subprocess.run([sys.executable, "-c", code], cwd=str(REPO),
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr[-600:])


@unittest.skipUnless(METRICS_DB.exists() and INDEX_DB.exists(), "缺少指标库或索引库，跳过需要真实库的用例")
class TestAspectRecallAgainstDb(unittest.TestCase):
    CATS = ["服饰服装", "手机/数码", "图书音像"]

    def _count(self, expr, cat_l1):
        conn = sqlite3.connect(f"{INDEX_DB.as_uri()}?mode=ro", uri=True)
        try:
            return conn.execute(
                "SELECT COUNT(*) FROM reviews WHERE reviews MATCH ? AND cat_l1 = ?",
                (expr, cat_l1)).fetchone()[0]
        finally:
            conn.close()

    def test_logistics_negative_reviews_recalled_for_apparel(self):
        # 页面「服饰服装 → 物流配送 → 查看原文」原来恒为 0 条。
        res = sr.search_reviews("物流配送", aspect="物流配送", label=0,
                                cat_l1="服饰服装", top_k=5)
        self.assertFalse(res["no_evidence"])
        self.assertGreater(res["found"], 0)
        for r in res["reviews"]:
            self.assertEqual(r["label"], 0)
            self.assertEqual(r["cat_l1"], "服饰服装")
            self.assertRegex(r["source_id"], r"^yf_amazon:\d+:\d+$")

    def test_all_aspects_recall_in_three_categories(self):
        # 8 个方面 × 3 个类目都能拿到差评原文（这几组指标表里都有差评提及）。
        conn = sqlite3.connect(f"{METRICS_DB.as_uri()}?mode=ro", uri=True)
        try:
            negatives = {(c, a): n for c, a, n in conn.execute(
                "SELECT cat_l1, aspect, negative FROM aspect_l1_metrics")}
        finally:
            conn.close()
        for cat in self.CATS:
            for aspect in sorted(sr.ALLOWED_ASPECTS):
                with self.subTest(cat_l1=cat, aspect=aspect):
                    res = sr.search_reviews(aspect, aspect=aspect, label=0,
                                            cat_l1=cat, top_k=5)
                    if res["found"] > 0:
                        self.assertTrue(all(r["label"] == 0 and r["cat_l1"] == cat
                                            for r in res["reviews"]))
                    else:
                        # 查不到时必须真的「没有」：指标表里该组合也不能有差评提及，
                        # 否则又是「表里有、原文查不到」。
                        self.assertEqual(negatives.get((cat, aspect), 0), 0)

    def test_new_condition_never_returns_fewer_than_old(self):
        # 新条件是旧条件的超集：逐组合数一遍，改后可检索数不能比改前少。
        for cat, aspect in (("服饰服装", "物流配送"), ("手机/数码", "服务售后"),
                            ("图书音像", "使用体验"), ("其他", "功能性能")):
            with self.subTest(cat_l1=cat, aspect=aspect):
                old = " OR ".join(old_name_tokens(aspect))
                self.assertLessEqual(self._count(old, cat), self._count(sr._aspect_expr(aspect), cat))

    def test_label_and_category_filters_unchanged(self):
        pos = sr.search_reviews("质量做工", aspect="质量做工", label=1,
                                cat_l1="图书音像", top_k=5)
        self.assertGreater(pos["found"], 0)
        self.assertTrue(all(r["label"] == 1 and r["cat_l1"] == "图书音像" for r in pos["reviews"]))
        # 换一个品类，返回的必须全是另一个品类（过滤没被新条件绕过）
        other = sr.search_reviews("质量做工", aspect="质量做工", label=0,
                                  cat_l1="手机/数码", top_k=5)
        self.assertTrue(all(r["cat_l1"] == "手机/数码" and r["label"] == 0 for r in other["reviews"]))

    def test_query_exactly_aspect_name_is_expanded(self):
        res = sr.search_reviews("物流配送", aspect="物流配送", label=0, cat_l1="服饰服装", top_k=1)
        self.assertIn("物流 OR", res["match_expr"])
        # 整条查询就是一个方面名：没有可排的相关度，按入库顺序取，取够即停（快）
        self.assertEqual(res["order"], "rowid")
        # 带其它词的整句不展开查询侧（收窄条件仍展开），并按相关度排序
        sent = sr.search_reviews("物流配送 差评", aspect="物流配送", label=0, cat_l1="服饰服装", top_k=1)
        self.assertTrue(sent["match_expr"].startswith("(物流配送 OR 差评) AND ("))
        self.assertIn("物流 OR", sent["match_expr"])
        self.assertEqual(sent["order"], "bm25")

    def test_aspect_name_query_is_fast(self):
        # 修召回时条件按词典展开，bm25 要给全部命中评论打分，热门组合实测 3–4 秒；
        # 改为按入库顺序后应远低于 2 秒（留足余量，机器慢也不该误报）。
        import time
        sr.search_reviews("差评", top_k=1, cat_l1="图书音像")      # 预热连接与磁盘缓存
        t0 = time.time()
        sr.search_reviews("质量做工", aspect="质量做工", label=0, cat_l1="图书音像", top_k=5)
        self.assertLess(time.time() - t0, 2.0)

    def test_api_negatives_payload_recalls_logistics(self):
        from scripts import app_server
        p = app_server.negatives_payload("服饰服装", "物流配送", 5)
        self.assertTrue(p["ok"])
        self.assertGreater(p["found"], 0)
        self.assertEqual(p["source"], "review_index.db (FTS5, label=0)")


if __name__ == "__main__":
    unittest.main()
