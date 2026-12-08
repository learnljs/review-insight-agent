"""主数据清洗与维度派生。

处理规则：
1. 评分必须为 1–5 星；非法或无法解析的评分记录剔除并记录原因。
2. 4–5 星派生为正面，1–2 星派生为负面，3 星为中性；中性不进入好评率分母。
3. 时间戳转换为年份；无效时间戳保留记录并标记异常。
4. 空评论保留评分并标记 has_comment=False，不参与文本去重。
5. 有文字评论按商品与规范化文本去重，每条删除记录均保留原因。

输出统一 schema，供后续指标表与评论证据使用：
    source_id, product_id, product_name, cat_id_l1..l3, cat_l1..l3,
    rating, label, year, text, has_comment, is_long, bad_timestamp
"""

from pyspark.sql import DataFrame
from pyspark.sql import functions as F
from pyspark.sql.types import StringType
from pyspark.sql.window import Window

from src.data_layer.clean import CleanReport, mask_pii_columns


def clean_large(df: DataFrame, cfg: dict, report: CleanReport) -> DataFrame:
    cur = df
    n0 = cur.count()
    n = n0
    report.add("00_ingest", n0, n0, "读取四文件关联后的入库宽表")

    # 01 校验评分：仅保留可解析且位于 1–5 的记录
    rv = F.col("rating").cast("int")
    cur = cur.filter(
        F.col("rating").isNotNull()
        & (F.trim(F.col("rating").cast("string")) != "")
        & rv.isNotNull()
        & (rv >= 1) & (rv <= 5)
    )
    n_after = cur.count()
    report.add(
        "01_validate_rating", n, n_after,
        "非 1–5 星或无法解析的评分记录剔除",
    )
    n = n_after

    # 02 文本规整（不丢行）
    cur = cur.withColumn(
        "_text_norm",
        F.regexp_replace(F.trim(F.col("comment").cast(StringType())), r"\s+", " "),
    )
    report.add("02_normalize", n, n, "去除首尾空白并压缩连续空白，不删除记录")

    # 03 空值标记（口径 A：不丢）
    cur = cur.withColumn(
        "has_comment", F.when(F.length(F.col("_text_norm")) > 0, F.lit(True)).otherwise(F.lit(False))
    )
    report.add("03_mark_empty", n, n, "空评论标记 has_comment=False，保留评分记录")

    # 04 超长标记（不丢）
    cur = cur.withColumn(
        "is_long", F.when(F.length(F.col("_text_norm")) > 10000, F.lit(True)).otherwise(F.lit(False))
    )
    report.add("04_mark_long", n, n, "长度 >10000 字标记 is_long=True，保留记录")

    # 05 脱敏（不丢行）
    cur = cur.withColumn(
        "text_masked",
        F.when(F.col("has_comment"), mask_pii_columns(F.col("_text_norm")))
        .otherwise(F.lit(None).cast(StringType())),
    )
    report.add("05_mask_pii", n, n, "邮箱、手机号与长数字串脱敏，不删除记录")

    # 06 维度派生：星级 -> label，时间戳 -> 年份
    label = (
        F.when((rv >= 4) & (rv <= 5), F.lit(1))
        .when((rv >= 1) & (rv <= 2), F.lit(0))
        .when(rv == 3, F.lit(2))
        .otherwise(F.lit(None).cast("int"))
    )
    ts = F.col("timestamp").cast("long")
    ts_valid = ts.isNotNull() & (ts > 0)
    cur = (
        cur.withColumn("label", label)
        .withColumn("rating_int", rv)
        .withColumn("year", F.when(ts_valid, F.substring(F.from_unixtime(ts), 1, 4).cast("int"))
                    .otherwise(F.lit(None).cast("int")))
        .withColumn("bad_timestamp", F.when(ts_valid, F.lit(False)).otherwise(F.lit(True)))
    )
    report.add(
        "06_derive_dimensions", n, n,
        "派生正面、负面、中性标签与年份，不删除记录",
    )

    # 07 去重：只对有文字的评论，按（商品，文本）保留最早一条
    cur = cur.persist()
    n_before = cur.count()  # 缓存后固定，后续不再重复扫全量
    with_text = cur.filter(F.col("has_comment"))
    no_text = cur.filter(~F.col("has_comment"))
    n_with_text = with_text.count()
    n_no_text = n_before - n_with_text

    w = Window.partitionBy("productId", "_text_norm").orderBy(F.col("_mid"))
    dedup_text = (
        with_text.withColumn("_rn", F.row_number().over(w))
        .filter(F.col("_rn") == 1)
        .drop("_rn")
    )
    n_text_after = dedup_text.count()
    cur = dedup_text.unionByName(no_text)
    n_after = n_text_after + n_no_text
    report.add(
        "07_dedup", n_before, n_after,
        "仅对有文字评论按 (商品, 文本) 去重，保留分片行号最小一条；"
        "空评论是独立评分事务，全部保留不参与去重",
    )
    n = n_after

    # 08 投影为统一 schema
    out = cur.select(
        F.col("source_id"),
        F.col("_mid"),
        F.col("productId").alias("product_id"),
        F.col("name").alias("product_name"),
        F.col("cat_id_l1"), F.col("cat_id_l2"), F.col("cat_id_l3"),
        F.col("cat_l1"), F.col("cat_l2"), F.col("cat_l3"),
        F.col("rating_int").alias("rating"),
        F.col("label"),
        F.col("year"),
        F.col("text_masked").alias("text"),
        F.col("has_comment"),
        F.col("is_long"),
        F.col("bad_timestamp"),
    )
    report.add("08_project", n, n, "转换为统一 schema，供指标表与评论证据共用")
    report.rows_final = n
    return out
