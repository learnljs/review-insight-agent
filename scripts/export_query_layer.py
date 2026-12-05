"""把 Spark 算出的指标表落成可查的 SQLite 库（数字出口）。

为什么要这一步：方案红线是「数字只从 SQL 指标表出」。Spark 的 parquet 是
批处理产物，不适合当在线查询源；这里把数字类指标表导出成 SQLite，
后面 query_metrics 工具用 Python 标准库 sqlite3 就能查，零额外依赖，
而且「指标表 = 一张 SQL 表」这件事在报告里说得清、验得了。

文本类证据表（evidence_index / aspect_evidence）仍在 parquet，
向量库与 get_evidence 的检索方式在 W3 定，不在本脚本范围。

运行：python scripts/export_query_layer.py
产出：outputs/large/query/metrics.db
"""

import os
import sqlite3
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
os.environ["PYSPARK_PYTHON"] = sys.executable
os.environ["PYSPARK_DRIVER_PYTHON"] = sys.executable
_HADOOP = REPO / ".hadoop"
os.environ["HADOOP_HOME"] = str(_HADOOP)
os.environ["hadoop.home.dir"] = str(_HADOOP)
os.environ["JAVA_TOOL_OPTIONS"] = f"-Djava.library.path={_HADOOP / 'bin'}"

from pyspark.sql import SparkSession

METRICS = REPO / "outputs" / "large" / "metrics"
QUERY = REPO / "outputs" / "large" / "query"

# 表名 -> 建索引的列（工具层高频查询条件）
TABLES = {
    "category_l1_metrics": ["cat_l1"],
    "category_l3_metrics": ["cat_l1", "cat_l3"],
    "product_metrics": ["product_id", "cat_l1"],
    "year_metrics": ["year", "cat_l1"],
    "aspect_l1_metrics": ["cat_l1", "aspect"],
    "aspect_l3_metrics": ["cat_l1", "cat_l3", "aspect"],
    "aspect_product_metrics": ["product_id", "aspect"],
    "product_rank_metrics": ["product_id", "cat_l1"],
}

# Spark simpleString() 里 LongType 叫 bigint（不是 long），漏了会让数字列落成 TEXT，
# 查询时按字符串排序（"100" < "20"），指标表就废了。
_PY_TO_SQL = {
    "int": "INTEGER", "bigint": "INTEGER", "long": "INTEGER",
    "smallint": "INTEGER", "tinyint": "INTEGER",
    "double": "REAL", "float": "REAL", "decimal": "REAL",
    "boolean": "INTEGER", "string": "TEXT",
}


def sql_type(dtype: str) -> str:
    if dtype.startswith("decimal"):
        return "REAL"
    return _PY_TO_SQL.get(dtype, "TEXT")


def main():
    QUERY.mkdir(parents=True, exist_ok=True)
    db = QUERY / "metrics.db"
    if db.exists():
        db.unlink()

    spark = (
        SparkSession.builder.master("local[*]").appName("export-query-layer")
        .config("spark.sql.shuffle.partitions", "8")
        .config("spark.driver.memory", "4g")
        .config("spark.local.dir", str(REPO / "data" / "spark_tmp"))
        .getOrCreate()
    )
    spark.sparkContext.setLogLevel("ERROR")
    con = sqlite3.connect(str(db))
    con.execute("PRAGMA journal_mode=WAL")
    summary = {}
    try:
        for name, index_cols in TABLES.items():
            src = METRICS / name
            if not src.exists():
                print(f"跳过 {name}：未产出")
                continue
            df = spark.read.parquet(str(src))
            cols = [(f.name, sql_type(f.dataType.simpleString())) for f in df.schema.fields]
            con.execute(f"DROP TABLE IF EXISTS {name}")
            con.execute(
                f"CREATE TABLE {name} ({', '.join(f'{c} {t}' for c, t in cols)})"
            )
            placeholders = ",".join("?" * len(cols))
            sql = f"INSERT INTO {name} VALUES ({placeholders})"
            rows = df.collect()  # 数字类表最大 52.6 万行，driver 可承载
            con.executemany(sql, [tuple(r) for r in rows])
            for c in index_cols:
                if c in [x[0] for x in cols]:
                    con.execute(f"CREATE INDEX idx_{name}_{c} ON {name}({c})")
            con.commit()
            summary[name] = len(rows)
            print(f"  {name}: {len(rows):,} 行")

        # 口径说明表：让工具层和报告读的是同一份定义
        con.execute("DROP TABLE IF EXISTS _metric_definitions")
        con.execute("CREATE TABLE _metric_definitions (table_name TEXT, definition TEXT)")
        con.executemany(
            "INSERT INTO _metric_definitions VALUES (?,?)",
            [
                ("category_l1_metrics", "一级类目总账；total = positive + negative + neutral"),
                ("category_l3_metrics", "三级类目总账；好评率分母排除 3 星中性"),
                ("product_metrics", "商品总账；confident 表示评分事务数 >= 5"),
                ("year_metrics", "年份 x 一级类目；排除异常时间戳"),
                ("aspect_l1_metrics", "一级类目 x 方面；confident 表示提及数 >= 5"),
                ("aspect_l3_metrics", "三级类目 x 方面"),
                ("aspect_product_metrics", "商品 x 方面；仅保留提及数达标的组合"),
                ("product_rank_metrics", "商品可信榜派生表；sample_ok 表示有文字评论 >= 30，rank_score 为 Wilson 95% 下界；原 product_metrics 原样保留供消融对照"),
                ("_positive_rate", "正面 /（正面 + 负面）；4-5 星正面、1-2 星负面、3 星中性"),
                ("_label", "1 正面 / 0 负面 / 2 中性，由星级派生，非情绪分类"),
            ],
        )
        con.commit()
    finally:
        con.close()
        spark.stop()

    # T11：库里补 Wilson 95% 区间列（与 scripts/add_wilson_columns.py 同一函数，
    # 保证「一次性迁移」与「以后重建」两条路径口径一致，见 src/data_layer/wilson.py）
    from src.data_layer.wilson import migrate
    wilson_report = migrate(db)
    for table, st in wilson_report.items():
        print(f"  [wilson] {table}: 新增列 {st['added'] or '（已存在）'}｜回填 {st['rows']:,} 行")

    print(f"\nSQLite 指标库: {db}")
    print(f"大小: {db.stat().st_size / 1024 / 1024:.1f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
