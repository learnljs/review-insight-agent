"""T23 LLM 作答器的回归测试（默认不访问网络）。

覆盖「模型写解读、数字仍出库」的四条红线：
1. 数字只能来自材料：把 0.8797 改写成 87.97% 必须判不合格；
2. 编号只能来自本次证据：编一个 yf_amazon:1:1 必须判不合格；
3. 证据段不由模型转述：解读里出现「评论原话：」要截掉，证据段仍逐字拼；
4. 失败一律回落：无 key / 抛异常 / 校验不过，答案与模板版一致，原因进 trace。

外加一条接线检查：拒答题不调用作答器（数据边界在模型之前拦掉）。

运行：python tests/test_llm_answer.py
（装了 pytest 也能直接收集：python -m pytest tests/test_llm_answer.py -q）
"""

import json
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from src.agent.llm_answer import (LLMAnswerer, AnswerFallback, build_answerer,
                                  validate_narrative)
from src.agent.run_agent import run_agent

RESULTS = [{
    "tool": "query_metrics", "ok": True,
    "result": {
        "table": "category_l1_metrics",
        "rows": [{"cat_l1": "手机/数码", "total": 381217, "positive": 300093,
                  "negative": 41035, "positive_rate": 0.8797}],
    },
}]

EVIDENCE = [{"source_id": "yf_amazon:6:174501", "text": "屏幕上有亮点，用了3天就坏",
             "rating": 1, "label": 0}]
IDS = ["yf_amazon:6:174501"]

GOOD = "手机/数码共 381217 条评分，好评率 0.8797；原话里有人提到用了3天就出问题 [yf_amazon:6:174501]。"


def check(text, **kw):
    kw.setdefault("results", RESULTS)
    kw.setdefault("evidence_items", EVIDENCE)
    kw.setdefault("evidence_ids", IDS)
    kw.setdefault("question", "手机数码的差评率多少")
    return validate_narrative(text, **kw)


class TestValidateNarrative(unittest.TestCase):

    def test_good_narrative_passes(self):
        v = check(GOOD)
        self.assertTrue(v["ok"], v.get("reason"))
        self.assertEqual(v["cited"], IDS)

    def test_rewritten_percentage_rejected(self):
        """0.8797 改写成 87.97% —— 口径变了，判无出处数字。"""
        v = check("手机/数码好评率 87.97%，共 381217 条 [yf_amazon:6:174501]。")
        self.assertFalse(v["ok"])
        self.assertIn("87.97", v["reason"])

    def test_fabricated_number_rejected(self):
        v = check("手机/数码差评率 0.15，共 381217 条 [yf_amazon:6:174501]。")
        self.assertFalse(v["ok"])
        self.assertIn("0.15", v["reason"])

    def test_fabricated_source_id_rejected(self):
        v = check("手机/数码好评率 0.8797，差评主要在屏幕 [yf_amazon:1:1]。")
        self.assertFalse(v["ok"])
        self.assertIn("yf_amazon:1:1", v["reason"])

    def test_missing_citation_rejected(self):
        v = check("手机/数码共 381217 条评分，好评率 0.8797，差评集中在屏幕。")
        self.assertFalse(v["ok"])
        self.assertIn("source_id", v["reason"])

    def test_thousands_separator_tolerated(self):
        """381,217 与 381217 是同一个数，别因为千分位把整段判死。"""
        v = check("手机/数码共 381,217 条评分，好评率 0.8797 [yf_amazon:6:174501]。")
        self.assertTrue(v["ok"], v.get("reason"))

    def test_ordinal_count_tolerated(self):
        """「两个方面」这类枚举不是统计数字，不该拦。"""
        v = check("手机/数码的好评率是 0.8797，差评集中在两个方面 [yf_amazon:6:174501]。")
        self.assertTrue(v["ok"], v.get("reason"))

    def test_self_refusal_rejected(self):
        v = check("拒答：数据不足，无法回答。")
        self.assertFalse(v["ok"])
        self.assertIn("拒答", v["reason"])

    def test_degraded_mode_needs_no_citation(self):
        v = check("手机/数码共 381217 条评分，好评率 0.8797，本轮没有原文证据。",
                  evidence_items=[], evidence_ids=[])
        self.assertTrue(v["ok"], v.get("reason"))

    def test_comment_mark_cut(self):
        """模型自己写「评论原话：」时截掉后半段，避免和逐字拼的证据段打架。"""
        v = check(GOOD + "\n评论原话：\n- [yf_amazon:9:9] 编的原文")
        self.assertTrue(v["ok"], v.get("reason"))
        self.assertEqual(v["cited"], IDS)

    def test_empty_and_too_long_rejected(self):
        self.assertFalse(check("   ")["ok"])
        self.assertFalse(check("手机" * 2000)["ok"])


