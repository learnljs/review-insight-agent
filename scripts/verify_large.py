"""W2 验收：身份证回查原文 + 指标表数字一致性 + 四维度抽查。

必须在 scripts/run_pipeline_large.py 全量跑完之后执行。

两条硬要求：
1. 结论必须挂评论 ID —— 抽 20 个 source_id，凭两段式编号翻回原始 ratings.csv
   那一行，比对商品编号、星级和原文开头，证明「翻得回去」。
   注意：两段式编号里的分片号来自文件扫描分片，回查时必须使用与流水线
   相同的 spark.sql.files.maxPartitionBytes，否则分片号对不上。
2. 数字只从指标表出 —— 抽查指标表里的数字与证据表 / 清洗宽表逐一对得上。

运行：python scripts/verify_large.py
输出：outputs/large/reports/large_verification.md
"""

import json
import os
import re
import sys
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

from config.config import get_dataset

OUT = REPO / "outputs" / "large"
METRICS = OUT / "metrics"
REPORTS = OUT / "reports"
_TWO_33 = 8589934592


def norm(s):
    """只保留汉字/字母/数字，避开标点与脱敏标记的干扰。"""
    return "".join(re.findall(r"[\u4e00-\u9fffA-Za-z0-9]", s or ""))


def main():
    cfg = get_dataset("large")
    spark = (
        SparkSession.builder.master("local[*]").appName("verify-large")
        .config("spark.sql.shuffle.partitions", "24")
        .config("spark.sql.files.maxPartitionBytes", "134217728")  # 必须与流水线一致
        .config("spark.local.dir", str(REPO / "data" / "spark_tmp"))
        .config("spark.driver.memory", "4g")
        .getOrCreate()
    )
    spark.sparkContext.setLogLevel("ERROR")
    results = {}
    lines = ["# W2 验收报告 · yf_amazon 720 万", "",
             "> 全部数字读自全量跑完后的指标表与清洗宽表，未做抽样估算。", ""]

    try:
        ev = spark.read.parquet(str(METRICS / "evidence_index"))
        cleaned = spark.read.parquet(
            str(REPO / "data" / "processed" / "large" / "yf_amazon_cleaned")
        )

        # ---- 1. source_id 回查原文 ----
        samples = ev.select("source_id", "product_id", "label", "text").limit(20).collect()
        targets = {}
        for r in samples:
            _, pid, rid = r["source_id"].split(":")
            mid = int(pid) * _TWO_33 + int(rid)
            targets[mid] = r

        raw = (
            spark.read.option("header", "true").option("mode", "PERMISSIVE")
            .option("encoding", "UTF-8")
            .csv(str(Path(cfg["path"]) / "ratings.csv"))
            .withColumn("_mid", F.monotonically_increasing_id())
        )
        found = raw.filter(F.col("_mid").isin(list(targets))).collect()
        hit_id, hit_text, hit_product, hit_rating = 0, 0, 0, 0
        for row in found:
            e = targets.get(row["_mid"])
            if e is None:
                continue
            hit_id += 1
            if str(row["productId"]) == str(e["product_id"]):
                hit_product += 1
            rv = int(float(row["rating"]))
            label = 1 if rv >= 4 else (0 if rv <= 2 else 2)
            if label == e["label"]:
                hit_rating += 1
            a, b = norm(e["text"]), norm(row["comment"])
            if a and b and (a[:24] == b[:24] or a[:24] in b or b[:24] in a):
                hit_text += 1
        results["source_id_lookup"] = {
            "sampled": len(samples), "located": hit_id,
            "product_id_match": hit_product, "rating_match": hit_rating,
            "text_prefix_match": hit_text,
        }
        lines += ["## 一、身份证回查原文（抽 20 条）", "",
                  f"- 抽样 {len(samples)} 条，凭编号定位到原始行 {hit_id} 条",
                  f"- 商品编号一致 {hit_product} 条；星级与情感派生一致 {hit_rating} 条",
                  f"- 原文开头比对一致 {hit_text} 条（脱敏会改掉正文里的手机号/邮箱，故用开头比对）", ""]

        # ---- 2. 指标表数字一致性 ----
        pm = spark.read.parquet(str(METRICS / "product_metrics"))
        pick = pm.filter(F.col("confident")).limit(10).collect()
        ok = 0
        for r in pick:
            n = cleaned.filter(F.col("product_id") == r["product_id"]).count()
            if n == r["total"]:
                ok += 1
        results["product_metrics_crosscheck"] = {"sampled": len(pick), "matched": ok}

        a1 = spark.read.parquet(str(METRICS / "aspect_l1_metrics"))
        aev = spark.read.parquet(str(METRICS / "aspect_evidence"))
        apick = a1.filter(F.col("confident")).limit(10).collect()
        aok = 0
        for r in apick:
            n = aev.filter(
                (F.col("cat_l1") == r["cat_l1"]) & (F.col("aspect") == r["aspect"])
            ).count()
            if n == r["mentions"]:
                aok += 1
        results["aspect_metrics_crosscheck"] = {"sampled": len(apick), "matched": aok}
        lines += ["## 二、指标表数字回查", "",
                  f"- 商品总账抽查 {len(pick)} 个商品，行数与清洗宽表一致 {ok} 个",
                  f"- 方面口碑表抽查 {len(apick)} 组，提及数与证据表一致 {aok} 组", ""]

        # ---- 3. 四维度 ----
        total = cleaned.count()
        dims = {}
        for c in ("product_name", "cat_l1", "cat_l2", "cat_l3", "year"):
            dims[c] = cleaned.filter(F.col(c).isNotNull()).count()
        results["dimension_non_null"] = dims
        results["cleaned_rows"] = total
        lines += ["## 三、四维度落表情况", "", f"- 清洗后宽表 {total:,} 行"]
        for c, n in dims.items():
            lines.append(f"- {c} 非空 {n:,} 行（{n / total:.2%}）")
        lines.append("")

        checks = {
            "身份证 20 条全部可定位": hit_id == len(samples),
            "回查商品编号全部一致": hit_product == len(samples),
            "回查星级派生全部一致": hit_rating == len(samples),
            "商品总账抽查全对": ok == len(pick) and len(pick) > 0,
            "方面口碑表抽查全对": aok == len(apick) and len(apick) > 0,
            "四维度均非全空": all(v > 0 for v in dims.values()),
        }
        results["checks"] = checks
        results["all_pass"] = all(checks.values())
        lines += ["## 验收结论", ""]
        for k, v in checks.items():
            lines.append(f"- {k}: {'PASS' if v else 'FAIL'}")
        lines.append(f"- **总校验: {'PASS' if all(checks.values()) else 'FAIL'}**")
        lines.append("")

        REPORTS.mkdir(parents=True, exist_ok=True)
        (REPORTS / "large_verification.json").write_text(
            json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (REPORTS / "large_verification.md").write_text("\n".join(lines), encoding="utf-8")
        print(json.dumps(checks, ensure_ascii=False, indent=2))
        print(f"验收报告: {REPORTS / 'large_verification.md'}")
        return 0 if all(checks.values()) else 1
    finally:
        spark.stop()


if __name__ == "__main__":
    sys.exit(main())
