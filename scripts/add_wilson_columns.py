"""T11：一次性给指标库补 Wilson 95% 区间列（不重跑 Spark）。

为什么要单独写一次性迁移，而不是重跑 `export_query_layer.py`：
重跑要读 740MB parquet、起 Spark、重建 260MB 库，二十分钟起步；而这次只是加两列、
按已有的 positive/negative 算一遍，5 秒能完成。以后重建库时，
`export_query_layer.py` 会在写完后调同一个函数补齐，所以两条路径口径一致。

口径：见 `src/data_layer/wilson.py` 文档串（p = positive/(positive+negative)，z=1.96，n=0 置 NULL）。

用法：
    python scripts/add_wilson_columns.py --dry-run   # 只报「会加哪些列」
    python scripts/add_wilson_columns.py             # 真加列并回填
    python scripts/add_wilson_columns.py --verify    # 只做对账（随机抽行，独立算法复核）
"""

import argparse
import math
import random
import sqlite3
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from src.data_layer.wilson import DECIMALS, TARGETS, migrate

DB = REPO / "outputs" / "large" / "query" / "metrics.db"
Z = 1.96


def independent_ci(pos, neg, z=Z):
    """独立复核用：解 Wilson 的二次方程，与 wilson_bounds 的代数路线不同。

    Wilson 区间等价于解方程  n(p̂ − p)² = z²·p(1 − p)：
        (n + z²)p² − (2n·p̂ + z²)p + n·p̂² = 0
    """
    n = pos + neg
    if n <= 0:
        return (None, None)
    p_hat = pos / n
    a = n + z * z
    b = 2 * n * p_hat + z * z
    c = n * p_hat * p_hat
    disc = b * b - 4 * a * c
    if disc < 0:                      # 浮点噪声兜底，理论不出现
        return (None, None)
    root = math.sqrt(disc)
    return (max(0.0, (b - root) / (2 * a)), min(1.0, (b + root) / (2 * a)))


def verify(sample_per_table=3, tol=1e-6, seed=20261205):
    """随机抽行，把库里存的区间与独立算法比对。返回 (通过?, 明细行, 最大误差)。"""
    rnd = random.Random(seed)         # 固定种子：报告里的抽样可复现
    conn = sqlite3.connect(f"{DB.as_uri()}?mode=ro", uri=True)
    rows, max_err, bad = [], 0.0, 0
    try:
        for table in TARGETS:
            ids = [r[0] for r in conn.execute(f"SELECT rowid FROM {table}")]
            for rowid in rnd.sample(ids, min(sample_per_table, len(ids))):
                pos, neg, lo, hi = conn.execute(
                    f"SELECT positive, negative, wilson_lower, wilson_upper "
                    f"FROM {table} WHERE rowid = ?", (rowid,)).fetchone()
                exp_lo, exp_hi = independent_ci(pos or 0, neg or 0)
                if exp_lo is None:
                    ok = lo is None and hi is None
                    err = 0.0
                else:
                    err = max(abs(lo - exp_lo), abs(hi - exp_hi)) if lo is not None else 1.0
                    ok = err <= tol
                if not ok:
                    bad += 1
                max_err = max(max_err, err)
                rows.append({"table": table, "rowid": rowid, "positive": pos, "negative": neg,
                             "stored": [lo, hi],
                             "expected": [None if exp_lo is None else round(exp_lo, DECIMALS),
                                          None if exp_hi is None else round(exp_hi, DECIMALS)],
                             "max_err": round(err, 9), "ok": ok})
    finally:
        conn.close()
    return bad == 0, rows, max_err


def main(argv=None):
    ap = argparse.ArgumentParser(description="给指标库补 Wilson 区间列")
    ap.add_argument("--dry-run", action="store_true", help="只报告会加哪些列，不写库")
    ap.add_argument("--verify", action="store_true", help="只做对账，不改库")
    ap.add_argument("--db", default=str(DB), help="指标库路径（默认 outputs/large/query/metrics.db）")
    args = ap.parse_args(argv)
    db = Path(args.db)

    if not db.exists():
        raise SystemExit(f"指标库不存在：{db}")

    if args.verify:
        ok, rows, max_err = verify()
        for r in rows:
            print(f"{r['table']} rowid={r['rowid']} pos={r['positive']} neg={r['negative']} "
                  f"库内={r['stored']} 独立算={r['expected']} err={r['max_err']:.2e} "
                  f"{'OK' if r['ok'] else 'FAIL'}")
        print(f"\n最大误差 {max_err:.2e}（阈值 1e-6）｜总体 {'通过' if ok else '未通过'}")
        return 0 if ok else 1

    t0 = time.time()
    report = migrate(db, dry_run=args.dry_run)
    print(f"指标库：{db}")
    for table, st in report.items():
        if args.dry_run:
            print(f"  {table}: 将新增列 {st['added'] or '（已存在，跳过 ALTER）'}")
        else:
            print(f"  {table}: 新增列 {st['added'] or '（已存在）'}｜回填 {st['rows']:,} 行｜"
                  f"n=0 置空 {st['null_rows']} 行｜原 lower 与本次算的最大差 "
                  f"{st['max_lower_diff']:.2e}")
    print(f"耗时 {time.time() - t0:.1f} 秒" + ("（dry-run，未写库）" if args.dry_run else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
