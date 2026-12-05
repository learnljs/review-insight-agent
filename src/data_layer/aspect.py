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


# 领域种子词典：电商评论高频方面。纯词典匹配，不用 LLM，结果可复现。
# 词表可扩展；扩展后需重跑并记录版本，保证报告数字与代码一致。
ASPECT_DICT = {
    "价格性价比": [
        "价格", "价钱", "性价比", "便宜", "贵", "实惠", "划算", "价位",
        "省钱", "优惠", "打折", "折扣", "不值",
    ],
    "质量做工": [
        "质量", "品质", "做工", "材质", "手感", "质感", "结实", "耐用",
        "劣质", "瑕疵", "粗糙", "精致", "次品",
    ],
    "物流配送": [
        "物流", "快递", "发货", "送货", "配送", "到货", "包邮", "运输", "签收",
    ],
    "服务售后": [
        "服务", "客服", "售后", "态度", "回复", "退换", "换货", "退款",
        "投诉", "解决",
    ],
    "外观包装": [
        "外观", "颜色", "款式", "设计", "包装", "漂亮", "好看", "时尚",
        "难看", "色差",
    ],
    "功能性能": [
        "功能", "性能", "效果", "续航", "电池", "容量", "功率", "效率",
        "噪音", "灵敏度", "清晰",
    ],
    "尺寸规格": [
        "尺寸", "大小", "重量", "厚度", "长度", "宽度", "体积", "偏小",
        "偏大", "合适",
    ],
    "使用体验": [
        "好用", "易用", "方便", "操作", "舒适", "顺手", "体验", "简单",
        "实用", "难用", "麻烦",
    ],
}

# 置信度下限：方面提及数低于此值不进口碑排名，避免两三条评论就登顶。
MIN_MENTIONS = 5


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
