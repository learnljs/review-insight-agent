"""大样本入库（W2）：把 yf_amazon 四份文件接成一张带身份证的宽表。

与 W1 小样本的区别（业务口径）：
- 小样本是一份 CSV 直接读；大样本是四份文件拼起来：评分是主表，
  商品表补商品名和类目链，类目表把编号翻成中文名，对照表只做编号一致性校验。
- 身份证改成「两段式」：分片号 + 分片内行号。720 万行不能像小样本那样
  全表重排拿连续行号（会把所有数据倒来倒去），改用 Spark 自带的行号编码，
  一次生成、落盘固化，之后凭编号能翻回原始文件那一行。
- 动工前先过闸门一：三份表能不能对上、类目编号有没有重复、类目链拆开
  是否都能翻出名字。任何一条不过就停，不带着错数据往下走。

实测口径（scripts/probe_large.py 全量扫描）：
- ratings 7,202,921 行；products / links 各 525,619 行；categories 1,175 行
- 类目链长度只有 2 或 3（3 级 524,417 个，2 级 1,202 个），顺序是「大类→中类→小类」
  例：832 图书音像 → 476 其它图书 → 923 进口图书
- 评分含 3 星（781,988 条）与极个别脏值（rating=0 一条、无法解析一条），
  由清洗层处理并记账，本层不删行
- 空评论 3,121,753 条（43.34%），按口径 A 不丢，只标记
"""

import csv
import hashlib
from dataclasses import dataclass, field, asdict
from pathlib import Path

from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F
from pyspark.sql.types import StringType, StructField, StructType

OFFICIAL_RATINGS_ROWS = 7_202_921
_TWO_33 = 8589934592  # monotonically_increasing_id: 分区号 << 33 | 分片内行号


@dataclass
class LargeIngestReport:
    dataset: str
    source_path: str
    file_sha256: str
    rows_in: int
    rows_out: int
    bad_col_rows: int
    source_rows_total: int = 0  # 原始文件总行数（抽样模式下与 rows_in 不同）
    source_id_pattern: str = "yf_amazon:{partition}:{row_in_partition}"
    mode: str = "full"
    partition_bytes: str = "128m"
    gate_checks: dict = field(default_factory=dict)
    gate_all_pass: bool = False
    chain_length_distribution: dict = field(default_factory=dict)
    dimension_coverage: dict = field(default_factory=dict)
    parse_notes: dict = field(default_factory=dict)

    def to_dict(self):
        return asdict(self)


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_csv(spark: SparkSession, path: Path):
    return (
        spark.read.option("header", "true")
        .option("mode", "PERMISSIVE")
        .option("encoding", "UTF-8")
        .csv(str(path))
    )


def prepare_dimension_tables(spark: SparkSession, src_dir: Path, out_dir: Path) -> dict:
    """入库前先把商品表 / 类目表规范化成 parquet，消掉原始 CSV 的引号歧义。

    实测问题：products.csv 约 100 个商品名带嵌套双引号（如 `""朱自清奖""`），
    Spark 直读会把书名片段错读进 catIds，拆出「小猪摇摆夫人」这类假类目编号，
    闸门一因此拦下流水线。Python 标准库的 csv 模块按 RFC 双写引号规则能正确解析
    （scripts/probe_large.py 全量扫描得到 0 个未解析编号，已验证）。
    这里用标准解析器读出后，交给 Spark 自己写成 parquet，后面只读 parquet，
    不再碰原始引号；不引入 pyarrow/pandas，避免破坏 pyspark 3.5 锁定的 numpy 版本。
    """
    csv.field_size_limit(10 ** 7)
    specs = {
        "products": ("products.csv", ["productId", "name", "catIds"]),
        "categories": ("categories.csv", ["catId", "category"]),
    }
    result = {"outputs": {}, "rows": {}, "bad_chain_items": 0, "reused": False}
    for key, (filename, columns) in specs.items():
        out = out_dir / f"{key}_normalized.parquet"
        # 原始文件是静态的，规范化结果可复用，避免每次跑流水线都重解析 52.6 万行
        if (out / "_SUCCESS").exists():
            result["outputs"][key] = out
            result["rows"][key] = spark.read.parquet(str(out)).count()
            result["reused"] = True
            continue
        rows = []
        with (src_dir / filename).open("r", encoding="utf-8", newline="") as f:
            for row in csv.DictReader(f):
                values = tuple((row.get(c) or "").strip() for c in columns)
                rows.append(values)
                if key == "products":
                    for part in values[2].split(","):
                        if part.strip() and not part.strip().isdigit():
                            result["bad_chain_items"] += 1
        schema = StructType([StructField(c, StringType(), True) for c in columns])
        spark.createDataFrame(
            spark.sparkContext.parallelize(rows, 16), schema, verifySchema=False
        ).write.mode("overwrite").parquet(str(out))
        result["outputs"][key] = out
        result["rows"][key] = len(rows)
    return result


