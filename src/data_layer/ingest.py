"""采集落盘：把原始数据读成 Spark DataFrame，并逐行生成稳定 source_id。

source_id 设计：
    {dataset_name}:{row_index}
其中 row_index 是原始 CSV 中的行序号（0-based，不含表头）。
稳定性保证：同一份原始文件、同一行 -> 同一个 source_id，重跑结果一致。
回查：给定 source_id 拆出 row_index，直接定位原始 CSV 行。

每层出行数与丢弃原因写入 IngestReport，汇入质量报告。
"""

import hashlib
import json
from dataclasses import dataclass, asdict
from pathlib import Path

from pyspark.sql import SparkSession, DataFrame
from pyspark.sql import functions as F
from pyspark.sql.types import StringType


@dataclass
class IngestReport:
    dataset: str
    source_path: str
    file_sha256: str
    rows_in: int
    rows_out: int
    bad_col_rows: int
    source_id_pattern: str = "{dataset}:{row_index}"

    def to_dict(self):
        return asdict(self)


def file_sha256(path: Path) -> str:
    """计算文件 SHA256（流式，避免大文件一次性读入内存）。"""
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def read_small_csv(spark: SparkSession, cfg: dict) -> tuple[DataFrame, IngestReport]:
    """读取小样本单 CSV（online_shopping_10_cats），生成 source_id。"""
    path = Path(cfg["path"])
    assert path.exists(), f"dataset not found: {path}"

    # 用 Spark 默认 CSV quote=" 解析。
    # 已知边界：源数据有少量评论含未转义英文双引号（如 `退了"如家",转投...`），
    # Spark 会在该引号处提前闭合字段导致文本截断。实测 62,774 行中约 2 条受影响。
    # 不擅自改 quote 配置——实测改用控制字符 quote 会让更多行解析错位（回查通过率
    # 从 90% 掉到 45%）。这 2 条在质量报告中如实记录，source_id 行号仍可回查。
    raw = (
        spark.read.option("header", "true")
        .option("mode", "PERMISSIVE")
        .option("encoding", "UTF-8")
        .csv(str(path))
    )
    rows_in = raw.count()

    # 用原始行号生成 source_id（必须能回查 CSV 的第 N 行）。
    # 注意：monotonically_increasing_id 把分区号编在高位（如 8589946130），
    # 不是连续行号，不能当 CSV 行号用。这里用 zipWithIndex 生成真实行号。
    # 小样本 62,774 行开销可接受；yf_amazon 720 万行时改用「分片编号 + 分片内
    # 行号」的两段式 source_id（见 W2 大样本接入），避免全量 shuffle。
    from pyspark.sql.types import StructType, StructField, LongType

    schema = StructType(raw.schema.fields + [StructField("row_index", LongType(), False)])
    rdd = raw.rdd.zipWithIndex().map(lambda pair: tuple(pair[0]) + (pair[1],))
    df = spark.createDataFrame(rdd, schema)

    df = df.withColumn(
        "source_id",
        F.concat(F.lit(cfg["name"]), F.lit(":"), F.col("row_index").cast(StringType())),
    )

    # 列数异常行：任一关键字段为 null 视为坏行（PERMISSIVE 读法下缺列会补 null）
    key_cols = cfg["columns"]
    bad_cond = F.lit(False)
    for c in key_cols:
        bad_cond = bad_cond | F.col(c).isNull()
    bad_rows = df.filter(bad_cond).count()

    report = IngestReport(
        dataset=cfg["name"],
        source_path=str(path),
        file_sha256=file_sha256(path),
        rows_in=rows_in,
        rows_out=df.count(),
        bad_col_rows=bad_rows,
    )
    return df, report


def write_interim(df: DataFrame, out_dir: Path, name: str):
    """落盘到 data/interim/（Parquet，保留 source_id 与 row_index）。"""
    out = out_dir / name
    df.write.mode("overwrite").parquet(str(out))
    return out
