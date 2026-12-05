"""T07 真实 LLM 规划器的回归测试（不访问网络）。

覆盖验收要求的四类情形，外加三条边界：
1. 正常返回 tool_calls -> 解析成计划；
2. HTTP 500 -> 回落规则版；
3. 返回乱码（不是 JSON）-> 回落；
4. 工具名不在白名单 -> 回落，绝不硬执行；
5. 模型没返回 tool_calls（直接想回答）-> 回落；
6. 超时 -> 回落；
7. 没有 key 时根本不发请求 -> 回落，且 reason 写明「未配置」；
8. 请求体里只有系统提示与用户问句，不含评论原文（红线：不把原文发给第三方模型）；
9. trace 新增四个字段，且护栏结论不受规划器影响（仍能挂 source_id、数字一致）。

运行：python tests/test_llm_planner.py
（装了 pytest 也能直接收集：python -m pytest tests/test_llm_planner.py -q）
"""

import json
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from src.agent.llm_planner import LLMPlanner, build_planner
from src.agent.planner import LocalPlanner
from src.agent.run_agent import run_agent


class FakeResp:
    """最小响应对象，够 urlopen 的 with 用法。"""

    def __init__(self, body: bytes):
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def tool_calls_body(*calls):
    """拼一个 OpenAI 风格响应；calls 是 (name, params_dict) 元组。"""
    return json.dumps({
        "choices": [{
            "message": {
                "role": "assistant",
                "tool_calls": [
                    {"id": f"c{i}", "type": "function",
                     "function": {"name": n, "arguments": json.dumps(p, ensure_ascii=False)}}
                    for i, (n, p) in enumerate(calls, 1)
                ],
            }
        }]
    }, ensure_ascii=False).encode("utf-8")


def make(**kw):
    return LLMPlanner(model="test-model", base_url="https://example.invalid/v1",
                      api_key="test-key", timeout=5, **kw)


class TestLLMPlannerFallback(unittest.TestCase):

    def test_normal_tool_calls_parsed(self):
        body = tool_calls_body(("query_metrics", {"table": "category_l1_metrics", "limit": 10}),
                               ("search_reviews", {"query": "手机 差评", "top_k": 5}))
        with mock.patch("urllib.request.urlopen", return_value=FakeResp(body)) as m:
            calls = make().plan("哪个品类差评最多")
        self.assertEqual([c["tool"] for c in calls], ["query_metrics", "search_reviews"])
        self.assertEqual(calls[0]["params"]["table"], "category_l1_metrics")
        self.assertEqual(calls[1]["params"]["top_k"], 5)
        self.assertEqual(m.call_count, 1)

    def test_http_500_falls_back(self):
        err = urllib.error.HTTPError("http://x", 500, "server error", {}, None)
        p = make()
        with mock.patch("urllib.request.urlopen", side_effect=err):
            calls = p.plan("哪个品类差评最多")
        self.assertEqual(p.last_fallback_reason, "HTTP 500")
        self.assertEqual(calls, LocalPlanner().plan("哪个品类差评最多"))

    def test_garbled_json_falls_back(self):
        p = make()
        with mock.patch("urllib.request.urlopen", return_value=FakeResp(b"<html>502 bad gateway</html>")):
            calls = p.plan("哪个品类差评最多")
        self.assertIn("JSON", p.last_fallback_reason)
        self.assertTrue(calls)

    def test_illegal_tool_name_falls_back(self):
        body = tool_calls_body(("drop_table", {"table": "category_l1_metrics"}))
        p = make()
        with mock.patch("urllib.request.urlopen", return_value=FakeResp(body)):
            calls = p.plan("哪个品类差评最多")
        self.assertIn("白名单", p.last_fallback_reason)
        self.assertTrue(all(c["tool"] in ("query_metrics", "search_reviews", "get_evidence") for c in calls))

    def test_no_tool_calls_falls_back(self):
        body = json.dumps({"choices": [{"message": {"role": "assistant", "content": "我直接回答"}}]}).encode()
        p = make()
        with mock.patch("urllib.request.urlopen", return_value=FakeResp(body)):
            calls = p.plan("哪个品类差评最多")
        self.assertIn("tool_calls", p.last_fallback_reason)
        self.assertTrue(calls)

    def test_timeout_falls_back(self):
        p = make()
        with mock.patch("urllib.request.urlopen", side_effect=TimeoutError()):
            calls = p.plan("哪个品类差评最多")
        self.assertIn("超时", p.last_fallback_reason)
        self.assertTrue(calls)

    def test_no_api_key_never_calls_network(self):
        p = LLMPlanner(model="m", base_url="https://example.invalid/v1", api_key="")
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("不应发请求")) as m:
            calls = p.plan("哪个品类差评最多")
        self.assertEqual(m.call_count, 0)
        self.assertIn("未配置", p.last_fallback_reason)
        self.assertTrue(calls)

    def test_payload_carries_only_question(self):
        body = tool_calls_body(("query_metrics", {"table": "category_l1_metrics"}))
        captured = {}

        def fake(req, timeout=None):
            captured["payload"] = json.loads(req.data.decode("utf-8"))
            captured["auth"] = req.get_header("Authorization")
            return FakeResp(body)

        with mock.patch("urllib.request.urlopen", side_effect=fake):
            make().plan("哪个品类差评最多")

        payload = captured["payload"]
        roles = [m["role"] for m in payload["messages"]]
        self.assertEqual(roles, ["system", "user"])          # 没有把工具结果/原文塞回去
        self.assertEqual(payload["messages"][1]["content"], "哪个品类差评最多")
        self.assertEqual(payload["temperature"], 0)
        self.assertIn("tools", payload)
        self.assertNotIn("评论原话", json.dumps(payload, ensure_ascii=False))  # 不含任何评论正文
        self.assertEqual(captured["auth"], "Bearer test-key")


class TestPlannerWiring(unittest.TestCase):

    DB = Path(__file__).resolve().parent.parent / "outputs" / "large" / "query" / "metrics.db"

    def test_build_planner_rule_and_llm(self):
        self.assertIsInstance(build_planner("rule"), LocalPlanner)
        self.assertEqual(build_planner("rule").name, "rule")
        self.assertIsInstance(build_planner("llm"), LLMPlanner)
        self.assertEqual(build_planner("llm").name, "llm")

    def test_db_trace_has_planner_fields_and_guardrail_intact(self):
        """无 key 用 llm -> 回落规则版，但链路、护栏、引用都不受影响。

        这条会真跑一次 Agent（要读指标库与评论库），所以名字带 db，
        CI 里 `-k "not db"` 会排除它。
        """
        if not self.DB.exists():
            self.skipTest("metrics.db 不存在")
        out = run_agent("哪个品类差评最多", planner=build_planner("llm"), save_trace=False)
        tr = out["trace"]
        for key in ("planner", "planner_latency_ms", "fallback_reason", "llm_model"):
            self.assertIn(key, tr)
        self.assertEqual(tr["planner"], "llm")
        self.assertTrue(tr["fallback_reason"])
        self.assertGreaterEqual(tr["planner_latency_ms"], 0)
        # 六字段仍在
        for key in ("question", "tool_calls", "params", "evidence_ids", "answer", "elapsed"):
            self.assertIn(key, tr)
        # 护栏结论不受影响：有证据、数字一致
        self.assertGreater(len(tr["evidence_ids"]), 0)
        self.assertTrue(tr["guardrail"]["consistency"]["check_pass"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
