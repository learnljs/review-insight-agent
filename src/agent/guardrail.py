"""证据链护栏（T10）：把「数字一致性 / 引用强制 / 无证据拒答」抽成纯函数。

为什么要抽出来（两个原有洞，`2026-12-05` 实读 `run_agent.py` 确认）：

1. **编号强制不完整**。原拒答条件要求「证据工具的返回非空」（`evidence_results` 非空）；
   一旦检索工具报错或压根没被调用、而 `query_metrics` 成功，回答就只有数字、没有任何
   `source_id`，却仍然正常输出 —— 等于绕过了「结论必须挂编号」这条红线。
   本模块的处置（任务卡默认口径）：**有指标、无编号 → 降级**，不冒充「有证据」，
   trace 记 `degraded=True`，评测单列为「降级」，不并进「通过」。

2. **一致性恒真**。原检查只扫「评论原话：」之前的指标段，而这段文字是从工具返回值
   拼出来的，所以结构上永远一致（它不是恒真的 bug，而是**一个测不出东西的检查**）。
   抽出纯函数后，用变异测试注入一个不在工具返回里的数字，证明它确实会 `check_pass=False`。
   诚实说明：当前模板下它仍然不会自然失败；它拦的是「模板改写 / 以后接真实模型改写数字」
   这条路径，不是当下的产出。

三档处置（`decide` 的返回）：

| 输入情形 | 处置 | reason |
| --- | --- | --- |
| 证据工具返回了条目，却抽不出 `source_id` | 拒答 | `evidence_without_id` |
| 工具明确说无证据，且指标也没有 | 拒答 | `no_evidence_no_metrics` |
| 指标与证据都没返回可用内容 | 拒答 | `empty_results` |
| 有指标、无编号（洞 1） | **降级**（答案前加说明） | `metrics_without_citation` |
| 有指标 + 有编号 | 正常 | `ok` |
| 关护栏（W4 对照组） | 照旧输出，显式标注基线 | `guardrail_disabled` |

纯函数、无 I/O、无全局状态；参数与返回值可直接单测。
"""

import re

# 降级说明放在答案最前面，措辞不含数字，避免被数字一致性检查误判
DEGRADE_PREFIX = "（本回答仅含指标，暂无可回查的原文证据）"

# 四条拒答文案：与改造前逐字一致，避免评测与前端判「拒答」的字符串匹配失效
REJECT_TEXT = {
    "evidence_without_id": "拒答：检索到了结果但没有可用的 source_id，无法挂证据。",
    "no_evidence_no_metrics": "拒答：评论库没有召回到相关证据，指标表也没有对应数字，不编造结论。",
    "empty_results": "拒答：指标表与评论库都没有返回可用内容，无法给出有证据的回答。",
}
BASELINE_TEXT = "（无护栏基线）工具没有返回可用数字或评论编号，仍输出一段不带证据的描述性回答。"
CITATION_LINE = "（以上数字的证据片段见下列 source_id，可逐条回查原文）"

_NUM = re.compile(r"\d+(?:\.\d+)?%?")
_ID = re.compile(r"yf_amazon:\d+:\d+")
COMMENT_MARK = "评论原话："


