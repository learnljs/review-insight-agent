"""大样本清洗（W2）：六工位的口径不变，补三个新工位处理新维度。

沿用 W1 的规矩：前几站只记账不删行，真删行的地方必须写清原因。
大样本比小样本多三件事：

1. 星级派生情感：4–5 星 = 正面，1–2 星 = 负面，3 星 = 中性。
   3 星单独记，不参与好评率分母——「没表态」不该被算成「不满意」。
   这样大样本的好评率算法与小样本完全一致：正面 /（正面 + 负面）。
2. 年份派生：时间戳换成年份；非正数时间戳标为异常，但不丢行。
3. 去重口径修正：只对「有文字」的评论按（商品，文本）去重。
   空评论有 312 万条，是独立的评分事务，不能因为文本都空就被压成一行。
   小样本几乎没有空评论，当时没暴露这个问题；这里按口径 A 补正。

输出统一 schema（后面所有指标表都从它出）：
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
    report.add("00_ingest", n0, n0, "采集落盘，四文件拼接后的宽表原样读入")

    # 01 验评分：rating 必须是 1–5，脏行真删并记原因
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
        "评分必须是 1–5 星；0 星 / 无法解析的脏行丢弃（实测 2 条）",
    )
    n = n_after

    # 02 文本规整（不丢行）
    cur = cur.withColumn(
        "_text_norm",
        F.regexp_replace(F.trim(F.col("comment").cast(StringType())), r"\s+", " "),
    )
    report.add("02_normalize", n, n, "文本规整：去首尾空白、压缩连续空白（不丢行）")

    # 03 空值标记（口径 A：不丢）
    cur = cur.withColumn(
        "has_comment", F.when(F.length(F.col("_text_norm")) > 0, F.lit(True)).otherwise(F.lit(False))
    )
    report.add("03_mark_empty", n, n, "口径 A：空评论标记 has_comment=False，不丢弃")

    # 04 超长标记（不丢）
    cur = cur.withColumn(
        "is_long", F.when(F.length(F.col("_text_norm")) > 10000, F.lit(True)).otherwise(F.lit(False))
    )
    report.add("04_mark_long", n, n, "长度 >10000 字标记 is_long=True，不丢弃")

    # 05 脱敏（不丢行）
    cur = cur.withColumn(
        "text_masked",
        F.when(F.col("has_comment"), mask_pii_columns(F.col("_text_norm")))
        .otherwise(F.lit(None).cast(StringType())),
    )
    report.add("05_mask_pii", n, n, "邮箱/手机号/长数字串脱敏（不丢行）")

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
        "星级派生情感（4–5 正 / 1–2 负 / 3 中性）、时间戳派生年份（不丢行）",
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
    report.add("08_project", n, n, "投影为统一 schema，供指标表与证据表共用")
    report.rows_final = n
    return out
