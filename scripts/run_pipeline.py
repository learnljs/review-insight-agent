"""一键数据流水线：入库 → 清洗 → 指标表 → 方面转换 → 结论 → 总账。

和分开跑 run_w1.py / run_aspect.py 的区别：
- 数据像水流一样在内存里往后传，清洗后的宽表缓存一次，指标表和方面转换共用，
  不重复计算、不反复落盘读盘。
- 每一站留下凭证，最后汇成一份总账 pipeline_report.md，从入库到结论一眼看全。
- 站与站之间做衔接校验：上一站的出 = 下一站的入，防止数据凭空增减。

这是批处理流水线（一次性把整批数据走完），不是实时流（来一条处理一条）。
评论洞察是离线批量分析，不需要实时。

用法：
    conda activate review-insight
    python scripts/run_pipeline.py --dataset small
"""

import argparse
import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

_PY = sys.executable
os.environ["PYSPARK_PYTHON"] = _PY
os.environ["PYSPARK_DRIVER_PYTHON"] = _PY

_HADOOP = REPO / ".hadoop"
if (_HADOOP / "bin" / "winutils.exe").exists():
    os.environ["HADOOP_HOME"] = str(_HADOOP)
    os.environ["hadoop.home.dir"] = str(_HADOOP)
    _NLP = f"-Djava.library.path={_HADOOP / 'bin'}"
    _JTO = os.environ.get("JAVA_TOOL_OPTIONS", "")
    if _NLP not in _JTO:
        os.environ["JAVA_TOOL_OPTIONS"] = (_JTO + " " + _NLP).strip()

from pyspark.sql import SparkSession
from pyspark.sql import functions as F

from config.config import get_dataset, PathConfig
from src.data_layer.ingest import read_small_csv, write_interim
from src.data_layer.clean import clean_small, CleanReport
from src.data_layer.metrics import build_category_metrics, build_evidence_index
from src.data_layer.aspect import build_aspect_tables, MIN_MENTIONS
from src.data_layer.quality import validate_and_write, write_pipeline_report


