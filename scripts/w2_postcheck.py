"""W2 收尾对账：把「丢弃有因」拆出业务含义，并验证数字出口可信。

三件事，全部只读已落盘产物，不重跑流水线、不改任何指标表：

A. 丢弃分布：完整复现清洗第 07 站的去重判定，找出被丢的 12,154 条重复文本，
   按一级类目 / 商品拆分布，回答「是某几个商品刷评，还是全平台均匀重复」。
B. 排名可分性：诊断商品好评榜并列 100% 的真实成因，试不同样本门槛与
   Wilson 置信下界，看哪些指标真能把商品排开、哪些只是换了个说法。
C. 跨库对账：从 SQLite 指标库随机取 12 个聚合值，回 Spark 清洗宽表重算，
   验证导出无精度丢失、无口径偏差（W4 数字一致性硬指标的预演）。

运行：python scripts/w2_postcheck.py
产出：outputs/large/reports/w2_postcheck.md / .json
"""

import json
import os
import random
import sqlite3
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
from pyspark.sql.window import Window

OUT = REPO / "outputs" / "large"
METRICS = OUT / "metrics"
REPORTS = OUT / "reports"
QUERY = OUT / "query" / "metrics.db"
STAGED = REPO / "data" / "interim" / "large" / "yf_amazon_staged"
CLEANED = REPO / "data" / "processed" / "large" / "yf_amazon_cleaned"

SEED = 20261201
Z = 1.96  # 95% 置信


def wilson_expr():
    """Wilson score 下界（95%）：样本越少，越向 0.5 收缩，天然压掉小样本极端值。"""
    pos = F.col("positive").cast("double")
    n = (F.col("positive") + F.col("negative")).cast("double")
    p = pos / n
    z2 = F.lit(Z * Z)
    return F.when(
        n > 0,
        (p + z2 / (2 * n) - F.lit(Z) * F.sqrt(p * (1 - p) / n + z2 / (4 * n * n)))
        / (1 + z2 / n),
    ).otherwise(F.lit(None).cast("double"))


def part_a(spark, result, lines):
    """丢弃分布：复现去重判定，回答重复集中在哪。"""
    print("[A] 复现去重判定，拆丢弃分布 ...", flush=True)
    staged = spark.read.parquet(str(STAGED))
    rv = F.col("rating").cast("int")
    valid = staged.filter(
        rv.isNotNull() & (rv >= 1) & (rv <= 5)
    ).withColumn(
        "_text_norm",
        F.regexp_replace(F.trim(F.col("comment").cast("string")), r"\s+", " "),
    )
    n_raw = staged.count()
    n_valid = valid.count()
    with_text = valid.filter(F.length("_text_norm") > 0)
    n_with_text = with_text.count()

    w = Window.partitionBy("productId", "_text_norm").orderBy(F.col("_mid"))
    ranked = with_text.withColumn("_rn", F.row_number().over(w)).persist()
    dropped = ranked.filter(F.col("_rn") > 1).persist()
    n_dropped = dropped.count()

    # 按一级类目：丢弃数 / 该类目有文字评论数 = 丢弃率，看是否集中
    dc = dropped.groupBy("cat_l1").agg(F.count("*").alias("dropped"))
    bc = with_text.groupBy("cat_l1").agg(F.count("*").alias("with_text"))
    cat_rows = (
        bc.join(dc, "cat_l1", "left").fillna(0)
        .withColumn("drop_rate", F.round(F.col("dropped") / F.col("with_text"), 6))
        .orderBy(F.col("dropped").desc())
        .collect()
    )
    cat_dist = [
        {"cat_l1": r["cat_l1"], "with_text": r["with_text"],
         "dropped": r["dropped"], "drop_rate": r["drop_rate"]}
        for r in cat_rows
    ]

    # 按商品：Top 20 集中商品
    by_prod = (
        dropped.groupBy("productId", "name")
        .agg(F.count("*").alias("dropped"))
        .orderBy(F.col("dropped").desc())
        .limit(20).collect()
    )
    prod_dist = [
        {"product_id": r["productId"], "name": (r["name"] or "")[:60],
         "dropped": r["dropped"]}
        for r in by_prod
    ]
    n_prod_affected = dropped.select("productId").distinct().count()
    top20_share = sum(x["dropped"] for x in prod_dist) / n_dropped if n_dropped else 0

    # 重复次数分布：_rn=2 表示同一文本第 2 次出现，_rn 越大说明刷得越多
    mult = (
        dropped.groupBy("_rn").agg(F.count("*").alias("n"))
        .orderBy("_rn").limit(12).collect()
    )
    mult_dist = {str(r["_rn"]): r["n"] for r in mult}

    rates = [x["drop_rate"] for x in cat_dist if x["with_text"] > 0]
    result["discard_distribution"] = {
        "raw_rows": n_raw,
        "dirty_rating_rows": n_raw - n_valid,
        "rows_with_text": n_with_text,
        "duplicate_rows_dropped": n_dropped,
        "affected_products": n_prod_affected,
        "top20_products_share": round(top20_share, 4),
        "by_category": cat_dist,
        "top_products": prod_dist,
        "repeat_ordinal_distribution": mult_dist,
        "category_drop_rate_min": min(rates) if rates else None,
        "category_drop_rate_max": max(rates) if rates else None,
    }

    lines += [
        "## 一、12,154 条重复文本丢在哪里", "",
        f"- 原始 {n_raw:,} 行，脏评分 {n_raw - n_valid} 行；有文字评论 {n_with_text:,} 行。",
        f"- 重复文本真删 {n_dropped:,} 行，涉及 {n_prod_affected:,} 件商品；"
        f"重复最多的 20 件商品占全部丢弃的 {top20_share:.1%}。", "",
        "按一级类目看丢弃率（`丢弃 / 该类目有文字评论数`）：", "",
    ]
    for x in cat_dist:
        lines.append(f"- {x['cat_l1']}：丢 {x['dropped']:,} / {x['with_text']:,}"
                     f"（{x['drop_rate']:.3%}）")
    lines += ["", "重复出现序位分布（前 12 档）：", "",
              "- " + "，".join(f"第 {k} 次 {v:,} 条" for k, v in mult_dist.items()), "",
              "重复最多的商品：", ""]
    for x in prod_dist[:10]:
        lines.append(f"- {x['name']}（{x['product_id']}）：{x['dropped']:,} 条")
    lines.append("")

    ranked.unpersist()
    dropped.unpersist()
    return staged


