"""T16：表感知的回答渲染器（纯函数，无 I/O）。

为什么要抽出来（`项目提升计划.md` T16，已核实）：
改造前 `run_agent._format_rows_metric` 的身份判断是
    name = cat_l1 or product_name or aspect or year or ...
`cat_l1` 永远优先，于是方面行只印类目、商品行只印类目、画像行全是问号。
50 题评测里 `aspect_* / product_* / profile_*` 十多条事实失败都出在这里。

三条口径（红线，与 `方案说明.md` 一致）：
1. 数字**原样**：不加千分位、不改小数位、不换算成百分数。
   `0.8711` 写成 `87.11%` 会被数字一致性检查判成孤立数字，也会让 facts 字符串匹配失配。
2. 只加标签，不造数：表里没有的列（如品类表的 `negative_rate`）就不印，不用别的列去算。
3. 身份来自哪一列由「表」决定，不靠 `or` 链猜。

整数形态的浮点（`1.0` / `5.0` / `1424595.0`）印成 `1` / `5` / `1424595`：
这是 SQLite 存储形态，不是指标口径；评测 facts 里写的也是 `1424595`。
"""

import re

# 商品名最长印 48 字，再长就把方面、数字挤出屏幕；编号完整印，不影响回查
MAX_PRODUCT_NAME = 48

# 列 → 中文标签。指标列只从这里取标签；fallback 表也用它，不手写列名
LABELS = {
    "total": "总评分", "positive": "好评", "negative": "差评", "neutral": "中性",
    "with_comment": "带评论", "positive_rate": "好评率", "negative_rate": "差评率",
    "mentions": "提及", "rank_score": "可信下界", "net_sentiment": "净情感",
    "users": "用户", "user_pct": "用户占比", "reviews": "评论", "review_pct": "评论占比",
    "value": "值", "count": "条数", "pct": "占比", "avg_rating": "平均星级",
    "neg_rate": "差评占比", "top_cat_n": "常买类目条数", "n_cats": "涉及类目数", "n": "评论",
}
# 这些列后面跟单位「条」/「次」，比率列不加
_UNITS = {"total": "条", "positive": "条", "negative": "条", "neutral": "条", "with_comment": "条",
          "mentions": "次", "reviews": "条", "count": "条", "top_cat_n": "条", "n": "条"}

# 身份 fallback 候选（非 FIELDS 表用），按这个顺序找第一个非空；product 是特殊标记
_FALLBACK_IDENTITY = ["product", "aspect", "frequency_band", "metric", "userId",
                     "cat_l3", "cat_l1", "year"]
FIELDS = {
    "category_l1_metrics": [("总评分", "total", "条"), ("好评", "positive", "条"),
                            ("差评", "negative", "条"), ("好评率", "positive_rate", "")],
    "category_l3_metrics": [("总评分", "total", "条"), ("好评", "positive", "条"),
                            ("差评", "negative", "条"), ("好评率", "positive_rate", "")],
    "aspect_l1_metrics": [("提及", "mentions", "次"), ("差评", "negative", "条"),
                          ("差评率", "negative_rate", ""), ("好评率", "positive_rate", "")],
    "aspect_l3_metrics": [("提及", "mentions", "次"), ("差评", "negative", "条"),
                           ("差评率", "negative_rate", ""), ("好评率", "positive_rate", "")],
    "aspect_product_metrics": [("提及", "mentions", "次"), ("差评", "negative", "条"),
                               ("差评率", "negative_rate", "")],
    "product_rank_metrics": [("评分", "total", "条"), ("差评", "negative", "条"),
                             ("差评率", "negative_rate", ""), ("可信下界", "rank_score", "")],
    "product_metrics": [("总评分", "total", "条"), ("差评", "negative", "条"),
                        ("好评率", "positive_rate", "")],
    "year_metrics": [("总评分", "total", "条"), ("差评", "negative", "条"),
                     ("好评率", "positive_rate", "")],
    "user_frequency_metrics": [("用户", "users", ""), ("用户占比", "user_pct", ""),
                               ("评论", "reviews", ""), ("评论占比", "review_pct", "")],
    "user_loyalty_metrics": [("值", "value", "")],
    "rating_distribution": [("条数", "count", "条"), ("占比", "pct", "")],
    "user_profile_metrics": [("评论", "reviews", "条"), ("平均星级", "avg_rating", ""),
                             ("差评占比", "neg_rate", "")],
    "user_category_metrics": [("评论", "n", "条")],
}

