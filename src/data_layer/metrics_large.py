"""主数据指标表：按类目、商品、年份和评论证据生成查询数据。

统计口径：
- 好评率 = 正面 /（正面 + 负面），3 星中性不进入分母。
- 每张汇总表包含 neutral，支持 total = positive + negative + neutral 校验。
- 商品排名候选要求评分数不少于 5，降低样本量过低造成的排名失真。

维度包括一级类目、三级类目、商品和年份 × 一级类目；评论证据只包含有文字记录。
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

MIN_RANK_COUNT = 5


def _base_agg(df: DataFrame, group_cols: list) -> DataFrame:
    agg = df.groupBy(*[F.col(c) for c in group_cols]).agg(
        F.count("*").alias("total"),
        F.sum(F.when(F.col("label") == 1, 1).otherwise(0)).alias("positive"),
        F.sum(F.when(F.col("label") == 0, 1).otherwise(0)).alias("negative"),
        F.sum(F.when(F.col("label") == 2, 1).otherwise(0)).alias("neutral"),
        F.sum(F.when(F.col("has_comment"), 1).otherwise(0)).alias("with_comment"),
    )
    return (
        agg.withColumn(
            "positive_rate",
            F.when(
                (F.col("positive") + F.col("negative")) > 0,
                F.round(F.col("positive") / (F.col("positive") + F.col("negative")), 4),
            ).otherwise(F.lit(None).cast("double")),
        )
        .withColumn("confident", F.col("total") >= F.lit(MIN_RANK_COUNT))
    )


# 行数统一由主流程在落盘后从 parquet 读回填写（列式 count 走元数据，几乎不耗时）。
# 若在这里 count，等于每张表把全量数据多算一遍；720 万行下代价很大。


def build_category_l1(df: DataFrame):
    m = _base_agg(df, ["cat_l1"]).orderBy(F.col("total").desc())
    return m, MetricsReport("category_l1_metrics", 0, m.columns)


def build_category_l3(df: DataFrame):
    m = _base_agg(df, ["cat_l1", "cat_l2", "cat_l3"]).orderBy(F.col("total").desc())
    return m, MetricsReport("category_l3_metrics", 0, m.columns)


def build_product(df: DataFrame):
    m = _base_agg(
        df, ["product_id", "product_name", "cat_l1", "cat_l2", "cat_l3"]
    ).orderBy(F.col("total").desc())
    return m, MetricsReport("product_metrics", 0, m.columns)


def build_year(df: DataFrame):
    valid = df.filter(~F.col("bad_timestamp"))
    m = _base_agg(valid, ["year", "cat_l1"]).orderBy(F.col("year"), F.col("cat_l1"))
    return m, MetricsReport("year_metrics", 0, m.columns)


def build_evidence_index(df: DataFrame):
    ev = df.filter(F.col("has_comment")).select(
        "source_id", "product_id", "product_name",
        "cat_l1", "cat_l2", "cat_l3",
        "rating", "label", "year", "text",
    )
    return ev, MetricsReport("evidence_index", 0, ev.columns)
