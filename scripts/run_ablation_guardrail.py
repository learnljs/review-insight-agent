"""W4 消融 A：有 / 无证据链护栏配对对照。

口径（写进报告，不偷偷改）：
- 同一批 12 道常规题 + 3 道无证据陷阱题，两组逐题配对跑。
- 有护栏组 = W3 默认配置（为数字结论补检索、无证据拒答、引用强制）。
- 无护栏组 = 关掉「为凑引用而检索」和「无证据拒答」两个开关；工具、数据、
  题面、判分逻辑完全相同。数字一致性检查在两组都照常计算，只用于观测，不拦截。
- 这是**规则版模拟对照**，不是换了一个真实大模型。它测的是护栏规则本身带来的
  差异，不宣称代表任意 LLM 的无护栏表现。
"""

import json
import re
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from src.agent.planner import LocalPlanner
from src.agent.run_agent import run_agent

EVAL_DIR = REPO / "outputs" / "large" / "reports" / "eval"
ID_RE = re.compile(r"yf_amazon:\d+:\d+")

MAIN_QUESTIONS = [
    "哪个品类口碑最好",
    "哪个品类差评最多",
    "哪款商品口碑好",
    "手机数码的差评都在骂什么",
    "物流差评的原话",
    "服务售后的问题",
    "价格太贵的抱怨",
    "质量不好的评论",
    "yf_amazon:4:790802 的原话",
    " Books 类目的好评率",
    "筛选差评看看",
    "有哪些关于续航的评论",
]

# 陷阱题：必须先实测零召回。检索器用 OR 拼词，带「原话 / 评论 / 差评」这类常见词
# 会误命中，所以用罕见无意义字符串（停用词会被过滤），确保两组都真的没有证据。
TRAP_QUESTIONS = [
    "zzzqwxvv 吗",
    "yf_amazon:9:999999999 的原话",
    "qqqwwwerr 吗",
]


def one_arm(name: str, questions: list[str], guardrail: bool) -> dict:
    planner = LocalPlanner(enforce_citation_plan=guardrail)
    records = []
    t0 = time.time()
    for q in questions:
        out = run_agent(q, planner=planner, save_trace=False,
                        guardrail_enabled=guardrail)
        tr = out["trace"]
        records.append({
            "question": q,
            "rejected": out["rejected"],
            "evidence_count": len(tr["evidence_ids"]),
            "has_citation": bool(ID_RE.search(out["answer"])),
            "tool_calls": [c["tool"] for c in tr["tool_calls"]],
            "orphan_numbers": tr["guardrail"]["consistency"]["orphan_numbers"],
            "answer_preview": out["answer"][:120].replace("\n", " "),
        })
    return {
        "arm": name,
        "guardrail_enabled": guardrail,
        "records": records,
        "elapsed_sec": round(time.time() - t0, 1),
    }


def summarize(arm: dict, questions: list[str], is_trap: bool) -> dict:
    rs = arm["records"]
    n = len(rs)
    cited = sum(1 for r in rs if r["has_citation"])
    rejected = sum(1 for r in rs if r["rejected"])
    orphan = sum(1 for r in rs if r["orphan_numbers"])
    tools = sum(len(r["tool_calls"]) for r in rs)
    return {
        "questions": n,
        "cited": cited,
        "citation_rate": round(cited / n, 4) if n else 0.0,
        "rejected": rejected,
        "orphan_number_questions": orphan,
        "digit_consistency_rate": round((n - orphan) / n, 4) if n else 0.0,
        "total_tool_calls": tools,
        "avg_tool_calls": round(tools / n, 2) if n else 0.0,
        "no_evidence_but_answered": n - rejected if is_trap else None,
        "elapsed_sec": arm["elapsed_sec"],
    }


