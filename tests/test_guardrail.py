"""T10 护栏纯函数的回归 + 变异测试。

纯标准库 unittest（pytest 装了也能直接收集）。

要证明三件事：
1. **不是恒真**：往答案里注入一个不在工具返回里的数字，`check_pass` 必须变成 False；
2. **不误报**：评论原话里的数字（如「40页」）不计入一致性检查，不制造假阳性；
3. **洞 1 真的补上了**：检索工具报错/未调用而指标成功时，改造前会「只有数字、没有编号」
   照常输出，改造后必须走降级（`degraded=True` + 答案前有说明），而不是冒充有证据。

运行：
    python tests/test_guardrail.py
    pytest tests/test_guardrail.py -q
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from src.agent import guardrail as g

ROLE = {"header": "根据指标表与评论证据：", "note": ""}
ROLE_NOTE = {"header": "以下是相关指标数据与原文证据（供问题定位与优先级判断）：",
             "note": "（本数据仅反映评论，选品请结合销量与价格信息）"}


def metric_result(rows, table="category_l1_metrics"):
    return {"call_id": "call_01", "tool": "query_metrics", "params": {},
            "ok": True, "result": {"ok": True, "table": table, "rows": rows}}


def evidence_result(reviews):
    return {"call_id": "call_02", "tool": "search_reviews", "params": {},
            "ok": True, "result": {"ok": True, "reviews": reviews}}


def metric_part(rows):
    """复刻 run_agent 的指标段文案（数字原样）。"""
    lines = []
    for row in rows:
        lines.append(f"- {row['cat_l1']}：共{row['total']}条，差评率{row['negative_rate']}")
    return "\n".join(lines)


ROWS = [{"cat_l1": "手机/数码", "total": 46518, "negative_rate": 0.0721}]


class TestDigitConsistency(unittest.TestCase):
    def setUp(self):
        self.results = [metric_result(ROWS),
                        evidence_result([{"source_id": "yf_amazon:1:2",
                                          "text": "电池不行，用了40页就掉电", "rating": 1,
                                          "label": 0}])]
        self.answer = ROLE["header"] + "\n" + metric_part(ROWS) + \
            "\n\n评论原话：\n- [yf_amazon:1:2]（1星/负面）：电池不行，用了40页就掉电"

    def test_normal_answer_passes(self):
        c = g.check_digit_consistency(self.answer, self.results)
        self.assertTrue(c["check_pass"], c)
        self.assertEqual(c["orphan_numbers"], [])

    def test_mutation_injected_number_fails(self):
        """变异测试：注入 99.9% —— 工具没返回过这个数，必须判不通过。"""
        mutated = self.answer.replace("差评率0.0721", "差评率99.9%")
        c = g.check_digit_consistency(mutated, self.results)
        self.assertFalse(c["check_pass"])
        self.assertIn("99.9%", c["orphan_numbers"])

    def test_number_only_in_comment_quote_not_flagged(self):
        """评论原话里的 40 不是 Agent 造的数字 → 不制造假阳性。"""
        c = g.check_digit_consistency(self.answer, self.results)
        self.assertNotIn("40", c["answer_numbers"])
        self.assertTrue(c["check_pass"])

    def test_no_metric_return_means_all_answer_numbers_are_orphans(self):
        """没有 query_metrics 返回时，答案里任何数字都无出处。"""
        c = g.check_digit_consistency(self.answer, [])
        self.assertFalse(c["check_pass"])
        self.assertIn("0.0721", c["orphan_numbers"])

    def test_source_id_digits_ignored(self):
        """编号里的数字（yf_amazon:1:2）不能被当成答案数字。"""
        c = g.check_digit_consistency("见 [yf_amazon:6:704157] 这条", [])
        self.assertEqual(c["answer_numbers"], [])


class TestDecide(unittest.TestCase):
    def test_metrics_and_citation_ok(self):
        parts = [metric_part(ROWS), "评论原话：\n- [yf_amazon:1:2]（1星/负面）：差"]
        d = g.decide(parts, [metric_result(ROWS)], [evidence_result([{"source_id": "yf_amazon:1:2"}])],
                     ["yf_amazon:1:2"], False, ROLE)
        self.assertEqual(d["reason"], "ok")
        self.assertFalse(d["rejected"])
        self.assertFalse(d["degraded"])
        self.assertIn("以上数字的证据片段见下列 source_id", d["answer"])

    def test_metrics_without_citation_degrades(self):
        """洞 1：有指标、无编号 → 降级，不是正常通过。"""
        d = g.decide([metric_part(ROWS)], [metric_result(ROWS)], [], [], False, ROLE)
        self.assertTrue(d["degraded"])
        self.assertFalse(d["rejected"])
        self.assertEqual(d["reason"], "metrics_without_citation")
        self.assertTrue(d["answer"].startswith(g.DEGRADE_PREFIX))
        self.assertNotIn("yf_amazon:", d["answer"])

    def test_evidence_tool_errored_still_degrades(self):
        """检索工具报错（ok=False）→ evidence_results 为空 → 也必须降级，不能静默输出。"""
        failed = {"call_id": "call_02", "tool": "search_reviews", "params": {},
                  "ok": False, "error": "boom"}
        results = [metric_result(ROWS), failed]
        metric_results = [r for r in results if r["tool"] == "query_metrics" and r.get("ok")]
        evidence_results = [r for r in results if r["tool"] in ("search_reviews", "get_evidence")
                            and r.get("ok")]
        d = g.decide([metric_part(ROWS)], metric_results, evidence_results, [], False, ROLE)
        self.assertTrue(d["degraded"])
        self.assertEqual(d["reason"], "metrics_without_citation")

    def test_evidence_without_id_rejects(self):
        d = g.decide([metric_part(ROWS)], [metric_result(ROWS)],
                     [evidence_result([{"text": "无编号"}])], [], False, ROLE)
        self.assertTrue(d["rejected"])
        self.assertEqual(d["reason"], "evidence_without_id")

    def test_no_evidence_no_metrics_rejects(self):
        d = g.decide([], [], [evidence_result([])], [], True, ROLE)
        self.assertTrue(d["rejected"])
        self.assertEqual(d["reason"], "no_evidence_no_metrics")

    def test_empty_results_rejects(self):
        d = g.decide([], [], [], [], False, ROLE)
        self.assertTrue(d["rejected"])
        self.assertEqual(d["reason"], "empty_results")

    def test_guardrail_disabled_keeps_baseline_behaviour(self):
        """W4 对照组：关护栏时行为与改造前一致（不拒答、不降级、给基线说明）。"""
        d = g.decide([], [], [], [], False, ROLE, guardrail_enabled=False)
        self.assertFalse(d["rejected"])
        self.assertFalse(d["degraded"])
        self.assertEqual(d["reason"], "guardrail_disabled")
        self.assertEqual(d["answer"], g.BASELINE_TEXT)

    def test_guardrail_disabled_with_parts_no_citation_line(self):
        parts = [metric_part(ROWS)]
        d = g.decide(parts, [metric_result(ROWS)], [], [], False, ROLE,
                     guardrail_enabled=False)
        self.assertFalse(d["degraded"])
        self.assertNotIn("以上数字的证据片段", d["answer"])

    def test_role_note_appended_after_degrade(self):
        d = g.decide([metric_part(ROWS)], [metric_result(ROWS)], [], [], False, ROLE_NOTE)
        self.assertTrue(d["answer"].startswith(g.DEGRADE_PREFIX))
        self.assertTrue(d["answer"].endswith(ROLE_NOTE["note"]))


class TestEndToEndThroughRunAgent(unittest.TestCase):
    """不只测纯函数：走一遍真实 run_agent，证明接线正确（需要 2.5GB 双库）。"""

    def setUp(self):
        db = REPO / "outputs" / "large" / "query" / "review_index.db"
        if not db.exists():
            raise unittest.SkipTest("review_index.db 不存在，跳过端到端断言")
        from src.agent.run_agent import run_agent
        self.run_agent = run_agent

    def test_normal_question_not_degraded(self):
        out = self.run_agent("哪个品类差评最多", save_trace=False)
        gr = out["trace"]["guardrail"]
        self.assertFalse(gr["degraded"])
        self.assertFalse(gr["rejected"])
        self.assertEqual(gr["reason"], "ok")
        self.assertTrue(out["trace"]["evidence_ids"])

    def test_trap_question_rejected(self):
        out = self.run_agent("zzzqwxvv 吗", save_trace=False)
        gr = out["trace"]["guardrail"]
        self.assertTrue(gr["rejected"])
        self.assertFalse(gr["degraded"])
        self.assertEqual(gr["reason"], "no_evidence_no_metrics")

    def test_six_trace_fields_kept(self):
        out = self.run_agent("哪个品类差评最多", save_trace=False)
        tr = out["trace"]
        for k in ("question", "tool_calls", "params", "evidence_ids", "answer", "elapsed"):
            self.assertIn(k, tr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
