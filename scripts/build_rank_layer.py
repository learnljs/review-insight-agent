"""商品排名派生层：在保留原始指标表的基础上增加样本门槛与 Wilson 排序。

为什么单独一层：
- 主数据 的 `product_metrics` 是原始总账，必须原样保留，消融 消融要拿它当「无约束」对照组。
- 本脚本只读它，派生一张 `product_rank_metrics`，新增样本门槛、Wilson 置信下界、
  差评率 / 净情感净值（后两者留作 消融 消融，实测净情感与好评率相关系数 0.9641，
  几乎线性重合，因此**不作为主排序**）。
- 结论：门槛解决长尾，不解决100% 并列；真正有区分度的是「差评绝对数」差评分析视图。

运行：python scripts/build_rank_layer.py [--min-with-comment 30]
产出：outputs/large/metrics/product_rank_metrics/
      outputs/large/reports/rank_layer.md / .json
"""

import argparse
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
Z = 1.96


def wilson_expr():
    pos = F.col("positive").cast("double")
    n = (F.col("positive") + F.col("negative")).cast("double")
    p = pos / n
    z2 = F.lit(Z * Z)
    return F.when(
        n > 0,
        (p + z2 / (2 * n) - F.lit(Z) * F.sqrt(p * (1 - p) / n + z2 / (4 * n * n)))
        / (1 + z2 / n),
    ).otherwise(F.lit(None).cast("double"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--min-with-comment", type=int, default=30,
                    help="有文字评论数门槛；30 来自 w2_postcheck.md 实测自然断点（p95=26）")
    args = ap.parse_args()
    n_min = args.min_with_comment
    t0 = time.time()

    spark = (
        SparkSession.builder.master("local[*]").appName("build-rank-layer")
        .config("spark.sql.shuffle.partitions", "16")
        .config("spark.driver.memory", "4g")
        .config("spark.local.dir", str(REPO / "data" / "spark_tmp"))
        .getOrCreate()
    )
    spark.sparkContext.setLogLevel("ERROR")

    try:
        pm = spark.read.parquet(str(METRICS / "product_metrics"))
        denom = F.col("positive") + F.col("negative")
        ranked = (
            pm.withColumn(
                "negative_rate",
                F.when(denom > 0, F.round(F.col("negative") / denom, 4))
                .otherwise(F.lit(None).cast("double")),
            )
            .withColumn(
                "net_sentiment",
                F.when(F.col("total") > 0,
                       F.round((F.col("positive") - F.col("negative"))
                               / F.col("total"), 4))
                .otherwise(F.lit(None).cast("double")),
            )
            .withColumn("wilson_lower", F.round(wilson_expr(), 6))
            .withColumn("sample_ok", F.col("with_comment") >= F.lit(n_min))
            .withColumn(
                "display_flag",
                F.when(F.col("sample_ok"), F.lit("可比较"))
                .otherwise(F.lit("样本不足")),
            )
            .withColumn(
                "rank_score",
                F.when(F.col("sample_ok"), F.col("wilson_lower"))
                .otherwise(F.lit(None).cast("double")),
            )
            .select(
                "product_id", "product_name", "cat_l1", "cat_l2", "cat_l3",
                "total", "with_comment", "positive", "negative", "neutral",
                "positive_rate", "negative_rate", "net_sentiment",
                "wilson_lower", "sample_ok", "display_flag", "rank_score",
            )
        ).persist()

        dest = METRICS / "product_rank_metrics"
        ranked.write.mode("overwrite").parquet(str(dest))
        saved = spark.read.parquet(str(dest)).persist()
        n_rows = saved.count()
        n_ok = saved.filter(F.col("sample_ok")).count()
        n_ok_100 = saved.filter(F.col("sample_ok") & (F.col("positive_rate") == 1.0)).count()

        old_top = (
            pm.filter(F.col("total") >= 20)
            .orderBy(F.col("positive_rate").desc(), F.col("total").desc())
            .limit(10).select("product_id", "product_name", "positive_rate", "total")
            .collect()
        )
        new_top = (
            saved.filter(F.col("sample_ok"))
            .orderBy(F.col("rank_score").desc())
            .limit(10)
            .select("product_id", "product_name", "positive_rate", "wilson_lower",
                    "with_comment", "negative")
            .collect()
        )
        complaints = (
            saved.filter(F.col("sample_ok"))
            .orderBy(F.col("negative").desc())
            .limit(10)
            .select("product_id", "product_name", "negative", "negative_rate", "total")
            .collect()
        )
        overlap = len({r["product_id"] for r in old_top}
                      & {r["product_id"] for r in new_top})
    finally:
        spark.stop()

    REPORTS.mkdir(parents=True, exist_ok=True)
    meta = {
        "source_table": "product_metrics（原样保留，供 消融 消融对照）",
        "min_with_comment": n_min,
        "rows": n_rows,
        "comparable_products": n_ok,
        "comparable_share": round(n_ok / n_rows, 4) if n_rows else 0,
        "comparable_perfect_100pct": n_ok_100,
        "old_top10_vs_new_top10_overlap": overlap,
        "main_sort": "rank_score = Wilson 95% 置信下界（仅 sample_ok 商品）",
        "net_sentiment_is_not_main_sort": True,
    }
    (REPORTS / "rank_layer.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    lines = [
        "# 商品可信榜派生层", "",
        "> 只读 `product_metrics`，不覆盖原始核心指标表；"
        "原表用于无置信度约束的消融对照。", "",
        f"- 门槛：有文字评论 ≥{n_min} 条（依据 `w2_postcheck.md`："
        "有文字评论数 p95=26，取 30 是自然断点）。",
        f"- 全量 {n_rows:,} 件商品，达标 {n_ok:,} 件（{n_ok / n_rows:.1%}）；"
        f"达标商品里仍有 {n_ok_100:,} 件好评率 100%。",
        f"- 主排序 `rank_score` = Wilson 95% 置信下界；"
        "净情感净值与好评率相关系数 0.9641，实测几乎线性重合，**不做主排序**，"
        "仅保留作消融对照。", "",
        "## 旧榜 Top 10（好评率 + 评分条数）", "",
    ]
    for r in old_top:
        lines.append(f"- {(r['product_name'] or '')[:60]}：好评率 {r['positive_rate']:.0%}，"
                     f"{r['total']:,} 条评分")
    lines += ["", "## 新榜 Top 10（达标商品，按 Wilson 下界）", ""]
    for r in new_top:
        lines.append(f"- {(r['product_name'] or '')[:60]}：好评率 {r['positive_rate']:.0%}，"
                     f"下界 {r['wilson_lower']:.4f}，有文字评论 {r['with_comment']:,} 条，"
                     f"差评 {r['negative']:,} 条")
    lines += [
        "", f"- 新旧榜 Top 10 重合 {overlap} 个。"
        "Wilson 下界同时考虑好评率与样本量，可降低少量全好评造成的极端排名；"
        "零差评的高样本商品仍会排在前面，因此需要结合差评绝对数视图阅读。", "",
        "## 商品差评数 Top 10（达标商品）", "",
        "> 差评绝对数用于定位差评集中商品，不直接代表差评率，也不构成购买建议。", "",
    ]
    for r in complaints:
        lines.append(f"- {(r['product_name'] or '')[:60]}：差评 {r['negative']:,} 条"
                     f" / 共 {r['total']:,} 条（差评率 {r['negative_rate']:.0%}）")
    lines += [
        "", "## 页面展示规则", "",
        "- 品类概览以差评率、最差方面和差评条数为主，因为 15 个一级类目的好评率集中在 87%–92%。",
        "- 商品主榜使用 `rank_score` 排序；样本不足商品降低展示权重并明确标注。",
        "- 差评绝对数作为并列视图展示，不与口碑排名混为同一口径。", "",
        "## 消融结果", "",
        f"- `product_metrics` 原好评率榜与 `product_rank_metrics` 的门槛加 Wilson 榜 Top10 重合 {overlap} 个。",
        "- 好评率与差评绝对数回答不同问题，两个视图均保留。", "",
        f"耗时 {round(time.time() - t0, 1)} 秒。", "",
    ]
    (REPORTS / "rank_layer.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"RANK LAYER DONE  {n_rows:,} 行，达标 {n_ok:,} 件，"
          f"新旧榜重合 {overlap} 个")
    print(f"报告: {REPORTS / 'rank_layer.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
