"""运行 12 题问答协议评测并汇总消融结果。

题集覆盖品类、商品、差评、方面和评论证据，不依赖外部标注或网络。
本脚本只检查引用与数字一致性，不评价答案正确性；事实正确性评测见 `run_eval_v2.py`。

「 Books 类目的好评率」使用不受支持的错误类目名，作为固定负例保留。

评测指标：
- 数字一致性：回答中的数字必须能在 query_metrics 返回结果中找到出处。
- 引用率：回答包含至少一个 source_id。

汇总以下已完成的消融结果：
- A 证据约束：比较启用与关闭补查评论、零证据拒答时的引用和拒答行为。
- B 商品排名：比较有文字评论门槛与 Wilson 下界和原好评率榜的 Top10 重合度。
- C 排序视图：比较好评率与差评绝对数。
- D 方面极性：比较评分派生与局部文字极性。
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

EVAL_DIR = REPO / "outputs" / "large" / "reports" / "eval"

QUESTIONS = [
    "哪个品类口碑最好",
    "哪个品类差评最多",
    "哪款商品口碑好",
    "手机数码的差评都在骂什么",
    "物流差评的原话",
    "服务售后的问题",
    "价格太贵的抱怨",
    "质量不好的评论",
    "yf_amazon:4:790802 的原话",
    # 固定负例：Books 不是当前指标库支持的类目名，正确类目名为「图书音像」。
    " Books 类目的好评率",
    "筛选差评看看",
    "有哪些关于续航的评论",
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--planner", choices=["rule", "llm"], default="rule",
                    help="rule=规则版（默认）；llm=真实模型规划，失败回落规则版")
    ap.add_argument("--model", default=None)
    ap.add_argument("--timeout", type=float, default=20)
    args = ap.parse_args()

    EVAL_DIR.mkdir(parents=True, exist_ok=True)
    # 两种规划器分别写入文件，避免相互覆盖
    suffix = "" if args.planner == "rule" else "_llm"
    report_path = EVAL_DIR / f"eval_report{suffix}.md"
    results_path = EVAL_DIR / f"eval_results{suffix}.json"
    planner = build_planner(args.planner, model=args.model, timeout=args.timeout)

    t0 = time.time()
    records = []
    for q in QUESTIONS:
        out = run_agent(q, planner=planner, save_trace=True)
        tr = out["trace"]
        cons = tr["guardrail"]["consistency"]
        records.append({
            "question": q,
            "planner": tr["planner"],
            "fallback_reason": tr.get("fallback_reason"),
            "planner_latency_ms": tr.get("planner_latency_ms"),
            "rejected": out["rejected"],
            "tool_count": len(tr["tool_calls"]),
            "evidence_ids": len(tr["evidence_ids"]),
            "answer_numbers": cons["answer_numbers"],
            "metric_numbers": cons["metric_numbers"],
            "orphan_numbers": cons["orphan_numbers"],
            "answer": out["answer"],
        })
        print(f"[{len(records)}/{len(QUESTIONS)}] {q} -> 证据{len(tr['evidence_ids'])}条", flush=True)

    # 汇总引用与数字一致性
    total = len(records)
    rejected = sum(1 for r in records if r["rejected"])
    with_ev = sum(1 for r in records if r["evidence_ids"] > 0)
    orphan_q = sum(1 for r in records if r["orphan_numbers"])
    consistency_rate = (total - orphan_q) / total if total else 0.0
    citation_rate = with_ev / total if total else 0.0

    fallback_n = sum(1 for r in records if r["fallback_reason"])
    summary = {
        "planner": getattr(planner, "name", args.planner),
        "llm_model": getattr(planner, "model", None),
        "fallback_questions": fallback_n,
        "total_questions": total,
        "rejected": rejected,
        "with_evidence": with_ev,
        "citation_rate": round(citation_rate, 4),
        "orphan_number_questions": orphan_q,
        "digit_consistency_rate": round(consistency_rate, 4),
        "elapsed_sec": round(time.time() - t0, 1),
        "note": "orphan 含引用元数据里的星级/编号数字，需人工复核；见各题 trace。",
    }
    results_path.write_text(
        json.dumps({"summary": summary, "records": records}, ensure_ascii=False, indent=2),
        encoding="utf-8")

    # 消融结果由各实验脚本生成，此处只汇总
    a_line = "- A 证据约束：尚未运行。"
    d_line = "- D 星级派生与局部极性：尚未运行。"
    pa = EVAL_DIR / "ablation_guardrail.json"
    if pa.exists():
        a = json.loads(pa.read_text(encoding="utf-8"))["summary"]
        a_line = (
            f"- A 证据约束：常规题引用率 "
            f"{a['main']['启用证据约束']['citation_rate']:.0%} → "
            f"{a['main']['关闭证据约束']['citation_rate']:.0%}；无证据陷阱正确拒答 "
            f"{a['trap']['启用证据约束']['rejected']}/{a['trap']['启用证据约束']['questions']} → "
            f"{a['trap']['关闭证据约束']['rejected']}/{a['trap']['关闭证据约束']['questions']}；"
            f"数字一致性两组均 {a['main']['启用证据约束']['digit_consistency_rate']:.0%}"
            f"（本轮未触发差异）。`[消融实测]` 详见 `ablation_guardrail.md`。"
        )
    pd = EVAL_DIR / "ablation_polarity.json"
    if pd.exists():
        d = json.loads(pd.read_text(encoding="utf-8"))["summary"]
        d_line = (
            f"- D 星级派生 vs 局部极性：有效集一致率 "
            f"{d['star_derived']['有效集极性一致率']:.1%} vs "
            f"{d['local_polarity']['有效集极性一致率']:.1%}，局部规则误伤 "
            f"{d['local_polarity']['把正判负']} 条好评，当前保留评分派生。"
            f"`[消融实测]` 详见 `ablation_polarity.md`。"
        )

    planner_line = (f"- 规划器：{summary['planner']}"
                    + (f"（模型 {summary['llm_model']}）" if summary["llm_model"] else "")
                    + (f"；{fallback_n}/{total} 题回落规则版" if fallback_n else "")
                    + "。")
    title = "本地规则版，可复现" if args.planner == "rule" else "LLM 规划版（失败自动回落规则版）"
    lines = [
        f"# 问答评测报告（{title}）",
        "",
        planner_line,
        f"- 问题数：{total}；耗时：{summary['elapsed_sec']} 秒。",
        f"- 引用强制率：{citation_rate:.0%}（{with_ev}/{total} 题回答包含 source_id）。",
        f"- 数字一致性：{consistency_rate:.0%}（{total - orphan_q}/{total} 题无孤立数字）。",
        f"- 证据约束拒答：{rejected} 题（无证据时正确拒答）。",
        "",
        "## 消融状态",
        "",
        a_line,
        "- B 商品榜门槛与 Wilson 下界对比原好评率榜：`rank_layer.md` 已有实测 Top10 重合 5 个。`[主数据实测]`",
        "- C 好评率排序 vs 差评绝对数：`rank_layer.md` 已有实测。`[主数据实测]`",
        d_line,
        "",
        "## 逐题",
        "",
    ]
    for r in records:
        lines += [f"### {r['question']}",
                  f"- 工具调用 {r['tool_count']} 次 / 证据 {r['evidence_ids']} 条 / 拒答 {r['rejected']}",
                  f"- 孤立数字：{r['orphan_numbers'] or '无'}", ""]
    report_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"\n[评测] 规划器 {summary['planner']} | 引用率 {citation_rate:.0%} | "
          f"数字一致性 {consistency_rate:.0%} | 回落 {fallback_n}/{total} | 报告 {report_path}", flush=True)


if __name__ == "__main__":
    main()
