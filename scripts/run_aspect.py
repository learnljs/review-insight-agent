"""W2 前半段：清洗后宽表 -> 方面转换 -> 方面指标表 + 方面证据表 -> 直觉结论。

只做数据层，不碰 Agent / 工具 / 界面。
输入：data/processed/{dataset}_cleaned（run_w1.py 已产出）
输出：
    outputs/metrics/aspect_metrics      方面指标表（数字唯一来源）
    outputs/metrics/aspect_evidence     方面证据表（挂 source_id）
    outputs/reports/aspect_report.json  转换报告
    outputs/reports/aspect_conclusion.md 从指标表读出的直觉结论（无 LLM）

用法：
    conda activate review-insight
    python scripts/run_aspect.py --dataset small
"""

import argparse
import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

_PY = sys.executable
os.environ["PYSPARK_PYTHON"] = _PY
os.environ["PYSPARK_DRIVER_PYTHON"] = _PY

_HADOOP = REPO / ".hadoop"
if (_HADOOP / "bin" / "winutils.exe").exists():
    os.environ["HADOOP_HOME"] = str(_HADOOP)
    os.environ["hadoop.home.dir"] = str(_HADOOP)
    _NLP = f"-Djava.library.path={_HADOOP / 'bin'}"
    _JTO = os.environ.get("JAVA_TOOL_OPTIONS", "")
    if _NLP not in _JTO:
        os.environ["JAVA_TOOL_OPTIONS"] = (_JTO + " " + _NLP).strip()

from pyspark.sql import SparkSession
from pyspark.sql import functions as F

from config.config import get_dataset, PathConfig
from src.data_layer.aspect import build_aspect_tables, ASPECT_DICT, MIN_MENTIONS


def write_conclusion(metrics, out_path: Path, min_mentions: int):
    """从指标表读结论，纯 SQL 结果，不经过 LLM。按品类列口碑最好/最差的方面。"""
    reliable = metrics.filter(F.col("confident"))
    rows = reliable.collect()
    by_cat = {}
    for r in rows:
        by_cat.setdefault(r["category"], []).append(r)

    lines = [
        "# 方面口碑结论",
        "",
        f"> [W1实测] 数据来自 aspect_metrics 指标表，仅含提及数 ≥ {min_mentions} 的方面；"
        "数字未经过 LLM 改写。",
        "",
        f"## 用到的方面词典（{len(ASPECT_DICT)} 类）",
        "",
    ]
    for aspect, words in ASPECT_DICT.items():
        lines.append(f"- **{aspect}**：{'、'.join(words)}")
    lines += ["", "## 各品类口碑最好 / 最差的方面", ""]

    for cat in sorted(by_cat):
        items = sorted(by_cat[cat], key=lambda x: (-x["positive_rate"], -x["mentions"]))
        best = items[0]
        worst = items[-1]
        lines.append(f"### {cat}")
        lines.append("")
        lines.append(
            f"- 口碑最好：**{best['aspect']}** 好评率 {best['positive_rate']:.0%}"
            f"（{best['positive']}/{best['mentions']} 条提及）"
        )
        lines.append(
            f"- 口碑最差：**{worst['aspect']}** 好评率 {worst['positive_rate']:.0%}"
            f"（{worst['negative']}/{worst['mentions']} 条负评）"
        )
        lines.append("")

    out_path.write_text("\n".join(lines), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", choices=["small"], default="small")
    ap.add_argument("--min-mentions", type=int, default=MIN_MENTIONS)
    args = ap.parse_args()

    cfg = get_dataset(args.dataset)
    cleaned_path = PathConfig.PROCESSED / f"{cfg['name']}_cleaned"
    assert cleaned_path.exists(), f"先跑 run_w1.py 产出清洗宽表：{cleaned_path}"

    PathConfig.ensure_dirs()
    spark = (
        SparkSession.builder
        .appName(f"review-aspect-{args.dataset}")
        .master("local[*]")
        .config("spark.sql.shuffle.partitions", "8")
        .config("spark.driver.memory", "2g")
        .config("spark.driver.extraLibraryPath", str(_HADOOP / "bin"))
        .config("spark.executor.extraLibraryPath", str(_HADOOP / "bin"))
        .getOrCreate()
    )
    spark.sparkContext.setLogLevel("ERROR")

    try:
        print("[1/3] 读清洗后宽表 ...")
        df = spark.read.parquet(str(cleaned_path))
        print(f"      rows={df.count()}")

        print("[2/3] 抽方面词 + 聚合指标表 ...")
        metrics, evidence, report = build_aspect_tables(
            df, cfg["name"], min_mentions=args.min_mentions
        )
        metrics.write.mode("overwrite").parquet(
            str(PathConfig.METRICS / "aspect_metrics")
        )
        evidence.write.mode("overwrite").parquet(
            str(PathConfig.METRICS / "aspect_evidence")
        )
        print(f"      aspect_metrics={report.metrics_rows} "
              f"aspect_evidence={report.evidence_rows}")

        print("[3/3] 写转换报告 + 直觉结论 ...")
        (PathConfig.REPORTS / "aspect_report.json").write_text(
            json.dumps(report.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        write_conclusion(metrics, PathConfig.REPORTS / "aspect_conclusion.md", args.min_mentions)

        print("\nASPECT DONE")
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    finally:
        spark.stop()


if __name__ == "__main__":
    main()
