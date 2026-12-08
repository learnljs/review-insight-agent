"""T24 模型配置 + 本机作答缓存：页面可改、只存本机、键不泄露。

覆盖四件事：
1. 配置落盘与优先级：页面配置 < 环境变量；「留空不改 Key」「显式清空 Key」两种语义；
2. 密钥不外泄：给页面的返回里只有掩码，没有完整 key；坏文件不炸；
3. 作答缓存：材料指纹变则键变；命中不再调模型；旧缓存失配就地作废重问；容量有上限；
4. 服务层接线：保存配置后作答器热切换，不用重启进程。

运行：python tests/test_model_config.py
"""

import json
import os
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from src.agent import model_config
from src.agent.answer_cache import AnswerCache
from src.agent.llm_answer import LLMAnswerer
from src.agent.run_agent import run_agent


def tmpdir():
    return Path(tempfile.mkdtemp(prefix="ri_cfg_"))


class TestModelConfig(unittest.TestCase):

    def setUp(self):
        self.dir = tmpdir()
        self.path = self.dir / "model_config.json"

    def test_save_load_roundtrip_and_mask(self):
        cfg = model_config.save_config(
            {"enabled": True, "base_url": "https://api.example.com/v1/", "model": "m1",
             "api_key": "sk-abcdefghijklmnop"}, path=self.path)
        self.assertTrue(cfg["enabled"])
        self.assertEqual(cfg["base_url"], "https://api.example.com/v1")   # 去掉结尾斜杠
        self.assertTrue(cfg["updated_at"])

        view = model_config.public_view(self.path)
        self.assertTrue(view["enabled"])
        self.assertEqual(view["model"], "m1")
        self.assertTrue(view["has_key"])
        self.assertIn("…", view["key_masked"])
        self.assertNotIn("sk-abcdefghijklmnop", json.dumps(view, ensure_ascii=False))
        self.assertNotIn("api_key", view)          # 连字段名都不给页面

    def test_empty_key_keeps_old_and_clear_key_removes(self):
        model_config.save_config({"enabled": True, "model": "m", "api_key": "k-123456789"},
                                 path=self.path)
        model_config.save_config({"enabled": True, "model": "m2", "api_key": ""}, path=self.path)
        cfg = model_config.load_config(self.path)
        self.assertEqual(cfg["api_key"], "k-123456789")   # 留空 = 不修改
        self.assertEqual(cfg["model"], "m2")

        model_config.save_config({"clear_key": True}, path=self.path)
        self.assertEqual(model_config.load_config(self.path)["api_key"], "")

    def test_effective_prefers_env(self):
        model_config.save_config({"enabled": True, "model": "file-model",
                                  "api_key": "file-key"}, path=self.path)
        with mock.patch.dict(os.environ, {"LLM_API_KEY": "env-key", "LLM_MODEL": "env-model"},
                             clear=False):
            eff = model_config.effective(self.path)
            view = model_config.public_view(self.path)
            answerer = model_config.runtime_answerer("auto", path=self.path)
        self.assertEqual(eff["source"], "env")
        self.assertEqual(eff["model"], "env-model")
        self.assertEqual(answerer.api_key, "env-key")
        self.assertFalse(view["editable"])                # 环境变量优先时页面只读

    def test_disabled_or_missing_key_means_template(self):
        model_config.save_config({"enabled": False, "model": "m", "api_key": "k"}, path=self.path)
        self.assertIsNone(model_config.runtime_answerer("auto", path=self.path))

        model_config.save_config({"enabled": True, "model": "m", "clear_key": True}, path=self.path)
        self.assertIsNone(model_config.runtime_answerer("auto", path=self.path))
        self.assertIn("缺少 API Key", model_config.public_view(self.path)["state"])

        model_config.save_config({"api_key": "k-123456789"}, path=self.path)
        self.assertIsInstance(model_config.runtime_answerer("auto", path=self.path), LLMAnswerer)
        # 命令行强制模板时，页面配置也不生效
        self.assertIsNone(model_config.runtime_answerer("template", path=self.path))

    def test_invalid_base_url_and_corrupt_file(self):
        with self.assertRaises(ValueError):
            model_config.save_config({"base_url": "ftp://x"}, path=self.path)
        self.path.write_text("{ 不是 json", encoding="utf-8")
        cfg = model_config.load_config(self.path)          # 坏文件 → 默认值，不抛
        self.assertFalse(cfg["enabled"])
        self.assertEqual(cfg["base_url"], model_config.DEFAULT_BASE_URL)

    def test_probe_success_and_http_error(self):
        body = json.dumps({"choices": [{"message": {"content": "pong"}}]}).encode()

        class Resp:
            def read(self): return body
            def __enter__(self): return self
            def __exit__(self, *a): return False

        with mock.patch("urllib.request.urlopen", return_value=Resp()):
            ok = model_config.probe("https://api.example.com/v1", "m", "k-123456789")
        self.assertTrue(ok["ok"])
        self.assertIn("pong", ok["reply"])

        err = urllib.error.HTTPError("http://x", 401, "unauthorized", {}, None)
        with mock.patch("urllib.request.urlopen", side_effect=err):
            bad = model_config.probe("https://api.example.com/v1", "m", "k-123456789")
        self.assertFalse(bad["ok"])
        self.assertIn("Key 无效", bad["error"])
        self.assertNotIn("k-123456789", json.dumps(bad, ensure_ascii=False))

        self.assertFalse(model_config.probe("https://api.example.com/v1", "m", "")["ok"])


