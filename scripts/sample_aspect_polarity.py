"""导出「方面极性」人工抽检清单（不编造误判率）。

背景：W2 的情感是「从整体星级派生」的，不是对每个方面单独判断。一条 5 星评论
提到「物流」时，局部可能是在骂物流慢。这个风险必须抽检，不能空口说准确。

本脚本只做两件诚实的事：
1. 从 4-5 星且命中「物流配送 / 服务售后」的方面证据里，固定种子随机抽 200 条，
   导出成可人工判读的 CSV，判读列留空 —— 结论由人填，不由脚本代填。
2. 给一个机器可算的「疑似负面词粗筛」标记，缩小人工阅读范围。
   明确说明：这是代理指标，不等于误判率，不能写进报告当结论。

判定标准（正 / 负 / 无关 / 存疑）冻结在 方案说明.md 附录 B，
并同步写进说明 md；判读由人填，脚本不代判、不推算误判率。

运行：
  python scripts/sample_aspect_polarity.py                  # 重新抽样（会重建 CSV）
  python scripts/sample_aspect_polarity.py --guide-only    # 只重生成说明 md，不碰 CSV
产出：outputs/large/reports/aspect_polarity_sample.csv / .md / .json
"""

import argparse
import csv
import json
import os
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
os.environ["PYSPARK_PYTHON"] = sys.executable
os.environ["PYSPARK_DRIVER_PYTHON"] = sys.executable
_HADOOP = REPO / ".hadoop"
os.environ["HADOOP_HOME"] = str(_HADOOP)
os.environ["hadoop.home.dir"] = str(_HADOOP)
os.environ["JAVA_TOOL_OPTIONS"] = f"-Djava.library.path={_HADOOP / 'bin'}"

from pyspark.sql import SparkSession
from pyspark.sql import functions as F

OUT = REPO / "outputs" / "large"
METRICS = OUT / "metrics"
REPORTS = OUT / "reports"

ASPECTS = ["物流配送", "服务售后"]
N_SAMPLE = 200
SEED = 20261201

# 只做「疑似需要人工复核」的粗筛，不是极性分类器。命中不代表判错。
NEGATIVE_HINTS = [
    "太慢", "很慢", "好慢", "太迟", "迟迟", "拖延", "拖了", "没到", "未到", "丢了",
    "破损", "摔坏", "坏了", "碎了", "漏发", "错发", "少发", "假货", "退货", "退款",
    "投诉", "不理", "没人管", "推脱", "推诿", "态度差", "很差", "太差", "差劲",
    "糟糕", "垃圾", "失望", "不耐烦", "敷衍", "踢皮球", "不给换", "不给退",
    "等了很久", "等了好久", "一个月", "半个月", "一直没", "多次联系", "打不通",
]

CSV_FIELDS = [
    "序号", "source_id", "product_id", "product_name", "cat_l1", "rating",
    "aspect", "text", "机器粗筛_疑似负面词", "人工判读_该方面极性", "备注",
]