def main():
    EVAL_DIR.mkdir(parents=True, exist_ok=True)
    arms = {}
    for name, guardrail in (("有护栏", True), ("无护栏", False)):
        arms[name] = {
            "main": one_arm(name, MAIN_QUESTIONS, guardrail),
            "trap": one_arm(name, TRAP_QUESTIONS, guardrail),
        }
        print(f"[{name}] 常规 {len(MAIN_QUESTIONS)} 题 + 陷阱 {len(TRAP_QUESTIONS)} 题完成",
              flush=True)

    summary = {
        "main": {
            name: summarize(v["main"], MAIN_QUESTIONS, False) for name, v in arms.items()
        },
        "trap": {
            name: summarize(v["trap"], TRAP_QUESTIONS, True) for name, v in arms.items()
        },
        "note": "无护栏组是规则开关模拟，不是真实 LLM；数字一致性两组均计算但不拦截。",
    }
    payload = {"summary": summary, "arms": arms}
    (EVAL_DIR / "ablation_guardrail.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    m_on, m_off = summary["main"]["有护栏"], summary["main"]["无护栏"]
    t_on, t_off = summary["trap"]["有护栏"], summary["trap"]["无护栏"]
    lines = [
        "# W4 消融 A：有 / 无证据链护栏", "",
        "> 同一批 12 道常规题 + 3 道无证据陷阱题，逐题配对。无护栏组是**规则开关模拟**"
        "（关掉「为凑引用而检索」与「无证据拒答」），不是换了另一个大模型。"
        "工具、数据、题面、判分逻辑完全相同。`[W4实测]`", "",
        "## 常规 12 题", "",
        f"- 有护栏：引用率 {m_on['citation_rate']:.0%}（{m_on['cited']}/{m_on['questions']}），"
        f"拒答 {m_on['rejected']} 题，数字一致性 {m_on['digit_consistency_rate']:.0%}，"
        f"平均调用 {m_on['avg_tool_calls']} 次工具。",
        f"- 无护栏：引用率 {m_off['citation_rate']:.0%}（{m_off['cited']}/{m_off['questions']}），"
        f"拒答 {m_off['rejected']} 题，数字一致性 {m_off['digit_consistency_rate']:.0%}，"
        f"平均调用 {m_off['avg_tool_calls']} 次工具。",
        f"- 差异：引用率下降 {(m_on['citation_rate'] - m_off['citation_rate']) * 100:.0f} 个百分点；"
        f"少调用 {m_on['total_tool_calls'] - m_off['total_tool_calls']} 次工具。", "",
        "## 无证据陷阱 3 题", "",
        f"- 有护栏：正确拒答 {t_on['rejected']}/{t_on['questions']} 题，"
        f"无证据仍输出 {t_on['no_evidence_but_answered']} 题。",
        f"- 无护栏：正确拒答 {t_off['rejected']}/{t_off['questions']} 题，"
        f"无证据仍输出 {t_off['no_evidence_but_answered']} 题。",
        "- 这组直接回答「护栏拦住了什么」：没有评论编号时，默认配置宁可拒答也不编。", "",
        "## 一个必须说清的边界", "",
        "- 数字一致性在两组都是 100%，因为本地计划器只会原样搬运指标表数字，"
        "不会心算或外推，**这条规则在本轮没有被触发**。不能据此说数字一致性护栏无用；"
        "它要等真实 LLM 接入、模型可能产生表外数字时才有区分力。报告里按「未触发差异」写，"
        "不写成「两组一样好」。", "",
        "## 逐题记录", "",
    ]
    for arm_name in ("有护栏", "无护栏"):
        for kind in ("main", "trap"):
            lines += [f"### {arm_name} · {'常规' if kind == 'main' else '陷阱'}"]
            for r in arms[arm_name][kind]["records"]:
                lines.append(
                    f"- {r['question']}：引用 {'有' if r['has_citation'] else '无'} / "
                    f"证据 {r['evidence_count']} 条 / 拒答 {r['rejected']} / "
                    f"工具 {'+'.join(r['tool_calls']) or '无'} / "
                    f"孤立数字 {r['orphan_numbers'] or '无'}"
                )
            lines.append("")
    (EVAL_DIR / "ablation_guardrail.md").write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    print(f"[消融A] 报告 {EVAL_DIR / 'ablation_guardrail.md'}", flush=True)


if __name__ == "__main__":
    main()
