"""W4 消融 D：星级派生 vs 命中词窗口内局部极性判断。

裁判是人工已判读的 200 条（正 / 负 / 无关 / 存疑）。两组对同一批样本预测方面极性：
- 星级派生（现行口径）：4-5 星 => 正。
- 局部判断（对照）：aspect 关键词窗口内找态度词，规则见 src/eval/local_polarity.py。

只做 200 条样本级对照，**不重算 720 万指标表**。是否被采纳由实测数字决定；
若局部 judged 更差，就如实否决，不改已上线的 W2 口径。
"""

import csv
import json
import sys
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from src.eval.local_polarity import judge_local, judge_star

EVAL_DIR = REPO / "outputs" / "large" / "reports" / "eval"
SRC_CSV = REPO / "outputs" / "large" / "reports" / "aspect_polarity_sample.csv"


def rate(n: int, d: int) -> float:
    return round(n / d, 4) if d else 0.0


def main():
    EVAL_DIR.mkdir(parents=True, exist_ok=True)
    rows = list(csv.DictReader(open(SRC_CSV, encoding="utf-8-sig", newline="")))
    key = "人工判读_该方面极性"
    bad = [r["序号"] for r in rows if r[key].strip() not in {"正", "负", "无关", "存疑"}]
    assert not bad, f"存在非法/空判读: {bad[:10]}"

    audit = []
    for r in rows:
        human = r[key].strip()
        star = judge_star(int(r["rating"]))
        local = judge_local(r["text"], r["aspect"].strip())
        audit.append({
            "序号": r["序号"], "source_id": r["source_id"], "aspect": r["aspect"],
            "rating": r["rating"], "人工": human, "星级派生": star, "局部判断": local,
            "星级一致": "是" if star == human else "否",
            "局部一致": "是" if local == human else "否",
            "备注": r.get("备注", ""),
        })

    n = len(audit)
    human_dist = Counter(r["人工"] for r in audit)
    actionable = [r for r in audit if r["人工"] in ("正", "负")]
    na = len(actionable)

    def arm_metrics(name: str):
        pred = name
        ok_all = sum(1 for r in audit if r[pred] == r["人工"])
        ok_act = sum(1 for r in actionable if r[pred] == r["人工"])
        wrong = sum(1 for r in actionable if r[pred] != r["人工"])
        false_pos = sum(1 for r in actionable if r["人工"] == "负" and r[pred] == "正")
        false_neg = sum(1 for r in actionable if r["人工"] == "正" and r[pred] == "负")
        noise_rows = [r for r in audit if r["人工"] == "无关"]
        noise_hit = sum(1 for r in noise_rows if r[pred] == "无关")
        changed = [r for r in audit if r[pred] != "正"]
        changed_right = sum(1 for r in changed if r["人工"] != "正")
        return {
            "严格一致率": rate(ok_all, n),
            "有效集极性一致率": rate(ok_act, na),
            "有效集误判率": rate(wrong, na),
            "把负判正": false_pos,
            "把正判负": false_neg,
            "无关识别率": rate(noise_hit, len(noise_rows)),
            "非正判定数": len(changed),
            "非正判定精确率": rate(changed_right, len(changed)),
            "非正判定覆盖率": rate(
                sum(1 for r in audit if r["人工"] != "正" and r[pred] != "正"),
                sum(1 for r in audit if r["人工"] != "正"),
            ),
        }

    summary = {
        "sample_size": n,
        "human_distribution": dict(human_dist),
        "actionable_size": na,
        "star_derived": arm_metrics("星级派生"),
        "local_polarity": arm_metrics("局部判断"),
        "note": "两组对同一 200 条人工判读做预测；局部判断为规则版对照，未重算 720 万指标表。",
    }
    (EVAL_DIR / "ablation_polarity.json").write_text(
        json.dumps({"summary": summary, "audit": audit}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    with (EVAL_DIR / "ablation_polarity_rows.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(audit[0].keys()))
        w.writeheader(); w.writerows(audit)

    s, l = summary["star_derived"], summary["local_polarity"]
    delta = l["有效集极性一致率"] - s["有效集极性一致率"]
    verdict = ("局部判断更好，建议进一步全量评估后再改造"
               if delta > 0 and l["非正判定精确率"] >= 0.5
               else "局部判断在本样本上未优于现状，否决改造")
    lines = [
        "# W4 消融 D：星级派生 vs 局部极性判断", "",
        "> 同一批 200 条人工判读做裁判，两组预测同一个字段：`aspect` 那一个方面的极性。"
        "局部判断是规则版对照（关键词窗口 + 态度词 + 否定处理），关键词直接复用方面词典，"
        "不为这 200 条调参。**只做样本级对照，没有重算 720 万指标表。**`[W4实测]`", "",
        f"- 人工判读分布：正 {human_dist['正']} / 负 {human_dist['负']} / "
        f"无关 {human_dist['无关']} / 存疑 {human_dist['存疑']}；"
        f"有效集（正+负）{na} 条。", "",
        "## 两种口径对比（同一裁判）", "",
        f"- 星级派生：严格一致 {s['严格一致率']:.1%}，"
        f"有效集一致 {s['有效集极性一致率']:.1%}，误判 {s['有效集误判率']:.1%}"
        f"（负判正 {s['把负判正']}、正判负 {s['把正判负']}），"
        f"无关识别 {s['无关识别率']:.1%}。",
        f"- 局部判断：严格一致 {l['严格一致率']:.1%}，"
        f"有效集一致 {l['有效集极性一致率']:.1%}，误判 {l['有效集误判率']:.1%}"
        f"（负判正 {l['把负判正']}、正判负 {l['把正判负']}），"
        f"无关识别 {l['无关识别率']:.1%}。",
        f"- 有效集一致率变化：{delta * 100:+.1f} 个百分点。", "",
        "## 局部判断的纠错质量", "",
        f"- 局部判断给出「非正」的有 {l['非正判定数']} 条，其中人工确实不是正的有 "
        f"{round(l['非正判定精确率'] * l['非正判定数'])} 条，精确率 {l['非正判定精确率']:.1%}。",
        f"- 对人工非正样本的覆盖率 {l['非正判定覆盖率']:.1%}。"
        "精确率低会把好评论误改成差评，覆盖率低则抓不到真正的误判，两者都要看。", "",
        "## 裁决", "",
        f"- **{verdict}**。",
        "- 裁决门槛：有效集一致率必须高于现状，且「非正判定精确率 ≥50%」，"
        "否则误伤好评的代价大于抓到差评的收益。门槛先定死，不看完结果再改。",
        "- 若未来采纳，需要重跑方面指标表与文本索引并更新质量报告；"
        "本轮没有这么做，W2 已上线的口径保持原样。",
        "- 边界：这条规则刻意保持通用、未按这 200 条调参。结论只针对「直接换成本规则」不成立，"
        "不排除更精细的规则或小模型可行；真要继续，必须另取独立验证集重测，"
        "不能拿同一批样本反复调参后当验证结果。", "",
        "## 逐行审计", "",
        "- `ablation_polarity_rows.csv` 每行含：人工判读、星级派生、局部判断、两者是否一致、原备注。",
        "- 原判读 CSV 一字未改；本脚本只读。", "",
    ]
    (EVAL_DIR / "ablation_polarity.md").write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"[消融D] {verdict} | 报告 {EVAL_DIR / 'ablation_polarity.md'}", flush=True)


if __name__ == "__main__":
    main()
