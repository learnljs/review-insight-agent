"""指标表层：把清洗后数据聚合成可查询的指标表。

指标表是"数字的唯一来源"——Agent 的 query_metrics 工具只读这里，
不直接扫原始评论，保证数字一致性与可复现。

小样本指标表（category_metrics）：
    category, total, positive, negative, avg_label, with_comment
"""

from dataclasses import dataclass, asdict

from pyspark.sql import DataFrame
from pyspark.sql import functions as F


@dataclass
class MetricsReport:
    table_name: str
    rows: int
    columns: list

    def to_dict(self):
        return asdict(self)


def build_category_metrics(df: DataFrame) -> tuple[DataFrame, MetricsReport]:
    """按品类聚合。label=1 正 / 0 负（小样本口径）。"""
    m = df.groupBy("category").agg(
        F.count("*").alias("total"),
        F.sum(F.when(F.col("label") == 1, 1).otherwise(0)).alias("positive"),
        F.sum(F.when(F.col("label") == 0, 1).otherwise(0)).alias("negative"),
        F.avg("label").alias("avg_label"),
        F.sum(F.when(F.col("has_comment"), 1).otherwise(0)).alias("with_comment"),
    ).orderBy(F.col("total").desc())

    report = MetricsReport("category_metrics", m.count(), m.columns)
    return m, report


def build_evidence_index(df: DataFrame) -> tuple[DataFrame, MetricsReport]:
    """证据索引：供向量库片段回查与 get_evidence 工具使用。
    只含有评论的行（口径 A：空评论不进向量库，但仍在指标表里）。
    """
    ev = df.filter(F.col("has_comment")).select(
        "source_id", "category", "label", "text"
    )
    report = MetricsReport("evidence_index", ev.count(), ev.columns)
    return ev, report