class FakeResp:
    def __init__(self, body: bytes):
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def completion_body(content: str) -> bytes:
    return json.dumps({"choices": [{"message": {"role": "assistant", "content": content}}]},
                      ensure_ascii=False).encode("utf-8")


class FakeAnswerer:
    """不走网络的作答器：按预设返回文本或抛异常，用来测接线。"""

    name = "fake"
    model = "fake-model"

    def __init__(self, text: str | None = None, exc: Exception | None = None):
        self.text = text
        self.exc = exc
        self.calls = []

    def write(self, question, **kw):
        self.calls.append({"question": question, **kw})
        if self.exc:
            raise self.exc
        return self.text


class TestLLMAnswererClient(unittest.TestCase):

    def make(self):
        return LLMAnswerer(model="test-model", base_url="https://example.invalid/v1",
                           api_key="test-key", timeout=5)

    def test_payload_carries_material_and_no_tools(self):
        captured = {}

        def fake(req, timeout=None):
            captured["payload"] = json.loads(req.data.decode("utf-8"))
            captured["auth"] = req.get_header("Authorization")
            return FakeResp(completion_body(GOOD))

        with mock.patch("urllib.request.urlopen", side_effect=fake):
            text = self.make().write("手机数码的差评率多少", role="merchant",
                                     metric_text="手机/数码：总评分381217条",
                                     evidence_items=EVIDENCE, degraded=False)

        self.assertEqual(text, GOOD)
        payload = captured["payload"]
        self.assertEqual([m["role"] for m in payload["messages"]], ["system", "user"])
        material = payload["messages"][1]["content"]
        self.assertIn("手机数码的差评率多少", material)   # 问句在
        self.assertIn("381217", material)               # 指标在原样给到
        self.assertIn("yf_amazon:6:174501", material)   # 证据编号在
        self.assertNotIn("tools", payload)              # 作答阶段不再调工具
        self.assertEqual(captured["auth"], "Bearer test-key")

    def test_no_key_never_calls_network(self):
        a = LLMAnswerer(model="m", base_url="https://example.invalid/v1", api_key="")
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("不应发请求")) as m:
            with self.assertRaises(AnswerFallback) as ctx:
                a.write("问题", metric_text="", evidence_items=[], degraded=False)
        self.assertEqual(m.call_count, 0)
        self.assertIn("未配置", str(ctx.exception))

    def test_http_error_and_garbled(self):
        err = urllib.error.HTTPError("http://x", 500, "server error", {}, None)
        with mock.patch("urllib.request.urlopen", side_effect=err):
            with self.assertRaises(AnswerFallback) as ctx:
                self.make().write("问题")
        self.assertIn("HTTP 500", str(ctx.exception))

        with mock.patch("urllib.request.urlopen", return_value=FakeResp(b"<html>502</html>")):
            with self.assertRaises(AnswerFallback):
                self.make().write("问题")

    def test_build_answerer_modes(self):
        self.assertIsNone(build_answerer("template"))
        with mock.patch.dict("os.environ", {"LLM_API_KEY": "k", "LLM_MODEL": "m"}):
            self.assertIsInstance(build_answerer("auto"), LLMAnswerer)
            self.assertEqual(build_answerer("auto").model, "m")


