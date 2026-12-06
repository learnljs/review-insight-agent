"""W3 Agent：手写 Function Calling 调度 + 证据链护栏 + 可回放 trace。

设计（方案说明.md 附录 A 第 A.6 节，第七节 Agent 与工具）：
- 工具清单与执行函数分离：清单在 `tool_specs.py`（给模型看），本文件只放 `TOOL_FUNCS`。
- 每次调用带 call_id，请求结果与编号配对记进日志。
- 护栏（红线，不改）：
  1. 数字只能来自 query_metrics 返回值；LLM 不心算、不外推、不改写单位。
  2. 每个结论句必须挂至少 1 个 [source_id]，挂不上就拒答。
  3. 参数校验失败在工具层直接返回错误，不塞给 LLM 让它换问法。
- trace 六字段：question / tool_calls / params / evidence_ids / answer / elapsed；
  T07 追加 planner / planner_latency_ms / fallback_reason / llm_model（向后兼容）。

数字一致性检查：回答里出现的数字，必须能在 query_metrics 的返回里找到出处；
否则判「无证据数字」，护栏拦截，不输出。
"""

import json
import re
import time
from pathlib import Path

from src.tools.query_metrics import query_metrics, QueryMetricsError
from src.tools.search_reviews import search_reviews, SearchReviewsError
from src.tools.get_evidence import get_evidence, GetEvidenceError
from src.agent.planner import LocalPlanner
from src.agent.tool_specs import TOOL_SPECS  # noqa: F401  （对外仍从这里可见）
# T10：护栏判定与数字一致性抽到 guardrail.py（纯函数），本文件只负责备料与落 trace
from src.agent.guardrail import (check_boundary_refusal, check_digit_consistency,
                                 decide as decide_guardrail)
# T16：指标行 → 人话的渲染器按「表」给身份与字段，本文件不再有 `cat_l1 or product_name or …`
from src.agent.format_rows import format_metric_rows

TRACE_DIR = Path(__file__).resolve().parents[2] / "outputs" / "large" / "logs" / "trace"

TOOL_FUNCS = {
    "query_metrics": query_metrics,
    "search_reviews": search_reviews,
    "get_evidence": get_evidence,
}

# 身份契约（薄版，W3 口径）：只决定回答的开头定位与末尾免责，不改工具调用、
# 不改检索权重、不改护栏。数字仍只从指标表出，证据仍只从证据库出。
# 文案里不写任何数字，避免被数字一致性检查误判为「无证据数字」。
ROLE_CONFIG = {
    None: {
        "header": "根据指标表与评论证据：",
        "note": "",
    },
    "consumer": {
        "header": "以下是与问题相关的评论数据与原文证据（供避坑参考）：",
        "note": "（仅基于公开评论数据，不构成购买建议）",
    },
    "merchant": {
        "header": "以下是相关指标数据与原文证据（供问题定位与优先级判断）：",
        "note": "（本数据仅反映评论，选品请结合销量与价格信息）",
    },
    "manufacturer": {
        "header": "以下是相关指标数据与原文证据（供缺陷线索梳理）：",
        "note": "（以下为评论描述性线索，非因果归因）",
    },
}
VALID_ROLES = tuple(r for r in ROLE_CONFIG if r is not None)

# T20 数据边界：数据集覆盖 2000–2014 年。问题里出现范围外的年份，或泛指「现在」，
# 一律先拒答，不让规划器派单、不拿全量数字硬答。
DATA_MIN_YEAR = 2000
DATA_MAX_YEAR = 2014
DATA_RANGE_TEXT = "2000–2014"
_OUT_OF_RANGE_YEAR = re.compile(r"(?<!\d)(19\d{2}|20\d{2})(?!\d)")
# source_id（yf_amazon:片:行）里的数字不是年份，先摘掉再找，避免误拒证据题
_SOURCE_ID = re.compile(r"yf_amazon:\d+:\d+")
_NOW_WORDS = ("2015年以后", "2015年后", "现在", "当前", "今年", "最近")


def detect_out_of_range(question: str) -> str | None:
    """问题是否越过数据覆盖范围；命中时返回拒答文案，否则 None。

    年份只认四位 19xx/20xx 且前后不紧邻数字，所以「15 个品类」「2014 年」
    不会被当年份越界；source_id 里的编号先摘掉再判断。
    """
    clean = _SOURCE_ID.sub(" ", question)
    years = [int(y) for y in _OUT_OF_RANGE_YEAR.findall(clean)]
    bad = [y for y in years if y < DATA_MIN_YEAR or y > DATA_MAX_YEAR]
    if bad:
        return (f"拒答：数据只覆盖 {DATA_RANGE_TEXT} 年，问题里的 {bad[0]} 年超出范围，"
                "本系统不用全量数字代替这段时间的结论。")
    if any(k in clean for k in _NOW_WORDS):
        return (f"拒答：数据只覆盖 {DATA_RANGE_TEXT} 年，无法回答现在或未来的问题，"
                "本系统不用全量数字硬答。")
    return None


def _write_trace(trace: dict, question: str) -> None:
    """落 trace：正常流程与边界拒答共用一套命名规则。"""
    TRACE_DIR.mkdir(parents=True, exist_ok=True)
    fname = time.strftime("%Y%m%d_%H%M%S_") + re.sub(r"\W+", "_", question)[:20] + ".json"
    (TRACE_DIR / fname).write_text(
        json.dumps(trace, ensure_ascii=False, indent=2), encoding="utf-8")


class GuardrailReject(Exception):
    """护栏拦截：回答无证据支撑，不予输出。"""


