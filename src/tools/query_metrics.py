"""工具 1：query_metrics —— 从 SQLite 指标库查数字。

护栏（方案说明.md 附录 A 第 A.5 节）：
- 表名、维度、排序字段全部白名单；非法值拒答，不拼 SQL。
- 所有参数用 ? 占位，杜绝字符串拼接进 SQL。
- 三级类目名不全局唯一，必须带一级类目。
- T19：`contains`（列包含某段文字）用 instr(列, ?) > 0，值走占位符；
  `min_total`（评分条数下限）只用于差评榜，挡掉「1 条评分、差评率 1.0」的刷榜商品。
- 返回数值原样 + 口径说明，不改写数字。
"""

import re
import sqlite3
from pathlib import Path

METRICS_DB = Path(__file__).resolve().parents[2] / "outputs" / "large" / "query" / "metrics.db"

# 指标表白名单（七张 W2 原始 + 派生表 + 顾客画像表）
ALLOWED_TABLES = {
    "category_l1_metrics", "category_l3_metrics", "product_metrics", "year_metrics",
    "aspect_l1_metrics", "aspect_l3_metrics", "aspect_product_metrics",
    "product_rank_metrics",
    # 顾客画像（userId 为公开数据集匿名编号）
    "user_frequency_metrics", "user_loyalty_metrics", "user_profile_metrics",
    "user_category_metrics", "rating_distribution",
}
ALLOWED_DIMENSIONS = {
    "cat_l1", "cat_l2", "cat_l3", "product_id", "year", "aspect", "userId", "metric", "rating",
}
ALLOWED_ORDER = {
    "total", "positive", "negative", "neutral", "with_comment",
    "positive_rate", "negative_rate", "mentions",
    # T11：Wilson 95% 区间列，只存在于 category_l1_metrics / aspect_l1_metrics /
    # product_rank_metrics；其他表没有这两列，会由下面的「列必须在表中」检查挡住
    "wilson_lower", "wilson_upper",
}
# 派生表另允许的排序键
RANK_ORDER = {"rank_score", "net_sentiment", "reviews", "avg_rating",
              "neg_rate", "n_cats", "top_cat_n", "value", "users", "user_pct", "review_pct",
              "n", "rating"}
# 允许使用 RANK_ORDER 额外排序键的表
DERIVED_TABLES = {
    "product_rank_metrics", "user_frequency_metrics", "user_loyalty_metrics",
    "user_profile_metrics", "user_category_metrics", "rating_distribution",
}

MAX_MIN_TOTAL = 1_000_000

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class QueryMetricsError(ValueError):
    """参数校验失败，工具层直接返回错误，不塞给 LLM。"""


def _check_ident(name: str) -> None:
    if not _IDENT.match(name or ""):
        raise QueryMetricsError(f"非法标识符: {name!r}")


