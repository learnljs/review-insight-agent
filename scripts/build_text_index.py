"""W3 文本出口：把证据表派生为可检索的评论片段库。

技术选型（2026-12-02，已实测论证）：
- 用中文分词 + SQLite FTS5 全文索引，不用向量库。
- 理由：环境无向量库/embedding 模型，406 万条做向量编码在这台机器上成本过高；
  评论是短评、查询多为「方面词+态度词」，关键词召回足够。语义召回留作后续升级。

契约遵循（方案说明.md 附录 A 第 A.2、A.4 节）：
- 入库集合唯一来源 = evidence_index，不另写 WHERE；态度过滤放检索层。
- 每条索引带 source_id 等元数据，验收随机 20 条能 join 回证据表。
- 索引行数必须等于派生子集行数，否则 G2 未过、停在 W3。

用法：
    conda activate review-insight
    python scripts/build_text_index.py --sample-frac 0.02   # 抽样验逻辑
    python scripts/build_text_index.py                       # 全量
    python scripts/build_text_index.py --verify-only         # 只验收索引

产出：
    outputs/large/query/review_index.db   FTS5 索引库（含元数据表 + 检索表）
    outputs/large/reports/text_index_report.md
"""

import argparse
import os
import re
import sqlite3
import sys
import time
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

import jieba

EVIDENCE = REPO / "outputs" / "large" / "metrics" / "evidence_index"
QUERY_DIR = REPO / "outputs" / "large" / "query"
INDEX_DB = QUERY_DIR / "review_index.db"
REPORT = REPO / "outputs" / "large" / "reports" / "text_index_report.md"
# 两阶段中间产物：Spark 并行导出 JSON 分片，本地逐片读，避免 toLocalIterator 长拉取丢结果
STAGE_DIR = REPO / "data" / "interim" / "large" / "text_index_stage"
ID_PATTERN = re.compile(r"^yf_amazon:\d+:\d+$")

