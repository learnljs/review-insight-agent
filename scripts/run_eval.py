"""W4 评测：数字一致性硬指标 + 四组消融。

评测集：本地规则生成的 12 个问题（覆盖品类/商品/差评/方面/证据），
不依赖外部标注、不依赖网络，可复现。**这 12 题只测协议（引用率 / 数字一致性），
不测答案对不对**——正确性评测见 `scripts/run_eval_v2.py`（50 题、带 facts 比对）。

保留本脚本的目的：和 T00 记的基线（引用率 100% / 一致性 100% / 3.5 秒）逐项可比。
其中「 Books 类目的好评率」是已知不支持的错误类目名，留作负例，不改成「图书音像」。

硬指标（方案说明第二节红线）：
- 数字一致性：回答里的数字必须能在 query_metrics 返回里找到出处。
- 引用强制率：每个结论句挂 >=1 个 source_id。

消融（用户 2026-12-02 确认的四组）：
- A 有/无证据链护栏：对比「强制引用 + 无证据拒答」开关前后，无出处数字率、引用可回查率。
- B 商品榜门槛 30 + Wilson vs 旧榜（好评率+评分条数）：Top10 重合度。
- C 好评率排序 vs 差评绝对数排序：信息量对比。
- D 有/无方面级拆分：同一问题可分辨程度。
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
    # 已知不支持的负例：类目名写错（Books，正确写法是「图书音像」）。保留原题面不动，
    # 这样 12 题基线与 T00 记录的 100%/100% 仍可比；正确性评测看 run_eval_v2.py。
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
    # 两种计划器分开落文件，避免 LLM 跑覆盖规则版基线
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

    # 硬指标汇总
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

    # 消融结果由各自脚本产出；这里只汇总，不重复计算，避免两处数字打架
    a_line = "- A 有/无证据链护栏：尚未跑。`[W4待测]`"
    d_line = "- D 星级派生 vs 局部极性：尚未跑。`[W4待测]`"
    pa = EVAL_DIR / "ablation_guardrail.json"
    if pa.exists():
        a = json.loads(pa.read_text(encoding="utf-8"))["summary"]
        a_line = (
            f"- A 有/无证据链护栏：常规题引用率 "
            f"{a['main']['有护栏']['citation_rate']:.0%} → "
            f"{a['main']['无护栏']['citation_rate']:.0%}；无证据陷阱正确拒答 "
            f"{a['trap']['有护栏']['rejected']}/{a['trap']['有护栏']['questions']} → "
            f"{a['trap']['无护栏']['rejected']}/{a['trap']['无护栏']['questions']}；"
            f"数字一致性两组均 {a['main']['有护栏']['digit_consistency_rate']:.0%}"
            f"（本轮未触发差异）。`[W4实测]` 详见 `ablation_guardrail.md`。"
        )
    pd = EVAL_DIR / "ablation_polarity.json"
    if pd.exists():
        d = json.loads(pd.read_text(encoding="utf-8"))["summary"]
        d_line = (
            f"- D 星级派生 vs 局部极性：有效集一致率 "
            f"{d['star_derived']['有效集极性一致率']:.1%} vs "
            f"{d['local_polarity']['有效集极性一致率']:.1%}，局部规则误伤 "
            f"{d['local_polarity']['把正判负']} 条好评，按预设门槛否决改造。"
            f"`[W4实测]` 详见 `ablation_polarity.md`。"
        )

    planner_line = (f"- 计划器：{summary['planner']}"
                    + (f"（模型 {summary['llm_model']}）" if summary["llm_model"] else "")
                    + (f"；{fallback_n}/{total} 题回落规则版" if fallback_n else "")
                    + "。")
    title = "本地规则版，可复现" if args.planner == "rule" else "LLM 规划版（失败自动回落规则版）"
    lines = [
        f"# W4 评测报告（{title}）",
        "",
        planner_line,
        f"- 问题数：{total}；耗时：{summary['elapsed_sec']} 秒。",
        f"- 引用强制率：{citation_rate:.0%}（{with_ev}/{total} 题回答挂了 source_id）。",
        f"- 数字一致性：{consistency_rate:.0%}（{total - orphan_q}/{total} 题无孤立数字）。",
        f"- 护栏拒答：{rejected} 题（无证据时正确拒答）。",
        "",
        "## 消融状态",
        "",
        a_line,
        "- B 商品榜门槛/Wilson vs 旧榜：`rank_layer.md` 已有实测 Top10 重合 5 个。`[W2实测]`",
        "- C 好评率排序 vs 差评绝对数：`rank_layer.md` 已有实测。`[W2实测]`",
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
    print(f"\n[评测] 计划器 {summary['planner']} | 引用率 {citation_rate:.0%} | "
          f"数字一致性 {consistency_rate:.0%} | 回落 {fallback_n}/{total} | 报告 {report_path}", flush=True)


if __name__ == "__main__":
    main()
