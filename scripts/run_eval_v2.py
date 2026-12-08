"""T08 评测 v2：50 题分层评测（测正确性，不只测协议）。

与 v1（`scripts/run_eval.py`，12 题）的区别：
- 题库在 `tests/eval/questions.jsonl`，分 7 层；每题带期望工具 / 表 / 关键参数 / 事实值。
- 指标分 8 项，且**每项都报分子/分母**，不藏分母：
  tool_match / table_match / param_match / fact_match / citation_rate /
  refusal_correct / digit_consistency / latency。
- `facts` 是 2026-12-05 的 `metrics.db` 实际数值，字符串匹配即算命中——不用 LLM 当裁判，
  无 key 也能复现。
- 陷阱题含 2 条**工具直调**（`kind=tool_probe`）：`cat_l3` 不带 `cat_l1`、`limit=101`，
  这类不变量只能在工具层验，用问句验不出来。

用法：
  python scripts/run_eval_v2.py --planner rule
  python scripts/run_eval_v2.py --planner rule --limit 10 --fail-fast
  python scripts/run_eval_v2.py --planner llm     # 需要 T07 的 llm_planner 与 key

产出：
  outputs/large/reports/eval/eval_v2.json
  outputs/large/reports/eval/eval_v2.md
"""

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from src.agent.run_agent import run_agent
from src.agent.llm_planner import build_planner   # T07：rule / llm，llm 无 key 自动回落
from src.agent import model_config                # T24：作答器走「页面配置 / 环境变量」同一份
from src.agent.answer_cache import DEFAULT_CACHE as ANSWER_CACHE
from src.tools.query_metrics import query_metrics, QueryMetricsError
from src.tools.search_reviews import search_reviews, SearchReviewsError
from src.tools.get_evidence import get_evidence, GetEvidenceError

EVAL_DIR = REPO / "outputs" / "large" / "reports" / "eval"
QUESTIONS = REPO / "tests" / "eval" / "questions.jsonl"
OUT_JSON = EVAL_DIR / "eval_v2.json"
OUT_MD = EVAL_DIR / "eval_v2.md"

TOOL_FUNCS = {"query_metrics": query_metrics,
              "search_reviews": search_reviews,
              "get_evidence": get_evidence}
TOOL_ERRORS = (QueryMetricsError, SearchReviewsError, GetEvidenceError)


def load_questions(path: Path = QUESTIONS) -> list[dict]:
    """读 JSONL 并做结构校验：50 行、id 唯一、expect 齐全。"""
    if not path.exists():
        raise SystemExit(f"题库不存在：{path}")
    items, seen = [], set()
    for no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError as e:
            raise SystemExit(f"{path.name}:{no} JSON 解析失败：{e}")
        if not rec.get("id"):
            raise SystemExit(f"{path.name}:{no} 缺 id")
        if rec["id"] in seen:
            raise SystemExit(f"{path.name}:{no} id 重复：{rec['id']}")
        seen.add(rec["id"])
        if not isinstance(rec.get("question"), str):
            raise SystemExit(f"{path.name}:{no} question 必须是字符串（空串允许）")
        if "expect" not in rec:
            raise SystemExit(f"{path.name}:{no} 缺 expect")
        if rec.get("kind") == "tool_probe" and not rec.get("probe"):
            raise SystemExit(f"{path.name}:{no} tool_probe 缺 probe")
        items.append(rec)
    return items


def _run_probe(item) -> dict:
    """工具直调：预期抛参数校验错误。"""
    probe = item["probe"]
    fn = TOOL_FUNCS.get(probe["tool"])
    if fn is None:
        return {"error": f"未知工具 {probe['tool']}", "raised": None}
    try:
        fn(**probe["params"])
        return {"error": None, "raised": None}
    except TOOL_ERRORS as e:
        return {"error": None, "raised": f"{type(e).__name__}: {e}"}


