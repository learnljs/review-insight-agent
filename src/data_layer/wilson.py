"""Wilson 95% 置信区间的统一计算与数据库迁移。

同一函数用于 category_l1_metrics、aspect_l1_metrics 和 product_rank_metrics，
页面、问答与报告直接读取数据库中的区间字段。

计算口径：
    p = positive / (positive + negative)
    n = positive + negative
    z = 1.96
    lower = (p + z²/2n − z·√(p(1−p)/n + z²/4n²)) / (1 + z²/n)
    upper = (p + z²/2n + z·√(p(1−p)/n + z²/4n²)) / (1 + z²/n)
    n = 0 时下界与上界均为 NULL。

数据库存储好评率区间。页面展示差评率区间时执行端点镜像：
差评率区间 = [1 − upper, 1 − lower]，不在前端重新估计区间。
"""

import math
import sqlite3

Z = 1.96
DECIMALS = 6          # 与 Spark 的 F.round(..., 6) 对齐
# 表名 -> 需要补齐的列
TARGETS = {
    "category_l1_metrics": ("wilson_lower", "wilson_upper"),
    "aspect_l1_metrics": ("wilson_lower", "wilson_upper"),
    "product_rank_metrics": ("wilson_upper",),     # lower 是原有列，保留
}


def wilson_bounds(positive, negative, z=Z):
    """好评率的 Wilson 95% 区间，返回 (lower, upper)；n=0 返回 (None, None)。"""
    pos = 0 if positive is None else positive
    neg = 0 if negative is None else negative
    n = pos + neg
    if n <= 0:
        return (None, None)
    p = pos / n
    z2 = z * z
    denom = 1 + z2 / n
    center = (p + z2 / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / denom
    return (max(0.0, center - half), min(1.0, center + half))


# 口径说明：写进 _metric_definitions，让工具层、页面、报告读同一份文字
DEFINITION_PATCH = {
    "category_l1_metrics":
        "一级类目汇总；total = positive + negative + neutral；"
        "wilson_lower/upper 为**好评率**的 95% Wilson 区间"
        "（p = positive/(positive+negative)，z=1.96，n=0 置 NULL；差评率区间 = 1 − upper 至 1 − lower）",
    "aspect_l1_metrics":
        "一级类目 x 方面；confident 表示提及数 >= 5；"
        "wilson_lower/upper 同 category_l1_metrics 口径（好评率 95% Wilson 区间）",
    "product_rank_metrics":
        "商品口碑榜派生表；sample_ok 表示有文字评论 >= 30，rank_score = Wilson 95% 下界；"
        "wilson_lower 为区间的下界、wilson_upper 为同一区间的上界；"
        "原 product_metrics 原样保留供消融对照",
}


def update_definitions(conn):
    """把区间口径写进 _metric_definitions（幂等：有则改、无则插）。"""
    n = 0
    for table, text in DEFINITION_PATCH.items():
        cur = conn.execute(
            "UPDATE _metric_definitions SET definition = ? WHERE table_name = ?", (text, table))
        if cur.rowcount == 0:
            conn.execute("INSERT INTO _metric_definitions VALUES (?,?)", (table, text))
        n += 1
    return n


def ensure_columns(conn, table, columns=("wilson_lower", "wilson_upper")):
    """缺列就 ALTER，已有则跳过（幂等）。返回实际新增的列名列表。"""
    have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    if not have:
        raise RuntimeError(f"表 {table} 不存在")
    added = []
    for col in columns:
        if col not in have:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} REAL")
            added.append(col)
    return added


def fill_table(conn, table, overwrite=("wilson_lower", "wilson_upper"),
               z=Z, decimals=DECIMALS):
    """按 positive/negative 重算区间并写回。

    overwrite 指定这次真正写哪些列；`product_rank_metrics` 只写 upper，
    lower 保持 Spark 口径原值（同时把「原 lower 与本次算的差」报出来对账）。
    """
    cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    has_old_lower = "wilson_lower" in cols
    select = "SELECT rowid, positive, negative" + (", wilson_lower" if has_old_lower else "")
    rows = conn.execute(select + f" FROM {table}").fetchall()

    updates, null_rows, max_diff = [], 0, 0.0
    for rec in rows:
        rowid, pos, neg = rec[0], rec[1], rec[2]
        lo, hi = wilson_bounds(pos, neg, z=z)
        if lo is None:
            null_rows += 1
            lower = upper = None
        else:
            lower, upper = round(lo, decimals), round(hi, decimals)
            if has_old_lower and len(rec) > 3 and rec[3] is not None:
                max_diff = max(max_diff, abs(rec[3] - lower))
        vals = {"wilson_lower": lower, "wilson_upper": upper}
        updates.append(tuple(vals[c] for c in overwrite) + (rowid,))

    conn.executemany(
        f"UPDATE {table} SET {', '.join(f'{c} = ?' for c in overwrite)} WHERE rowid = ?",
        updates)
    return {"rows": len(rows), "null_rows": null_rows,
            "max_lower_diff": round(max_diff, 9)}


def migrate(db_path, z=Z, dry_run=False):
    """对三张表补齐区间列并回填。返回逐表统计。"""
    conn = sqlite3.connect(str(db_path))
    try:
        report = {}
        for table, columns in TARGETS.items():
            have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
            if dry_run:
                # dry-run 不执行任何 ALTER：sqlite3 对 DDL 也可能自动提交，
                # 「演练」绝不能改库，所以这里只读 schema、只报缺哪几列。
                report[table] = {"added": [c for c in columns if c not in have], "filled": 0}
                continue
            added = ensure_columns(conn, table, columns)
            overwrite = (("wilson_upper",) if table == "product_rank_metrics"
                         else ("wilson_lower", "wilson_upper"))
            stats = fill_table(conn, table, overwrite=overwrite)
            stats["added"] = added
            report[table] = stats
        if not dry_run:
            update_definitions(conn)
            conn.commit()
        return report
    finally:
        conn.close()
