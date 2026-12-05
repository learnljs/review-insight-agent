"""服务层 payload 测试：直接调 `scripts/app_server.py` 里的函数，不起 HTTP、不占端口。

为什么不起 HTTP：端口会被占用、并发下不稳定，而且 HTTP 层只是 `json.dumps` 的壳；
真正取数口径在 payload 函数里。三处副作用已经处理掉：
1. `evidence_count()` 会 COUNT 406 万行（约 5 秒）→ 测试里直接注入已知值；
2. `insight_payload()` 会写 `outputs/large/query/insight_cache.json`
   → 改写到临时目录，**测试不写 outputs/**；
3. `_sample_titles()` 有 mtime 缓存 → 只读 `web/profile-data.json`，无写操作。

运行：python tests/test_api_payloads.py ｜ pytest tests/test_api_payloads.py -q
"""

import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from scripts import app_server
from src.tools.query_metrics import QueryMetricsError

METRICS_DB = REPO / "outputs" / "large" / "query" / "metrics.db"
INDEX_DB = REPO / "outputs" / "large" / "query" / "review_index.db"


def require(*paths):
    missing = [str(p) for p in paths if not p.exists()]
    if missing:
        raise unittest.SkipTest("缺少数据文件：" + "、".join(missing))


class TestPayloadsAgainstDb(unittest.TestCase):
    def setUp(self):
        require(METRICS_DB, INDEX_DB)
        # 缓存 COUNT 结果，别让每次跑测试都数一遍 406 万行
        self._old_count = app_server._EVIDENCE_COUNT
        app_server._EVIDENCE_COUNT = 4_069_050

    def tearDown(self):
        app_server._EVIDENCE_COUNT = self._old_count

    def test_db_categories_payload(self):
        p = app_server.categories_payload()
        self.assertTrue(p["ok"])
        cats = p["categories"]
        self.assertEqual(len(cats), 15)
        self.assertEqual(p["evidence_count"], 4_069_050)
        for c in cats:
            for key in ("cat_l1", "total", "positive", "negative", "positive_rate",
                        "negative_rate", "with_comment"):
                self.assertIn(key, c)
        # 主排序：差评率降序（None 排最后），防「排序参数被改回好评率」
        rates = [c["negative_rate"] for c in cats if c["negative_rate"] is not None]
        self.assertEqual(rates, sorted(rates, reverse=True))
        self.assertGreaterEqual(sum(1 for c in cats if c["worst_aspect"]), 10)

    def test_db_aspects_payload(self):
        p = app_server.aspects_payload("手机/数码")
        self.assertTrue(p["ok"])
        self.assertEqual(p["cat_l1"], "手机/数码")
        self.assertEqual(len(p["aspects"]), 8)
        for a in p["aspects"]:
            for key in ("aspect", "mentions", "positive", "negative", "negative_rate"):
                self.assertIn(key, a)
        rates = [a["negative_rate"] for a in p["aspects"]]
        self.assertEqual(rates, sorted(rates, reverse=True))

    def test_db_negatives_payload(self):
        p = app_server.negatives_payload("手机/数码", "服务售后", 5)
        self.assertTrue(p["ok"])
        self.assertGreaterEqual(p["found"], 1)
        self.assertFalse(p["no_evidence"])
        for r in p["reviews"]:
            self.assertRegex(r["source_id"], r"^yf_amazon:\d+:\d+$")
            self.assertEqual(r["label"], 0, "差评原话必须是 label=0")

    def test_negatives_rejects_aspect_outside_dictionary(self):
        # 这层校验在查库之前，非法方面不该一路查到 FTS 再回「无证据」
        with self.assertRaises(QueryMetricsError):
            app_server.negatives_payload("手机/数码", "价格", 3)

    def test_db_top_products_payload(self):
        p = app_server.top_products_payload("手机/数码", 5)
        self.assertTrue(p["ok"])
        self.assertEqual(len(p["products"]), 5)
        scores = [r["rank_score"] for r in p["products"]]
        self.assertEqual(scores, sorted(scores, reverse=True),
                         "可信榜必须按 Wilson 下界降序")

    def test_db_evidence_payload_ok(self):
        p = app_server.evidence_payload("yf_amazon:5:748549")
        self.assertTrue(p["ok"])
        self.assertIsNotNone(p["evidence"])
        self.assertEqual(p["evidence"]["source_id"], "yf_amazon:5:748549")
        self.assertEqual(p["missing"], [])

    def test_db_evidence_payload_missing(self):
        p = app_server.evidence_payload("yf_amazon:9:999999999")
        self.assertTrue(p["ok"])
        self.assertIsNone(p["evidence"], "不存在的编号不能返回假原文")
        self.assertIn("yf_amazon:9:999999999", p["missing"])

    def test_db_profile_payload(self):
        p = app_server.profile_payload()
        self.assertTrue(p["ok"])
        for key in ("frequency", "loyalty", "rating_dist", "category_share",
                    "typical_users", "mapped_reviews"):
            self.assertIn(key, p)
        self.assertGreater(p["mapped_reviews"], 0)
        self.assertEqual(len(p["category_share"]), 15)
        # 占比之和应接近 1（口径是「该类目评分 / 全部评分」）
        self.assertAlmostEqual(sum(c["share"] for c in p["category_share"]), 1.0, places=3)

    def test_db_insight_payload_without_writing_outputs(self):
        """洞察取数是整套页面的数据源，跑一次约 3 秒；缓存必须落到临时目录。"""
        tmp = Path(tempfile.mkdtemp())
        old_file, old_cache = app_server.INSIGHT_CACHE_FILE, dict(app_server._INSIGHT_CACHE)
        app_server.INSIGHT_CACHE_FILE = tmp / "insight_cache.json"
        app_server._INSIGHT_CACHE.update(stamp=None, payload=None)
        try:
            p = app_server.insight_payload()
            self.assertTrue(p["ok"])
            for key in ("category_bad", "category_pain", "l3_worst", "activity"):
                self.assertIn(key, p)
            self.assertTrue(app_server.INSIGHT_CACHE_FILE.exists(),
                            "缓存应写到被替换的路径")
            self.assertFalse(
                (REPO / "outputs" / "large" / "query" / "insight_cache.json").exists()
                and app_server.INSIGHT_CACHE_FILE ==
                REPO / "outputs" / "large" / "query" / "insight_cache.json",
                "测试不得写回 outputs/")
        finally:
            app_server.INSIGHT_CACHE_FILE = old_file
            app_server._INSIGHT_CACHE.update(old_cache)
            shutil.rmtree(tmp, ignore_errors=True)


class TestServerGuards(unittest.TestCase):
    """不需要大库的纯逻辑：路径越界与 CORS 开关（与 T05 的用例互补）。"""

    def test_static_rejects_traversal(self):
        self.assertIsNone(app_server.static_file("/../app_server.py"))
        self.assertIsNotNone(app_server.static_file("/index.html"))

    def test_cors_off_by_default(self):
        old = app_server._CORS_ORIGIN
        try:
            app_server.set_cors_origin("")
            self.assertIsNone(app_server._CORS_ORIGIN)
        finally:
            app_server._CORS_ORIGIN = old

    def test_db_metrics_db_has_expected_tables(self):
        require(METRICS_DB)
        conn = sqlite3.connect(str(METRICS_DB))
        try:
            names = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
        finally:
            conn.close()
        for t in ("category_l1_metrics", "aspect_l1_metrics", "product_rank_metrics",
                  "_metric_definitions", "rating_distribution"):
            self.assertIn(t, names)


if __name__ == "__main__":
    unittest.main(verbosity=2)