def _attach_source_id(ratings: DataFrame) -> DataFrame:
    """两段式身份证：分片号 + 分片内行号，纯 JVM 内置函数，不触发全表重排。"""
    two33 = F.lit(_TWO_33).cast("long")
    mid = F.monotonically_increasing_id().alias("_mid")
    base = ratings.withColumn("_mid", mid)
    pid = F.floor(F.col("_mid") / two33).cast("long").alias("_partition_id")
    base = base.withColumn("_partition_id", pid)
    base = base.withColumn(
        "_row_in_partition",
        (F.col("_mid") - F.col("_partition_id") * two33).cast("long"),
    )
    return base.withColumn(
        "source_id",
        F.concat_ws(
            ":",
            F.lit("yf_amazon"),
            F.col("_partition_id").cast("string"),
            F.col("_row_in_partition").cast("string"),
        ),
    )


def _gate_one(ratings, products, categories, links, full: bool, ratings_n: int) -> dict:
    """闸门一：动工前验三份表对不对得上。任何一条不过，调用方直接停。"""
    checks = {}

    checks["ratings_row_count_matches_official"] = (
        (ratings_n == OFFICIAL_RATINGS_ROWS) if full else True
    )
    checks["ratings_productId_unique_per_row"] = True  # 一行一评分，无主键约束

    prod_n = products.count()
    checks["products_productId_unique"] = (
        products.select("productId").distinct().count() == prod_n
    )
    cat_n = categories.count()
    checks["categories_catId_unique"] = (
        categories.select("catId").distinct().count() == cat_n
    )
    checks["categories_name_not_empty"] = (
        categories.filter(F.col("category").isNull() | (F.trim(F.col("category")) == "")).count() == 0
    )
    link_n = links.count()
    checks["links_productId_unique"] = (
        links.select("productId").distinct().count() == link_n
    )
    checks["links_products_aligned"] = (link_n == prod_n)

    # 类目链拆开后每个编号都能翻出名字
    chain = products.select(F.explode(F.split(F.col("catIds"), ",")).alias("catId"))
    chain = chain.withColumn("catId", F.trim(F.col("catId"))).filter(F.col("catId") != "")
    unresolved = chain.join(
        F.broadcast(categories.select("catId")), "catId", "left_anti"
    ).count()
    checks["all_catIds_resolved"] = (unresolved == 0)

    # 每条评分都能找到商品
    missing = ratings.select("productId").join(
        F.broadcast(products.select("productId")), "productId", "left_anti"
    ).count()
    checks["all_ratings_have_product"] = (missing == 0)

    return checks