def part_b(spark, result, lines):
    """排名可分性：并列 100% 到底是不是小样本造成的。"""
    print("[B] 诊断商品排名可分性 ...", flush=True)
    pm = spark.read.parquet(str(METRICS / "product_metrics")).persist()
    n_products = pm.count()

    def quantiles(col):
        return [round(float(v), 2) for v in pm.approxQuantile(col, [0.5, 0.75, 0.9, 0.95, 0.99], 0.001)]

    q_total = quantiles("total")
    q_comment = quantiles("with_comment")
    q_negative = quantiles("negative")

    n_zero_neg = pm.filter(F.col("negative") == 0).count()
    n_perfect = pm.filter(F.col("positive_rate") == 1.0).count()
    n_perfect_ge20 = pm.filter((F.col("positive_rate") == 1.0) & (F.col("total") >= 20)).count()

    # 100% 好评商品的样本量分布：如果是「2 条评论」造成的，这里会全部落在最小桶
    buckets = (
        pm.filter(F.col("positive_rate") == 1.0)
        .withColumn(
            "bucket",
            F.when(F.col("total") < 5, "01_<5")
            .when(F.col("total") < 20, "02_5-19")
            .when(F.col("total") < 50, "03_20-49")
            .when(F.col("total") < 100, "04_50-99")
            .when(F.col("total") < 200, "05_100-199")
            .otherwise("06_>=200"),
        )
        .groupBy("bucket").agg(F.count("*").alias("n"))
        .orderBy("bucket").collect()
    )
    bucket_dist = {r["bucket"]: r["n"] for r in buckets}

    # 门槛敏感性：门槛提高后还剩多少商品、其中还有多少是 100%
    tier_rows = []
    for t in (5, 20, 30, 50, 100, 200, 500):
        sub = pm.filter(F.col("total") >= t)
        c = sub.count()
        p = sub.filter(F.col("positive_rate") == 1.0).count()
        tier_rows.append({"threshold": t, "candidates": c,
                          "perfect": p, "perfect_share": round(p / c, 4) if c else 0})

    # 第二组门槛按「有文字评论数」：榜单要能翻到原话，光有星级不够
    comment_tiers = []
    for t in (5, 10, 20, 30, 50, 100):
        sub = pm.filter(F.col("with_comment") >= t)
        c = sub.count()
        p = sub.filter(F.col("positive_rate") == 1.0).count()
        comment_tiers.append({"threshold": t, "candidates": c,
                              "perfect": p, "perfect_share": round(p / c, 4) if c else 0})

    # Wilson 下界排序后的 Top 20，看是否仍然全是 100%
    wl = pm.filter(F.col("total") >= 20).withColumn("wilson_lower", wilson_expr())
    top_wilson = (
        wl.orderBy(F.col("wilson_lower").desc()).limit(20).collect()
    )
    top_wilson_rows = [
        {"name": (r["product_name"] or "")[:48], "total": r["total"],
         "positive": r["positive"], "negative": r["negative"],
         "positive_rate": r["positive_rate"],
         "wilson_lower": round(r["wilson_lower"], 6) if r["wilson_lower"] is not None else None}
        for r in top_wilson
    ]

    # 负面信号：差评绝对数、差评率、净情感净值，看哪个真能排开
    neg_expr = F.round(
        F.col("negative") / (F.col("positive") + F.col("negative")), 4
    )
    net_expr = F.round(
        (F.col("positive") - F.col("negative")) / F.col("total"), 4
    )
    enriched = pm.withColumn(
        "negative_rate",
        F.when((F.col("positive") + F.col("negative")) > 0, neg_expr)
        .otherwise(F.lit(None).cast("double")),
    ).withColumn("net_sentiment", net_expr)
    q_neg_rate = [round(float(v), 4) for v in enriched.approxQuantile(
        "negative_rate", [0.5, 0.75, 0.9, 0.99], 0.001)]
    corr = enriched.select(F.corr("positive_rate", "net_sentiment")).first()[0]

    # 顺带查三级类目名是否全局唯一：跨库对账第一次 FAIL 就栽在重名上
    l3 = spark.read.parquet(str(METRICS / "category_l3_metrics"))
    dup_l3 = (
        l3.filter(F.col("cat_l3").isNotNull())
        .groupBy("cat_l3")
        .agg(F.countDistinct(F.concat_ws("/", "cat_l1", "cat_l2")).alias("paths"))
        .filter(F.col("paths") > 1)
    )
    n_dup_l3 = dup_l3.count()
    dup_examples = [
        r["cat_l3"] for r in dup_l3.orderBy(F.col("paths").desc()).limit(8).collect()
        if r["cat_l3"]
    ]

    worst = (
        enriched.filter(F.col("total") >= 20)
        .orderBy(F.col("negative").desc()).limit(10).collect()
    )
    worst_rows = [
        {"name": (r["product_name"] or "")[:48], "total": r["total"],
         "negative": r["negative"], "negative_rate": r["negative_rate"]}
        for r in worst
    ]

    result["rank_diagnosis"] = {
        "products": n_products,
        "total_quantiles_p50_p75_p90_p95_p99": q_total,
        "with_comment_quantiles": q_comment,
        "negative_quantiles": q_negative,
        "zero_negative_products": n_zero_neg,
        "zero_negative_share": round(n_zero_neg / n_products, 4),
        "perfect_100pct_products": n_perfect,
        "perfect_100pct_ge20": n_perfect_ge20,
        "perfect_sample_buckets": bucket_dist,
        "threshold_sensitivity": tier_rows,
        "with_comment_threshold_sensitivity": comment_tiers,
        "wilson_top20": top_wilson_rows,
        "negative_rate_quantiles_p50_p75_p90_p99": q_neg_rate,
        "corr_positive_rate_vs_net_sentiment": round(float(corr), 4) if corr else None,
        "most_complained_top10": worst_rows,
        "duplicate_l3_names": n_dup_l3,
        "duplicate_l3_examples": dup_examples,
    }

    lines += [
        "## 二、商品榜为什么全是并列 100%", "",
        f"- 商品总数 {n_products:,} 件；评分条数分位（p50/p75/p90/p95/p99）：{q_total}；"
        f"有文字评论分位：{q_comment}。",
        f"- 差评数为 0 的商品 {n_zero_neg:,} 件（{n_zero_neg / n_products:.1%}）；"
        f"好评率 100% 的商品 {n_perfect:,} 件，其中评分 ≥20 条的仍有 {n_perfect_ge20:,} 件。", "",
        "100% 好评商品按评分条数分桶：", "",
    ]
    for k, v in bucket_dist.items():
        lines.append(f"- {k}：{v:,} 件")
    lines += ["", "提高「评分条数」门槛后，候选商品里还剩多少 100%：", ""]
    for t in tier_rows:
        lines.append(f"- 门槛 ≥{t['threshold']} 条：候选 {t['candidates']:,} 件，"
                     f"其中 100% 好评 {t['perfect']:,} 件（{t['perfect_share']:.1%}）")
    lines += ["", "提高「有文字评论数」门槛后（更贴合榜单要能翻到原话）：", ""]
    for t in comment_tiers:
        lines.append(f"- 门槛 ≥{t['threshold']} 条：候选 {t['candidates']:,} 件，"
                     f"其中 100% 好评 {t['perfect']:,} 件（{t['perfect_share']:.1%}）")
    lines += [
        "", "换 Wilson 95% 置信下界排序后的前 5 名（门槛 ≥20）：", "",
    ]
    for r in top_wilson_rows[:5]:
        lines.append(f"- {r['name']}：好评率 {r['positive_rate']:.0%}，"
                     f"下界 {r['wilson_lower']:.4f}，{r['total']} 条评分")
    lines += [
        "", f"- 差评率分位（p50/p75/p90/p99）：{q_neg_rate}；"
        f"净情感净值与好评率相关系数 {corr:.4f}（接近 1 说明它没带来新信息）。",
        "- 换成「差评绝对数」排序，前 10 名是：", "",
    ]
    for r in worst_rows:
        lines.append(f"- {r['name']}：差评 {r['negative']:,} 条 / 共 {r['total']:,} 条"
                     f"（差评率 {r['negative_rate']:.0%}）")
    lines += ["", f"- 顺带发现：{n_dup_l3:,} 个三级类目名在多条上级路径下重名"
              f"（如 {'、'.join(dup_examples[:4])}）。"
              "查询三级类目必须同时带一级/二级，否则会把多个类目合成一个数。", ""]
    pm.unpersist()