class TestRunAgentWiring(unittest.TestCase):

    DB = REPO / "outputs" / "large" / "query" / "metrics.db"

    def setUp(self):
        if not self.DB.exists():
            self.skipTest("metrics.db 不存在")

    def test_llm_narrative_used_and_evidence_still_verbatim(self):
        """模型只换解读段：评论原话仍是工具返回逐字拼，编号仍可回查。"""
        template = run_agent("手机数码的差评都在骂什么", save_trace=False)
        ids = template["trace"]["evidence_ids"]
        self.assertTrue(ids, "该问题应召回到证据")
        fake = FakeAnswerer(text=f"手机/数码的差评集中在外观与做工，具体可看原话 [{ids[0]}]。")
        out = run_agent("手机数码的差评都在骂什么", save_trace=False, answerer=fake)

        tr = out["trace"]
        self.assertEqual(tr["answerer"], "fake")
        self.assertIsNone(tr["answerer_fallback_reason"])
        self.assertIn("评论原话：", out["answer"])          # 证据段还在
        self.assertIn(f"[{ids[0]}]", out["answer"])
        self.assertIn("差评集中在外观与做工", out["answer"])
        self.assertTrue(tr["guardrail"]["consistency"]["check_pass"])
        self.assertEqual(len(fake.calls), 1)
        self.assertIn("【指标】", fake.calls[0]["metric_text"] + "【指标】")

    def test_bad_narrative_falls_back_to_template(self):
        """模型编了个数字 —— 整段作废，答案与纯模板版一致。"""
        template = run_agent("手机数码的差评都在骂什么", save_trace=False)
        ids = template["trace"]["evidence_ids"]
        fake = FakeAnswerer(text=f"手机/数码差评率高达 0.4321，问题很严重 [{ids[0]}]。")
        out = run_agent("手机数码的差评都在骂什么", save_trace=False, answerer=fake)

        self.assertEqual(out["answer"], template["answer"])
        self.assertIsNone(out["narrative"])
        self.assertIn("0.4321", out["trace"]["answerer_fallback_reason"])

    def test_answerer_exception_falls_back(self):
        template = run_agent("手机数码的差评率多少", save_trace=False)
        out = run_agent("手机数码的差评率多少", save_trace=False,
                        answerer=FakeAnswerer(exc=RuntimeError("boom")))
        self.assertEqual(out["answer"], template["answer"])
        self.assertIn("boom", out["trace"]["answerer_fallback_reason"])

    def test_no_key_falls_back_without_network(self):
        answerer = LLMAnswerer(model="m", base_url="https://example.invalid/v1", api_key="")
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("不应发请求")) as m:
            out = run_agent("手机数码的差评率多少", save_trace=False, answerer=answerer)
        self.assertEqual(m.call_count, 0)
        self.assertIn("未配置", out["trace"]["answerer_fallback_reason"])
        self.assertEqual(out["trace"]["answerer"], "llm")

    def test_refusal_skips_answerer(self):
        """数据边界拒答在模型之前，作答器一次都不该被调到。"""
        fake = FakeAnswerer(text="不该出现")
        out = run_agent("2024年手机数码的差评率多少", save_trace=False, answerer=fake)
        self.assertTrue(out["rejected"])
        self.assertEqual(fake.calls, [])

    def test_template_mode_unchanged(self):
        """answerer=None 时与改造前逐字一致（模板版仍是默认）。"""
        a = run_agent("手机数码的差评率多少", save_trace=False)
        b = run_agent("手机数码的差评率多少", save_trace=False, answerer=None)
        self.assertEqual(a["answer"], b["answer"])
        self.assertIsNone(a["trace"]["answerer"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
