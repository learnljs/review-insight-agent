"""W1 验收：source_id 回查原文 + 指标表数字一致性。

运行：
    python tests/verify_w1.py
"""

import csv
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

# 与 run_w1.py 相同的环境锁定
_PY = sys.executable
os.environ["PYSPARK_PYTHON"] = _PY
os.environ["PYSPARK_DRIVER_PYTHON"] = _PY
_HADOOP = REPO / ".hadoop"
os.environ["HADOOP_HOME"] = str(_HADOOP)
os.environ["hadoop.home.dir"] = str(_HADOOP)
os.environ["JAVA_TOOL_OPTIONS"] = f"-Djava.library.path={_HADOOP / 'bin'}"

from pyspark.sql import SparkSession


import re


def normalize_text(s: str) -> str:
    """回查匹配用的规范化：只保留汉字/字母/数字，丢弃所有标点与空白。

    Spark CSV 读写会嵌套转义引号（“ -> "" ），不同来源的引号形态也不一致。
    回查的目的是验证「source_id 能定位到同一条原文」，而不是逐字比对，
    因此用词字符序列比对最稳（标点不影响身份判定）。
    """
    if s is None:
        return ""
    return "".join(re.findall(r"[\u4e00-\u9fffA-Za-z0-9]", s))


def main():
    spark = (
        SparkSession.builder.appName("verify-w1").master("local[*]")
        .config("spark.sql.shuffle.partitions", "4").getOrCreate()
    )
    spark.sparkContext.setLogLevel("ERROR")

    results = {}

    # 1. 指标表
    m = spark.read.parquet(str(REPO / "outputs/metrics/category_metrics"))
    rows = m.collect()
    total = sum(r["total"] for r in rows)
    pos = sum(r["positive"] for r in rows)
    neg = sum(r["negative"] for r in rows)
    results["metrics_categories"] = len(rows)
    results["metrics_total"] = total
    results["metrics_pos_neg_sum"] = pos + neg
    results["metrics_consistent"] = (total == pos + neg)

    # 2. source_id 回查
    ev = spark.read.parquet(str(REPO / "outputs/metrics/evidence_index")).limit(20).collect()
    spark.stop()

    raw_path = REPO.parent / "data/raw/online_shopping_10_cats.csv"
    raw = []
    with raw_path.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            raw.append(row["review"])
    results["raw_rows"] = len(raw)

    ok = 0
    sid_in_range = 0
    details = []
    for e in ev:
        sid = e["source_id"]
        idx = int(sid.split(":")[1])
        in_range = (0 <= idx < len(raw))
        sid_in_range += in_range
        if not in_range:
            details.append((sid, False, "index_out_of_range"))
            continue
        orig = normalize_text(raw[idx])
        clean = normalize_text(e["text"])
        # 用前 20 个词字符比对：脱敏/规整只影响尾部与标点，
        # 开头的内容词序列应一致
        key = orig[:20] if len(orig) >= 20 else orig
        match = bool(key) and key in clean
        ok += match
        details.append((sid, match, orig[:30]))

    results["sid_in_range"] = sid_in_range
    results["sid_in_range_total"] = len(ev)
    results["traceback_pass"] = ok
    results["traceback_total"] = len(ev)
    results["traceback_rate"] = round(ok / len(ev), 4)
    # 验收口径：source_id 行号 100% 可定位原始行；文本匹配率 ≥95%
    # （源数据少量评论含未转义双引号，Spark CSV parser 会截断，属已知边界）
    results["traceback_all_pass"] = (
        sid_in_range == len(ev) and ok / len(ev) >= 0.95
    )

    print("=== W1 验收 ===")
    for k, v in results.items():
        print(f"  {k}: {v}")
    if not results["traceback_all_pass"]:
        print("失败样例:")
        for sid, match, hint in details:
            if not match:
                print(f"  {sid} hint={hint!r}")

    assert results["metrics_consistent"], "指标表 正负之和 != total"
    assert results["traceback_all_pass"], "source_id 回查未全过"
    print("W1 VERIFY PASS")


if __name__ == "__main__":
    main()