def write_conclusion(metrics, out_path: Path, min_mentions: int):
    """从指标表读结论，纯 SQL 结果，不经过 LLM。"""
    reliable = metrics.filter(F.col("confident"))
    rows = reliable.collect()
    by_cat = {}
    for r in rows:
        by_cat.setdefault(r["category"], []).append(r)

    lines = [
        "# 方面口碑结论",
        "",
        f"> [W1实测] 数据来自 aspect_metrics 指标表，仅含提及数 ≥ {min_mentions} 的方面；"
        "数字未经过 LLM 改写。",
        "",
        "## 各品类口碑最好 / 最差的方面",
        "",
    ]
    for cat in sorted(by_cat):
        items = sorted(by_cat[cat], key=lambda x: (-x["positive_rate"], -x["mentions"]))
        best, worst = items[0], items[-1]
        lines.append(f"### {cat}")
        lines.append("")
        lines.append(
            f"- 口碑最好：**{best['aspect']}** 好评率 {best['positive_rate']:.0%}"
            f"（{best['positive']}/{best['mentions']} 条提及）"
        )
        lines.append(
            f"- 口碑最差：**{worst['aspect']}** 好评率 {worst['positive_rate']:.0%}"
            f"（{worst['negative']}/{worst['mentions']} 条负评）"
        )
        lines.append("")

    out_path.write_text("\n".join(lines), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", choices=["small"], default="small")
    ap.add_argument("--min-mentions", type=int, default=MIN_MENTIONS)
    ap.add_argument("--sample-frac", type=float, default=1.0,
                    help="抽样比例，仅用于快速试跑（<1 时不是完整结果）")
    args = ap.parse_args()

    cfg = get_dataset(args.dataset)
    PathConfig.ensure_dirs()

    spark = (
        SparkSession.builder
        .appName(f"review-pipeline-{args.dataset}")
        .master("local[*]")
        .config("spark.sql.shuffle.partitions", "8")
        .config("spark.driver.memory", "2g")
        .config("spark.driver.extraLibraryPath", str(_HADOOP / "bin"))
        .config("spark.executor.extraLibraryPath", str(_HADOOP / "bin"))
        .getOrCreate()
    )
    spark.sparkContext.setLogLevel("ERROR")

    try:
        # 第 1 站：入库登记
        print("[1/5] 入库登记 ...")
        df, ingest_report = read_small_csv(spark, cfg)
        if args.sample_frac < 1.0:
            df = df.sample(False, args.sample_frac, seed=42)
            ingest_report.rows_out = df.count()
        write_interim(df, PathConfig.INTERIM, cfg["name"])
        print(f"      进 {ingest_report.rows_in} → 出 {ingest_report.rows_out}")

        # 第 2 站：清洗六工位。清洗后的宽表缓存一次，后面两站共用，不重复计算。
        print("[2/5] 清洗六工位 ...")
        clean_report = CleanReport(dataset=cfg["name"])
        cleaned = clean_small(df, cfg, clean_report).persist()
        cleaned.count()
        cleaned.write.mode("overwrite").parquet(
            str(PathConfig.PROCESSED / f"{cfg['name']}_cleaned")
        )
        print(f"      进 {clean_report.steps[0].rows_in} → 出 {clean_report.rows_final}")

        # 第 3 站：出指标表
        print("[3/5] 出指标表（数字唯一来源）...")
        cat_metrics, m1 = build_category_metrics(cleaned)
        evidence, m2 = build_evidence_index(cleaned)
        cat_metrics.write.mode("overwrite").parquet(
            str(PathConfig.METRICS / "category_metrics")
        )
        evidence.write.mode("overwrite").parquet(
            str(PathConfig.METRICS / "evidence_index")
        )
        print(f"      品类指标 {m1.rows} 行 / 证据 {m2.rows} 行")

        # 第 4 站：方面转换（复用第 2 站缓存的宽表）
        print("[4/5] 方面转换 ...")
        aspect_metrics, aspect_evidence, aspect_report = build_aspect_tables(
            cleaned, cfg["name"], min_mentions=args.min_mentions
        )
        aspect_metrics.write.mode("overwrite").parquet(
            str(PathConfig.METRICS / "aspect_metrics")
        )
        aspect_evidence.write.mode("overwrite").parquet(
            str(PathConfig.METRICS / "aspect_evidence")
        )
        write_conclusion(
            aspect_metrics, PathConfig.REPORTS / "aspect_conclusion.md", args.min_mentions
        )
        print(f"      命中方面 {aspect_report.rows_with_aspect} / "
              f"未命中 {aspect_report.rows_without_aspect} → 指标 {aspect_report.metrics_rows} 行")

        # 第 5 站：汇凭证（清洗段 G1 + 全流水线总账）
        print("[5/5] 汇凭证 ...")
        g1 = validate_and_write(
            ingest_report, clean_report, [m1, m2], PathConfig.REPORTS, cfg["name"]
        )

        # 站与站衔接校验：上一站的出 = 下一站的入，数据不凭空增减
        checks = {
            "入库出 = 清洗入": ingest_report.rows_out == clean_report.steps[0].rows_in,
            "清洗出 = 方面转换入": clean_report.rows_final == aspect_report.rows_in,
            "证据表行数 ≤ 清洗出": m2.rows <= clean_report.rows_final,
            "方面证据行数 ≥ 方面指标行数": (
                aspect_report.evidence_rows >= aspect_report.metrics_rows
            ),
            "清洗段 G1 全过": g1["g1_redefined"]["all_pass"],
        }
        pipeline = write_pipeline_report(
            ingest_report, clean_report, [m1, m2], aspect_report,
            checks, PathConfig.REPORTS, cfg["name"],
        )
        (PathConfig.REPORTS / "aspect_report.json").write_text(
            json.dumps(aspect_report.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        cleaned.unpersist()

        print("\nPIPELINE DONE")
        print(json.dumps(checks, ensure_ascii=False, indent=2))
        print(f"总账: {PathConfig.REPORTS / 'pipeline_report.md'}")
    finally:
        spark.stop()


if __name__ == "__main__":
    main()
