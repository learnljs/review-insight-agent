"""T05 小 bug 修复包的回归测试。

纯标准库 unittest（当前环境未装 pytest，T12 再统一装），pytest 装了也能直接收集。

覆盖 5 项：
1. 计划器 15 个一级类目都能识别（含「其他」），且「其他方面」不误命中「其他」；
2. search_reviews 的 cat_l1 枚举校验：非法值明确抛错，指标库缺失也明确抛错；
3. 静态文件路径越界：`../web-evil/` 同前缀兄弟目录被拦，正常文件放行；
4. 画像标题缓存：连续 10 次只读一次 profile-data.json；
5. CORS 默认关闭（不发 Access-Control-Allow-Origin）。

运行：python tests/test_t05_bugfix_pack.py
"""

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from src.agent import planner
from src.tools import search_reviews as sr
from scripts import app_server

CATS_DB = REPO / "outputs" / "large" / "query" / "metrics.db"


def _db_categories():
    """从指标库读 15 个一级类目；库不在就跳过（CI 里没有 2.5GB 库）。"""
    if not CATS_DB.exists():
        raise unittest.SkipTest("metrics.db 不存在，跳过需要真实库的断言")
    conn = sqlite3.connect(str(CATS_DB))
    try:
        return sorted(r[0] for r in conn.execute(
            "SELECT DISTINCT cat_l1 FROM category_l1_metrics"))
    finally:
        conn.close()


class TestPlannerCategories(unittest.TestCase):
    def test_alias_keys_match_db(self):
        """L1_ALIASES 的键必须与库里 15 个一级类目一一对应。"""
        self.assertEqual(sorted(planner.L1_ALIASES), _db_categories())

    def test_db_all_categories_detected(self):
        """15 个类目问句都能识别；「其他」用明确说法（其他类目）。"""
        for cat in _db_categories():
            question = ("其他类目的差评集中在哪些方面" if cat == "其他"
                        else f"{cat}的差评集中在哪些方面")
            with self.subTest(cat=cat):
                self.assertEqual(planner.detect_l1(question), cat)

    def test_generic_other_word_not_matched(self):
        """「其他方面」是泛指方面，不能被当成「其他」类目。"""
        for q in ("其他方面怎么样", "其他问题有哪些", "还有没有其他"):
            with self.subTest(question=q):
                self.assertIsNone(planner.detect_l1(q))


class TestCatL1Validation(unittest.TestCase):
    def setUp(self):
        # 依赖真实指标库：没有就跳过，不把「环境缺数据」报成「代码坏了」
        if not CATS_DB.exists():
            self.skipTest("metrics.db 不存在")

    def tearDown(self):
        sr._ALLOWED_CAT_L1 = None      # 每个用例后恢复，避免污染其它调用

    def test_db_whitelist_matches_db(self):
        self.assertEqual(sorted(sr.allowed_cat_l1()), _db_categories())

    def test_db_invalid_cat_raises(self):
        with self.assertRaises(sr.SearchReviewsError):
            sr.search_reviews("差评", top_k=3, cat_l1="不存在的类目")

    def test_db_valid_cat_passes_validation(self):
        res = sr.search_reviews("差评", top_k=1, cat_l1="手机/数码")
        self.assertTrue(res["ok"])
        self.assertLessEqual(res["found"], 1)

    def test_db_missing_db_raises_explicitly(self):
        """指标库读不到时必须报错，不能静默放过校验。"""
        sr._ALLOWED_CAT_L1 = None
        with mock.patch.object(sr, "CATEGORY_DB", Path("no/such/metrics.db")):
            with self.assertRaises(sr.SearchReviewsError):
                sr.allowed_cat_l1()
        sr._ALLOWED_CAT_L1 = None
        self.assertEqual(len(sr.allowed_cat_l1()), 15)


class TestStaticPath(unittest.TestCase):
    def test_normal_file_ok(self):
        self.assertIsNotNone(app_server.static_file("/index.html"))

    def test_sibling_prefix_blocked(self):
        """复现旧 bug：web-evil/ 与 web/ 前缀相同，startswith 判断会放过。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            web = root / "web"
            web.mkdir()
            (web / "index.html").write_text("ok", encoding="utf-8")
            evil = root / "web-evil"
            evil.mkdir()
            (evil / "secret.txt").write_text("secret", encoding="utf-8")
            with mock.patch.object(app_server, "STATIC", web):
                self.assertIsNotNone(app_server.static_file("/index.html"))
                self.assertIsNone(app_server.static_file("/../web-evil/secret.txt"))
                self.assertIsNone(app_server.static_file("/../web/x/y.txt"))

    def test_traversal_blocked(self):
        self.assertIsNone(app_server.static_file("/../app_server.py"))
        self.assertIsNone(app_server.static_file("/../../项目现状梳理.md"))


class TestProfileTitlesCache(unittest.TestCase):
    def setUp(self):
        app_server._PROFILE_TITLES.update(mtime=None, data={}, reads=0, hits=0)

    def tearDown(self):
        app_server._PROFILE_TITLES.update(mtime=None, data={}, reads=0, hits=0)

    def test_repeated_calls_read_file_once(self):
        first = app_server._sample_titles()
        self.assertTrue(first, "profile-data.json 应能解析出标题")
        for _ in range(9):
            app_server._sample_titles()
        self.assertEqual(app_server._PROFILE_TITLES["reads"], 1)
        self.assertEqual(app_server._PROFILE_TITLES["hits"], 9)

    def test_mtime_change_invalidates(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "profile-data.json").write_text(
                '{"typical_users": {"g": [{"userId": 1, "sample_title": "a"}]}}',
                encoding="utf-8")
            with mock.patch.object(app_server, "STATIC", root):
                self.assertEqual(app_server._sample_titles(), {1: "a"})
                # 改文件后 mtime 变，应重新读
                (root / "profile-data.json").write_text(
                    '{"typical_users": {"g": [{"userId": 2, "sample_title": "b"}]}}',
                    encoding="utf-8")
                import os
                os.utime(root / "profile-data.json",
                         ns=(app_server._PROFILE_TITLES["mtime"] + 10**9,) * 2)
                self.assertEqual(app_server._sample_titles(), {2: "b"})
                self.assertEqual(app_server._PROFILE_TITLES["reads"], 2)


class TestCorsDefaultOff(unittest.TestCase):
    def test_default_no_header(self):
        app_server.set_cors_origin("")
        self.assertIsNone(app_server._CORS_ORIGIN)

    def test_explicit_origin(self):
        app_server.set_cors_origin("http://127.0.0.1:3000")
        self.assertEqual(app_server._CORS_ORIGIN, "http://127.0.0.1:3000")
        app_server.set_cors_origin("")


if __name__ == "__main__":
    unittest.main(verbosity=2)
