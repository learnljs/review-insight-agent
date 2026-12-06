"""T16 表感知渲染器的单测（纯标准库 unittest，pytest 可收集）。

假 row 取自真实库的一条样本（`PRAGMA table_info` + `LIMIT 1` 读出），
断言三件事：
1. 身份字段按表给对（方面行有方面名、商品行有商品名+编号、画像行有频次档/用户号）；
2. 关键数字原样出现（不加千分位、不改小数位）；
3. 渲染后的整段过得了数字一致性检查（含商品名 / 编号里的数字）。

运行：
    python tests/test_format_rows.py
    pytest tests/test_format_rows.py -q
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from src.agent.format_rows import format_metric_rows, MAX_PRODUCT_NAME  # noqa: E402
from src.agent.guardrail import check_digit_consistency  # noqa: E402


def line(text: str) -> str:
    """只返回第一行（多数用例只有一行）。"""
    return text.split("\n")[0]


def _results(table, rows):
    """造一份 run_agent 风格的工具返回，供数字一致性检查当出处。"""
    return [{"call_id": "call_01", "tool": "query_metrics", "params": {"table": table},
             "ok": True, "result": {"ok": True, "table": table, "rows": rows}}]


class TestIdentityPerTable(unittest.TestCase):
    """任务卡第 2 步的 13 张表 + fallback，逐表验身份与字段。"""

    def test_aspect_l1_shows_aspect_not_only_cat(self):
        row = {"cat_l1": "手机/数码", "aspect": "服务售后", "mentions": 14261,
               "positive": 9027, "negative": 4610, "neutral": 624,
               "positive_rate": 0.6326, "negative_rate": 0.3674, "confident": 1}
        self.assertEqual(
            line(format_metric_rows("aspect_l1_metrics", [row])),
            "- 手机/数码 · 服务售后：提及14261次，差评4610条，差评率0.3674，好评率0.6326")

    def test_aspect_l3_shows_cat_chain(self):
        row = {"cat_l1": "其他", "cat_l2": "鲜花/绿植", "cat_l3": "花种/花苗",
               "aspect": "使用体验", "mentions": 2, "negative": 0, "negative_rate": 0.0,
               "positive_rate": 1.0}
        self.assertEqual(
            line(format_metric_rows("aspect_l3_metrics", [row])),
            "- 其他 / 花种/花苗 · 使用体验：提及2次，差评0条，差评率0，好评率1")

    def test_product_rank_shows_name_id_and_lower_bound(self):
        row = {"product_id": "119465", "product_name": "Apple iPod shuffle",
               "cat_l1": "手机/数码", "total": 740, "negative": 12,
               "negative_rate": 0.0162, "rank_score": 0.972599, "display_flag": "可比较"}
        out = line(format_metric_rows("product_rank_metrics", [row]))
        self.assertEqual(out, "- Apple iPod shuffle（119465）：评分740条，差评12条，"
                              "差评率0.0162，可信下界0.972599")

    def test_product_rank_sample_insufficient_flag(self):
        row = {"product_id": "101304", "product_name": "幽默是一种心态", "total": 1,
               "negative": 0, "negative_rate": 0.0, "rank_score": None,
               "display_flag": "样本不足"}
        out = line(format_metric_rows("product_rank_metrics", [row]))
        self.assertNotIn("可信下界", out)
        self.assertIn("样本不足", out)

    def test_product_name_truncated_but_id_kept(self):
        row = {"product_id": "499125", "product_name": "超长商品名" * 40, "total": 6,
               "negative": 0, "negative_rate": 0.0, "rank_score": 0.5}
        out = line(format_metric_rows("product_rank_metrics", [row]))
        self.assertIn("（499125）", out)
        self.assertNotIn("超长商品名" * 40, out)
        self.assertIn("…", out)
        self.assertLessEqual(out.index("（499125）"), MAX_PRODUCT_NAME + len("- ") + 2)

    def test_truncation_never_splits_a_number(self):
        """商品名切在型号数字中间（`GS200` → `GS2…`）会造出无出处数字，必须整段让开。"""
        row = {"product_id": "61800", "product_name": "飞电池 一电一充套装 适用于C300/C320/GS200",
               "total": 1, "negative": 0, "negative_rate": 0.0, "rank_score": None,
               "display_flag": "样本不足"}
        # 把 48 字截断点精确压在「GS200」的 2 后面：「飞电池 」4 字 + 前缀 41 字 + 「GS2」3 字 = 48
        prefix = "甲" * (48 - 3 - len("飞电池 "))
        row["product_name"] = "飞电池 " + prefix + "GS200"
        out = line(format_metric_rows("product_rank_metrics", [row]))
        self.assertNotIn("GS2…", out)
        self.assertIn("GS…", out)
        answer = "根据指标表：\n" + out
        c = check_digit_consistency(answer, _results("product_rank_metrics", [row]))
        self.assertTrue(c["check_pass"], c)

    def test_aspect_product_shows_name_and_aspect(self):
        row = {"product_id": "499125", "product_name": "AP 奥鹏 移动电源", "cat_l1": "手机/数码",
               "aspect": "外观包装", "mentions": 6, "negative": 0, "negative_rate": 0.0}
        self.assertEqual(
            line(format_metric_rows("aspect_product_metrics", [row])),
            "- AP 奥鹏 移动电源（499125） · 外观包装：提及6次，差评0条，差评率0")

    def test_category_l1_shows_negative_count(self):
        """rank_05「手机数码的差评有多少条」要的是 negative 条数，必须印出来。"""
        row = {"cat_l1": "手机/数码", "total": 46518, "positive": 381217, "negative": 41035,
               "neutral": 3000, "with_comment": 20000, "positive_rate": 0.8711}
        self.assertEqual(
            line(format_metric_rows("category_l1_metrics", [row])),
            "- 手机/数码：总评分46518条，好评381217条，差评41035条，好评率0.8711")

    def test_category_l1_no_negative_rate_column_not_fabricated(self):
        row = {"cat_l1": "图书音像", "total": 4371399, "positive": 3571452, "negative": 315747,
               "positive_rate": 0.9188}
        out = line(format_metric_rows("category_l1_metrics", [row]))
        self.assertNotIn("差评率", out)  # 品类表没这列，不许拿 1-好评率 现算

    def test_category_l3_shows_cat_chain(self):
        row = {"cat_l1": "图书音像", "cat_l2": "文学艺术", "cat_l3": "小说", "total": 572795,
               "positive": 463575, "negative": 42692, "positive_rate": 0.9157}
        self.assertEqual(
            line(format_metric_rows("category_l3_metrics", [row])),
            "- 图书音像 / 小说：总评分572795条，好评463575条，差评42692条，好评率0.9157")

    def test_year_shows_year_and_cat(self):
        row = {"year": 2011, "cat_l1": "图书音像", "total": 18, "negative": 0,
               "positive_rate": 1.0}
        self.assertEqual(
            line(format_metric_rows("year_metrics", [row])),
            "- 2011年 · 图书音像：总评分18条，差评0条，好评率1")

    def test_user_frequency(self):
        row = {"frequency_band": "1次", "users": 615602, "reviews": 615602,
               "user_pct": 0.432124, "review_pct": 0.085467}
        self.assertEqual(
            line(format_metric_rows("user_frequency_metrics", [row])),
            "- 1次：用户615602，用户占比0.432124，评论615602，评论占比0.085467")

    def test_user_loyalty(self):
        rows = [{"metric": "人均评论数", "value": 5.0561},
                {"metric": "总用户数", "value": 1424595.0}]
        self.assertEqual(format_metric_rows("user_loyalty_metrics", rows),
                         "- 人均评论数：值5.0561\n- 总用户数：值1424595")

    def test_rating_distribution(self):
        row = {"rating": 5.0, "count": 4184574, "pct": 0.580962}
        self.assertEqual(line(format_metric_rows("rating_distribution", [row])),
                         "- 5星：条数4184574条，占比0.580962")

    def test_user_profile_shows_user_and_top_cat(self):
        row = {"userId": 135, "reviews": 26180, "avg_rating": 4.3761, "neg_rate": 0.0756,
               "top_cat": "图书音像", "top_cat_n": 26180, "n_cats": 1}
        self.assertEqual(
            line(format_metric_rows("user_profile_metrics", [row])),
            "- 用户135：评论26180条，平均星级4.3761，差评占比0.0756，常买图书音像")

    def test_user_category(self):
        row = {"userId": 15905, "cat_l1": "图书音像", "n": 27}
        self.assertEqual(line(format_metric_rows("user_category_metrics", [row])),
                         "- 用户15905 · 图书音像：评论27条")

    def test_unknown_table_falls_back_without_cat_l1_priority(self):
        """不在 FIELDS 里的表：商品行印商品，不印类目。"""
        row = {"cat_l1": "图书音像", "product_name": "某书", "product_id": "9", "n": 3}
        out = line(format_metric_rows("some_new_table", [row]))
        self.assertTrue(out.startswith("- 某书（9）："), out)
        self.assertIn("3", out)


class TestNumbersUntouched(unittest.TestCase):
    def test_no_thousands_separator_no_percent(self):
        row = {"cat_l1": "图书音像", "total": 4371399, "positive": 1, "negative": 1,
               "positive_rate": 0.9188}
        out = format_metric_rows("category_l1_metrics", [row])
        self.assertIn("4371399", out)
        self.assertNotIn("4,371,399", out)
        self.assertIn("0.9188", out)
        self.assertNotIn("91.88%", out)

    def test_decimal_places_kept(self):
        row = {"product_id": "1", "product_name": "x", "total": 1, "negative": 0,
               "negative_rate": 0.123456789, "rank_score": 0.123456789}
        out = format_metric_rows("product_rank_metrics", [row])
        self.assertIn("0.123456789", out)

    def test_none_values_skipped_and_empty_rows(self):
        row = {"product_id": "1", "product_name": "x", "total": None, "negative": None,
               "negative_rate": None, "rank_score": None}
        self.assertEqual(format_metric_rows("product_rank_metrics", [row]), "")
        self.assertEqual(format_metric_rows("product_rank_metrics", []), "")
        self.assertEqual(format_metric_rows("product_rank_metrics", None), "")


class TestConsistencyWithIdentityText(unittest.TestCase):
    """T16 的连带约束：身份字段里的数字也要能在工具返回里找到出处。"""

    _results = staticmethod(_results)

    def test_product_id_and_name_digits_are_not_orphans(self):
        rows = [{"product_id": "318699", "product_name": "移动电源 12000mAh 充电宝",
                 "cat_l1": "手机/数码", "total": 50, "negative": 9, "negative_rate": 0.18,
                 "rank_score": 0.7}]
        answer = "根据指标表与评论证据：\n" + format_metric_rows("product_rank_metrics", rows) + \
                 "\n\n评论原话：\n- [yf_amazon:1:2]（1星/负面）：用了40页就坏"
        c = check_digit_consistency(answer, self._results("product_rank_metrics", rows))
        self.assertTrue(c["check_pass"], c)
        self.assertEqual(c["orphan_numbers"], [])

    def test_mutated_number_in_product_row_still_fails(self):
        rows = [{"product_id": "318699", "product_name": "x", "total": 50, "negative": 9,
                 "negative_rate": 0.18, "rank_score": 0.7}]
        answer = "根据指标表与评论证据：\n" + \
            format_metric_rows("product_rank_metrics", rows).replace("差评率0.18", "差评率99.9%")
        c = check_digit_consistency(answer, self._results("product_rank_metrics", rows))
        self.assertFalse(c["check_pass"])
        self.assertIn("99.9%", c["orphan_numbers"])

    def test_integer_float_two_spellings_both_accepted(self):
        """库里 1424595.0 / 5.0 印成 1424595 / 5：同一个数，不能被判成无出处。"""
        rows = [{"metric": "总用户数", "value": 1424595.0}, {"metric": "人均评论数", "value": 5.0561}]
        answer = "根据指标表：\n" + format_metric_rows("user_loyalty_metrics", rows)
        c = check_digit_consistency(answer, self._results("user_loyalty_metrics", rows))
        self.assertTrue(c["check_pass"], c)

        rows = [{"rating": 5.0, "count": 4184574, "pct": 0.580962}]
        answer = "根据指标表：\n" + format_metric_rows("rating_distribution", rows)
        c = check_digit_consistency(answer, self._results("rating_distribution", rows))
        self.assertTrue(c["check_pass"], c)

    def test_definitions_text_is_not_a_number_source(self):
        """口径说明长文里的数字不能当出处（出处集合只从数据行来）。"""
        res = self._results("product_rank_metrics", [{"product_id": "1", "product_name": "x",
                                                       "total": 5, "negative": 0}])
        res[0]["result"]["definitions"] = {"t": "正样本 rating>=4，置信 z=1.96"}
        c = check_digit_consistency("根据指标表：\n- x（1）：评分5条，可信下界1.96",
                                    res)
        self.assertFalse(c["check_pass"])
        self.assertIn("1.96", c["orphan_numbers"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
