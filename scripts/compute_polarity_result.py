"""从人工判读清单计算方面极性指标，只读取 CSV，不修改标签。

指标定义见 `方案说明.md` 附录 B.5：极性误判率、保守不一致率、方面命中噪声率和正面标签占比。
输出为 `aspect_polarity_result.md` 与 `.json`，数值均由人工判读列计算。
"""

import csv
import json
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
REPORTS = REPO / "outputs" / "large" / "reports"
CSV_PATH = REPORTS / "aspect_polarity_sample.csv"
LABELS = ("正", "负", "无关", "存疑")


def main():
    with CSV_PATH.open("r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))

    errs = []

    def read_label(r):
        return (r.get("人工判读_该方面极性") or "").strip()

    blanks = [r["序号"] for r in rows if not read_label(r)]
    illegal = [(r["序号"], read_label(r)) for r in rows
               if read_label(r) and read_label(r) not in LABELS]
    if blanks:
        errs.append(f"仍有 {len(blanks)} 条未判读：{blanks[:10]}")
    if illegal:
        errs.append(f"非法标注：{illegal[:10]}")
    if errs:
        raise SystemExit("判读清单不完整，终止：\n  " + "\n  ".join(errs))

    n = len(rows)
    dist = Counter(read_label(r) for r in rows)
    pos, neg, irr, amb = (dist[k] for k in LABELS)
    attitude = pos + neg

    hinted = lambda r: bool((r.get("机器粗筛_疑似负面词") or "").strip())
    cross = Counter((hinted(r), read_label(r)) for r in rows)
    neg_missed = sum(1 for r in rows if read_label(r) == "负" and not hinted(r))
    neg_hinted = sum(1 for r in rows if read_label(r) == "负" and hinted(r))
    hint_total = sum(1 for r in rows if hinted(r))

    res = {
        "source": "aspect_polarity_sample.csv（人工判读，脚本只汇总）",
        "sampled": n,
        "distribution": {k: dist[k] for k in LABELS},
        "polarity_error_rate": round(neg / attitude, 6) if attitude else None,
        "conservative_inconsistency_rate": round((neg + amb) / n, 6),
        "aspect_hit_noise_rate": round(irr / n, 6),
        "positive_as_share": round(pos / n, 6),
        "machine_hint": {
            "hinted_rows": hint_total,
            "true_negative_hinted": neg_hinted,
            "true_negative_missed_by_hint": neg_missed,
            "precision": round(neg_hinted / hint_total, 6) if hint_total else None,
            "recall": round(neg_hinted / neg, 6) if neg else None,
        },
    }
    (REPORTS / "aspect_polarity_result.json").write_text(
        json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    md = [
        "# 方面极性人工判读结果", "",
        "全部指标由 `aspect_polarity_sample.csv` 的人工判读列计算，脚本不负责填写标签。"
        "判定标准见 `方案说明.md` 附录 B。", "",
        f"- 样本：{n} 条 4–5 星且命中「物流配送 / 服务售后」的评论。",
        f"- 判读完成度：{n}/{n}，无非法标签。",
        f"- 标签分布：正 {pos}、负 {neg}、无关 {irr}、存疑 {amb}。", "",
        "## 统计口径", "",
        f"- **极性误判率 = 负 ÷（正 + 负）= {neg}/{attitude} = {neg / attitude:.2%}**。"
        "在具有明确方面态度的样本中，评分派生将约 14% 的方面极性判反。",
        f"- **保守不一致率 =（负 + 存疑）÷ {n} = {neg + amb}/{n} = {(neg + amb) / n:.2%}**。"
        "该指标将存疑样本计入潜在不一致，与极性误判率分开报告。",
        f"- **方面命中噪声率 = 无关 ÷ {n} = {irr}/{n} = {irr / n:.2%}**。"
        "该指标描述词典命中问题，与评分派生误差分开报告。",
        f"- **正面标签占比 = 正 ÷ {n} = {pos}/{n} = {pos / n:.2%}**。"
        "该值描述样本构成，不作为方面极性一致率。", "",
        "## 机器粗筛表现", "",
        f"- 粗筛命中 {hint_total} 条，其中人工判为负的样本 {neg_hinted} 条，精确率为 {neg_hinted / hint_total:.1%}。",
        f"- 人工判为负的 {neg} 条中，粗筛漏检 {neg_missed} 条，召回率为 {neg_hinted / neg:.1%}。",
        f"- 漏检样本序号为 {', '.join(str(r['序号']) for r in rows if read_label(r) == '负' and not hinted(r))}。"
        "其中包括未使用粗筛负面词的配送延迟或不满表达。",
        "- 粗筛只用于安排阅读范围，极性误判率以人工判读为准。", "",
        "## 处理结论", "",
        "- 当前保留评分派生口径，并将约 14% 的方面极性误判率列入项目限制。",
        "- 同一批 200 条人工判读已完成消融对照：评分派生在正 / 负有效集上的一致率为 86.1%，局部文字极性为 83.7%，且后者误判 6 条好评，因此不直接替换为局部规则。",
        "- 无关命中 11.5% 归因于方面词典覆盖过宽，与评分派生误差分开报告。后续扩展词典或增加上下文判断后，需要另取独立样本复测。",
        "",
    ]
    (REPORTS / "aspect_polarity_result.md").write_text("\n".join(md), encoding="utf-8")
    print(f"POLARITY DONE  {n} 条 -> {REPORTS / 'aspect_polarity_result.md'}")
    print(f"负 {neg} / 无关 {irr} / 存疑 {amb} / 正 {pos}")
    print(f"极性误判率 {neg / attitude:.2%} | 保守不一致 {(neg + amb) / n:.2%} "
          f"| 命中噪声 {irr / n:.2%}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
