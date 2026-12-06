"""工具 2：search_reviews —— 从全文索引库召回相关评论片段。

护栏（方案说明.md 附录 A 第 A.5 节）：
- query 1-200 字，top_k 1-20；aspect / label / cat_l1 / year 枚举白名单。
  cat_l1 的 15 个取值在首次调用时从 metrics.db 的 category_l1_metrics 读出并缓存，
  与指标表同源；库读不到直接报错，不静默跳过校验。
- 查询先分词，与建索引时一致；态度过滤放检索层，不放入库层。
- aspect 收窄条件 = 方面词典的词 ∪ 方面名切出来的词（见 _aspect_expr），
  与指标表统计方面时用的是同一本词典。
- 返回每条带 source_id；召回 0 条明确返回「无证据」，不交给 LLM 发挥。
- FTS5 MATCH 表达式只用分词后的词拼 AND，查询串先做转义，杜绝注入。
"""

import re
import sqlite3
import threading
from pathlib import Path

import jieba

from src.data_layer.aspect_dict import ASPECT_DICT

INDEX_DB = Path(__file__).resolve().parents[2] / "outputs" / "large" / "query" / "review_index.db"
# cat_l1 白名单的单一来源：指标表的 category_l1_metrics
CATEGORY_DB = Path(__file__).resolve().parents[2] / "outputs" / "large" / "query" / "metrics.db"

# 方面白名单的单一来源：方面词典 ASPECT_DICT 的键（与指标表 aspect_l1_metrics 同一套名称）。
# 不在这里手抄：手抄的那份漏改时，词典新增的方面会被当成非法值拒掉。
ALLOWED_ASPECTS = frozenset(ASPECT_DICT)
ALLOWED_LABELS = {1, 0, 2}

# FTS5 查询串只保留这些字符，其余剔除，避免 MATCH 语法被注入
_SAFE_TOKEN = re.compile(r"^[\w\u4e00-\u9fff]+$", re.UNICODE)

# 中文停用词：整句查询时过滤，避免 AND 连接虚词导致零召回
_STOPWORDS = {
    "的", "了", "都", "在", "什么", "怎么", "是", "有", "和", "我", "你", "他", "她", "它",
    "这", "那", "个", "吗", "呢", "把", "被", "就", "还", "也", "很", "太", "不", "吧", "啊",
    "呀", "吧", "看", "说", "问", "一下", "这些", "那些", "哪些", "多少", "为什么",
}


class SearchReviewsError(ValueError):
    """参数校验失败。"""


_ALLOWED_CAT_L1: frozenset[str] | None = None
_ALLOWED_CAT_L1_LOCK = threading.Lock()


def allowed_cat_l1() -> frozenset[str]:
    """一级类目白名单，首次调用从 metrics.db 读一次后缓存（15 个）。

    读不到库时抛 SearchReviewsError 而不是静默放过：契约要求 cat_l1 是枚举，
    静默跳过校验会让非法类目一路查到 FTS 层、返回「无证据」，把参数错误伪装成数据结论。
    """
    global _ALLOWED_CAT_L1
    if _ALLOWED_CAT_L1 is not None:
        return _ALLOWED_CAT_L1
    with _ALLOWED_CAT_L1_LOCK:
        if _ALLOWED_CAT_L1 is not None:
            return _ALLOWED_CAT_L1
        if not CATEGORY_DB.exists():
            raise SearchReviewsError(f"类目白名单读取失败：指标库不存在 {CATEGORY_DB}")
        try:
            # 只读打开，避免路径写错时 sqlite 静默建一个空库
            conn = sqlite3.connect(f"{CATEGORY_DB.as_uri()}?mode=ro", uri=True)
            try:
                rows = conn.execute(
                    "SELECT DISTINCT cat_l1 FROM category_l1_metrics").fetchall()
            finally:
                conn.close()
        except sqlite3.Error as e:
            raise SearchReviewsError(f"类目白名单读取失败：{e}") from e
        cats = frozenset(r[0] for r in rows if r[0])
        if not cats:
            raise SearchReviewsError("类目白名单为空：category_l1_metrics 无数据")
        _ALLOWED_CAT_L1 = cats
    return _ALLOWED_CAT_L1


def _fts_expr(query: str) -> str:
    """分词 + 停用词过滤 + 拼 OR 表达式。空串表示无有效词。

    用 OR 而非 AND：用户常传整句（如「手机数码的差评都在骂什么」），
    AND 会要求评论同时含所有词、几乎零召回；OR 配合 bm25 相关度排序更合理。
    """
    tokens = []
    for tok in jieba.cut(query):
        tok = tok.strip()
        if tok and tok not in _STOPWORDS and len(tok) > 1 and _SAFE_TOKEN.match(tok):
            tokens.append(tok)
    # 去重保序
    seen, uniq = set(), []
    for t in tokens:
        if t not in seen:
            seen.add(t)
            uniq.append(t)
    return " OR ".join(uniq)