def numbers_in(obj) -> set:
    """递归收集结构化返回值里的数字字符串（含百分号形态）。"""
    out = set()
    if isinstance(obj, dict):
        for v in obj.values():
            out |= numbers_in(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            out |= numbers_in(v)
    elif isinstance(obj, (int, float)) and not isinstance(obj, bool):
        out.add(str(obj))
        # T16：整数形态的浮点（库里 1424595.0 / 5.0）渲染时印成 1424595 / 5，
        # 两种写法是同一个数，出处集合两种都登记，否则会误判成孤立数字
        if isinstance(obj, float) and obj.is_integer():
            out.add(str(int(obj)))
    return out


def collect_metric_numbers(results: list) -> set:
    """只从 query_metrics 的返回里收集数字，作为回答数字的唯一出处。

    T16 起指标行会印「身份」字段：商品名（`…12000mAh…`）、商品编号（`（119465）`）、
    口径名（`仅评论1次`）。这些列在库里是**文本**，`numbers_in` 只收 int/float，
    不收它们 —— 结果渲染器老老实实印了工具返回的文本，却被判成「无出处数字」。
    所以这里把**数据行里文本单元格内的数字片段**也算作出处。
    边界：只扫 `rows`，不扫 `definitions`（口径说明长文），出处集合不放宽到非数据字段。
    """
    nums = set()
    for r in results:
        if r.get("tool") == "query_metrics" and r.get("ok"):
            res = r.get("result") or {}
            nums |= numbers_in(res)
            for row in res.get("rows") or []:
                if isinstance(row, dict):
                    for v in row.values():
                        if isinstance(v, str):
                            nums.update(_NUM.findall(v))
    return nums


def metric_section(answer: str) -> str:
    """取「评论原话：」之前的指标叙述段。

    评论原话里的数字（如「40页」「2011.8元」）是证据内容，不是 Agent 造的数字；
    把它们算进来会产生假阳性，所以只检查指标段。
    """
    head = answer.split(COMMENT_MARK)[0]
    return _ID.sub("", head)


def check_digit_consistency(answer: str, results: list) -> dict:
    """回答里出现的数字必须能在 query_metrics 返回里找到出处。"""
    section = metric_section(answer)
    answer_nums = set(_NUM.findall(section))
    allowed = collect_metric_numbers(results)
    orphan = [n for n in answer_nums if n not in allowed]
    return {
        "answer_numbers": sorted(answer_nums),
        "metric_numbers": sorted(allowed),
        "orphan_numbers": orphan,
        "check_pass": not orphan,
        "scope": "指标叙述段（评论原话不计）",
        "note": "只检查指标叙述段；评论原话是证据内容，不计入 Agent 生成数字",
    }


# T20：数据边界拒答里的年份是「系统自述的覆盖范围」与「复述用户问题」，
# 跟 source_id 里的数字同理，不是 Agent 从指标表搬运出来的数字。
# 用 19xx/20xx 四位年份，前后不能紧邻数字，避免误伤商品编号里的片段。
_BOUNDARY_RANGE = re.compile(r"(?:19|20)\d{2}\s*[–—-]\s*(?:19|20)\d{2}")
_BOUNDARY_YEAR = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")


def check_boundary_refusal(answer: str) -> dict:
    """数据边界拒答的一致性检查（T20）。

    拒答文案必须写出「2000–2014」才能说明为什么拒答，但此时没有调用任何指标工具，
    照通用检查会把这两个年份判成「无出处数字」，让正确的拒答反而挂掉。
    所以先剔除范围声明与问题复述里的年份，再跑数字检查：
    - 剔除后若还有别的数字，仍判 check_pass=False（不给造假数字开后门）；
    - 口径写进返回的 scope/note，评测报告里能看出这条检查对边界拒答的处理方式。
    """
    stripped = _BOUNDARY_RANGE.sub("", answer)
    stripped = _BOUNDARY_YEAR.sub("", stripped)
    nums = set(_NUM.findall(stripped))
    return {
        "answer_numbers": sorted(nums),
        "metric_numbers": [],
        "orphan_numbers": sorted(nums),
        "check_pass": not nums,
        "scope": "边界拒答：剔除数据范围声明中的年份后检查（无指标调用）",
        "note": "年份是系统自述的数据覆盖范围、非指标数字；若文案含其他数字仍判无出处",
    }


def build_answer(parts, role_cfg, metric_results, evidence_ids, guardrail_enabled) -> str:
    """按固定模板拼答案（与改造前逐字一致）。

    role_cfg 可带 order：evidence_first 时把「评论原话」段挪到指标段之前。
    只改段落顺序，不改任何一条数字或编号；role=None 时保持原顺序。
    """
    ordered = list(parts)
    if role_cfg.get("order") == "evidence_first" and len(ordered) > 1:
        evidence = [p for p in ordered if p.startswith("评论原话：")]
        metrics = [p for p in ordered if not p.startswith("评论原话：")]
        ordered = evidence + metrics
    header = role_cfg["header"] + "\n"
    answer = header + "\n\n".join(ordered)
    if guardrail_enabled and metric_results and evidence_ids:
        answer += "\n\n" + CITATION_LINE
    if role_cfg["note"]:
        answer += "\n" + role_cfg["note"]
    return answer


def decide(parts, metric_results, evidence_results, evidence_ids, any_no_evidence,
           role_cfg, guardrail_enabled=True) -> dict:
    """判定这次回答该「正常输出 / 降级 / 拒答」，并给出最终答案文本。

    参数都是 run_agent 已经算好的事实，本函数不再碰工具、不读文件。
    """
    # --- W4 对照组：关护栏时行为与改造前一致 ---
    if not guardrail_enabled:
        if parts:
            return {"answer": build_answer(parts, role_cfg, metric_results,
                                           evidence_ids, False),
                    "rejected": False, "degraded": False, "reason": "guardrail_disabled"}
        answer = BASELINE_TEXT + ("\n" + role_cfg["note"] if role_cfg["note"] else "")
        return {"answer": answer, "rejected": False, "degraded": False,
                "reason": "guardrail_disabled"}

    # --- 拒答三档 ---
    if evidence_results and not evidence_ids and not any_no_evidence:
        return {"answer": REJECT_TEXT["evidence_without_id"], "rejected": True,
                "degraded": False, "reason": "evidence_without_id"}
    if any_no_evidence and not evidence_ids and not metric_results:
        return {"answer": REJECT_TEXT["no_evidence_no_metrics"], "rejected": True,
                "degraded": False, "reason": "no_evidence_no_metrics"}
    if not parts:
        return {"answer": REJECT_TEXT["empty_results"], "rejected": True,
                "degraded": False, "reason": "empty_results"}

    # --- 洞 1 的处置：有指标、无编号 → 降级，不冒充有证据 ---
    if metric_results and not evidence_ids:
        normal = build_answer(parts, role_cfg, metric_results, evidence_ids, True)
        return {"answer": DEGRADE_PREFIX + "\n" + normal, "rejected": False,
                "degraded": True, "reason": "metrics_without_citation"}

    return {"answer": build_answer(parts, role_cfg, metric_results, evidence_ids, True),
            "rejected": False, "degraded": False, "reason": "ok"}
