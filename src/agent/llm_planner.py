"""真实 LLM 规划器：调 OpenAI 兼容 /chat/completions 让模型选工具，失败即回落规则版。

三条设计约束（方案说明.md 第二节红线）：
1. **只发问题，不发评论原文**：规划阶段的消息里只有用户问句与工具清单，
   评论正文只在工具执行后由本地生成回答时使用，不出本机。
2. **不硬执行模型的输出**：工具名不在白名单、参数不是对象、没有 tool_calls、
   超时、HTTP 非 200、返回不是 JSON —— 一律回落到 `LocalPlanner`，并记 `fallback_reason`。
   参数是否合法由工具层再校验一次，模型给什么都不会绕过它。
3. **零新增运行时依赖**：用标准库 `urllib.request`，不引 requests / openai SDK。

用法（脚本侧）：
    python scripts/run_agent_cli.py "哪个品类差评最多" --planner llm --model gpt-4o-mini
凭据只从环境变量读：`LLM_API_KEY`（或 `OPENAI_API_KEY`）、`LLM_BASE_URL`（可选）、`LLM_MODEL`（可选）。
密钥不写进代码、不进 trace、不进日志。
"""

import json
import os
import time
import urllib.error
import urllib.request

from src.agent.planner import LocalPlanner, Planner
from src.agent.tool_specs import ALLOWED_TOOLS, OPENAI_TOOLS, TOOL_SPECS

DEFAULT_BASE_URL = "https://api.openai.com/v1"

SYSTEM_PROMPT = (
    "你是电商评论洞察分析的工具规划器。根据用户问题，选择需要调用的工具并给出参数。\n"
    "规则：\n"
    "1. 只输出工具调用，不要解释、不要编造数字、不要直接回答用户。\n"
    "2. 数字问题必须先调 query_metrics；要原话/证据时调 search_reviews；"
    "已知 source_id 时调 get_evidence。\n"
    "3. 类目名用全称（如「手机/数码」），方面名用八个标准方面词之一。\n"
    "4. 参数必须符合工具定义的范围；不确定就少传参数，让工具用默认值。\n"
    "可用工具：" + "；".join(f"{s['name']}（{s['description']}）" for s in TOOL_SPECS)
)


class _Fallback(Exception):
    """内部信号：这次不满足「值得执行」的条件，改用规则版。"""


class LLMPlanner(Planner):
    name = "llm"

    def __init__(self, model: str = "", base_url: str = DEFAULT_BASE_URL,
                 api_key: str = "", timeout: float = 20,
                 fallback: Planner | None = None, temperature: float = 0):
        self.model = model
        self.base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self.api_key = api_key or ""
        self.timeout = timeout
        self.temperature = temperature
        self.fallback = fallback or LocalPlanner()
        self.last_fallback_reason: str | None = None
        self.last_latency_ms: int | None = None
        self.last_tool_calls: list[dict] = []

    # ---- 对外 ----
    def plan(self, question: str) -> list[dict]:
        self.last_fallback_reason = None
        self.last_tool_calls = []
        t0 = time.perf_counter()
        try:
            calls = self._request(question)
            self.last_tool_calls = calls
        except _Fallback as e:
            self.last_fallback_reason = str(e)
            calls = None
        except urllib.error.HTTPError as e:
            self.last_fallback_reason = f"HTTP {e.code}"
            calls = None
        except urllib.error.URLError as e:
            self.last_fallback_reason = f"网络错误: {getattr(e, 'reason', e)}"
            calls = None
        except TimeoutError:
            self.last_fallback_reason = f"超时（>{self.timeout}s）"
            calls = None
        except json.JSONDecodeError as e:
            self.last_fallback_reason = f"返回不是合法 JSON: {e}"
            calls = None
        except Exception as e:  # 兜底：任何意外都不许硬执行
            self.last_fallback_reason = f"{type(e).__name__}: {e}"
            calls = None
        finally:
            self.last_latency_ms = int((time.perf_counter() - t0) * 1000)

        if calls is None:
            return self.fallback.plan(question)
        return calls

    # ---- 内部 ----
    def _request(self, question: str) -> list[dict]:
        if not self.api_key:
            raise _Fallback("未配置 LLM_API_KEY")
        if not self.model:
            raise _Fallback("未指定模型（--model 或 LLM_MODEL）")

        payload = {
            "model": self.model,
            "temperature": self.temperature,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": question},   # 只发问题，不发评论原文
            ],
            "tools": OPENAI_TOOLS,
            "tool_choice": "auto",
        }
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")

        data = json.loads(raw)   # 乱码在这里抛 JSONDecodeError
        try:
            message = data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError):
            raise _Fallback("返回结构里没有 choices[0].message")

        tool_calls = message.get("tool_calls") or []
        if not tool_calls:
            # 模型选择直接回答而不是调工具：不采信它的话，退回规则版
            raise _Fallback("模型没有返回 tool_calls")

        calls: list[dict] = []
        for tc in tool_calls:
            fn = (tc or {}).get("function") or {}
            name = fn.get("name")
            if name not in ALLOWED_TOOLS:
                raise _Fallback(f"工具不在白名单: {name!r}")
            args = fn.get("arguments")
            if isinstance(args, str):
                try:
                    params = json.loads(args or "{}")
                except json.JSONDecodeError:
                    raise _Fallback(f"工具 {name} 的 arguments 不是合法 JSON")
            elif isinstance(args, dict):
                params = args
            else:
                raise _Fallback(f"工具 {name} 的 arguments 类型异常")
            if not isinstance(params, dict):
                raise _Fallback(f"工具 {name} 的 arguments 不是对象")
            calls.append({"tool": name, "params": params})
        return calls


def build_planner(kind: str = "rule", model: str | None = None,
                  base_url: str | None = None, timeout: float = 20) -> Planner:
    """按名字取计划器。`llm` 即使没有凭据也返回 LLMPlanner——它会自己回落并记原因，
    这样「无 key 时自动回落」这件事在 trace 里看得见，而不是静默变成规则版。"""
    if kind == "llm":
        api_key = os.environ.get("LLM_API_KEY") or os.environ.get("OPENAI_API_KEY") or ""
        return LLMPlanner(
            model=model or os.environ.get("LLM_MODEL") or "",
            base_url=base_url or os.environ.get("LLM_BASE_URL")
            or os.environ.get("OPENAI_BASE_URL") or DEFAULT_BASE_URL,
            api_key=api_key,
            timeout=timeout,
        )
    return LocalPlanner()