def _aspect_expr(aspect: str) -> str:
    """方面收窄条件：方面词典的词 ∪ 方面名切出来的词，OR 连接。

    为什么不只拿方面名分词（T18 修的 bug）：索引建库时评论正文被切成
    「物流」「配送」这类常用词，几乎不会出现「物流配送」这个整词，而指标表
    统计方面用的是词典里的词（物流 / 快递 / 发货…）。只拿方面名去查，就会出现
    「指标表记了 170 次差评提及，原文一条都查不到」。实测「其他 / 功能性能」：
    只用方面名只能查到 70 条，换成词典词后 379 条（指标表 388 条）。

    为什么还并上方面名词（如「使用」「规格」）：它们不在词典里，但沿用旧条件
    才能保证新条件是旧条件的超集——任何以前查得到的评论现在仍然查得到，不让
    别处的已通过用例因为「条件变严」掉回去。代价是少数只含「使用」的评论也会
    被放行，这一点在 T09 检索实验的命中率里能看到。

    与词典词的两个已知空隙（建库切词造成，查询侧修不了，如实列出）：
    1. 复合成词：「不好用」「太贵了」在库里是一个整词，检索「好用」「贵」碰不上；
    2. 单字词：「贵」只在它单独成词时才命中，复合成词（太贵 / 很贵）不算。
    """
    words = [w for w in ASPECT_DICT[aspect]
             if w not in _STOPWORDS and _SAFE_TOKEN.match(w)]
    # 方面名词沿用 _fts_expr 的规则（长度 > 1、安全字符、去重保序）
    name = [t for t in _fts_expr(aspect).split(" OR ") if t]
    return " OR ".join(dict.fromkeys(words + name))


def search_reviews(
    query: str,
    top_k: int = 10,
    aspect: str | None = None,
    label: int | None = None,
    cat_l1: str | None = None,
    year: int | None = None,
) -> dict:
    """按关键词召回评论片段，每条带 source_id 与元数据。"""
    if not isinstance(query, str) or not query.strip():
        raise SearchReviewsError("query 不能为空")
    if len(query) > 200:
        raise SearchReviewsError("query 不能超过 200 字")
    if not isinstance(top_k, int) or isinstance(top_k, bool) or not (1 <= top_k <= 20):
        raise SearchReviewsError("top_k 必须是 1-20 的整数")
    if aspect is not None and aspect not in ALLOWED_ASPECTS:
        raise SearchReviewsError(f"aspect {aspect!r} 不在词典白名单")
    if label is not None and label not in ALLOWED_LABELS:
        raise SearchReviewsError("label 必须是 1/0/2")
    if year is not None and (not isinstance(year, int) or not (2000 <= year <= 2014)):
        raise SearchReviewsError("year 必须是 2000-2014 的整数")
    if cat_l1 is not None and cat_l1 not in allowed_cat_l1():
        raise SearchReviewsError(
            f"cat_l1 {cat_l1!r} 不在 15 个一级类目白名单："
            f"{'、'.join(sorted(allowed_cat_l1()))}")

    # 查询词恰好是一个方面名时（页面「查看原文」与检索实验 A 臂的现网用法），
    # 主条件同样按词典展开。只展开「整条查询就是一个方面名」这一种，
    # 整句里的其它词不动，避免把用户自由输入的句子改写成别的意思。
    q = query.strip()
    exact_aspect = q in ALLOWED_ASPECTS
    expr = _aspect_expr(q) if exact_aspect else _fts_expr(query)
    if not expr:
        return {"ok": True, "found": 0, "no_evidence": True,
                "reason": "查询没有有效检索词", "reviews": []}

    conn = sqlite3.connect(str(INDEX_DB))
    try:
        # aspect 收窄：必须命中该方面的词典词或方面名词（AND 到主表达式），查询词用 OR 放宽召回。
        # 例：query="质量差" aspect="物流配送" -> (质量 OR 差) AND (物流 OR 快递 OR … OR 物流配送)
        match_expr = expr
        if aspect is not None:
            aspect_tokens = _aspect_expr(aspect)
            if aspect_tokens:
                match_expr = f"({expr}) AND ({aspect_tokens})"

        where = ["reviews MATCH ?"]
        params = [match_expr]
        if label is not None:
            where.append("label = ?"); params.append(label)
        if cat_l1 is not None:
            where.append("cat_l1 = ?"); params.append(cat_l1)
        if year is not None:
            where.append("year = ?"); params.append(year)

        # 排序分两种：
        # - 自由文本：按相关度 bm25 排序（分数越小越相关）。
        # - 整条查询就是一个方面名（页面「查看原文」）：没有可排的相关度，按入库顺序取前几条。
        #   bm25 要给全部命中评论打完分才能排序，条件按词典展开后热门组合要 3–4 秒；
        #   按入库顺序则是「取够即停」，实测几十毫秒。返回里带 order 字段说明用的是哪种。
        if exact_aspect:
            order_sql, order_by = "ORDER BY rowid", "rowid"
            score_sql = "NULL"
        else:
            order_sql, order_by = "ORDER BY bm25(reviews) ASC", "bm25"
            score_sql = "bm25(reviews)"
        sql = ("SELECT source_id, product_id, product_name, cat_l1, cat_l2, cat_l3, "
               f"rating, label, year, text, {score_sql} AS score FROM reviews WHERE " +
               " AND ".join(where) + f" {order_sql} LIMIT ?")
        params.append(top_k)
        rows = conn.execute(sql, params).fetchall()
        names = ["source_id", "product_id", "product_name", "cat_l1", "cat_l2", "cat_l3",
                 "rating", "label", "year", "text"]
        reviews = [dict(zip(names, r)) for r in rows]

        if not reviews:
            return {"ok": True, "found": 0, "no_evidence": True,
                    "reason": "未召回到相关评论，不得据此编造结论", "reviews": []}
        return {"ok": True, "found": len(reviews), "no_evidence": False,
                "match_expr": match_expr, "order": order_by, "reviews": reviews}
    finally:
        conn.close()
