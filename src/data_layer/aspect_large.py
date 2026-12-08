"""主数据方面识别与指标汇总。

- 使用确定性规则词典识别评论涉及的方面，不调用语言模型。
- 好评率与差评率的分母为正面 + 负面，3 星中性单独计数。
- 输出一级类目、三级类目、商品三个维度的方面指标及评论证据。
- 商品 × 方面只保留达到提及门槛的组合，样本量不足的组合不参与排名。
"""

import re
from dataclasses import dataclass, asdict

from pyspark.sql import DataFrame
from pyspark.sql import functions as F

from src.data_layer.aspect_dict import ASPECT_DICT, MIN_MENTIONS

# 每个方面使用一条正则，8 次匹配替代逐词 contains；词表统一来自 aspect_dict。
# re.escape 将词典词按字面值处理，避免正则元字符改变匹配范围。
_ASPECT_PATTERNS = {
    aspect: "|".join(re.escape(w) for w in words)
    for aspect, words in ASPECT_DICT.items()
}


def tag_aspects_fast(df: DataFrame, text_col: str = "text") -> DataFrame:
    """为每条评论生成方面标签数组；同一评论可命中多个方面。"""
    conds = [
        F.when(F.col(text_col).rlike(pattern), F.lit(aspect))
        for aspect, pattern in _ASPECT_PATTERNS.items()
    ]
    return df.withColumn("aspects", F.array_compact(F.array(*conds)))


@dataclass
class LargeAspectReport:
    dataset: str
    rows_in: int
    rows_with_aspect: int
    rows_without_aspect: int
    aspect_mentions: int
    l1_metrics_rows: int
    l3_metrics_rows: int
    product_metrics_rows: int
    evidence_rows: int
    min_mentions: int = MIN_MENTIONS

    def to_dict(self):
        return asdict(self)


def _aspect_agg(exploded: DataFrame, group_cols: list, min_mentions: int) -> DataFrame:
    m = exploded.groupBy(*[F.col(c) for c in group_cols]).agg(
        F.count("*").alias("mentions"),
        F.sum(F.when(F.col("label") == 1, 1).otherwise(0)).alias("positive"),
        F.sum(F.when(F.col("label") == 0, 1).otherwise(0)).alias("negative"),
        F.sum(F.when(F.col("label") == 2, 1).otherwise(0)).alias("neutral"),
    )
    m = (
        m.withColumn(
            "positive_rate",
            F.when(
                (F.col("positive") + F.col("negative")) > 0,
                F.round(F.col("positive") / (F.col("positive") + F.col("negative")), 4),
            ).otherwise(F.lit(None).cast("double")),
        )
        .withColumn(
            "negative_rate",
            F.when(
                (F.col("positive") + F.col("negative")) > 0,
                F.round(F.col("negative") / (F.col("positive") + F.col("negative")), 4),
            ).otherwise(F.lit(None).cast("double")),
        )
        .withColumn("confident", F.col("mentions") >= F.lit(min_mentions))
    )
    return m


def build_aspect_tables_large(
    df: DataFrame,
    dataset: str,
    min_mentions: int = MIN_MENTIONS,
):
    """输入清洗后宽表（只对有文字的行做匹配），输出四张表 + 转换报告。

    中间表全部缓存：720 万行下每多一次计数就等于多扫一遍全量，
    这里让每张表只算一次，计数与落盘共用缓存。
    """
    with_text = df.filter(F.col("has_comment"))
    tagged = tag_aspects_fast(with_text, "text").persist()
    rows_in = tagged.count()
    rows_with_aspect = tagged.filter(F.size("aspects") > 0).count()

    exploded = tagged.filter(F.size("aspects") > 0).withColumn(
        "aspect", F.explode("aspects")
    ).persist()
    aspect_mentions = exploded.count()

    l1 = _aspect_agg(exploded, ["cat_l1", "aspect"], min_mentions).orderBy(
        F.col("cat_l1"), F.col("positive_rate").desc()
    ).persist()
    l3 = _aspect_agg(
        exploded, ["cat_l1", "cat_l2", "cat_l3", "aspect"], min_mentions
    ).orderBy(
        F.col("cat_l1"), F.col("cat_l2"), F.col("cat_l3"), F.col("positive_rate").desc()
    ).persist()
    prod = (
        _aspect_agg(
            exploded,
            ["product_id", "product_name", "cat_l1", "aspect"],
            min_mentions,
        )
        .filter(F.col("mentions") >= F.lit(min_mentions))
        .orderBy(F.col("cat_l1"), F.col("product_id"), F.col("aspect"))
        .persist()
    )

    evidence = exploded.select(
        "source_id", "product_id", "cat_l1", "cat_l3", "aspect",
        "label", "rating", "year", "text",
    )

    report = LargeAspectReport(
        dataset=dataset,
        rows_in=rows_in,
        rows_with_aspect=rows_with_aspect,
        rows_without_aspect=rows_in - rows_with_aspect,
        aspect_mentions=aspect_mentions,
        l1_metrics_rows=l1.count(),
        l3_metrics_rows=l3.count(),
        product_metrics_rows=prod.count(),
        evidence_rows=aspect_mentions,  # 一行一个方面命中，与证据表一一对应
        min_mentions=min_mentions,
    )
    return l1, l3, prod, evidence, report