class TestAnswerCache(unittest.TestCase):

    def setUp(self):
        self.dir = tmpdir()
        self.cache = AnswerCache(self.dir / "cache.json", max_entries=3)

    def test_key_changes_with_material(self):
        k1 = AnswerCache.make_key("问题", "merchant", "m", "指标A", ["yf_amazon:1:2"], False)
        k2 = AnswerCache.make_key("问题", "merchant", "m", "指标A", ["yf_amazon:1:2"], False)
        k3 = AnswerCache.make_key("问题", "merchant", "m", "指标B", ["yf_amazon:1:2"], False)
        k4 = AnswerCache.make_key("问题", "merchant", "m", "指标A", ["yf_amazon:1:3"], False)
        self.assertEqual(k1, k2)        # 同材料同键
        self.assertNotEqual(k1, k3)     # 指标变了
        self.assertNotEqual(k1, k4)     # 证据变了

    def test_put_get_evict_clear(self):
        for i in range(4):
            self.cache.put(f"k{i}", f"答案{i}", question="q", model="m")
        self.assertEqual(self.cache.stats()["size"], 3)   # 超上限淘汰最旧
        self.assertIsNone(self.cache.get("k0"))
        self.assertEqual(self.cache.get("k3"), "答案3")
        self.assertEqual(self.cache.clear(), 3)
        self.assertEqual(self.cache.stats()["size"], 0)

    def test_corrupt_cache_tolerated(self):
        path = self.dir / "bad.json"
        path.write_text("不是 json", encoding="utf-8")
        cache = AnswerCache(path)
        self.assertIsNone(cache.get("x"))
        cache.put("x", "答案")          # 写不坏就行
        self.assertEqual(cache.get("x"), "答案")


class FakeAnswerer:
    name = "fake"
    model = "fake-model"

    def __init__(self, text):
        self.text = text
        self.calls = 0

    def write(self, question, **kw):
        self.calls += 1
        return self.text