def part_c(spark, result, lines):
    """跨库对账：SQLite 里的数字，回清洗宽表重算一遍。"""
    print("[C] SQLite 指标库跨库对账 ...", flush=True)
    cleaned = spark.read.parquet(str(CLEANED)).persist()
    con = sqlite3.connect(str(QUERY))
    random.seed(SEED)

    specs = [
        ("category_l1_metrics", "cat_l1", 3),
        ("category_l3_metrics", "cat_l3", 3),
        ("product_metrics", "product_id", 3),
        ("year_metrics", "year_cat_l1", 3),
    ]
    checks = []
    for table, kind, k in specs:
        cols = [r[1] for r in con.execute(f"PRAGMA table_info({table})")]
        # 从「有意义」的聚合行里抽：避开 total=1 的长尾，让对账覆盖真实报表会用的数字
        where = {"product_metrics": "total >= 20",
                 "year_metrics": "total >= 100"}.get(table, "1=1")
        pool_ids = [r[0] for r in con.execute(
            f"SELECT rowid FROM {table} WHERE {where}")]
        ids = random.sample(pool_ids, min(k, len(pool_ids)))
        for rid in ids:
            row = con.execute(
                f"SELECT rowid, {','.join(cols)} FROM {table} WHERE rowid = ?", (rid,)
            ).fetchone()
            rec = dict(zip(["rowid"] + cols, row))
            base = cleaned
            if table == "year_metrics":
                base = base.filter(~F.col("bad_timestamp"))
                base = base.filter(F.col("year").eqNullSafe(F.lit(rec["year"])))
                if rec["cat_l1"] is not None:
                    base = base.filter(F.col("cat_l1") == rec["cat_l1"])
                key_desc = f"{rec['year']} 年 / {rec['cat_l1']}"
            elif table == "category_l1_metrics":
                base = base.filter(F.col("cat_l1").eqNullSafe(F.lit(rec["cat_l1"])))
                key_desc = str(rec["cat_l1"])
            elif table == "category_l3_metrics":
                # 三级类目名会重名，必须按指标表的完整分组键 (l1,l2,l3) 重算
                base = base.filter(F.col("cat_l3").eqNullSafe(F.lit(rec["cat_l3"])))
                if rec["cat_l1"] is not None:
                    base = base.filter(F.col("cat_l1") == rec["cat_l1"])
                if rec.get("cat_l2") is not None:
                    base = base.filter(F.col("cat_l2") == rec["cat_l2"])
                key_desc = f"{rec['cat_l1']} / {rec.get('cat_l2')} / {rec['cat_l3']}"
            else:
                base = base.filter(F.col("product_id").eqNullSafe(F.lit(rec["product_id"])))
                key_desc = str(rec["product_id"])

            a = base.agg(
                F.count("*").alias("total"),
                F.sum(F.when(F.col("label") == 1, 1).otherwise(0)).alias("positive"),
                F.sum(F.when(F.col("label") == 0, 1).otherwise(0)).alias("negative"),
                F.sum(F.when(F.col("label") == 2, 1).otherwise(0)).alias("neutral"),
            ).first()

            calc_rate = None
            denom = (a["positive"] or 0) + (a["negative"] or 0)
            if denom:
                calc_rate = round(a["positive"] / denom, 4)
            ok = (
                a["total"] == rec["total"]
                and a["positive"] == rec["positive"]
                and a["negative"] == rec["negative"]
                and a["neutral"] == rec["neutral"]
                and (calc_rate == rec["positive_rate"]
                     or (calc_rate is None and rec["positive_rate"] is None))
            )
            checks.append({
                "table": table, "key": key_desc, "rowid": rid,
                "sqlite": {"total": rec["total"], "positive": rec["positive"],
                           "negative": rec["negative"], "neutral": rec["neutral"],
                           "positive_rate": rec["positive_rate"]},
                "spark_recomputed": {"total": a["total"], "positive": a["positive"],
                                     "negative": a["negative"], "neutral": a["neutral"],
                                     "positive_rate": calc_rate},
                "match": ok,
            })

    # 导出完整性：每张表行数与关键聚合总量，SQLite vs parquet
    integrity = []
    for table in ("category_l1_metrics", "category_l3_metrics", "product_metrics",
                  "year_metrics", "aspect_l1_metrics", "aspect_l3_metrics",
                  "aspect_product_metrics"):
        n_db = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        df = spark.read.parquet(str(METRICS / table))
        n_pq = df.count()
        integrity.append({"table": table, "sqlite_rows": n_db,
                          "parquet_rows": n_pq, "match": n_db == n_pq})

    con.close()
    n_ok = sum(1 for c in checks if c["match"])
    result["sqlite_reconciliation"] = {
        "sampled_aggregates": len(checks),
        "matched": n_ok,
        "details": checks,
        "export_integrity": integrity,
        "all_pass": n_ok == len(checks) and all(x["match"] for x in integrity),
    }
    lines += [
        "## 三、SQLite 指标库跨库对账（W4 数字一致性预演）", "",
        f"- 随机抽 {len(checks)} 个聚合值，回清洗宽表重算，一致 {n_ok} 个。", "",
    ]
    for c in checks:
        lines.append(f"- {c['table']}｜{c['key']}："
                     f"库内 total={c['sqlite']['total']:,} / 重算={c['spark_recomputed']['total']:,}"
                     f"，好评率 {c['sqlite']['positive_rate']} vs {c['spark_recomputed']['positive_rate']}"
                     f" → {'PASS' if c['match'] else 'FAIL'}")
    lines += ["", "七张 SQLite 表与 parquet 指标表行数对账：", ""]
    for x in integrity:
        lines.append(f"- {x['table']}：{x['sqlite_rows']:,} / {x['parquet_rows']:,}"
                     f" → {'PASS' if x['match'] else 'FAIL'}")
    lines.append("")
    cleaned.unpersist()


