"""验证「8 条正则」版本与 W1「逐词 contains」版本判定完全一致。

优化不能改口径：同一份词典、同一批评论，两个版本给每条评论打出的方面集合
必须逐条相同。不一致条数必须为 0，否则说明优化动了业务结果，不能上线。

运行：python tests/verify_aspect_equivalence.py [--limit 20000]
"""

import argparse
import os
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

from src.data_layer.aspect import tag_aspects
from src.data_layer.aspect_large import tag_aspects_fast


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=20000)
    args = ap.parse_args()

    src = REPO / "data" / "processed" / "large" / "yf_amazon_cleaned"
    if not src.exists():
        print(f"缺少清洗后宽表：{src}\n请先跑 scripts/run_pipeline_large.py --sample-frac 0.02")
        return 1

    spark = (
        SparkSession.builder.master("local[*]").appName("verify-aspect-equiv")
        .config("spark.sql.shuffle.partitions", "8")
        .config("spark.local.dir", str(REPO / "data" / "spark_tmp"))
        .getOrCreate()
    )
    spark.sparkContext.setLogLevel("ERROR")
    try:
        df = (
            spark.read.parquet(str(src))
            .filter(F.col("has_comment"))
            .limit(args.limit)
            .select("source_id", "text")
        )
        slow = tag_aspects(df, "text").select(
            "source_id", F.array_sort("aspects").alias("slow_aspects")
        )
        fast = tag_aspects_fast(df, "text").select(
            "source_id", F.array_sort("aspects").alias("fast_aspects")
        )
        joined = slow.join(fast, "source_id")
        total = joined.count()
        diff = joined.filter(F.col("slow_aspects") != F.col("fast_aspects")).count()
        print(f"比对评论数: {total}")
        print(f"判定不一致数: {diff}")
        print(f"结论: {'PASS — 优化未改口径' if diff == 0 else 'FAIL — 不能用优化版'}")
        return 0 if diff == 0 else 1
    finally:
        spark.stop()


if __name__ == "__main__":
    sys.exit(main())
