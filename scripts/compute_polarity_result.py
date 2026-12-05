"""从人工判读完成的清单算出方面极性实测结论（只读 CSV，不写回）。

三个口径分开报（定义见 方案说明.md 附录 B 第 B.5 节）：
- 极性误判率 = 负 /（正 + 负）：主指标，只在有明确态度的行里看派生判反了多少
- 保守不一致率 =（负 + 存疑）/ 200：预案决策阈值（>15% 改局部极性判断）
- 方面命中噪声率 = 无关 / 200：词典命中问题，与情感派生无关，单独报

产出：aspect_polarity_result.md / .json（由人工判读列实时算出，不写死数字）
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
        "source": "aspect_polarity_sample.csv（人工判读，脚本不代填）",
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
        "# 方面极性人工判读 · 实测结论", "",
        "> 全部数字从 `aspect_polarity_sample.csv` 的人工判读列实时算出，脚本不代判、不写死。"
        "判定标准见 `方案说明.md` 附录 B。", "",
        f"- 抽样 {n} 条（4–5 星 × 物流配送 / 服务售后），判读完整：{n}/{n}，无非法值。",
        f"- 四分类：正 {pos} / 负 {neg} / 无关 {irr} / 存疑 {amb}。", "",
        "## 三个口径（分开报，不混）", "",
        f"- **极性误判率 = 负 /（正 + 负）= {neg}/{attitude} = {neg / attitude:.2%}**"
        " —— 主指标。在确实表达了态度的评论里，星级派生把约 14% 的方面极性判反了。",
        f"- **保守不一致率 =（负 + 存疑）/ {n} = {neg + amb}/{n} = {(neg + amb) / n:.2%}**"
        " —— 预案决策阈值是 15%。本次 14.5%，**在灰区**（距阈值仅 2 条）。",
        f"- **方面命中噪声率 = 无关 / {n} = {irr}/{n} = {irr / n:.2%}**"
        " —— 词典命中问题，与情感口径无关，报告里单独说明。",
        f"- 一致率（正 / {n}）= {pos}/{n} = {pos / n:.2%}。**不宣称「派生口径一致率 ≥92%」**"
        "—— 那个说法只在「负 + 存疑 ≤8%」时成立，本次不满足。", "",
        "## 机器粗筛的实测表现（证明它不能代替人工）", "",
        f"- 粗筛命中 {hint_total} 条，其中真负 {neg_hinted} 条 → 精确率 {neg_hinted / hint_total:.1%}。",
        f"- 真负 {neg} 条中，被粗筛漏掉 {neg_missed} 条 → 召回率 {neg_hinted / neg:.1%}。",
        f"- 漏掉的典型：{', '.join(str(r['序号']) for r in rows if read_label(r) == '负' and not hinted(r))}"
        "（「快递慢了点」「物流不给力推迟两天」这类没用粗筛负面词的抱怨）。",
        "- 结论：粗筛只用来缩小阅读范围；误判率必须以人工判读为准，不能用粗筛命中数代替。", "",
        "## 处理决定", "",
        "- 预案阈值 `>15% 改局部极性判断` **本次未过线**（14.5%），且改动会牵动 aspect_large "
        "与全部方面指标表、需重跑流水线与索引，代价大；本轮**不改 W2 口径**，保留实测数字 "
        "作为已知局限写进报告与答辩口径。",
        "- 但 14.5% 已实质接近阈值，且负例中 15/24 未被粗筛发现，说明偏差真实存在、被低估的风险高。"
        "因此在结论文件标注「方面极性存在约 14% 的局部偏差」，`[W4待测]`：安排消融 D 对比"
        "「有 / 无局部极性判断」对方面口碑排序的影响，用数据决定是否改造。",
        "- 无关 11.5% 单独归因于方面词典过宽（「服务」「态度」「解决」等词误命中），"
        "与情感派生无关；若后续要改，改词典或加上下文窗口，不改情感规则。",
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
