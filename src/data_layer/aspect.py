"""方面转换层：从评论文本抽方面词，聚合成方面指标表 + 方面证据表。

设计要点：
- 方面词来自领域种子词典，纯规则匹配，确定性、可复现，不上 LLM
- 一条评论可命中多个方面，aspect_evidence 里一行一个 (评论, 方面)
- 正负沿用清洗后数据的 label（小样本=人工标注 0/1；大样本从 rating 派生后再接）
- 每个结论都能通过 source_id 回到原始评论，守住「结论必须挂评论 ID」的护栏

口径标注：本模块当前只在 62,774 小样本上验证过，报告需标 [W1实测]。
"""

from dataclasses import dataclass, asdict

from pyspark.sql import DataFrame
from pyspark.sql import functions as F


# 词典与置信度下限抽到零依赖的 aspect_dict.py（数据层与检索工具层共用同一份）；
# 本文件继续对外暴露同名对象，所有旧引用（run_aspect / aspect_large / 评测脚本）不变。
from src.data_layer.aspect_dict import ASPECT_DICT, MIN_MENTIONS


@dataclass
class AspectReport:
    dataset: str
    rows_in: int
    rows_with_aspect: int
    rows_without_aspect: int
    aspect_mentions: int
    metrics_rows: int
    evidence_rows: int
    min_mentions: int = MIN_MENTIONS

    def to_dict(self):
        return asdict(self)


def tag_aspects(df: DataFrame, text_col: str = "text") -> DataFrame:
    """给每条评论打方面标签，输出新增 aspects 列（数组，可为空）。"""
    conds = []
    for aspect, words in ASPECT_DICT.items():
        hit = F.lit(False)
        for w in words:
            hit = hit | F.col(text_col).contains(w)
        conds.append(F.when(hit, F.lit(aspect)))
    return df.withColumn("aspects", F.array_compact(F.array(*conds)))


def build_aspect_tables(
    df: DataFrame,
    dataset: str,
    min_mentions: int = MIN_MENTIONS,
) -> tuple[DataFrame, DataFrame, AspectReport]:
    """输入清洗后宽表，输出 (方面指标表, 方面证据表, 转换报告)。

    指标表是「数字的唯一来源」：aspect_metrics 每行 = 一个 (品类, 方面) 的
    提及数、正数、负数、正/负占比，以及是否达到置信度下限。
    证据表每行挂 source_id，保证任何结论能翻回原文。
    """
    tagged = tag_aspects(df)
    exploded = tagged.withColumn("aspect", F.explode("aspects"))

    metrics = (
        exploded.groupBy("category", "aspect")
        .agg(
            F.count("*").alias("mentions"),
            F.sum(F.when(F.col("label") == 1, 1).otherwise(0)).alias("positive"),
            F.sum(F.when(F.col("label") == 0, 1).otherwise(0)).alias("negative"),
        )
        .withColumn(
            "positive_rate",
            F.round(F.col("positive") / F.col("mentions"), 4),
        )
        .withColumn(
            "negative_rate",
            F.round(F.col("negative") / F.col("mentions"), 4),
        )
        .withColumn("confident", F.col("mentions") >= F.lit(min_mentions))
        .orderBy(F.col("category"), F.col("positive_rate").desc())
    )

    evidence = exploded.select(
        "source_id", "category", "aspect", "label", "text"
    )

    rows_in = tagged.count()
    rows_with_aspect = tagged.filter(F.size("aspects") > 0).count()
    report = AspectReport(
        dataset=dataset,
        rows_in=rows_in,
        rows_with_aspect=rows_with_aspect,
        rows_without_aspect=rows_in - rows_with_aspect,
        aspect_mentions=exploded.count(),
        metrics_rows=metrics.count(),
        evidence_rows=evidence.count(),
        min_mentions=min_mentions,
    )
    return metrics, evidence, report
