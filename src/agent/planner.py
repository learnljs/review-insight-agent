"""模型接口（可插拔）。

默认 LocalPlanner：不依赖任何密钥或网络，用规则把用户问题翻译成三工具的调用计划。
作用不是「智能」，而是让整条链路（工具调用 -> 护栏 -> 引用 -> trace）在无 key 环境
也能跑通、可复现、可评测——课程交付不卡在密钥上。

需要真实 LLM 时，实现 same signature 的 Planner.plan(question) -> list[dict] 即可，
返回格式：[{"tool": "query_metrics", "params": {...}}, ...]。
"""

import re
import sqlite3
from pathlib import Path

METRICS_DB = Path(__file__).resolve().parents[2] / "outputs" / "large" / "query" / "metrics.db"

L1_ALIASES = {
    "服饰服装": ["服饰服装", "服饰", "服装"],
    "手机/数码": ["手机/数码", "手机数码", "手机", "数码"],
    "图书音像": ["图书音像", "图书", "音像", "书籍"],
    "家用电器": ["家用电器", "家电", "电器"],
    "电脑/办公": ["电脑/办公", "电脑", "办公"],
    "食品/保健": ["食品/保健", "食品", "保健"],
    "美妆个护": ["美妆个护", "美妆", "个护"],
    "鞋类箱包": ["鞋类箱包", "鞋类", "箱包", "鞋"],
    "运动户外": ["运动户外", "运动", "户外"],
    "母婴/玩具": ["母婴/玩具", "母婴", "玩具"],
    "家居生活": ["家居生活", "家居"],
    "家具/家装/建材": ["家具/家装/建材", "家具", "家装", "建材"],
    "钟表/首饰/眼镜/礼品": ["钟表/首饰/眼镜/礼品", "钟表", "首饰", "眼镜", "礼品"],
    "机票/充值/票务/虚拟": ["机票/充值/票务/虚拟", "机票", "票务", "虚拟"],
    # 「其他」是泛词，不放开单独匹配：只认「其他类目 / 其他品类 / 其他类」这类
    # 明确说法，否则「其他方面怎么样」会被误判成「其他」类目。
    # 放在字典最后，语义上就是「前面 14 个都没命中时」才轮到这里。
    "其他": ["其他类目", "其他品类", "其他类", "其它类目", "其它品类", "其它类"],
}

ASPECTS = ["价格性价比", "质量做工", "物流配送", "服务售后", "外观包装",
           "使用体验", "尺寸规格", "功能性能"]


def detect_l1(question: str) -> str | None:
    for full, aliases in L1_ALIASES.items():
        if any(a in question for a in aliases):
            return full
    return None


def worst_category() -> str | None:
    """品类排行问题：先定最差类目，让后续检索限定在该类目内，避免跨类目乱召回。"""
    try:
        conn = sqlite3.connect(str(METRICS_DB))
        try:
            row = conn.execute(
                "SELECT cat_l1 FROM category_l1_metrics ORDER BY positive_rate ASC LIMIT 1"
            ).fetchone()
            return row[0] if row else None
        finally:
            conn.close()
    except sqlite3.Error:
        return None


class Planner:
    def plan(self, question: str) -> list[dict]:
        raise NotImplementedError


class LocalPlanner(Planner):
    """规则版计划器：把常见问题映射到工具调用序列。

    覆盖四类问法：
    - 「各品类差评率/口碑排名」-> category_l1_metrics 按好评率升序
    - 「某品类的差评集中在哪些方面」-> aspect_l1_metrics 按差评率降序
    - 「哪个商品口碑最好/最差」-> product_rank_metrics
    - 「原文/证据/编号」-> get_evidence 或 search_reviews
    """

    name = "rule"

    NEG_WORDS = ["差评", "投诉", "不好", "骂", "问题", "踩坑", "避坑", "抱怨", "不满意", "最差"]
    POS_WORDS = ["好评", "口碑好", "推荐", "最好"]

    def __init__(self, enforce_citation_plan: bool = True):
        """默认 True。False 仅供 W4 护栏消融：不为凑引用而额外召回评论。"""
        self.enforce_citation_plan = enforce_citation_plan

    def plan(self, question: str) -> list[dict]:
        q = question.strip()
        calls: list[dict] = []

        # 显式 source_id -> 直接取原文
        ids = re.findall(r"yf_amazon:\d+:\d+", q)
        if ids:
            return [{"tool": "get_evidence", "params": {"review_ids": ids[:20]}}]

        aspect = next((a for a in ASPECTS if a in q), None)
        cat = detect_l1(q)
        neg = any(w in q for w in self.NEG_WORDS)
        pos = any(w in q for w in self.POS_WORDS)
        asks_rank = any(w in q for w in ["排名", "排行", "排序", "榜单", "哪个", "哪款", "top", "口碑"])
        asks_dist = any(w in q for w in ["集中在", "哪些方面", "方面", "痛点", "原因", "构成"])
        asks_product = any(w in q for w in ["商品", "哪款", "款", "产品"])

        if asks_product and (asks_rank or neg or pos):
            calls.append({
                "tool": "query_metrics",
                "params": {
                    "table": "product_rank_metrics",
                    "order_by": "rank_score" if not neg else "negative_rate",
                    "desc": not neg,
                    "limit": 10,
                    **({"extra_filters": {"cat_l1": cat}} if cat else {}),
                },
            })
        elif cat and asks_dist:
            # 某品类的方面结构：直接读方面指标表，按差评率降序
            calls.append({
                "tool": "query_metrics",
                "params": {
                    "table": "aspect_l1_metrics",
                    "order_by": "negative_rate",
                    "desc": True,
                    "limit": 8,
                    "extra_filters": {"cat_l1": cat},
                },
            })
        elif asks_rank or "差评率" in q or asks_dist:
            # 类目层排行：品类表无 negative_rate 列，好评率最低即差评率最高
            calls.append({
                "tool": "query_metrics",
                "params": {
                    "table": "category_l1_metrics",
                    "order_by": "positive_rate",
                    "desc": False,
                    "limit": 10,
                },
            })

        if self.enforce_citation_plan and not any(c["tool"] == "search_reviews" for c in calls):
            # 检索词取「类目 + 方面 + 差评」，避免把整句问话直接丢给 FTS 造成跨类目误召回
            kw = " ".join(x for x in [cat or "", aspect or "", "差评" if neg else ""] if x).strip()
            params = {"query": kw or q[:200], "top_k": 10}
            if neg:
                params["label"] = 0
            if aspect:
                params["aspect"] = aspect
            if cat:
                params["cat_l1"] = cat
            elif any(c["tool"] == "query_metrics" and c["params"]["table"] == "category_l1_metrics"
                     for c in calls):
                worst = worst_category()
                if worst:
                    params["cat_l1"] = worst
            calls.append({"tool": "search_reviews", "params": params})

        return calls