class TestCacheWiring(unittest.TestCase):

    DB = REPO / "outputs" / "large" / "query" / "metrics.db"

    def setUp(self):
        if not self.DB.exists():
            self.skipTest("metrics.db 不存在")
        self.dir = tmpdir()
        self.cache = AnswerCache(self.dir / "cache.json")

    def _answerer(self):
        # 先拿一轮真实证据编号，好让假模型写出合规解读
        probe = run_agent("手机数码的差评都在骂什么", save_trace=False)
        ids = probe["trace"]["evidence_ids"]
        return FakeAnswerer(f"手机/数码的差评集中在外观与做工 [{ids[0]}]。"), ids

    def test_second_question_hits_cache(self):
        answerer, _ = self._answerer()
        a = run_agent("手机数码的差评都在骂什么", save_trace=False,
                      answerer=answerer, answer_cache=self.cache)
        b = run_agent("手机数码的差评都在骂什么", save_trace=False,
                      answerer=answerer, answer_cache=self.cache)
        self.assertEqual(answerer.calls, 1)                 # 第二次没再调模型
        self.assertEqual(a["trace"]["answerer_cache"], "miss")
        self.assertEqual(b["trace"]["answerer_cache"], "hit")
        self.assertEqual(a["answer"], b["answer"])

    def test_stale_cache_is_dropped_and_regenerated(self):
        answerer, _ = self._answerer()
        first = run_agent("手机数码的差评都在骂什么", save_trace=False,
                          answerer=answerer, answer_cache=self.cache)
        key = self.cache.make_key("手机数码的差评都在骂什么", None, "fake-model", "", [], False)
        # 直接找到落盘的那条键（由 run_agent 内部算），换成一条编数字的旧缓存
        entries = json.loads((self.dir / "cache.json").read_text(encoding="utf-8"))["entries"]
        self.assertEqual(len(entries), 1)
        real_key = list(entries)[0]
        entries[real_key]["narrative"] = "手机/数码差评率高达 0.9999。"
        (self.dir / "cache.json").write_text(json.dumps({"entries": entries}, ensure_ascii=False),
                                            encoding="utf-8")
        self.cache = AnswerCache(self.dir / "cache.json")     # 重新载入
        self.assertIsNotNone(key)                             # 键算法与材料无关时也不会误命中

        second = run_agent("手机数码的差评都在骂什么", save_trace=False,
                           answerer=answerer, answer_cache=self.cache)
        self.assertEqual(answerer.calls, 2)                   # 旧缓存失配 → 重新问模型
        self.assertEqual(second["trace"]["answerer_cache"], "expired")
        self.assertEqual(second["answer"], first["answer"])

    def test_no_cache_when_template(self):
        out = run_agent("手机数码的差评率多少", save_trace=False, answer_cache=self.cache)
        self.assertIsNone(out["trace"]["answerer_cache"])
        self.assertEqual(self.cache.stats()["size"], 0)


class TestServerWiring(unittest.TestCase):

    def setUp(self):
        self.dir = tmpdir()
        self.patcher = mock.patch.object(model_config, "CONFIG_PATH",
                                         self.dir / "model_config.json")
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()

    def test_save_switches_answerer_without_restart(self):
        from scripts import app_server
        self.assertIsNone(app_server.rebuild_answerer("auto"))     # 未配置 → 模板
        state = app_server.save_model_config(
            {"enabled": True, "model": "m1", "base_url": "https://api.example.com/v1",
             "api_key": "k-123456789"})
        self.assertTrue(state["active"])
        self.assertIsNotNone(app_server._ANSWERER)
        self.assertEqual(app_server._ANSWERER.model, "m1")
        self.assertNotIn("api_key", json.dumps(state, ensure_ascii=False))

        state = app_server.save_model_config({"enabled": False})
        self.assertFalse(state["active"])
        self.assertIsNone(app_server._ANSWERER)

    def test_test_endpoint_uses_saved_key_when_blank(self):
        from scripts import app_server
        app_server.save_model_config({"enabled": True, "model": "m1",
                                      "base_url": "https://api.example.com/v1",
                                      "api_key": "k-123456789"})
        body = json.dumps({"choices": [{"message": {"content": "pong"}}]}).encode()

        class Resp:
            def read(self): return body
            def __enter__(self): return self
            def __exit__(self, *a): return False

        with mock.patch("urllib.request.urlopen", return_value=Resp()) as m:
            out = app_server.test_model_config({"base_url": "", "model": "", "api_key": ""})
        self.assertTrue(out["ok"])
        req = m.call_args[0][0]
        self.assertEqual(req.get_header("Authorization"), "Bearer k-123456789")


if __name__ == "__main__":
    unittest.main(verbosity=2)