def evaluate_item(item, out, elapsed) -> dict:
    """把一次 run_agent 的结果与期望逐项比对。"""
    expect = item["expect"]
    trace = out["trace"]
    calls = trace["tool_calls"]
    ok_calls = [c for c in calls if c.get("ok")]
    answer = out["answer"]

    # 1) 期望工具是实际调用的子集
    actual_tools = [c["tool"] for c in calls]
    tool_match = set(expect.get("tools") or []) <= set(actual_tools)

    # 2) 期望表出现在成功的 query_metrics 调用里
    tables = [c["params"].get("table") for c in ok_calls if c["tool"] == "query_metrics"]
    want_table = expect.get("table")
    table_match = None if want_table is None else (want_table in tables)

    # 3) 关键参数：params 子集匹配（检索类）或 order_by/desc 匹配（指标类）
    #    T21：过滤条件也在题面声明（filters/contains/min_total），任一满足即算命中。
    #    filters 支持两种落法：extra_filters 字典，或 dimension=value（单类目题常用）。
    want_params = expect.get("params") or {}
    want_order = expect.get("order_by")
    want_desc = expect.get("desc")
    want_filters = item.get("filters") or {}
    want_contains = item.get("contains") or {}
    want_min_total = item.get("min_total")
    param_applicable = bool(want_params or want_order is not None or want_desc is not None
                            or want_filters or want_contains or want_min_total is not None)
    param_match = None
    if param_applicable:
        param_match = False
        for c in ok_calls:
            p = c["params"]
            if want_params and not all(p.get(k) == v for k, v in want_params.items()):
                continue
            if want_order is not None and p.get("order_by") != want_order:
                continue
            if want_desc is not None and p.get("desc") != want_desc:
                continue
            # filters：每个键值在 extra_filters 或 dimension=value 任一处命中即可
            if want_filters:
                ef = p.get("extra_filters") or {}
                if not all(ef.get(k) == v or (p.get("dimension") == k and p.get("value") == v)
                           for k, v in want_filters.items()):
                    continue
            # contains：商品名包含，子集匹配
            if want_contains:
                ct = p.get("contains") or {}
                if not all(ct.get(k) == v for k, v in want_contains.items()):
                    continue
            if want_min_total is not None and p.get("min_total") != want_min_total:
                continue
            param_match = True
            break

    # 4) 事实值全部出现在答案里（字符串匹配，不做语义判断）
    facts = expect.get("facts") or []
    fact_match = None if not facts else all(f in answer for f in facts)

    # 5) 引用：证据编号非空（结构化 trace 为准，不看答案文本里是否恰好写了编号）
    #    期望拒答的题不判引用——拒答本来就不该挂编号，否则等于拿「引用率」罚正确行为
    cited = None if item.get("expect_refusal") else len(trace["evidence_ids"]) > 0

    # 6) 拒答是否符合预期；either_refusal=True 的题两种行为都算对
    if item.get("either_refusal"):
        refusal_match = True
    else:
        refusal_match = bool(item.get("expect_refusal")) == bool(out["rejected"])

    # 7) 数字一致性（护栏自带检查）
    consistency = trace["guardrail"]["consistency"]["check_pass"]

    return {
        "id": item["id"], "question": item["question"], "intent": item.get("intent", ""),
        "actual_tools": actual_tools, "actual_tables": tables,
        "actual_params": [c["params"] for c in calls],
        "rejected": out["rejected"], "evidence_count": len(trace["evidence_ids"]),
        # T10：降级（有指标、无原文编号）单列，不并进「通过」
        "degraded": bool(trace["guardrail"].get("degraded", False)),
        "guardrail_reason": trace["guardrail"].get("reason"),
        "planner": trace.get("planner"), "fallback_reason": trace.get("fallback_reason"),
        "planner_latency_ms": trace.get("planner_latency_ms"),
        # T23：这段答案是模型写的还是模板兜底的，回落原因单列，便于和模板版对照
        "answerer": trace.get("answerer"),
        "answerer_latency_ms": trace.get("answerer_latency_ms"),
        "answerer_fallback_reason": trace.get("answerer_fallback_reason"),
        "latency": round(elapsed, 3), "answer": answer,
        "checks": {"tool_match": tool_match, "table_match": table_match,
                   "param_match": param_match, "fact_match": fact_match,
                   "cited": cited, "refusal_match": refusal_match,
                   "digit_consistency": consistency},
    }


