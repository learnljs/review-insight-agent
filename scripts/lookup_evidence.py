"""按抽检清单的「序号」回查证据表全文，供人工判读遇到文本截断时使用。

清单 CSV 的 text 只存前 600 字，长评可能被截到一半，判「存疑」前应看完整原话。
本脚本只读不写：按序号取 source_id，从 evidence_index 取回完整 text 并打印。

运行：
  python scripts/lookup_evidence.py 1 26 53
产出：标准输出，不落盘、不改 CSV。
"""

import argparse
import csv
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

CSV_PATH = REPO / "outputs" / "large" / "reports" / "aspect_polarity_sample.csv"
EVIDENCE = REPO / "outputs" / "large" / "metrics" / "evidence_index"


def main():
    ap = argparse.ArgumentParser(
        description="按 aspect_polarity_sample.csv 的序号回查评论全文"
    )
    ap.add_argument("seqs", nargs="+", type=int, help="清单里的序号，可跟多个")
    args = ap.parse_args()

    with CSV_PATH.open("r", encoding="utf-8-sig", newline="") as f:
        by_seq = {int(r["序号"]): r for r in csv.DictReader(f)}

    wanted = []
    for seq in args.seqs:
        row = by_seq.get(seq)
        if row is None:
            print(f"序号 {seq} 不在清单里，跳过", flush=True)
            continue
        wanted.append((seq, row["source_id"], row["aspect"], row["rating"]))
    if not wanted:
        return 1

    spark = (
        SparkSession.builder.master("local[*]").appName("lookup-evidence")
        .config("spark.sql.shuffle.partitions", "8")
        .config("spark.local.dir", str(REPO / "data" / "spark_tmp"))
        .getOrCreate()
    )
    spark.sparkContext.setLogLevel("ERROR")
    try:
        ev = spark.read.parquet(str(EVIDENCE))
        ids = [x[1] for x in wanted]
        found = {
            r["source_id"]: r["text"]
            for r in ev.filter(F.col("source_id").isin(ids))
            .select("source_id", "text").collect()
        }
        for seq, sid, aspect, rating in wanted:
            print(f"\n===== 序号 {seq} | {sid} | {rating} 星 | {aspect} =====")
            print(found.get(sid, "[证据表未找到该 source_id，请核对清单]"))
    finally:
        spark.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