def run_agent(question: str, planner=None, save_trace: bool = True,
              guardrail_enabled: bool = True, role: str | None = None) -> dict:
    """跑一次完整问答，返回回答与完整 trace。

    guardrail_enabled 默认 True，与 W3 行为完全一致；False 仅供 W4 护栏消融对照组，
    不执行「无证据拒答 / 强制补引用」，但数字一致性仍照常计算用于评测。

    role 仅决定回答模板的开头定位与末尾免责（见 ROLE_CONFIG）；不参与工具规划、
    不改变检索权重、不放松护栏。非法 role 视为 None，与 W3 默认行为一致。
    """
    if role not in ROLE_CONFIG:
        role = None
    role_cfg = ROLE_CONFIG[role]
    t0 = time.time()

    # ---- T20 数据边界预检：在规划之前 ----
    # 关护栏对照组也拦：数据范围之外没有可引用的事实，跟「有没有证据链」无关。
    boundary_reject = detect_out_of_range(question)
    if boundary_reject is not None:
        consistency = check_boundary_refusal(boundary_reject)
        trace = {
            "question": question,
            "role": role,
            "planner": getattr(planner, "name", type(planner).__name__) if planner else None,
            "planner_latency_ms": 0,
            "fallback_reason": None,
            "llm_model": getattr(planner, "model", None) if planner else None,
            "tool_calls": [],
            "params": [],
            "evidence_ids": [],
            "answer": boundary_reject,
            "elapsed": round(time.time() - t0, 3),
            "guardrail": {"enabled": guardrail_enabled, "rejected": True,
                          "degraded": False, "reason": "out_of_range",
                          "consistency": consistency},
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        if save_trace:
            _write_trace(trace, question)
        return {"answer": boundary_reject, "trace": trace, "rejected": True}

    planner = planner or LocalPlanner()
    t_plan = time.perf_counter()
    calls = planner.plan(question)
    planner_latency_ms = int((time.perf_counter() - t_plan) * 1000)

    results = []
    for i, call in enumerate(calls, 1):
        cid = f"call_{i:02d}"
        tool = call["tool"]
        params = call["params"]
        rec = {"call_id": cid, "tool": tool, "params": params}
        fn = TOOL_FUNCS.get(tool)
        if fn is None:
            rec.update({"ok": False, "error": f"工具 {tool} 不存在"})
        else:
            try:
                result = fn(**params)
                rec.update({"ok": result.get("ok", True), "result": result})
            except (QueryMetricsError, SearchReviewsError, GetEvidenceError) as e:
                # 参数校验失败在工具层返回错误，不塞给 LLM 让它换问法
                rec.update({"ok": False, "error": str(e)})
        results.append(rec)

    # ---- 护栏（T10 起全部逻辑在 src/agent/guardrail.py，本文件只负责备料）----
    metric_results = [r for r in results if r["tool"] == "query_metrics" and r.get("ok")]
    evidence_results = [r for r in results if r["tool"] in ("search_reviews", "get_evidence")
                        and r.get("ok")]
    evidence_ids = []
    for r in evidence_results:
        res = r["result"]
        for item in (res.get("reviews") or res.get("evidence") or []):
            sid = item.get("source_id")
            if sid and sid not in evidence_ids:
                evidence_ids.append(sid)

    any_no_evidence = any(
        r["result"].get("no_evidence") for r in evidence_results
        if isinstance(r.get("result"), dict)
    )

    # 答案素材：数字段只讲 query_metrics 返回的数字；证据段逐条挂编号
    parts = [format_metric_rows(r["result"].get("table"), r["result"].get("rows"))
             for r in metric_results]
    parts = [p for p in parts if p]  # 指标表有行但全是空值时不留空段
    cited = []
    for r in evidence_results:
        res = r["result"]
        for item in (res.get("reviews") or res.get("evidence") or []):
            sid = item.get("source_id")
            if not sid:
                continue
            text = (item.get("text") or "").replace("\n", " ")[:80]
            star = item.get("rating")
            label = item.get("label")
            attitude = {1: "正面", 0: "负面", 2: "中性"}.get(label, "")
            cited.append(f"- [{sid}]（{star}星/{attitude}）：{text}")
    if cited:
        parts.append("评论原话：\n" + "\n".join(cited[:10]))

    decision = decide_guardrail(parts, metric_results, evidence_results, evidence_ids,
                                any_no_evidence, role_cfg, guardrail_enabled)
    answer = decision["answer"]
    rejected = decision["rejected"]
    degraded = decision["degraded"]

    # 数字一致性：纯函数在 guardrail.py，口径不变（只查指标叙述段）
    consistency = check_digit_consistency(answer, results)

    elapsed = time.time() - t0
    trace = {
        "question": question,
        "role": role,
        # W3 的六字段（question/tool_calls/params/evidence_ids/answer/elapsed）保持不变，
        # 下面四个是 T07 新增，供消融区分「规则版」与「LLM 版」以及定位回落原因。
        "planner": getattr(planner, "name", type(planner).__name__),
        "planner_latency_ms": planner_latency_ms,
        "fallback_reason": getattr(planner, "last_fallback_reason", None),
        "llm_model": getattr(planner, "model", None),
        "tool_calls": results,
        "params": [r["params"] for r in results],
        "evidence_ids": evidence_ids,
        "answer": answer,
        "elapsed": round(elapsed, 3),
        # T10 新增 degraded / reason：降级也算「没挂上证据」，评测里单独一列，不并进通过
        "guardrail": {"enabled": guardrail_enabled, "rejected": rejected,
                      "degraded": degraded, "reason": decision["reason"],
                      "consistency": consistency},
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
    }

    if save_trace:
        _write_trace(trace, question)

    return {"answer": answer, "trace": trace, "rejected": rejected}
