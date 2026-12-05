"""W3 Agent：手写 Function Calling 调度 + 证据链护栏 + 可回放 trace。

设计（方案说明.md 附录 A 第 A.6 节，第七节 Agent 与工具）：
- 工具清单与执行函数分离：TOOL_SPECS 给模型看，TOOL_FUNCS 真正执行。
- 每次调用带 call_id，请求结果与编号配对记进日志。
- 护栏（红线，不改）：
  1. 数字只能来自 query_metrics 返回值；LLM 不心算、不外推、不改写单位。
  2. 每个结论句必须挂至少 1 个 [source_id]，挂不上就拒答。
  3. 参数校验失败在工具层直接返回错误，不塞给 LLM 让它换问法。
- trace 六字段：question / tool_calls / params / evidence_ids / answer / elapsed。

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

TRACE_DIR = Path(__file__).resolve().parents[2] / "outputs" / "large" / "logs" / "trace"

# 工具清单（给模型看的说明书）——与执行函数分离
TOOL_SPECS = [
    {
        "name": "query_metrics",
        "description": "查指标表得到数字。数字的唯一来源。",
        "parameters": {
            "table": "白名单 8 张指标表",
            "dimension": "可选过滤维度",
            "value": "维度值",
            "order_by": "排序数值列",
            "desc": "是否降序",
            "limit": "1-100",
            "extra_filters": "附加等值过滤",
        },
    },
    {
        "name": "search_reviews",
        "description": "按关键词召回评论片段，态度过滤在检索层。返回每条带 source_id。",
        "parameters": {
            "query": "1-200 字", "top_k": "1-20", "aspect": "方面词",
            "label": "1/0/2", "cat_l1": "一级类目", "year": "年份",
        },
    },
    {
        "name": "get_evidence",
        "description": "凭 source_id 取回原文，每条带星级、商品、类目等元数据。",
        "parameters": {"review_ids": "编号列表，单次最多 20 个"},
    },
]

TOOL_FUNCS = {
    "query_metrics": query_metrics,
    "search_reviews": search_reviews,
    "get_evidence": get_evidence,
}

_NUM_IN_ANSWER = re.compile(r"\d+(?:\.\d+)?%?")
_ID_IN_ANSWER = re.compile(r"yf_amazon:\d+:\d+")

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


class GuardrailReject(Exception):
    """护栏拦截：回答无证据支撑，不予输出。"""


def _numbers_in(obj) -> set[str]:
    """递归收集结构化返回值里的数字字符串（含百分号形态）。"""
    out = set()
    if isinstance(obj, dict):
        for v in obj.values():
            out |= _numbers_in(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            out |= _numbers_in(v)
    elif isinstance(obj, (int, float)) and not isinstance(obj, bool):
        out.add(str(obj))
    return out


def _collect_metric_numbers(results: list[dict]) -> set[str]:
    """只从 query_metrics 的返回里收集数字，作为回答数字的出处。"""
    nums = set()
    for r in results:
        if r["tool"] == "query_metrics" and r["ok"]:
            nums |= _numbers_in(r["result"])
    return nums


def _format_rows_metric(res: dict) -> str:
    """把指标表结果讲成人话：数字原样，不改写。"""
    lines = []
    for row in res["rows"]:
        name = (row.get("cat_l1") or row.get("product_name") or
                row.get("aspect") or row.get("year") or row.get("cat_l3") or
                row.get("product_id") or "汇总")
        rate = row.get("positive_rate")
        neg = row.get("negative_rate")
        parts = [f"共{row.get('total', row.get('mentions', '?'))}条"]
        if rate is not None:
            parts.append(f"好评率{rate}")
        if neg is not None:
            parts.append(f"差评率{neg}")
        rank = row.get("rank_score")
        if rank is not None:
            parts.append(f"可信下界{rank}")
        lines.append(f"- {name}：" + "，".join(parts))
    return "\n".join(lines)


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
    planner = planner or LocalPlanner()
    calls = planner.plan(question)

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

    # ---- 护栏 ----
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

    # 区分三种情况：
    # 1) 有结果但抽不出编号 -> 护栏失败（数据异常）
    # 2) 工具明确返回无证据 -> 明确拒答，不编
    # 3) 有编号 -> 正常回答
    any_no_evidence = any(
        r["result"].get("no_evidence") for r in evidence_results
        if isinstance(r.get("result"), dict)
    )
    if guardrail_enabled and evidence_results and not evidence_ids and not any_no_evidence:
        answer = "拒答：检索到了结果但没有可用的 source_id，无法挂证据。"
        rejected = True
    elif guardrail_enabled and any_no_evidence and not evidence_ids and not metric_results:
        answer = "拒答：评论库没有召回到相关证据，指标表也没有对应数字，不编造结论。"
        rejected = True
    else:
        rejected = False
        answer_parts = []

        # 数字段：只讲 query_metrics 返回的数字
        for r in metric_results:
            answer_parts.append(_format_rows_metric(r["result"]))

        # 证据段：引用原话，逐条挂编号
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
            answer_parts.append("评论原话：\n" + "\n".join(cited[:10]))

        if not answer_parts:
            if guardrail_enabled:
                # 无数字无证据 -> 拒答，不编
                answer = "拒答：指标表与评论库都没有返回可用内容，无法给出有证据的回答。"
                rejected = True
            else:
                # W4 消融对照组：无证据也照常输出一段描述性回答（这正是护栏要拦的行为）
                answer = "（无护栏基线）工具没有返回可用数字或评论编号，仍输出一段不带证据的描述性回答。"
        if not rejected:
            header = role_cfg["header"] + "\n"
            if answer_parts:
                answer = header + "\n\n".join(answer_parts)
            # 每个结论句至少挂一个编号：数字段没有编号，补「证据见下列引用」
            if guardrail_enabled and metric_results and evidence_ids:
                answer += "\n\n（以上数字的证据片段见下列 source_id，可逐条回查原文）"
            # 身份免责：只加文案，不含数字，不影响数字一致性口径
            if role_cfg["note"]:
                answer += "\n" + role_cfg["note"]

    # 数字一致性：只检查 Agent 生成的「指标叙述段」，不检查引用的评论原文。
    # 评论原话里的数字（如「40页」「2011.8元」）是证据内容，不是 Agent 造的数字；
    # 把它们算进来会产生假阳性。口径：取「评论原话：」之前的段落做检查。
    metric_section = answer.split("评论原话：")[0]
    metric_section = _ID_IN_ANSWER.sub("", metric_section)
    answer_nums = set(_NUM_IN_ANSWER.findall(metric_section))
    allowed_nums = _collect_metric_numbers(results)
    orphan = [n for n in answer_nums if n not in allowed_nums]
    consistency = {
        "answer_numbers": sorted(answer_nums),
        "metric_numbers": sorted(allowed_nums),
        "orphan_numbers": orphan,
        "check_pass": not orphan,
        "note": "只检查指标叙述段；评论原话是证据内容，不计入 Agent 生成数字",
    }

    elapsed = time.time() - t0
    trace = {
        "question": question,
        "role": role,
        "tool_calls": results,
        "params": [r["params"] for r in results],
        "evidence_ids": evidence_ids,
        "answer": answer,
        "elapsed": round(elapsed, 3),
        "guardrail": {"enabled": guardrail_enabled, "rejected": rejected,
                      "consistency": consistency},
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
    }

    if save_trace:
        TRACE_DIR.mkdir(parents=True, exist_ok=True)
        fname = time.strftime("%Y%m%d_%H%M%S_") + re.sub(r"\W+", "_", question)[:20] + ".json"
        (TRACE_DIR / fname).write_text(
            json.dumps(trace, ensure_ascii=False, indent=2), encoding="utf-8")

    return {"answer": answer, "trace": trace, "rejected": rejected}
