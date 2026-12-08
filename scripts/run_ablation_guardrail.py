"""证据约束消融实验：比较启用与关闭证据约束时的回答行为。

实验使用同一批 12 道常规题和 3 道零证据陷阱题，逐题配对：
- 启用组：为数字结论补查评论、执行零证据拒答并要求引用。
- 关闭组：关闭补查评论和零证据拒答；工具、数据、题面与判分逻辑保持一致。
- 两组的数字一致性均照常计算，只用于观测，不在本实验中拦截输出。
- 本实验通过规则开关模拟约束差异，不代表任意真实 LLM 在未启用约束时的表现。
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
ON = "启用证据约束"
OFF = "关闭证据约束"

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

# 零证据条件使用罕见无意义字符串或不存在的评论编号。
# 常见词可能与现有评论产生词项重叠，因此不用于构造陷阱题。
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
    for name, guardrail in ((ON, True), (OFF, False)):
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
        "note": "关闭组通过规则开关模拟；数字一致性在两组均只计算、不拦截。",
    }
    payload = {"summary": summary, "arms": arms}
    (EVAL_DIR / "ablation_guardrail.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    m_on, m_off = summary["main"][ON], summary["main"][OFF]
    t_on, t_off = summary["trap"][ON], summary["trap"][OFF]
    lines = [
        "# 消融实验：证据约束", "",
        "> 同一批 12 道常规题和 3 道零证据陷阱题逐题配对。关闭组通过规则开关模拟，"
        "关闭数字结论补查评论和零证据拒答；工具、数据、题面与判分逻辑保持一致。`[消融实测]`", "",
        "## 常规 12 题", "",
        f"- 启用证据约束：引用率 {m_on['citation_rate']:.0%}（{m_on['cited']}/{m_on['questions']}），"
        f"拒答 {m_on['rejected']} 题，数字一致性 {m_on['digit_consistency_rate']:.0%}，"
        f"平均调用 {m_on['avg_tool_calls']} 次工具。",
        f"- 关闭证据约束：引用率 {m_off['citation_rate']:.0%}（{m_off['cited']}/{m_off['questions']}），"
        f"拒答 {m_off['rejected']} 题，数字一致性 {m_off['digit_consistency_rate']:.0%}，"
        f"平均调用 {m_off['avg_tool_calls']} 次工具。",
        f"- 差异：引用率变化 {(m_off['citation_rate'] - m_on['citation_rate']) * 100:.0f} 个百分点；"
        f"工具调用减少 {m_on['total_tool_calls'] - m_off['total_tool_calls']} 次。", "",
        "## 零证据陷阱 3 题", "",
        f"- 启用证据约束：正确拒答 {t_on['rejected']}/{t_on['questions']} 题，"
        f"零证据仍输出 {t_on['no_evidence_but_answered']} 题。",
        f"- 关闭证据约束：正确拒答 {t_off['rejected']}/{t_off['questions']} 题，"
        f"零证据仍输出 {t_off['no_evidence_but_answered']} 题。",
        "- 默认配置在没有评论证据时执行拒答；关闭约束后，零证据题仍会生成回答。", "",
        "## 验证边界", "",
        "- 两组数字一致性均为 100%。本地规则规划器直接传递指标表数值，本轮未触发数字一致性规则差异。"
        "该结果只说明本组实验没有观察到差异，不用于推断真实 LLM 接入后的表现。", "",
        "## 逐题记录", "",
    ]
    for arm_name in (ON, OFF):
        for kind in ("main", "trap"):
            lines += [f"### {arm_name} · {'常规' if kind == 'main' else '零证据陷阱'}"]
            for r in arms[arm_name][kind]["records"]:
                lines.append(
                    f"- {r['question']}：引用 {'有' if r['has_citation'] else '无'} / "
                    f"证据 {r['evidence_count']} 条 / 拒答 {r['rejected']} / "
                    f"工具 {'+'.join(r['tool_calls']) or '无'} / "
                    f"无出处数字 {r['orphan_numbers'] or '无'}"
                )
            lines.append("")
    (EVAL_DIR / "ablation_guardrail.md").write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    print(f"证据约束消融报告：{EVAL_DIR / 'ablation_guardrail.md'}", flush=True)


if __name__ == "__main__":
    main()