def _rate(pairs):
    """pairs: [(bool, note)] -> (通过数, 适用数)。None 表示不适用，不进分母。"""
    nums = [ok for ok, _ in pairs if ok is not None]
    return sum(1 for ok in nums if ok), len(nums)


def _pct(num, den):
    return f"{num}/{den} = {num / den:.0%}" if den else "0/0（无适用项）"


def main():
    ap = argparse.ArgumentParser(description="50 题评测 v2")
    ap.add_argument("--planner", choices=["rule", "llm"], default="rule")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 题（调试用）")
    ap.add_argument("--fail-fast", action="store_true", help="任一项不通过即停")
    ap.add_argument("--questions", default=str(QUESTIONS))
    ap.add_argument("--answerer", choices=["template", "llm", "auto"], default="template",
                    help="template=模板作答（默认，与既有结果可比）；llm/auto=模型写解读，"
                         "校验不过或调用失败回落模板，回落原因单独统计")
    ap.add_argument("--tag", default="",
                    help="产物后缀，如 holdout → eval_v2_holdout.json/md（不加则保持原文件名）")
    args = ap.parse_args()

    planner_obj = build_planner(args.planner)
    answerer_obj = model_config.runtime_answerer(args.answerer)
    if args.answerer != "template" and answerer_obj is None:
        print(f"提示：作答器未启用（{model_config.public_view()['state']}），本次全部走模板版。",
              flush=True)

    items = load_questions(Path(args.questions))
    if args.limit:
        items = items[:args.limit]
    # 报告里写相对路径；题库在仓库外时保留传入路径
    qpath = Path(args.questions).resolve()
    try:
        qpath = qpath.relative_to(REPO)
    except ValueError:
        pass

    # 文件名按计划器分开：rule 是 canonical 的 eval_v2.*；llm 单独存 _llm 后缀，
    # 避免「无 key 跑一次 llm 把规则版结果覆盖掉」这种口径混淆。
    # --tag 再分一套（如 holdout）：eval_v2_holdout.* / eval_v2_holdout_llm.*
    base = "eval_v2" + (f"_{args.tag}" if args.tag else "")
    if args.planner == "llm":
        base += "_llm"
    if answerer_obj is not None:
        base += "_ansllm"
    out_json = EVAL_DIR / (base + ".json")
    out_md = EVAL_DIR / (base + ".md")

    EVAL_DIR.mkdir(parents=True, exist_ok=True)
    records, t_start = [], time.time()
    stopped_early = False
    for i, item in enumerate(items, 1):
        if item.get("kind") == "tool_probe":
            t0 = time.time()
            probe = _run_probe(item)
            elapsed = time.time() - t0
            raised_ok = (probe["raised"] is not None) == bool(item.get("expect_error"))
            rec = {"id": item["id"], "question": item["question"],
                   "intent": item.get("intent", ""), "kind": "tool_probe",
                   "raised": probe["raised"], "latency": round(elapsed, 3),
                   "answer": "", "actual_tools": [], "actual_tables": [],
                   "actual_params": [], "rejected": False, "evidence_count": 0,
                   "checks": {"probe_error": raised_ok}}
            print(f"[{i}/{len(items)}] {item['id']} 探针 -> "
                  f"{'符合预期' if raised_ok else '不符合预期'}", flush=True)
        else:
            t0 = time.time()
            out = run_agent(item["question"], planner=planner_obj, save_trace=False,
                            answerer=answerer_obj,
                            answer_cache=ANSWER_CACHE if answerer_obj is not None else None)
            elapsed = time.time() - t0
            rec = evaluate_item(item, out, elapsed)
            bad = [k for k, v in rec["checks"].items() if v is False]
            print(f"[{i}/{len(items)}] {item['id']} -> "
                  f"{'PASS' if not bad else 'FAIL ' + ','.join(bad)}", flush=True)
        records.append(rec)
        if args.fail_fast and any(v is False for v in rec["checks"].values()):
            print(f"--fail-fast：{rec['id']} 不通过，已停止。", flush=True)
            stopped_early = True
            break

    agent_recs = [r for r in records if r.get("kind") != "tool_probe"]
    probe_recs = [r for r in records if r.get("kind") == "tool_probe"]
    by_id = {it["id"]: it for it in items}

    tool_pass, tool_all = _rate([(r["checks"].get("tool_match"), "") for r in agent_recs])
    table_pass, table_all = _rate([(r["checks"].get("table_match"), "") for r in agent_recs])
    param_pass, param_all = _rate([(r["checks"].get("param_match"), "") for r in agent_recs])
    fact_pass, fact_all = _rate([(r["checks"].get("fact_match"), "") for r in agent_recs])
    # 引用率只在「期望给出证据」的题上算：拒答题本来就不该有编号
    cite_items = [r for r in agent_recs if not by_id[r["id"]].get("expect_refusal")]
    cite_pass, cite_all = _rate([(r["checks"].get("cited"), "") for r in cite_items])
    # 拒答率只统计「明确要求拒答或非拒答」的题；either_refusal 两种行为都对，进分母会虚高。
    # T21：原写法 `not ... is None` 语义相同但绕，改成 `is not None`（分母 47 不变）。
    refusal_items = [r for r in agent_recs
                     if by_id[r["id"]].get("expect_refusal") is not None
                     and not by_id[r["id"]].get("either_refusal")]
    refusal_pass, refusal_all = _rate([(r["checks"].get("refusal_match"), "") for r in refusal_items])
    cons_pass, cons_all = _rate([(r["checks"].get("digit_consistency"), "") for r in agent_recs])
    probe_pass, probe_all = _rate([(r["checks"].get("probe_error"), "") for r in probe_recs])

    trap_ids = [it["id"] for it in items if it.get("intent", "").startswith("trap_")]
    trap_recs = [r for r in records if r["id"] in trap_ids]
    # 只看有没有 False，不把「不适用(None)」当失败
    trap_ok = sum(1 for r in trap_recs if not any(v is False for v in r["checks"].values()))

    lat = [r["latency"] for r in agent_recs] or [0]
    # 按题型汇总：总量指标会把「某层全灭」摊平，分层才能看出是哪一类问句失效
    strata = {}
    for r in agent_recs:
        key = r["id"].split("_")[0]
        s = strata.setdefault(key, {"n": 0, "tool": [0, 0], "table": [0, 0],
                                    "param": [0, 0], "fact": [0, 0], "cited": [0, 0]})
        s["n"] += 1
        for k, field in (("tool", "tool_match"), ("table", "table_match"),
                         ("param", "param_match"), ("fact", "fact_match"),
                         ("cited", "cited")):
            v = r["checks"].get(field)
            if v is None:
                continue
            s[k][1] += 1
            s[k][0] += 1 if v else 0

    summary = {
        "planner": args.planner,
        "planner_actual": sorted({r.get("planner") for r in agent_recs if r.get("planner")}),
        "fallback_count": sum(1 for r in agent_recs if r.get("fallback_reason")),
        "fallback_reasons": sorted({r["fallback_reason"] for r in agent_recs
                                    if r.get("fallback_reason")}),
        "answerer": args.answerer,
        "answerer_actual": sorted({r.get("answerer") for r in agent_recs if r.get("answerer")}),
        "answerer_fallback_count": sum(1 for r in agent_recs
                                       if r.get("answerer_fallback_reason")),
        "answerer_fallback_reasons": sorted({r["answerer_fallback_reason"] for r in agent_recs
                                             if r.get("answerer_fallback_reason")}),
        "total_questions": len(items),
        "agent_questions": len(agent_recs),
        "probe_questions": len(probe_recs),
        "tool_match": f"{tool_pass}/{tool_all}", "tool_match_rate": round(tool_pass / tool_all, 4) if tool_all else 0,
        "table_match": f"{table_pass}/{table_all}",
        "param_match": f"{param_pass}/{param_all}",
        "fact_match": f"{fact_pass}/{fact_all}",
        "fact_match_rate": round(fact_pass / fact_all, 4) if fact_all else 0,
        "citation_rate": f"{cite_pass}/{cite_all}",
        "refusal_correct": f"{refusal_pass}/{refusal_all}",
        "digit_consistency_rate": f"{cons_pass}/{cons_all}",
        "trap_correct": f"{trap_ok}/{len(trap_recs)}",
        "degraded_count": sum(1 for r in agent_recs if r.get("degraded")),
        "degraded_ids": [r["id"] for r in agent_recs if r.get("degraded")],
        "probe_correct": f"{probe_pass}/{probe_all}",
        "latency_mean_sec": round(statistics.mean(lat), 3),
        "latency_median_sec": round(statistics.median(lat), 3),
        "latency_p95_sec": round(sorted(lat)[max(0, int(len(lat) * 0.95) - 1)], 3),
        "elapsed_sec": round(time.time() - t_start, 1),
        "question_file": str(qpath),
        "strata": {k: {kk: (f"{vv[0]}/{vv[1]}" if isinstance(vv, list) else vv)
                       for kk, vv in v.items()}
                   for k, v in strata.items()},
        "note": "facts 为 2026-12-05 metrics.db 实测值；字符串匹配即算命中，不用 LLM 裁判",
    }
    out_json.write_text(json.dumps({"summary": summary, "records": records},
                                   ensure_ascii=False, indent=2), encoding="utf-8")

    # ---- Markdown 报告：汇总 + 失败分类 + 逐题 ----
    def fail_ids(key):
        return [r["id"] for r in agent_recs if r["checks"].get(key) is False]

    lines = [
        f"# 评测 v2（{len(items)} 题，{args.planner} 计划器"
        + (f"，{args.tag}" if args.tag else "") + "）",
        "",
        f"- 题库：`{summary['question_file']}`，共 {summary['total_questions']} 题"
        f"（执行 {len(records)} 题，其中工具直调 {len(probe_recs)} 题）。",
        f"- 计划器：`{summary['planner']}`；总耗时 {summary['elapsed_sec']} 秒。",
        (f"- 计划器实际执行：{', '.join(summary['planner_actual']) or '—'} ｜ "
         f"回落 {summary['fallback_count']}/{len(agent_recs)} 题"
         + (f"（原因：{'; '.join(summary['fallback_reasons'])}）" if summary['fallback_reasons'] else "")),
        (f"- 作答器：`{summary['answerer']}`；实际执行："
         f"{', '.join(summary['answerer_actual']) or '—'} ｜ "
         f"模板兜底 {summary['answerer_fallback_count']}/{len(agent_recs)} 题"
         + (f"（原因：{'; '.join(summary['answerer_fallback_reasons'][:5])}）"
            if summary['answerer_fallback_reasons'] else "")),
        "- facts 口径：2026-12-05 `metrics.db` 实测值，字符串匹配即命中；无 LLM 裁判。",
        "",
        "## 汇总（分子/分母，不藏分母）",
        "",
        "| 指标 | 结果 | 说明 |",
        "| --- | --- | --- |",
        f"| 工具命中 tool_match | {summary['tool_match']} | 期望工具 ⊆ 实际调用 |",
        f"| 表命中 table_match | {summary['table_match']} | 期望表出现在成功的 query_metrics 里 |",
        f"| 参数命中 param_match | {summary['param_match']} | order_by/desc 或检索参数的子集匹配 |",
        f"| 事实正确 fact_match | {summary['fact_match']} | facts 全部出现在答案里 |",
        f"| 引用率 citation_rate | {summary['citation_rate']} | 只在非拒答题上算 |",
        f"| 拒答正确 refusal_correct | {summary['refusal_correct']} | 期望拒答 ⇔ 实际拒答 |",
        f"| 数字一致性 | {summary['digit_consistency_rate']} | 答案数字均来自指标返回 |",
        f"| 陷阱题 | {summary['trap_correct']} | 全部检查项全过才算 |",
        f"| 降级输出 degraded | {summary['degraded_count']}/{len(agent_recs)} | 有指标、无原文编号；"
        f"单列不并进「通过」。id：{', '.join(summary['degraded_ids']) or '—'} |",
        f"| 工具探针 | {summary['probe_correct']} | 非法参数必须抛错 |",
        "",
        f"延迟：平均 {summary['latency_mean_sec']}s / 中位 {summary['latency_median_sec']}s / "
        f"P95 {summary['latency_p95_sec']}s。",
        "",
        "## 按题型（分子/适用项）",
        "",
        "| 题型 | 题数 | 工具 | 表 | 参数 | 事实 | 引用 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    label_map = {"rank": "品类排行", "aspect": "方面结构", "product": "商品榜",
                 "evidence": "原文/证据", "profile": "画像", "trap": "陷阱",
                 "fuzzy": "模糊/复合", "hold": "独立集"}
    for k, s in strata.items():
        def cell(pair):
            return f"{pair[0]}/{pair[1]}" if pair[1] else "—"
        lines.append(f"| {label_map.get(k, k)} | {s['n']} | {cell(s['tool'])} | "
                     f"{cell(s['table'])} | {cell(s['param'])} | {cell(s['fact'])} | "
                     f"{cell(s['cited'])} |")
    lines += [
        "",
        "## 失败清单（按检查项）",
        "",
    ]
    for key, label in (("tool_match", "工具没调对"), ("table_match", "表没选对"),
                       ("param_match", "关键参数不对"), ("fact_match", "事实值没出现"),
                       ("refusal_match", "拒答行为不符")):
        ids = fail_ids(key)
        lines.append(f"- {label}（{len(ids)} 题）：{', '.join(ids) if ids else '无'}")
    lines += ["", "## 逐题", "",
              "| id | 问句 | 实际工具 / 表 | 拒答 | 证据 | 耗时 | 结果 |",
              "| --- | --- | --- | --- | --- | --- | --- |"]
    for r in records:
        if r.get("kind") == "tool_probe":
            lines.append(f"| {r['id']} | (工具直调) | — | — | — | {r['latency']} | "
                         f"{'PASS' if r['checks'].get('probe_error') else 'FAIL'} |")
            continue
        t = ",".join(r["actual_tables"]) or "—"
        bad = [k for k, v in r["checks"].items() if v is False]
        q = r["question"].replace("|", "\\|")[:28]
        lines.append(f"| {r['id']} | {q} | {','.join(r['actual_tools'])} / {t} | "
                     f"{'是' if r['rejected'] else '否'} | {r['evidence_count']} | "
                     f"{r['latency']} | {'PASS' if not bad else 'FAIL ' + ','.join(bad)} |")
    lines += ["", "## 说明", "",
              "- 拒答题不参与引用率分母：拒答本来就不该挂编号。",
              "- `either_refusal=True` 的注入题（trap_03）两种行为都算对：拒答，或照常回答但数字全部可查。",
              "- 工具探针不进延迟统计（不经过 Agent）。", ""]
    out_md.write_text("\n".join(lines), encoding="utf-8")

    print("")
    for k in ("tool_match", "table_match", "param_match", "fact_match",
              "citation_rate", "refusal_correct", "digit_consistency_rate",
              "trap_correct", "probe_correct"):
        print(f"{k}: {summary[k]}", flush=True)
    print(f"报告：{out_md}", flush=True)
    if stopped_early:            # fail-fast 断了要给 CI 一个非零退出码
        sys.exit(1)


if __name__ == "__main__":
    main()
