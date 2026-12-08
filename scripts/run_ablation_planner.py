"""比较规则规划器与 LLM 规划器在同一组问题上的工具选择。

记录工具序列、引用率、数字一致性和规划延迟。引用与数字一致性由证据约束和工具层处理。

未配置 `LLM_API_KEY` 时，LLM 通道回落到规则规划器；该结果只用于验证回落等价性，不能用于比较真实模型规划效果。

运行：
    python scripts/run_ablation_planner.py
    python scripts/run_ablation_planner.py --model <model-name>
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
from scripts.run_eval import QUESTIONS   # 与 12 题协议评测使用同一组问题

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
        f"- 题数：{total}；总耗时 {summary['elapsed_sec']} 秒；规则回落路径仍可用。",
        f"- LLM 模型：{summary['llm_model'] or '（未指定）'}；"
        f"回落 {fallback_n}/{total} 题。",
    ]
    if not summary["real_llm_ran"]:
        lines += [
            "",
            "> **本次没有真实 LLM 参与**：未配置 `LLM_API_KEY`，LLM 通道每题都回落到规则版，",
            "> 下表两组数字必然相同，只验证回落等价性，不评价真实 LLM 的工具选择效果。",
            "> 真实模型对照需配置接口后重新运行本脚本。",
        ]
    lines += [
        "",
        "| 指标 | 规则版 | LLM 版 |",
        "| --- | --- | --- |",
        f"| 引用率（包含 source_id 的题占比） | {summary['rule']['citation_rate']:.0%} | {summary['llm']['citation_rate']:.0%} |",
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
        "## 结果解释",
        "",
        "- **证据约束独立于规划器**：引用率与数字一致性由工具层和证据约束处理，规划器变化不应改变这些规则。"
        "本次全部回落，因此两组相同只验证回落路径的一致性。",
        "- **规划器影响工具与参数选择**：工具序列差异用于观察规划效果；未运行真实 LLM 时，该差异不构成模型能力证据。",
        "- 规划延迟只包含调度开销，不包含工具执行时间。",
    ]
    (EVAL_DIR / "ablation_planner.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    print(f"\n[消融] 规则 vs LLM：工具序列一致 {same_n}/{total}，回落 {fallback_n}/{total}，"
          f"真实 LLM 参与 {'是' if summary['real_llm_ran'] else '否'}")
    print(f"报告：{EVAL_DIR / 'ablation_planner.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