# fallback 身份候选：有 product 用 product，否则按这个顺序找第一个非空
_FALLBACK_IDENTITY = ["product", "aspect", "frequency_band", "metric", "userId",
                      "cat_l3", "cat_l1", "year"]


def _raw(value) -> str:
    """数字原样：整数直接印；浮点去掉 SQLite 的 `.0` 尾巴，其余小数位不动。"""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else str(value)
    return str(value)


def _product(row: dict) -> str:
    name = row.get("product_name") or ""
    if len(name) > MAX_PRODUCT_NAME:
        cut = name[:MAX_PRODUCT_NAME]
        # 截断处不能停在半个数字上：`GS200` 切成 `GS2` 会让「2」变成无出处数字，
        # 所以把结尾这一截数字（连同小数点）整段去掉再补省略号
        cut = re.sub(r"[\d.]+$", "", cut)
        name = cut + "…"
    pid = row.get("product_id")
    return f"{name}（{pid}）" if pid is not None else (name or "未知商品")


def _identity(table: str, row: dict) -> str:
    """身份文本：哪张表就印哪几列，不靠 `cat_l1 or product_name or ...` 猜。"""
    r = _raw
    if table in ("product_rank_metrics", "product_metrics"):
        return _product(row)
    if table == "aspect_product_metrics":
        return f"{_product(row)} · {row.get('aspect')}"
    if table == "aspect_l1_metrics":
        return f"{row.get('cat_l1')} · {row.get('aspect')}"
    if table == "aspect_l3_metrics":
        return f"{row.get('cat_l1')} / {row.get('cat_l3')} · {row.get('aspect')}"
    if table == "category_l1_metrics":
        return str(row.get("cat_l1"))
    if table == "category_l3_metrics":
        return f"{row.get('cat_l1')} / {row.get('cat_l3')}"
    if table == "year_metrics":
        return f"{r(row.get('year'))}年 · {row.get('cat_l1')}"
    if table == "rating_distribution":
        return f"{r(row.get('rating'))}星"
    if table == "user_profile_metrics":
        return f"用户{r(row.get('userId'))}"
    if table == "user_category_metrics":
        return f"用户{r(row.get('userId'))} · {row.get('cat_l1')}"
    if table in ("user_frequency_metrics", "user_loyalty_metrics"):
        return str(row.get("frequency_band") or row.get("metric"))
    # 其他表：先看商品，再按这个顺序找第一个非空；都没有就归为「汇总」
    for c in _FALLBACK_IDENTITY:
        if c == "product" and row.get("product_name"):
            return _product(row)
        if row.get(c) is not None:
            return r(row[c])
    return "汇总"


def _spec(table: str, row: dict):
    """返回 (身份文本, [(标签, 列名, 单位), ...])。"""
    fields = FIELDS.get(table)
    if fields is None:
        # 不在 FIELDS 里的表：数字列全印，标签查 LABELS，查不到就印列名
        skip = set(_FALLBACK_IDENTITY) | {"product_name", "product_id", "top_cat",
                                          "display_flag", "cat_l2"}
        fields = [(LABELS.get(k, k), k, _UNITS.get(k, "")) for k in row
                  if k not in skip and isinstance(row[k], (int, float))
                  and not isinstance(row[k], bool)]
    return _identity(table, row), fields


def _tail(row: dict, table: str) -> str:
    """身份后面补一句非数字的说明（画像的常买类目、榜单的样本标记）。"""
    extras = []
    if table == "user_profile_metrics" and row.get("top_cat"):
        extras.append("常买" + str(row["top_cat"]))
    if table == "product_rank_metrics" and row.get("rank_score") is None and row.get("display_flag"):
        extras.append(str(row["display_flag"]))
    return "".join("，" + e for e in extras)


def format_metric_rows(table: str, rows) -> str:
    """把一张指标表的若干行讲成人话。每行 `- 身份：标签+数字…`。

    数字只来自 row 的值，本函数不做任何算术。
    """
    lines = []
    for row in rows or []:
        identity, fields = _spec(table, row)
        parts = []
        for label, key, unit in fields:
            value = row.get(key)
            if value is None:
                continue
            parts.append(f"{label}{_raw(value)}{unit}")
        if not parts:
            continue
        lines.append(f"- {identity}：" + "，".join(parts) + _tail(row, table))
    return "\n".join(lines)
