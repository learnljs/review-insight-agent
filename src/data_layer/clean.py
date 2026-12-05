"""清洗层：空值/重复/异常/脱敏，逐层记账。

口径 A（用户 2026-11-29 拍板）：
- 以评分事务为单位，空评论不丢，只标记 has_comment=False（供向量库双出口过滤）
- 只丢弃真正无效的行：关键字段缺失、无法解析的脏数据
- 每层出行数与丢弃原因写入 CleanReport，逐层行数可加总
"""

import json
from dataclasses import dataclass, field, asdict
from pathlib import Path

from pyspark.sql import DataFrame
from pyspark.sql import functions as F
from pyspark.sql.types import StringType


@dataclass
class LayerStep:
    step: str
    rows_in: int
    rows_out: int
    dropped: int
    reason: str


@dataclass
class CleanReport:
    dataset: str
    steps: list = field(default_factory=list)
    rows_final: int = 0

    def add(self, step, rows_in, rows_out, reason):
        self.steps.append(LayerStep(step, rows_in, rows_out, rows_in - rows_out, reason))

    def to_dict(self):
        d = asdict(self)
        return d


# ---- 脱敏（Spark 内置正则，不启动 Python worker） ----------------------
# 用 regexp_replace 而非 Python UDF：Windows 上 UDF worker 启动慢且易超时，
# 内置函数在 JVM 内跑，稳定且快。
_EMAIL_PATTERN = r"[\w.+-]+@[\w-]+\.[\w.-]+"
_PHONE_PATTERN = r"(?<!\d)1[3-9]\d{9}(?!\d)"   # 中国大陆手机号
_LONGNUM_PATTERN = r"(?<!\d)\d{12,}(?!\d)"     # 长数字串（订单号/卡号等）


def mask_pii_columns(col):
    """对一列依次打码邮箱、手机号、长数字串。"""
    c = F.regexp_replace(col, _EMAIL_PATTERN, "<EMAIL>")
    c = F.regexp_replace(c, _PHONE_PATTERN, "<PHONE>")
    c = F.regexp_replace(c, _LONGNUM_PATTERN, "<NUM>")
    return c


def clean_small(df: DataFrame, cfg: dict, report: CleanReport) -> DataFrame:
    """清洗小样本（online_shopping_10_cats）。

    输入列：cat, label, review, row_index, source_id
    输出列：source_id, row_index, category, label, text, has_comment, is_long
    """
    cur = df
    n0 = cur.count()
    report.add("00_ingest", n0, n0, "采集落盘，原样读入")

    # 1. 规整文本：去首尾 + 压缩连续空白
    text_col = cfg["text_col"]
    cur = cur.withColumn(
        "_text_raw", F.col(text_col).cast(StringType())
    ).withColumn(
        "_text_norm", F.regexp_replace(F.trim(F.col("_text_raw")), r"\s+", " ")
    )
    report.add("01_normalize", n0, cur.count(), "文本规整：去首尾空白、压缩连续空白（不丢行）")

    # 2. 口径 A：空评论不丢，只标记
    cur = cur.withColumn(
        "has_comment", F.when(F.length(F.col("_text_norm")) > 0, F.lit(True)).otherwise(F.lit(False))
    )
    n2 = cur.count()
    report.add("02_mark_empty", n2, n2, "口径 A：空评论标记 has_comment=False，不丢弃")

    # 3. 异常长度标记（不丢）
    cur = cur.withColumn(
        "is_long", F.when(F.length(F.col("_text_norm")) > 10000, F.lit(True)).otherwise(F.lit(False))
    )
    n3 = cur.count()
    report.add("03_mark_long", n3, n3, "长度 >10000 字标记 is_long=True，不丢弃")

    # 4. 脱敏（仅对有评论的文本），Spark 内置正则，不启动 Python worker
    cur = cur.withColumn(
        "text_masked",
        F.when(F.col("has_comment"), mask_pii_columns(F.col("_text_norm"))).otherwise(F.lit(None).cast(StringType())),
    )
    n4 = cur.count()
    report.add("04_mask_pii", n4, n4, "邮箱/手机号/长数字串脱敏（不丢行）")

    # 5. 完全重复去重：按 (text_norm, cat) 分组取首条
    # 用 row_index 决定保留哪条（最小 row_index）
    from pyspark.sql.window import Window

    w = Window.partitionBy("_text_norm", "cat").orderBy(F.col("row_index"))
    cur = cur.withColumn("_rn", F.row_number().over(w))
    n5_before = cur.count()
    cur = cur.filter(F.col("_rn") == 1).drop("_rn")
    n5_after = cur.count()
    report.add(
        "05_dedup", n5_before, n5_after,
        "按 (text, category) 完全去重，保留 row_index 最小的一条",
    )

    # 6. 投影为统一 schema
    out = cur.select(
        F.col("source_id"),
        F.col("row_index"),
        F.col("cat").alias("category"),
        F.col("label").cast("int").alias("label"),
        F.col("text_masked").alias("text"),
        F.col("has_comment"),
        F.col("is_long"),
    )
    n6 = out.count()
    report.add("06_project", n6, n6, "投影为统一 schema")
    report.rows_final = n6
    return out