# FTS5 用 unicode61 分词器， feed 已由 jieba 切成空格分隔的词。
# 元数据列用 UNINDEXED：可返回、可过滤，但不进全文索引，避免脏元数据干扰召回。
SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS reviews USING fts5(
    seg,
    source_id UNINDEXED, product_id UNINDEXED, product_name UNINDEXED,
    cat_l1 UNINDEXED, cat_l2 UNINDEXED, cat_l3 UNINDEXED,
    rating UNINDEXED, label UNINDEXED, year UNINDEXED, text UNINDEXED,
    tokenize = 'unicode61'
);
CREATE TABLE IF NOT EXISTS index_meta (
    meta_key TEXT PRIMARY KEY, meta_value TEXT
);
"""


def seg(text: str) -> str:
    """jieba 分词，空格连接；空串返回空串。"""
    if not text:
        return ""
    return " ".join(jieba.cut(text))


def build_index(spark, sample_frac: float):
    """两阶段构建：
    阶段1 Spark 并行把证据表导成 JSON 分片（一次独立写操作，不留长迭代）；
    阶段2 本地逐分片读、jieba 分词、批量写 SQLite。
    """
    t0 = time.time()
    df = spark.read.parquet(str(EVIDENCE)).select(
        "source_id", "product_id", "product_name", "cat_l1", "cat_l2", "cat_l3",
        "rating", "label", "year", "text",
    )
    if sample_frac and sample_frac < 1.0:
        df = df.sample(False, sample_frac, seed=42)
    total = df.count()
    print(f"[文本出口] 派生集合行数 = {total}", flush=True)

    # 阶段1：Spark 并行导出 JSON 分片
    if STAGE_DIR.exists():
        import shutil
        shutil.rmtree(STAGE_DIR)
    df.write.mode("overwrite").json(str(STAGE_DIR))
    parts = sorted(p for p in STAGE_DIR.glob("part-*.json"))
    print(f"[文本出口] Spark 导出 {len(parts)} 个分片 ({time.time()-t0:.0f}s)", flush=True)

    # 阶段2：本地逐片读、分词、写库
    QUERY_DIR.mkdir(parents=True, exist_ok=True)
    if INDEX_DB.exists():
        INDEX_DB.unlink()

    conn = sqlite3.connect(str(INDEX_DB))
    conn.executescript(SCHEMA)
    cols = ("source_id", "product_id", "product_name", "cat_l1", "cat_l2", "cat_l3",
            "rating", "label", "year", "text", "seg")
    placeholders = ",".join(["?"] * len(cols))
    sql = f"INSERT INTO reviews ({','.join(cols)}) VALUES ({placeholders})"

    import json
    batch = []
    written = 0
    for part in parts:
        with part.open("r", encoding="utf-8") as fh:
            for line in fh:
                r = json.loads(line)
                vals = [r.get(c) for c in cols[:-1]] + [seg(r.get("text"))]
                batch.append(tuple(vals))
                if len(batch) >= 5000:
                    conn.executemany(sql, batch)
                    written += len(batch)
                    batch = []
                    if written % 500000 == 0:
                        print(f"  已写入 {written} 行 ({time.time()-t0:.0f}s)", flush=True)
    if batch:
        conn.executemany(sql, batch)
        written += len(batch)
    conn.commit()

    meta = [
        ("source_table", "evidence_index"),
        ("derived_rows", str(total)),
        ("indexed_rows", str(written)),
        ("sample_frac", str(sample_frac)),
        ("tokenizer", "jieba + sqlite fts5 unicode61"),
        ("source_id_pattern", ID_PATTERN.pattern),
        ("build_sec", f"{time.time()-t0:.1f}"),
    ]
    conn.executemany("INSERT OR REPLACE INTO index_meta VALUES (?,?)", meta)
    conn.commit()
    conn.close()

    elapsed = time.time() - t0
    print(f"[文本出口] 写入 {written} 行耗时 {elapsed:.1f}s", flush=True)
    return total, written, elapsed


def verify(spark):
    """验收：索引行数 == 派生行数、20 条编号可回查证据表、检索冒烟。"""
    t0 = time.time()
    conn = sqlite3.connect(str(INDEX_DB))
    meta = dict(conn.execute("SELECT meta_key, meta_value FROM index_meta").fetchall())
    derived = int(meta["derived_rows"])
    indexed = conn.execute("SELECT count(*) FROM reviews").fetchone()[0]
    print(f"[验收] 派生行数={derived} 索引行数={indexed}", flush=True)

    # 编号回查：随机抽 20 条 source_id，回证据表核对文本一致
    ids = [r[0] for r in conn.execute(
        "SELECT source_id FROM reviews ORDER BY RANDOM() LIMIT 20").fetchall()]
    bad = [sid for sid in ids if not ID_PATTERN.match(sid or "")]
    id_valid = len(bad) == 0

    ev = spark.read.parquet(str(EVIDENCE))
    id_set = set(ids)
    found = {r["source_id"]: r["text"] for r in ev.where(F.col("source_id").isin(id_set))
             .select("source_id", "text").collect()}
    in_idx = dict(conn.execute(
        f"SELECT source_id, text FROM reviews WHERE source_id IN ({','.join('?'*len(ids))})", ids
    ).fetchall())
    mismatch = [sid for sid in ids if found.get(sid) != in_idx.get(sid)]
    id_check = len(found) == len(ids) and not mismatch

    # 检索冒烟：查询先分词（与 search_reviews 工具层一致），含态度过滤
    smoke = []
    for q, extra in [("速度太慢", ""), ("续航", ""), ("物流", " AND label = 0"), ("质量", "")]:
        tokens = seg(q)  # 工具层同款分词
        match_expr = " AND ".join(tokens.split())
        where = f"reviews MATCH '{match_expr}'{extra}"
        n = conn.execute(f"SELECT count(*) FROM reviews WHERE {where}").fetchone()[0]
        smoke.append((q + extra, n))
    conn.close()

    row_ok = derived == indexed
    passed = row_ok and id_valid and id_check
    print(f"[验收] 编号格式 {'PASS' if id_valid else 'FAIL'} | 回查一致 {'PASS' if id_check else 'FAIL'} ({len(found)}/20)", flush=True)
    for label, n in smoke:
        print(f"  检索[{label}] -> {n} 条", flush=True)
    print(f"[验收] {'PASS' if passed else 'FAIL'} 耗时 {time.time()-t0:.1f}s", flush=True)
    return {
        "derived": derived, "indexed": indexed, "row_ok": row_ok,
        "id_valid": id_valid, "id_check": id_check, "smoke": smoke,
        "passed": passed, "elapsed": time.time() - t0,
    }


def write_report(meta, v, sample_frac):
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# W3 文本出口 · 评论片段检索库",
        "",
        "> 全部数字读自构建与验收脚本，未经过 LLM 改写。",
        "",
        "## 选型与理由",
        "",
        "- 技术：中文分词（jieba）+ SQLite FTS5 全文索引（unicode61）。",
        "- 不用向量库：环境无 embedding 模型，406 万条向量编码在本机成本过高；短评查询以「方面词+态度词」为主，关键词召回足够。语义召回留作后续升级。",
        "- 双出口对齐：入库集合唯一来源是证据表 `evidence_index`，未另写筛选条件；态度过滤放检索层（查询时加 label），不放入库层。",
        "",
        "## 构建结果",
        "",
        f"- 派生集合：{meta.get('derived_rows')} 行（证据表全量；抽样 frac={sample_frac}）。",
        f"- 索引行数：{meta.get('indexed_rows')} 行，与派生集合{'一致' if v['row_ok'] else '不一致'}。",
        f"- 构建耗时：{meta.get('build_sec')} 秒。",
        f"- 索引库：`outputs/large/query/review_index.db`（含元数据表 + 检索表）。",
        "",
        "## 验收",
        "",
        f"- 编号格式（{ID_PATTERN.pattern}）：{'PASS' if v['id_valid'] else 'FAIL'}。",
        f"- 随机 20 条 source_id 回查证据表文本一致：{'PASS' if v['id_check'] else 'FAIL'}。",
        f"- 总判定：{'PASS' if v['passed'] else 'FAIL'}。",
        "",
        "检索冒烟：",
        "",
    ]
    for label, n in v["smoke"]:
        lines.append(f"- 查询[{label}] -> {n} 条")
    lines += ["", f"[{'W3实测' if v['passed'] else '未通过'}]", ""]
    REPORT.write_text("\n".join(lines), encoding="utf-8")
    print(f"[报告] {REPORT}", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sample-frac", type=float, default=0.0)
    ap.add_argument("--verify-only", action="store_true")
    args = ap.parse_args()

    spark = SparkSession.builder.master("local[*]").appName("build-text-index") \
        .config("spark.ui.enabled", "false") \
        .config("spark.sql.files.maxPartitionBytes", 134217728) \
        .getOrCreate()
    spark.sparkContext.setLogLevel("ERROR")

    if not args.verify_only:
        build_index(spark, args.sample_frac)
    meta = dict(sqlite3.connect(str(INDEX_DB)).execute(
        "SELECT meta_key, meta_value FROM index_meta").fetchall())
    v = verify(spark)
    write_report(meta, v, args.sample_frac)
    spark.stop()
    if not v["passed"]:
        sys.exit(2)


if __name__ == "__main__":
    main()