def query_metrics(
    table: str,
    dimension: str | None = None,
    value: str | int | None = None,
    order_by: str | None = None,
    desc: bool = True,
    limit: int = 20,
    extra_filters: dict | None = None,
    min_total: int | None = None,
    contains: dict | None = None,
) -> dict:
    """查指标表。

    Args:
        table: 白名单表名
        dimension: 过滤维度（可选）
        value: 维度值（dimension 给定时必填）
        order_by: 排序数值列（可选）
        desc: 是否降序
        limit: 1-100
        extra_filters: 附加等值过滤，如 {"cat_l1": "图书音像", "aspect": "物流配送"}。
                       键必须合法标识符；值由 sqlite 占位符绑定，不拼进 SQL。
        min_total: 可选，只要 total >= min_total 的行（差评榜样本门槛，避免
                   「1 条评分 1 条差评」的商品以 1.0 刷榜）。1-1,000,000 的整数；
                   表没有 total 列则拒。**只用于差评榜**，口碑榜不加（见 T19）。
        contains: 可选，「某列包含某段文字」过滤，如 {"product_name": "吹风"}。
                  键必须是表里的合法列；值必须是非空字符串（最多 100 字）。
                  用 instr(列, ?) > 0 实现，不走 LIKE，所以 % 和 _ 按字面匹配；
                  值由占位符绑定，不拼进 SQL。
    """
    if table not in ALLOWED_TABLES:
        raise QueryMetricsError(f"表 {table!r} 不在白名单")
    if not isinstance(limit, int) or isinstance(limit, bool) or not (1 <= limit <= 100):
        raise QueryMetricsError("limit 必须是 1-100 的整数")
    if dimension and dimension not in ALLOWED_DIMENSIONS:
        raise QueryMetricsError(f"维度 {dimension!r} 不在白名单")
    if min_total is not None and (
            not isinstance(min_total, int) or isinstance(min_total, bool)
            or not (1 <= min_total <= MAX_MIN_TOTAL)):
        raise QueryMetricsError(f"min_total 必须是 1-{MAX_MIN_TOTAL} 的整数")
    if contains is not None:
        if not isinstance(contains, dict):
            raise QueryMetricsError("contains 必须是 {列名: 文字} 字典")
        for k, v in contains.items():
            _check_ident(k)
            if not isinstance(v, str) or not v.strip() or len(v) > 100:
                raise QueryMetricsError(
                    f"contains[{k!r}] 的值必须是非空字符串（最多 100 字）")

    conn = sqlite3.connect(str(METRICS_DB))
    try:
        # 用 PRAGMA 取真实列，防止对不存在的表/列拼 SQL
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if not cols:
            raise QueryMetricsError(f"表 {table!r} 不存在")

        where, params = [], []
        if dimension:
            if dimension not in cols:
                raise QueryMetricsError(f"维度 {dimension!r} 不在表 {table} 中")
            if value is None:
                raise QueryMetricsError("给了 dimension 必须给 value")
            where.append(f"{dimension} = ?")
            params.append(value)

        for k, v in (extra_filters or {}).items():
            _check_ident(k)
            if k not in cols:
                raise QueryMetricsError(f"过滤字段 {k!r} 不在表 {table} 中")
            where.append(f"{k} = ?")
            params.append(v)

        # 「包含文字」过滤：instr(列, ?) > 0。不用 LIKE，% / _ 按字面匹配
        for k, v in (contains or {}).items():
            if k not in cols:
                raise QueryMetricsError(f"contains 字段 {k!r} 不在表 {table} 中")
            where.append(f"instr({k}, ?) > 0")
            params.append(v)

        # 样本门槛：只保留 total 达标的行。用占位符，不拼数值进 SQL
        if min_total is not None:
            if "total" not in cols:
                raise QueryMetricsError(f"表 {table} 没有 total 列，不支持 min_total")
            where.append("total >= ?")
            params.append(min_total)

        # 三级类目必须带一级：按契约，只给 cat_l3 的请求直接拒
        filters = (set((extra_filters or {}).keys()) | set((contains or {}).keys())
                   | ({dimension} if dimension else set()))
        if "cat_l3" in filters and "cat_l1" not in filters:
            raise QueryMetricsError("三级类目名不全局唯一，查询 cat_l3 必须同时带 cat_l1")

        sql = f"SELECT * FROM {table}"
        if where:
            sql += " WHERE " + " AND ".join(where)
        if order_by:
            allowed = ALLOWED_ORDER | (RANK_ORDER if table in DERIVED_TABLES else set())
            if order_by not in allowed:
                raise QueryMetricsError(f"排序字段 {order_by!r} 不在白名单")
            if order_by not in cols:
                raise QueryMetricsError(f"排序字段 {order_by!r} 不在表 {table} 中")
            sql += f" ORDER BY {order_by} {'DESC' if desc else 'ASC'}"
        sql += " LIMIT ?"
        params.append(limit)

        rows = conn.execute(sql, params).fetchall()
        names = [d[0] for d in conn.execute(f"SELECT * FROM {table} LIMIT 0").description]
        result = [dict(zip(names, r)) for r in rows]

        # 口径说明从 _metric_definitions 读，不手写在提示词里
        # 表结构为 (table_name, definition)：每张指标表一条口径定义
        defs = dict(conn.execute(
            "SELECT table_name, definition FROM _metric_definitions").fetchall())

        # 维度值不存在时明确返回，不让 LLM 自己圆
        if dimension and not result:
            exists = conn.execute(
                f"SELECT 1 FROM {table} WHERE {dimension} = ? LIMIT 1", [value]).fetchone()
            if not exists:
                raise QueryMetricsError(f"维度值 {dimension}={value!r} 在表 {table} 中不存在")

        return {
            "ok": True, "table": table, "row_count": len(result), "rows": result,
            "definitions": defs, "order_by": order_by, "limit": limit,
            "min_total": min_total, "contains": contains,
        }
    finally:
        conn.close()