def main():
    t0 = time.time()
    REPORTS.mkdir(parents=True, exist_ok=True)
    spark = (
        SparkSession.builder.master("local[*]").appName("w2-postcheck")
        .config("spark.sql.shuffle.partitions", "24")
        .config("spark.driver.memory", "4g")
        .config("spark.driver.maxResultSize", "2g")
        .config("spark.sql.files.maxPartitionBytes", "134217728")
        .config("spark.local.dir", str(REPO / "data" / "spark_tmp"))
        .config("spark.sql.autoBroadcastJoinThreshold", str(128 * 1024 * 1024))
        .getOrCreate()
    )
    spark.sparkContext.setLogLevel("ERROR")
    result = {"seed": SEED}
    lines = [
        "# W2 收尾对账 · 丢弃分布 / 排名可分性 / 跨库一致性", "",
        "> 全部只读已落盘产物（入库宽表、清洗宽表、指标表、SQLite 库），不重跑流水线、不改指标表。", "",
    ]
    try:
        part_a(spark, result, lines)
        part_b(spark, result, lines)
        part_c(spark, result, lines)
    finally:
        spark.stop()

    result["elapsed_seconds"] = round(time.time() - t0, 1)
    (REPORTS / "w2_postcheck.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    lines += ["---", "", f"耗时 {result['elapsed_seconds']} 秒；随机种子 {SEED}（可复现）。", ""]
    (REPORTS / "w2_postcheck.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"POSTCHECK DONE  耗时 {result['elapsed_seconds']} 秒")
    print(f"跨库对账: {result['sqlite_reconciliation']['matched']}"
          f"/{result['sqlite_reconciliation']['sampled_aggregates']} 一致，"
          f"总校验 {'PASS' if result['sqlite_reconciliation']['all_pass'] else 'FAIL'}")
    print(f"报告: {REPORTS / 'w2_postcheck.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
