"""W1 端到端：采集落盘 -> 清洗 -> 指标表 -> 质量报告。

用法：
    conda activate review-insight
    python scripts/run_w1.py --dataset small

小样本（62,774 条）先跑通链路验证字段与工具，yf_amazon 到手后切 --dataset large。
"""

import argparse
import json
import os
import sys
from pathlib import Path

# 让脚本能 import src / config
REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

# 关键：显式指定 PySpark 使用的 Python 解释器。
# WorkBuddy 会话会把托管 Python 注入 PATH 最前，Spark worker 若用系统 `python`
# 会解析到 3.13 而非 conda 环境，导致 worker 崩溃。这里用当前解释器绝对路径锁定。
_PY = sys.executable
os.environ["PYSPARK_PYTHON"] = _PY
os.environ["PYSPARK_DRIVER_PYTHON"] = _PY

# Windows 上 Spark 写 Parquet 需要 winutils.exe（Hadoop 文件系统工具）。
# 仓库自带 Hadoop 3.3.5 的 winutils（兼容 PySpark 3.5.3 内置的 Hadoop 3.3.4）。
_HADOOP = REPO / ".hadoop"
if (_HADOOP / "bin" / "winutils.exe").exists():
    os.environ["HADOOP_HOME"] = str(_HADOOP)
    os.environ["hadoop.home.dir"] = str(_HADOOP)
    # hadoop.dll 必须在 JVM 启动前通过 java.library.path 加载，
    # SparkSession 的 extraLibraryPath 对 driver 自身不生效。
    _NLP = f"-Djava.library.path={_HADOOP / 'bin'}"
    _JTO = os.environ.get("JAVA_TOOL_OPTIONS", "")
    if _NLP not in _JTO:
        os.environ["JAVA_TOOL_OPTIONS"] = (_JTO + " " + _NLP).strip()

from pyspark.sql import SparkSession

from config.config import get_dataset, PathConfig
from src.data_layer.ingest import read_small_csv, write_interim
from src.data_layer.clean import clean_small, CleanReport
from src.data_layer.metrics import build_category_metrics, build_evidence_index
from src.data_layer.quality import validate_and_write


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", choices=["small", "large"], default="small")
    ap.add_argument("--sample-frac", type=float, default=1.0,
                    help="抽样比例，用于快速试跑（<1 时不是完整结果）")
    args = ap.parse_args()

    cfg = get_dataset(args.dataset)
    if args.dataset == "large":
        print("W1 large 尚未实现（四文件三表 join），先用 small 跑通链路。")
        sys.exit(2)

    PathConfig.ensure_dirs()

    spark = (
        SparkSession.builder
        .appName(f"review-insight-{args.dataset}")
        .master("local[*]")
        .config("spark.sql.shuffle.partitions", "8")
        .config("spark.driver.memory", "2g")
        .config("spark.driver.extraLibraryPath", str(_HADOOP / "bin"))
        .config("spark.executor.extraLibraryPath", str(_HADOOP / "bin"))
        .getOrCreate()
    )
    spark.sparkContext.setLogLevel("ERROR")

    try:
        # 1. 采集落盘
        print("[1/4] ingest ...")
        df, ingest_report = read_small_csv(spark, cfg)
        if args.sample_frac < 1.0:
            df = df.sample(False, args.sample_frac, seed=42)
            ingest_report.rows_out = df.count()
        write_interim(df, PathConfig.INTERIM, cfg["name"])
        print(f"      rows_in={ingest_report.rows_in} rows_out={ingest_report.rows_out}")

        # 2. 清洗
        print("[2/4] clean ...")
        clean_report = CleanReport(dataset=cfg["name"])
        cleaned = clean_small(df, cfg, clean_report)
        cleaned.write.mode("overwrite").parquet(
            str(PathConfig.PROCESSED / f"{cfg['name']}_cleaned")
        )
        print(f"      rows_final={clean_report.rows_final}")

        # 3. 指标表
        print("[3/4] metrics ...")
        cat_metrics, m1 = build_category_metrics(cleaned)
        evidence, m2 = build_evidence_index(cleaned)
        cat_metrics.write.mode("overwrite").parquet(
            str(PathConfig.METRICS / "category_metrics")
        )
        evidence.write.mode("overwrite").parquet(
            str(PathConfig.METRICS / "evidence_index")
        )
        print(f"      category_metrics={m1.rows} evidence_index={m2.rows}")

        # 4. 质量报告
        print("[4/4] quality report ...")
        report = validate_and_write(
            ingest_report, clean_report, [m1, m2], PathConfig.REPORTS, cfg["name"]
        )
        print(f"      G1 all_pass={report['g1_redefined']['all_pass']}")

        print("\nW1 DONE")
        print(json.dumps(report["g1_redefined"], ensure_ascii=False, indent=2))
    finally:
        spark.stop()


if __name__ == "__main__":
    main()
