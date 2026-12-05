"""工具层回归：参数校验（不拼 SQL、不放过非法值）+ 少量真库读取。

与 T05 的关系：`tests/test_t05_bugfix_pack.py` 验的是「修过的 bug 不再出现」
（补 `其他` 类目、`cat_l1` 白名单、路径越界、CORS、画像缓存）；本文件验的是
**契约本身**——白名单、上限、类型、必须成对出现的参数。

命名约定：方法名带 `db` 的是要读真实 `metrics.db` / `review_index.db` 的用例，
CI 里用 `pytest -k "not db"` 只跑纯校验那部分。

运行：python tests/test_tools.py ｜ pytest tests/test_tools.py -q
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from src.tools.query_metrics import query_metrics, QueryMetricsError
from src.tools.search_reviews import search_reviews, SearchReviewsError
from src.tools.get_evidence import get_evidence, GetEvidenceError

METRICS_DB = REPO / "outputs" / "large" / "query" / "metrics.db"
INDEX_DB = REPO / "outputs" / "large" / "query" / "review_index.db"


def require(*paths):
    """缺库就跳过，不让没数据的环境红一片。"""
    missing = [str(p) for p in paths if not p.exists()]
    if missing:
        raise unittest.SkipTest("缺少数据文件：" + "、".join(missing))


class TestQueryMetricsValidation(unittest.TestCase):
    """能在连库之前就拦住的非法参数（纯校验，不需要库）。"""

    def test_table_not_whitelisted(self):
        for bad in ("users", "sqlite_master", "category_l1_metrics; DROP TABLE x"):
            with self.subTest(table=bad):
                with self.assertRaises(QueryMetricsError):
                    query_metrics(bad)

    def test_limit_out_of_range(self):
        for bad in (0, 101, -1):
            with self.subTest(limit=bad):
                with self.assertRaises(QueryMetricsError):
                    query_metrics("category_l1_metrics", limit=bad)

    def test_limit_wrong_type(self):
        for bad in ("10", 10.5, True, None):
            with self.subTest(limit=bad):
                with self.assertRaises(QueryMetricsError):
                    query_metrics("category_l1_metrics", limit=bad)

    def test_dimension_not_whitelisted(self):
        with self.assertRaises(QueryMetricsError):
            query_metrics("category_l1_metrics", dimension="password", value="x")


class TestQueryMetricsAgainstDb(unittest.TestCase):
    """要读真实库的用例：列存在性、三级类目成对、排序字段落在表里。"""

    def setUp(self):
        require(METRICS_DB)

    def test_db_dimension_without_value(self):
        with self.assertRaises(QueryMetricsError):
            query_metrics("category_l1_metrics", dimension="cat_l1")

    def test_db_extra_filter_bad_identifier(self):
        # 键会拼进 SQL 的列名位置，必须是合法标识符；值走占位符
        with self.assertRaises(QueryMetricsError):
            query_metrics("category_l1_metrics", extra_filters={"cat_l1 OR 1=1": "x"})

    def test_db_extra_filter_unknown_column(self):
        with self.assertRaises(QueryMetricsError):
            query_metrics("category_l1_metrics", extra_filters={"no_such_col": "x"})

    def test_db_cat_l3_without_l1(self):
        with self.assertRaises(QueryMetricsError) as ctx:
            query_metrics("aspect_l3_metrics", dimension="cat_l3", value="投资理财")
        self.assertIn("cat_l1", str(ctx.exception))

    def test_db_cat_l3_with_l1_ok(self):
        res = query_metrics("aspect_l3_metrics", dimension="cat_l3", value="投资理财",
                            extra_filters={"cat_l1": "图书音像"}, limit=5)
        self.assertTrue(res["ok"])
        self.assertGreater(res["row_count"], 0)

    def test_db_order_by_whitelisted_but_absent(self):
        # `mentions` 在排序白名单里，但品类表没有这一列 —— 必须拒，
        # 不能因为「名字合法」就拼出 SQL 让 SQLite 报语法错。
        # （选 mentions 而不是 negative_rate：后者将来可能被加进品类表，断言会误伤。）
        with self.assertRaises(QueryMetricsError) as ctx:
            query_metrics("category_l1_metrics", order_by="mentions")
        self.assertIn("不在表", str(ctx.exception))

    def test_db_order_by_unknown(self):
        with self.assertRaises(QueryMetricsError):
            query_metrics("category_l1_metrics", order_by="evil_column")

    def test_db_dimension_value_missing(self):
        with self.assertRaises(QueryMetricsError):
            query_metrics("category_l1_metrics", dimension="cat_l1", value="不存在的类目")

    def test_db_query_returns_rows_and_definitions(self):
        res = query_metrics("category_l1_metrics", order_by="positive_rate",
                            desc=False, limit=3)
        self.assertTrue(res["ok"])
        self.assertEqual(res["row_count"], 3)
        self.assertEqual(len(res["rows"]), 3)
        self.assertTrue(res["definitions"], "口径说明不能为空")
        # 升序必须真的升序，防「参数传了但没生效」
        rates = [r["positive_rate"] for r in res["rows"]]
        self.assertEqual(rates, sorted(rates))

    def test_db_wilson_order_only_where_column_exists(self):
        """T11 把 Wilson 下界放进 SQL 排序白名单：能排序的表必须真有序，
        没有该列的表仍然要拒——「名字合法」不等于「列存在」。"""
        res = query_metrics("category_l1_metrics", order_by="wilson_lower",
                            desc=True, limit=5)
        lows = [r["wilson_lower"] for r in res["rows"]]
        self.assertEqual(lows, sorted(lows, reverse=True))
        with self.assertRaises(QueryMetricsError):
            query_metrics("product_metrics", order_by="wilson_lower")


class TestSearchReviewsValidation(unittest.TestCase):
    """校验在分词之前就完成，所以这些用例不碰库。"""

    def test_empty_query(self):
        for bad in ("", "   "):
            with self.subTest(query=repr(bad)):
                with self.assertRaises(SearchReviewsError):
                    search_reviews(bad)

    def test_query_too_long(self):
        with self.assertRaises(SearchReviewsError):
            search_reviews("差" * 201)

    def test_aspect_not_in_dictionary(self):
        with self.assertRaises(SearchReviewsError):
            search_reviews("差评", aspect="价格")

    def test_top_k_out_of_range(self):
        for bad in (0, 21, -3):
            with self.subTest(top_k=bad):
                with self.assertRaises(SearchReviewsError):
                    search_reviews("差评", top_k=bad)

    def test_label_out_of_range(self):
        with self.assertRaises(SearchReviewsError):
            search_reviews("差评", label=3)

    def test_year_out_of_range(self):
        for bad in (1999, 2015):
            with self.subTest(year=bad):
                with self.assertRaises(SearchReviewsError):
                    search_reviews("差评", year=bad)


class TestSearchReviewsAgainstDb(unittest.TestCase):
    def setUp(self):
        require(METRICS_DB, INDEX_DB)

    def test_db_cat_l1_not_in_whitelist(self):
        with self.assertRaises(SearchReviewsError) as ctx:
            search_reviews("差评", cat_l1="耳机")
        self.assertIn("白名单", str(ctx.exception))

    def test_db_search_returns_source_ids(self):
        res = search_reviews("差评", top_k=3, label=0, cat_l1="手机/数码",
                             aspect="服务售后")
        self.assertTrue(res["ok"])
        self.assertGreaterEqual(res["found"], 1)
        for r in res["reviews"]:
            self.assertRegex(r["source_id"], r"^yf_amazon:\d+:\d+$")
            self.assertEqual(r["label"], 0)


class TestGetEvidenceValidation(unittest.TestCase):
    def test_empty_list(self):
        with self.assertRaises(GetEvidenceError):
            get_evidence([])

    def test_not_a_list(self):
        with self.assertRaises(GetEvidenceError):
            get_evidence("yf_amazon:1:1")

    def test_too_many_ids(self):
        with self.assertRaises(GetEvidenceError):
            get_evidence([f"yf_amazon:1:{i}" for i in range(21)])

    def test_bad_id_format(self):
        for bad in ("abc", "yf_amazon:1", "1:2:3"):
            with self.subTest(sid=bad):
                with self.assertRaises(GetEvidenceError):
                    get_evidence([bad])


class TestGetEvidenceAgainstDb(unittest.TestCase):
    def setUp(self):
        require(INDEX_DB)

    def test_db_known_id_returns_text(self):
        res = get_evidence(["yf_amazon:5:748549"])
        self.assertTrue(res["ok"])
        self.assertTrue(res["evidence"], "已知编号应取回原文")
        item = res["evidence"][0]
        self.assertEqual(item["source_id"], "yf_amazon:5:748549")
        self.assertIn("rating", item)

    def test_db_missing_id_reported_not_fabricated(self):
        res = get_evidence(["yf_amazon:9:999999999"])
        self.assertTrue(res["ok"])
        self.assertFalse(res["evidence"], "不存在的编号不能编出原文")
        self.assertIn("yf_amazon:9:999999999", res["missing"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
