"""T07 消融：规则版规划器 vs LLM 规划器，同一套题跑两遍并对比。

对比四项（都是规划层能影响、且不影响护栏的指标）：
- 工具选择：调了哪些工具、顺序是否一致（不一致的题逐条列出）
- 引用率：回答是否挂了 source_id（护栏在，理论上都应 100%）
- 数字一致性：回答里的数字能否在 query_metrics 返回里找到
- 规划延迟：planner_latency_ms

没有 `LLM_API_KEY` 时，LLM 版会全部回落规则版：脚本照跑，报告里如实写
「本次无 key，仅验证回落等价性，真实 LLM 对比未做」——不假装跑过。

运行：
    python scripts/run_ablation_planner.py
    set LLM_API_KEY=... & python scripts/run_ablation_planner.py --model gpt-4o-mini
"""

import argparse
import json
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from src.agent.run_agent import run_agent
from src.agent.llm_planner import build_planner
from scripts.run_eval import QUESTIONS   # 与 12 题评测同一套问题，避免两套题打架

EVAL_DIR = REPO / "outputs" / "large" / "reports" / "eval"


def _run(planner, question):
    out = run_agent(question, planner=planner, save_trace=False)
    tr = out["trace"]
    return {
        "planner": tr["planner"],
        "llm_model": tr.get("llm_model"),
        "fallback_reason": tr.get("fallback_reason"),
        "planner_latency_ms": tr.get("planner_latency_ms"),
        "tools": [c["tool"] for c in tr["tool_calls"]],
        "params": tr["params"],
        "evidence_ids": len(tr["evidence_ids"]),
        "rejected": out["rejected"],
        "digit_consistent": tr["guardrail"]["consistency"]["check_pass"],
        "elapsed": tr["elapsed"],
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=None)
    ap.add_argument("--timeout", type=float, default=20)
    args = ap.parse_args()

    EVAL_DIR.mkdir(parents=True, exist_ok=True)
    rule = build_planner("rule")
    llm = build_planner("llm", model=args.model, timeout=args.timeout)

    t0 = time.time()
    records = []
    for q in QUESTIONS:
        r = _run(rule, q)
        m = _run(llm, q)
        records.append({
            "question": q,
            "rule": r,
            "llm": m,
            "same_tools": r["tools"] == m["tools"],
            "fell_back": bool(m["fallback_reason"]),
        })
        print(f"[{len(records)}/{len(QUESTIONS)}] {q} | rule={r['tools']} | llm={m['tools']}"
              + ("  ← 回落" if m["fallback_reason"] else ""), flush=True)

    total = len(records)
    fallback_n = sum(1 for x in records if x["fell_back"])
    same_n = sum(1 for x in records if x["same_tools"])

    def rate(key, sub):
        ok = sum(1 for x in records if x[key][sub])
        return round(ok / total, 4) if total else 0.0

    summary = {
        "questions": total,
        "llm_model": llm.model or None,
        "llm_fallback_questions": fallback_n,
        "real_llm_ran": fallback_n < total,
        "same_tool_sequence": same_n,
        "rule": {
            "citation_rate": rate("rule", "evidence_ids"),
            "digit_consistency_rate": rate("rule", "digit_consistent"),
            "avg_planner_latency_ms": round(sum(x["rule"]["planner_latency_ms"] or 0 for x in records) / total, 1),
        },
        "llm": {
            "citation_rate": rate("llm", "evidence_ids"),
            "digit_consistency_rate": rate("llm", "digit_consistent"),
            "avg_planner_latency_ms": round(sum(x["llm"]["planner_latency_ms"] or 0 for x in records) / total, 1),
        },
        "elapsed_sec": round(time.time() - t0, 1),
    }

    (EVAL_DIR / "ablation_planner.json").write_text(
        json.dumps({"summary": summary, "records": records}, ensure_ascii=False, indent=2),
        encoding="utf-8")

    lines = [
        "# 消融：规则版规划器 vs LLM 规划器",
        "",
        f"- 题数：{total}；总耗时 {summary['elapsed_sec']} 秒；退化路线仍全部可用。",
        f"- LLM 模型：{summary['llm_model'] or '（未指定）'}；"
        f"回落 {fallback_n}/{total} 题。",
    ]
    if not summary["real_llm_ran"]:
        lines += [
            "",
            "> **本次没有真实 LLM 参与**：未配置 `LLM_API_KEY`，LLM 版每题都回落到规则版，",
            "> 因此下表两组数字必然相同，只能证明「回落等价」，不能证明「LLM 选得更准」。",
            "> 真实对比需配置密钥后重跑本脚本，脚本会自动改成真实数字。",
        ]
    lines += [
        "",
        "| 指标 | 规则版 | LLM 版 |",
        "| --- | --- | --- |",
        f"| 引用率（挂 source_id 的题占比） | {summary['rule']['citation_rate']:.0%} | {summary['llm']['citation_rate']:.0%} |",
        f"| 数字一致性（无孤立数字的题占比） | {summary['rule']['digit_consistency_rate']:.0%} | {summary['llm']['digit_consistency_rate']:.0%} |",
        f"| 平均规划延迟 | {summary['rule']['avg_planner_latency_ms']} ms | {summary['llm']['avg_planner_latency_ms']} ms |",
        f"| 工具序列与规则版一致 | — | {same_n}/{total} |",
        "",
        "## 逐题工具选择",
        "",
    ]
    for x in records:
        tag = "（回落）" if x["fell_back"] else ""
        lines.append(f"- {x['question']}{tag}：rule `{' → '.join(x['rule']['tools'])}`"
                     f"｜llm `{' → '.join(x['llm']['tools'])}`")
    lines += [
        "",
        "## 怎么看这张对比",
        "",
        "- **护栏不随规划器变化**：引用率与数字一致性由工具层与护栏决定，换规划器不应改变，"
        "两组相同恰好说明护栏是独立于模型的硬约束。",
        "- **规划器只影响「先查哪张表、要不要召回原话」**：工具序列不一致的题才是 LLM 真正"
        "起作用的地方；无 key 时这个数字没有意义。",
        "- 规划延迟是纯调度开销，不含工具执行；引用它比较两种规划器的响应成本。",
    ]
    (EVAL_DIR / "ablation_planner.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    print(f"\n[消融] 规则 vs LLM：工具序列一致 {same_n}/{total}，回落 {fallback_n}/{total}，"
          f"真实 LLM 参与 {'是' if summary['real_llm_ran'] else '否'}")
    print(f"报告：{EVAL_DIR / 'ablation_planner.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
