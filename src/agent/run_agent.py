"""W3 Agent：手写 Function Calling 调度 + 证据链护栏 + 可回放 trace。

设计（方案说明.md 附录 A 第 A.6 节，第七节 Agent 与工具）：
- 工具清单与执行函数分离：清单在 `tool_specs.py`（给模型看），本文件只放 `TOOL_FUNCS`。
- 每次调用带 call_id，请求结果与编号配对记进日志。
- 护栏（红线，不改）：
  1. 数字只能来自 query_metrics 返回值；LLM 不心算、不外推、不改写单位。
  2. 每个结论句必须挂至少 1 个 [source_id]，挂不上就拒答。
  3. 参数校验失败在工具层直接返回错误，不塞给 LLM 让它换问法。
- trace 六字段：question / tool_calls / params / evidence_ids / answer / elapsed；
  T07 追加 planner / planner_latency_ms / fallback_reason / llm_model（向后兼容）；
  T23 追加 answerer / answerer_model / answerer_latency_ms / answerer_fallback_reason，
  用来回答「这次是模型写的还是模板兜底的、为什么」。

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
                                 decide as decide_guardrail, build_answer, DEGRADE_PREFIX)
# T16：指标行 → 人话的渲染器按「表」给身份与字段，本文件不再有 `cat_l1 or product_name or …`
from src.agent.format_rows import format_metric_rows
# T23：模型只写解读段，数字与编号仍出工具返回；校验不过回落模板（见 llm_answer 文件头）
from src.agent.llm_answer import validate_narrative, AnswerFallback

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
        "order": "metrics_first",
    },
    "consumer": {
        "header": "以下是与问题相关的评论数据与原文证据（供避坑参考）：",
        "note": "（仅基于公开评论数据，不构成购买建议）",
        # 消费者先看原话、再看整体比例：比例说明「面上多大」，原话说明「具体踩了什么坑」
        "order": "evidence_first",
    },
    "merchant": {
        "header": "以下是相关指标数据与原文证据（供问题定位与优先级判断）：",
        "note": "（本数据仅反映评论，选品请结合销量与价格信息）",
        # 商家先看指标与分母/区间，再看原话定位环节
        "order": "metrics_first",
    },
    "manufacturer": {
        "header": "以下是相关指标数据与原文证据（供缺陷线索梳理）：",
        "note": "（以下为评论描述性线索，非因果归因）",
        # 厂家先按方面指标定位环节，再逐条读原话
        "order": "metrics_first",
    },
}
VALID_ROLES = tuple(r for r in ROLE_CONFIG if r is not None)

# 身份专属的问题边界：只拦「越界问法」，不改工具、不改数字。
# 消费者要的是「买哪款」的推荐，商家要的是「进什么货」的选品判断，厂家要的是因果结论——
# 这三类都不是评论数据能回答的，硬答会越过「描述性数据」的边界。
ROLE_SCOPE = {
    "consumer": (
        re.compile(r"(我该买|买哪|选哪|推荐.{0,6}(买|款|商品)|哪款.{0,4}(值得买|适合我)|帮我选)"),
        "拒答：这是购买推荐，不是评论数据能回答的问题。"
        "本系统只能给出该品类的差评方面、比例与可回查原话，买不买、买哪款需要你自己判断。",
    ),
    "merchant": (
        re.compile(r"(进什么货|进货|备货|选品|该卖什么|铺货|上什么货)"),
        "拒答：本数据只有评论，没有销量、价格、库存与利润，不能判断进什么货。"
        "可以看品类与方面的差评结构，作为选品前的风险参考。",
    ),
    "manufacturer": (
        re.compile(r"(是不是.{0,8}(导致|造成)|导致.{0,6}(差评|退货)|因为.{0,6}(差评|退货)|因果|是因为)"),
        "拒答：评论只能提供描述性线索，不能证明因果关系。"
        "可以按方面看差评集中在哪里，再逐条对照原话判断可能的缺陷。",
    ),
}


def detect_role_scope(role: str | None, question: str) -> str | None:
    """身份专属的越界问法；命中返回拒答文案，否则 None。

    只认明确的推荐 / 选品 / 因果问法，不碰「值得买吗」「为什么差评多」这类
    仍可由评论数据描述的问题；role=None（评测与默认路径）永不命中。
    """
    item = ROLE_SCOPE.get(role)
    if not item:
        return None
    pattern, reply = item
    return reply if pattern.search(question) else None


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
              guardrail_enabled: bool = True, role: str | None = None,
              answerer=None, answer_cache=None) -> dict:
    """跑一次完整问答，返回回答与完整 trace。

    guardrail_enabled 默认 True，与 W3 行为完全一致；False 仅供 W4 护栏消融对照组，
    不执行「无证据拒答 / 强制补引用」，但数字一致性仍照常计算用于评测。

    role 仅决定回答模板的开头定位、末尾免责、段落顺序与越界问法边界
    （见 ROLE_CONFIG / ROLE_SCOPE）；不参与工具规划、不改变检索权重、不放松护栏。
    非法 role 视为 None，与 W3 默认行为一致。

    answerer（T23）只在**不拒答**时接手「怎么说」：它拿指标行与证据原文写一段解读，
    经 `validate_narrative` 校验（数字有出处、编号真实、有证据必挂编号）通过才采用；
    任何一步失败都回落模板版，原因记进 trace 的 answerer_fallback_reason。
    传 None 时行为与改造前逐字一致（模板版）。

    answer_cache（T24）是本机作答缓存：键含「问题 + 身份 + 模型 + 指标行 + 证据编号」，
    命中后仍重新校验一遍，材料变了就作废重问。传 None 表示不缓存。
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
            # 前置拒答不经过作答器：这里显式记 None，避免 trace 里出现空白字段
            "answerer": None, "answerer_model": None, "answerer_latency_ms": None,
            "answerer_fallback_reason": "out_of_range（前置拒答，未调用作答器）",
            "answerer_cache": None,
            "guardrail": {"enabled": guardrail_enabled, "rejected": True,
                          "degraded": False, "reason": "out_of_range",
                          "consistency": consistency},
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        if save_trace:
            _write_trace(trace, question)
        return {"answer": boundary_reject, "trace": trace, "rejected": True,
                "narrative": None, "answerer": None}

    # ---- 身份边界预检：推荐 / 选品 / 因果不在评论数据能回答的范围 ----
    # 只对显式 role 生效；评测与默认路径 role=None，行为与改造前完全一致。
    role_reject = detect_role_scope(role, question)
    if role_reject is not None:
        consistency = check_boundary_refusal(role_reject)
        trace = {
            "question": question,
            "role": role,
            "planner": None,
            "planner_latency_ms": 0,
            "fallback_reason": None,
            "llm_model": None,
            "tool_calls": [],
            "params": [],
            "evidence_ids": [],
            "answer": role_reject,
            "elapsed": round(time.time() - t0, 3),
            "answerer": None, "answerer_model": None, "answerer_latency_ms": None,
            "answerer_fallback_reason": "role_scope（前置拒答，未调用作答器）",
            "answerer_cache": None,
            "guardrail": {"enabled": guardrail_enabled, "rejected": True,
                          "degraded": False, "reason": "role_scope",
                          "consistency": consistency},
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        if save_trace:
            _write_trace(trace, question)
        return {"answer": role_reject, "trace": trace, "rejected": True,
                "narrative": None, "answerer": None}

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
    metric_parts = [format_metric_rows(r["result"].get("table"), r["result"].get("rows"))
                    for r in metric_results]
    metric_parts = [p for p in metric_parts if p]  # 指标表有行但全是空值时不留空段
    evidence_items = []
    for r in evidence_results:
        res = r["result"]
        for item in (res.get("reviews") or res.get("evidence") or []):
            if item.get("source_id"):
                evidence_items.append(item)
    cited = []
    for item in evidence_items:
        sid = item.get("source_id")
        text = (item.get("text") or "").replace("\n", " ")[:80]
        star = item.get("rating")
        label = item.get("label")
        attitude = {1: "正面", 0: "负面", 2: "中性"}.get(label, "")
        cited.append(f"- [{sid}]（{star}星/{attitude}）：{text}")
    evidence_parts = ["评论原话：\n" + "\n".join(cited[:10])] if cited else []
    parts = metric_parts + evidence_parts

    decision = decide_guardrail(parts, metric_results, evidence_results, evidence_ids,
                                any_no_evidence, role_cfg, guardrail_enabled)
    answer = decision["answer"]
    rejected = decision["rejected"]
    degraded = decision["degraded"]

    # ---- T23 LLM 作答：只换「怎么说」，不换「说什么」----
    # 拒答不交给模型（数据边界与身份越界已在前置规则拦掉），模板仍是它的兜底。
    answerer_name = getattr(answerer, "name", type(answerer).__name__) if answerer else None
    answerer_latency_ms = None
    answerer_fallback_reason = None
    answerer_model = getattr(answerer, "model", None) if answerer else None
    answerer_cache = None          # hit / miss / expired；模板模式为 None
    narrative = None
    metric_text = "\n".join(metric_parts)
    if answerer is not None and not rejected:
        t_ans = time.perf_counter()
        cache_key = None
        # 缓存只在「本机内存/文件」这一层，键含材料指纹：材料变了就不会命中旧答案
        if answer_cache is not None and answerer_model:
            cache_key = answer_cache.make_key(question, role, answerer_model,
                                              metric_text, evidence_ids, degraded)
            cached = answer_cache.get(cache_key)
            if cached:
                narrative = cached
                verdict = validate_narrative(
                    narrative, question=question, results=results,
                    evidence_items=evidence_items, evidence_ids=evidence_ids,
                    require_citation=bool(evidence_ids))
                if verdict.get("ok"):
                    answerer_cache = "hit"
                else:
                    # 数据更新后旧解读可能引用已变动的数字：就地作废，重新问模型
                    answer_cache.drop(cache_key)
                    answerer_cache = "expired"
                    narrative = None

        if narrative is None:
            try:
                narrative = answerer.write(
                    question, role=role, metric_text=metric_text,
                    evidence_items=evidence_items, degraded=degraded)
                verdict = validate_narrative(
                    narrative, question=question, results=results,
                    evidence_items=evidence_items, evidence_ids=evidence_ids,
                    require_citation=bool(evidence_ids))
            except Exception as e:  # 模型侧任何意外都不许硬执行，一律回落模板
                narrative = None
                # 作答器自己抛的回落信号，原因本身就是人话（如「未配置 LLM_API_KEY」），
                # 不再套一层类名；其他意外保留类名，便于定位
                reason = str(e) if isinstance(e, AnswerFallback) else f"{type(e).__name__}: {e}"
                verdict = {"ok": False, "reason": reason}

        answerer_latency_ms = int((time.perf_counter() - t_ans) * 1000)
        if narrative and verdict.get("ok"):
            # 证据段仍用工具返回逐字拼（红线 3），模型只占解读这一段
            answer = build_answer([narrative] + evidence_parts, role_cfg, metric_results,
                                  evidence_ids, guardrail_enabled)
            if degraded:
                answer = DEGRADE_PREFIX + "\n" + answer
            if cache_key and answer_cache is not None and answerer_cache != "hit":
                answer_cache.put(cache_key, narrative, question=question,
                                 model=answerer_model or "")
                answerer_cache = answerer_cache or "miss"
        else:
            narrative = None
            answerer_fallback_reason = verdict.get("reason") or "未知原因"
            if cache_key and answerer_cache is None:
                answerer_cache = "miss"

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
        # T23：谁写的解读、花了多久、为什么没用上模型（模板兜底时必填）
        "answerer": answerer_name,
        "answerer_model": answerer_model,
        "answerer_latency_ms": answerer_latency_ms,
        "answerer_fallback_reason": answerer_fallback_reason,
        # T24：这次解读是缓存命中、重新生成，还是旧缓存失配后重建
        "answerer_cache": answerer_cache,
        # T10 新增 degraded / reason：降级也算「没挂上证据」，评测里单独一列，不并进通过
        "guardrail": {"enabled": guardrail_enabled, "rejected": rejected,
                      "degraded": degraded, "reason": decision["reason"],
                      "consistency": consistency},
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
    }

    if save_trace:
        _write_trace(trace, question)

    return {"answer": answer, "trace": trace, "rejected": rejected,
            "narrative": narrative, "answerer": answerer_name}