def write_guide_md(n_pool: int, sampled: int, hinted: int):
    """只重写说明文件，不碰 CSV —— 人工判读列由人填，任何重生成都不能覆盖。"""
    md = [
        "# 方面极性人工抽检清单", "",
        "> 情感由整体星级派生（4-5 星正面 / 1-2 星负面 / 3 星中性），不是对每个方面单独判断。"
        "本清单用于抽检「整体好评但骂了某个方面」的风险。", "",
        f"- 候选池：{n_pool:,} 条（4-5 星且命中 {' / '.join(ASPECTS)} 的方面证据）。",
        f"- 固定种子 {SEED} 随机抽 {sampled} 条，详见 `aspect_polarity_sample.csv`。", "",
        "## 一行判什么", "",
        "- 每行 = 一条 4-5 星评论命中了 `aspect` 列那一个方面；系统把它记为该方面的一次**正面**提及。",
        "- 你要判的是：作者在这条评论里，对 `aspect` 写明的那一个方面，是夸、是骂、还是压根没评价。",
        "- 不看星级、不判商品整体、不判别的方面。一行只判一个方面。", "",
        "## 四选一判定标准（完整版见 `方案说明.md` 附录 B）", "",
        "- **正**：对该方面有明确肯定（快 / 及时 / 给力 / 态度好 / 包装结实），且没有指向该方面的负面。",
        "- **负**：对该方面有明确不满（慢 / 拖了一星期 / 破损 / 态度差 / 退货了），哪怕整条 5 星、"
        "哪怕只是「唯一遗憾的是」后面一小句。吐槽明确指向本行 aspect 就判负 —— 这正是系统算错的地方。",
        "- **无关**：出现了词典词但没在评价这个方面。命中词是别的语义（「中立的态度」指写作态度）、"
        "只是客观叙述（「到货以后觉得纸质还行」）、或评价的是别的方面。**这是词典命中噪声，不是极性判错**。",
        "- **存疑**：正负并存分不出主次、反讽难判、文本被截断、负面词指向别家分不清。不猜、不硬判正，备注写原因。", "",
        "## 六条裁决规则（纠结时按顺序走）", "",
        "1. 只看本行 `aspect` 那一个方面；别的方面被骂不影响本行。",
        "2. 只看写出来的态度，不推测；「没抱怨」≠「夸」，无态度词的客观陈述判「无关」。",
        "3. 先夸后吐槽：吐槽明确指向本行 aspect → 判「负」，不因整体好评判正。",
        "4. 否定式 / 引用他人负面不算负（「不像评论里说的书页有损坏」）→ 判「正」。",
        "5. 负面词指向别的主体（别的商城、第三方商家、书的内容）→ 不算本方面负面；分不清 → 存疑。",
        "6. 正负并存且都明确、或反讽 → 存疑（归正会高估一致率）。", "",
        "## 判读纪律", "",
        "- 不看 `机器粗筛_疑似负面词` 列下结论：命中不等于负，未命中不等于正。",
        "- 「负 / 无关 / 存疑」在备注写一句短理由，方便复核。",
        "- 文本只存前 600 字，长评可能被截断；用 `python scripts/lookup_evidence.py <序号...>` 查全文再判。", "",
        "## 机器粗筛（只是缩小阅读范围）", "",
        f"- 全文出现明确负面词的有 {hinted} / {sampled} 条，已标在 `机器粗筛_疑似负面词` 列。",
        "- **这不是误判率，也不是极性分类器**：命中可能只是转折句、或骂的是别的方面；"
        "未命中也不代表判对了。真正数字必须由人工判读得出。", "",
        "## 判完后怎么算（三个数分开报）", "",
        "- 极性误判率 = 负 ÷（正 + 负）：主指标，回答「星级能不能代表方面极性」。",
        "- 保守不一致率 =（负 + 存疑）÷ 200：> 15% 改成「命中词窗口内局部判断」；≤ 8% 且无关很少时，"
        "才能写「派生口径一致率 ≥92%」。",
        "- 方面命中噪声率 = 无关 ÷ 200：单独报。它高说明词典太宽，该改方面词典 / 加上下文窗口，"
        "不是情感派生的问题。报告里两类问题必须分开写。",
        "- 一致率按「正 ÷ 200」报，不要只靠「负 + 存疑」反推 —— 无关多时那样会虚高。",
        "- 报告措辞用实测数填：`抽样 200 条人工判读：正 X、负 Y、无关 Z、存疑 W；极性误判率 …；命中噪声率 …`。", "",
        "## 判完后怎么用", "",
        "- 若极性误判率 ≤ 8% 且无关占比可接受：在报告写「抽样 200 条人工判读，派生口径方面极性一致率 ≥92%」，"
        "并附上填好的 CSV 作为凭证。",
        "- 若「负 + 存疑」> 15%：说明整体星级不能代表方面极性，需改成「命中词窗口内局部判断」，"
        "并如实写进质量报告与方案说明的局限一节。", "",
        "- 完整判定手册（含真实行对照）：`方案说明.md` 附录 B。", "",
    ]
    (REPORTS / "aspect_polarity_sample.md").write_text("\n".join(md), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description="导出方面极性人工抽检清单")
    ap.add_argument(
        "--guide-only", action="store_true",
        help="只重生成判读说明 md，不触碰 CSV（保护已填的人工判读列）",
    )
    args = ap.parse_args()
    if args.guide_only:
        meta = json.loads(
            (REPORTS / "aspect_polarity_sample.json").read_text(encoding="utf-8")
        )
        write_guide_md(
            meta["pool_rows"], meta["sampled"], meta["machine_hint_hits"]
        )
        print("GUIDE ONLY: 说明已重生成，CSV 未改动")
        return 0

    t0 = time.time()
    spark = (
        SparkSession.builder.master("local[*]").appName("aspect-polarity-sample")
        .config("spark.sql.shuffle.partitions", "16")
        .config("spark.driver.memory", "4g")
        .config("spark.local.dir", str(REPO / "data" / "spark_tmp"))
        .getOrCreate()
    )
    spark.sparkContext.setLogLevel("ERROR")
    try:
        aev = spark.read.parquet(str(METRICS / "aspect_evidence"))
        pool = aev.filter(
            (F.col("label") == 1) & (F.col("aspect").isin(ASPECTS))
            & F.col("text").isNotNull()
        )
        n_pool = pool.count()
        print(f"候选池（4-5 星 x 物流/售后命中）: {n_pool:,} 行", flush=True)

        # 固定种子抽样；frac 留 3 倍余量，再取前 N 条
        frac = min(1.0, (N_SAMPLE * 4) / max(n_pool, 1))
        names = (
            spark.read.parquet(str(METRICS / "product_metrics"))
            .select("product_id", "product_name").dropDuplicates(["product_id"])
        )
        picked = (
            pool.sample(False, frac, seed=SEED)
            .join(F.broadcast(names), "product_id", "left")
            .orderBy(F.rand(SEED)).limit(N_SAMPLE)
            .select("source_id", "product_id", "product_name", "cat_l1",
                    "rating", "aspect", "text")
            .collect()
        )
    finally:
        spark.stop()

    rows = []
    hinted = 0
    for i, r in enumerate(picked, 1):
        text = r["text"] or ""
        hits = [w for w in NEGATIVE_HINTS if w in text]
        if hits:
            hinted += 1
        rows.append({
            "序号": i,
            "source_id": r["source_id"],
            "product_id": r["product_id"],
            "product_name": (r["product_name"] or "")[:80],
            "cat_l1": r["cat_l1"],
            "rating": r["rating"],
            "aspect": r["aspect"],
            "text": text[:600],
            "机器粗筛_疑似负面词": "、".join(hits[:5]),
            "人工判读_该方面极性": "",
            "备注": "",
        })

    REPORTS.mkdir(parents=True, exist_ok=True)
    csv_path = REPORTS / "aspect_polarity_sample.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        w.writeheader()
        w.writerows(rows)

    meta = {
        "seed": SEED,
        "pool_rows": n_pool,
        "sampled": len(rows),
        "aspects": ASPECTS,
        "label_filter": "label=1（4-5 星正面）",
        "machine_hint_hits": hinted,
        "machine_hint_is_proxy_not_error_rate": True,
        "human_judgement": "待人工填写，脚本不代填、不推算误判率",
    }
    (REPORTS / "aspect_polarity_sample.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    write_guide_md(n_pool, len(rows), hinted)
    print(f"SAMPLE DONE  {len(rows)} 条 -> {csv_path}")
    print(f"机器粗筛命中 {hinted} 条（代理指标，不是误判率）")
    print(f"耗时 {round(time.time() - t0, 1)} 秒。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