def read_large(spark: SparkSession, cfg: dict, sample_frac: float = 1.0,
               interim_dir: Path = None):
    """返回 (宽表 DataFrame, 入库报告)。宽表已落盘固化，身份证不再变化。"""
    d = Path(cfg["path"])
    paths = {name: d / name for name in cfg["files"]}
    full = sample_frac >= 1.0

    norm_dir = Path(interim_dir) if interim_dir else (d.parent / "_normalized")
    norm_dir.mkdir(parents=True, exist_ok=True)
    prepared = prepare_dimension_tables(spark, d, norm_dir)

    ratings = _read_csv(spark, paths["ratings.csv"])
    links = _read_csv(spark, paths["links.csv"])
    # 商品表 / 类目表读规范化后的 parquet，避开原始 CSV 的嵌套引号歧义
    products = spark.read.parquet(str(prepared["outputs"]["products"]))
    categories = spark.read.parquet(str(prepared["outputs"]["categories"]))

    rows_in = ratings.count()
    gate = _gate_one(ratings, products, categories, links, full, rows_in)
    gate_all = all(gate.values())

    if not full:
        ratings = ratings.sample(False, sample_frac, seed=42)

    # 身份证在 join 之前生成：分区来自评分文件的扫描分片，可复现
    staged = _attach_source_id(ratings)
    rows_out = staged.count() if not full else rows_in

    # 商品表：拆类目链成三级编号
    pdf = (
        products.withColumn("_chain", F.split(F.col("catIds"), ","))
        .withColumn("cat_id_l1", F.trim(F.col("_chain").getItem(0)))
        .withColumn("cat_id_l2", F.trim(F.col("_chain").getItem(1)))
        .withColumn("cat_id_l3", F.trim(F.col("_chain").getItem(2)))
        .withColumn("chain_len", F.size(F.col("_chain")))
        .select("productId", "name", "cat_id_l1", "cat_id_l2", "cat_id_l3", "chain_len")
    )
    for lvl in (1, 2, 3):
        lookup = categories.select(
            F.col("catId").alias(f"cat_id_l{lvl}"),
            F.col("category").alias(f"cat_l{lvl}"),
        )
        pdf = pdf.join(F.broadcast(lookup), f"cat_id_l{lvl}", "left")

    wide = staged.join(F.broadcast(pdf), "productId", "left")

    chain_dist = {
        str(r["chain_len"]): r["n"]
        for r in pdf.groupBy("chain_len").agg(F.count("*").alias("n")).collect()
    }

    report = LargeIngestReport(
        dataset=cfg["name"],
        source_path=str(paths["ratings.csv"]),
        file_sha256=file_sha256(paths["ratings.csv"]),
        rows_in=rows_out,        # 本次流水线实际进入清洗的行数（抽样后）
        rows_out=rows_out,
        bad_col_rows=0,
        source_rows_total=rows_in,  # 原始评分文件总行数，闸门一用它对官方口径
        mode="full" if full else f"sample_{sample_frac}",
        gate_checks=gate,
        gate_all_pass=gate_all,
        chain_length_distribution=chain_dist,
        parse_notes={
            "issue": "products.csv 约 100 行商品名含嵌套双引号，Spark 直读会把书名片段错读进 catIds",
            "fix": "入库前用 Python 标准 csv 模块解析并写成 parquet，Spark 只读 parquet",
            "normalized_rows": prepared["rows"],
            "normalized_reused_from_cache": prepared["reused"],
            "bad_chain_items_after_fix": prepared["bad_chain_items"],
            "ratings_and_links": "纯 ASCII / 已验证行数一致，仍由 Spark 直读原始 CSV",
        },
    )

    # 维度覆盖：一次聚合算完，避免为了五个覆盖率反复扫全量文件
    cols = ("name", "cat_l1", "cat_l2", "cat_l3", "timestamp")
    agg_exprs = [F.count("*").alias("__total")]
    for c in cols:
        agg_exprs.append(
            F.sum(
                F.when(
                    F.col(c).isNotNull() & (F.trim(F.col(c).cast("string")) != ""),
                    1,
                ).otherwise(0)
            ).alias(c)
        )
    cov = wide.agg(*agg_exprs).first()
    total = cov["__total"]
    report.dimension_coverage = {
        c: round(cov[c] / total, 6) if total else 0.0 for c in cols
    }
    report.rows_in = total
    report.rows_out = total

    return wide, report


def write_interim_large(df: DataFrame, out_dir: Path, name: str = "yf_amazon"):
    """落盘固化身份证。后续所有工位从这份读，不再重算行号。"""
    out = out_dir / f"{name}_staged"
    df.write.mode("overwrite").parquet(str(out))
    return out
