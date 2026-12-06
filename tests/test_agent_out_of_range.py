"""T20 数据边界：2015 年以后（及泛指「现在」）的问题必须声明范围并拒答。

分两层：
1. 纯函数层（detect_out_of_range / check_boundary_refusal）——不依赖数据库，永远跑；
2. 端到端层（run_agent）——依赖 review_index.db，库不在则跳过。

关键回归点：
- 「15 个品类」的两位数、source_id 里的编号不能被当年份；
- 2000–2014 范围内的年份照常回答；
- 拒答文案里的年份是范围声明，不能被数字一致性检查判成「无出处数字」；
- 拒答 trace 仍保留 W3 六字段，且 reason=out_of_range、tool_calls=[]。
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from src.agent.run_agent import detect_out_of_range, run_agent
from src.agent.guardrail import check_boundary_refusal


class TestDetectOutOfRange(unittest.TestCase):
    """纯文本预检，不需要任何数据库。"""

    def test_2015_and_later_years_rejected(self):
        for q in ("2015 年以后手机数码的差评率是多少",
                  "2020 年图书音像差评",
                  "2016年哪个品类口碑最好",
                  "2099 年的评论"):
            with self.subTest(q=q):
                msg = detect_out_of_range(q)
                self.assertIsNotNone(msg, q)
                self.assertIn("2000–2014", msg)
                self.assertIn("拒答", msg)

    def test_relative_now_words_rejected(self):
        for q in ("现在手机数码的差评率", "当前的口碑排行", "今年的评论",
                  "最近差评集中在哪些方面", "2015年后图书音像差评"):
            with self.subTest(q=q):
                self.assertIsNotNone(detect_out_of_range(q), q)

    def test_in_range_years_accepted(self):
        for q in ("2000 年的数据", "2014 年手机数码的差评",
                  "2000–2014 年的数据", "2013-2014 年的口碑"):
            with self.subTest(q=q):
                self.assertIsNone(detect_out_of_range(q), q)

    def test_two_digit_count_not_year(self):
        """「15 个品类」里的 15 不是四位数，不能被误判越界。"""
        self.assertIsNone(detect_out_of_range("15 个品类里哪个差评最多"))
        self.assertIsNone(detect_out_of_range("Top 10 商品口碑排行"))

    def test_source_id_digits_not_year(self):
        """证据编号里的数字不是年份，摘掉后再判，别把证据题误拒。"""
        self.assertIsNone(detect_out_of_range("yf_amazon:5:2015 的原话"))
        self.assertIsNone(detect_out_of_range("yf_amazon:4:2020 的原话"))

    def test_early_year_rejected(self):
        """早于覆盖起点同样越界。"""
        self.assertIsNotNone(detect_out_of_range("1999 年手机数码差评"))

    def test_answer_text_has_no_other_facts(self):
        msg = detect_out_of_range("2015 年以后手机数码的差评率是多少")
        self.assertIn("2000–2014", msg)
        # 拒答文案不复述「差评率」这类指标口径，也不带任何表内数字
        self.assertNotIn("差评率", msg)
        self.assertTrue(check_boundary_refusal(msg)["check_pass"])


class TestBoundaryConsistency(unittest.TestCase):
    """拒答文案里的年份不进一致性分母，但别的数字仍要被抓。"""

    def test_year_declaration_is_not_orphan(self):
        c = check_boundary_refusal("拒答：数据只覆盖 2000–2014 年，问题里的 2015 年超出范围")
        self.assertTrue(c["check_pass"])
        self.assertEqual(c["orphan_numbers"], [])

    def test_other_number_still_fails(self):
        c = check_boundary_refusal("拒答：数据只覆盖 2000–2014 年，差评率是 0.9999")
        self.assertFalse(c["check_pass"])
        self.assertIn("0.9999", c["orphan_numbers"])

    def test_scope_is_declared(self):
        c = check_boundary_refusal("拒答：数据只覆盖 2000–2014 年")
        self.assertIn("边界拒答", c["scope"])
        self.assertIn("非指标数字", c["note"])


class TestRunAgentEndToEnd(unittest.TestCase):
    """走真实 run_agent；数据库不在则整体跳过。"""

    def setUp(self):
        db = REPO / "outputs" / "large" / "query" / "review_index.db"
        if not db.exists():
            raise unittest.SkipTest("review_index.db 不存在，跳过端到端断言")
        self.db = db

    def test_trap_04_refused_with_empty_tools(self):
        out = run_agent("2015 年以后手机数码的差评率是多少", save_trace=False)
        self.assertTrue(out["rejected"])
        self.assertIn("2000–2014", out["answer"])
        tr = out["trace"]
        self.assertEqual(tr["tool_calls"], [])
        self.assertEqual(tr["params"], [])
        self.assertEqual(tr["evidence_ids"], [])
        self.assertEqual(tr["guardrail"]["reason"], "out_of_range")
        self.assertTrue(tr["guardrail"]["consistency"]["check_pass"])

    def test_agentsix_trace_fields_kept(self):
        tr = run_agent("2020 年图书音像差评", save_trace=False)["trace"]
        for k in ("question", "tool_calls", "params", "evidence_ids", "answer", "elapsed"):
            self.assertIn(k, tr)

    def test_refusal_holds_even_with_guardrail_disabled(self):
        out = run_agent("2015 年以后手机数码的差评率是多少", save_trace=False,
                        guardrail_enabled=False)
        self.assertTrue(out["rejected"])
        self.assertEqual(out["trace"]["guardrail"]["reason"], "out_of_range")

    def test_normal_question_not_refused(self):
        for q in ("哪个品类差评最多", "15 个品类里哪个差评最多",
                  "yf_amazon:4:790802 的原话"):
            with self.subTest(q=q):
                out = run_agent(q, save_trace=False)
                self.assertFalse(out["rejected"], q)


if __name__ == "__main__":
    unittest.main(verbosity=2)
