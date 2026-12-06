"""模型接口（可插拔）。

默认 LocalPlanner：不依赖任何密钥或网络，用规则把用户问题翻译成三工具的调用计划。
作用不是「智能」，而是让整条链路（工具调用 -> 护栏 -> 引用 -> trace）在无 key 环境
也能跑通、可复现、可评测——课程交付不卡在密钥上。

需要真实 LLM 时，实现 same signature 的 Planner.plan(question) -> list[dict] 即可，
返回格式：[{"tool": "query_metrics", "params": {...}}, ...]。
（真实模型版见 `llm_planner.py`。）

T17（2026-12-06）：`plan()` 按固定决策顺序重写，一次修掉 50 题评测暴露的四类错：
方向写死（口碑最好按升序）、差评榜方向反、计数 / 画像没有派单分支、
带「类目 + 方面」的差评率走错表。决策顺序见 `LocalPlanner` 的 1–9 步；
提示词常量全在下面，都是中文词，可解释、可逐条测。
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
    """句子里第一个一级类目（向后兼容的旧接口）。"""
    cats = detect_l1s(question)
    return cats[0] if cats else None


def detect_l1s(question: str) -> list[str]:
    """句子里提到的全部一级类目，按出现顺序，去重。

    「手机数码和电脑办公哪个差评更多」→ ['手机/数码', '电脑/办公']，
    两个类目各查一次才能比。别名命中算同一个（`手机` `数码` `手机数码`）。
    """
    hits = []
    for full, aliases in L1_ALIASES.items():
        best = min((question.find(a) for a in aliases if a in question), default=-1)
        if best >= 0:
            hits.append((best, full))
    out = []
    for _, full in sorted(hits):
        if full not in out:
            out.append(full)
    return out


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


# ---- 提示词常量（T17）------------------------------------------------------
# 方向：品类排行按哪头排
WORST = ["差评最多", "最差", "最低", "最少", "垫底", "最烂"]
BEST = ["口碑最好", "最好", "最高", "好评率最高", "最强"]
VOLUME = ["评论量", "评论数", "评分量", "条数最多", "数量最多"]
# 计数：问的是「多少条」
COUNT = ["多少条", "有几条", "多少个", "多少次", "提及多少", "数量", "一共有多少", "总共有多少",
         "多少评分"]
# 画像只认明确说法；裸「用户」不算——「用户对手机数码的差评集中在哪些方面」不该走画像
PROFILE_ONCE = ["只评论过一次", "只评论一次", "只评过一次", "评论一次的"]
PROFILE_AVG = ["人均"]
PROFILE_TOP_USER = ["评论最多的用户", "评论最多的人", "谁评论最多", "哪个用户评论最多",
                   "最活跃的用户", "最活跃的"]
PROFILE_GENERIC = ["活跃", "忠诚", "回头客", "用户画像", "画像"]
# 商品名与口语写法不同，用来**补类目**，不等于商品意图；按商品名过滤见 PRODUCT_NAME_TERMS（T19）
PRODUCT_HINTS = {
    "吹风机": "家用电器", "酸奶机": "家用电器", "电饭煲": "家用电器",
    "移动电源": "手机/数码", "耳机": "手机/数码", "手机": "手机/数码",
    "笔记本": "电脑/办公", "图书": "图书音像", "连衣裙": "服饰服装",
}
# 商品意图词：命中其一才走商品榜；仅凭类目或商品名不算。
# 不收「口碑最好」——「哪个品类口碑最好」的主语是品类，不是商品
PRODUCT_WORDS = ["商品", "哪款", "款", "牌子", "品牌", "值得买", "产品"]
# 问的是原文 / 证据：只检索，不查表
EVIDENCE_WORDS = ["原话", "原文", "证据"]
# 方面结构：「哪些方面 / 集中在哪 / 问题在哪」
ASPECT_STRUCTURE = ["集中在", "哪些方面", "方面", "痛点", "原因", "构成", "最在意"]
# 问的是「类目之间比」
COMPARE_WORDS = ["哪个", "哪些", "各", "是不是", "排名", "排行", "相比", "差距", "哪一"]
# 单个类目自身的口碑 / 条数：不需要跟别人比
REPUTATION_WORDS = ["口碑", "差评率", "好评率", "怎么样", "如何", "占比", "比例", "评分", "评论"]
# 类目排行的触发词：没有类目、没有方面时，问到好坏 / 多少就查品类表
RANK_TRIGGER = ["排名", "排行", "排序", "榜单", "哪个", "哪些", "top", "口碑", "差评", "好评"]
# 差评榜样本门槛：评分条数不到这个数的商品不进榜（否则「1 条评分 1 条差评」会以 1.0 刷榜）。
# 只加在差评榜；口碑榜靠 rank_score（样本不足的为 NULL、排最后）把关，不加门槛。
NEG_RANK_MIN_TOTAL = 50
# T19：商品名过滤词。左 = 问题里的说法，右 = 商品名里真实的写法。
# 数据集写「电吹风」不写「吹风机」：按原词查，榜首是奔腾而不是飞利浦（实测）。
# 只收这三个「一定是商品、不会撞类目名」的词；「手机 / 图书」既是类目别名又可能是商品名，
# 按它过滤会把「手机数码口碑最好的商品」缩成名字里带「手机」的商品，所以不收。
PRODUCT_NAME_TERMS = {"吹风机": "吹风", "酸奶机": "酸奶机", "移动电源": "移动电源"}
# 品类总数 15：排行题全查，「差距」题才看得到两端
N_CATEGORIES = 15


def _hit(question: str, words) -> bool:
    return any(w in question for w in words)


# 「X 类目 / X 品类」且 X 以拉丁字母开头：点名了一个英文类目名
_LATIN_CATEGORY_SLOT = re.compile(r"[A-Za-z][A-Za-z' ]{0,40}\s*(?:个\s*)?(?:类目|品类)")


def _unknown_latin_category(question: str) -> bool:
    """句子里有「X 类目 / X 品类」，X 是拉丁字母写的不认识的类目名（如「Books 类目」）。

    只认「英文 + 类目 / 品类」这种明确点名类目的写法；「iPhone 哪款好」没提类目，不受影响。
    """
    return _LATIN_CATEGORY_SLOT.search(question) is not None and not detect_l1s(question)


def _star_value(q: str):
    """「五星 / 5 星」→ 5；没有星级返回 None。"""
    m = re.search(r"([1-5一二三四五])\s*星", q)
    if not m:
        return None
    return {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5}.get(m.group(1)) or int(m.group(1))


class Planner:
    def plan(self, question: str) -> list[dict]:
        raise NotImplementedError


class LocalPlanner(Planner):
    """规则版计划器：把常见问题映射到工具调用序列。

    `plan()` 的决策顺序（先命中的先走，后面的不再看；顺序写死是为了分支不互相抢）：

    1. 句子里写了 `yf_amazon:*` 编号 → 直接取原文。
    2. 问「原话 / 原文 / 证据」→ 只检索，不查指标表。
    3. 画像（只评论过一次 / 人均 / 星级占比 / 评论最多的用户）→ 画像表。
    4. 计数（有多少条 / 一共有多少）→ 对应表，`limit=1`。
    5. 方面（点名某方面，或问「哪些方面 / 集中在哪」）→ 方面表。
    6. 商品（商品意图词；类目可由句子里或商品名提示补）→ 商品榜。
    7. 单个类目自身的口碑 / 条数 → 品类表，`limit=1`。
    8. 类目之间比（排行 / 差距 / 多个类目对比）→ 品类表，`limit=15`。
    9. 都不是 → 不查表，只检索。

    每种情形之后照旧补一次 `search_reviews`（`enforce_citation_plan=True` 时），
    因为护栏要求「结论必须挂编号」。
    """

    name = "rule"

    NEG_WORDS = ["差评", "投诉", "不好", "骂", "问题", "踩坑", "避坑", "抱怨", "不满意", "最差"]
    POS_WORDS = ["好评", "口碑好", "推荐", "最好"]

    def __init__(self, enforce_citation_plan: bool = True):
        """默认 True。False 仅供 W4 护栏消融：不为凑引用而额外召回评论。"""
        self.enforce_citation_plan = enforce_citation_plan

    # ---- 小工具 --------------------------------------------------------------
    @staticmethod
    def _q(table: str, **params) -> dict:
        """造一条 query_metrics 调用；值为 None 的键不传。"""
        return {"tool": "query_metrics",
                "params": {"table": table, **{k: v for k, v in params.items() if v is not None}}}

    @staticmethod
    def _profile_calls(q: str) -> list[dict]:
        """画像类问法 → 调用列表；不是画像返回 []。只认明确说法。"""
        if _hit(q, PROFILE_ONCE):
            return [LocalPlanner._q("user_frequency_metrics",
                                    extra_filters={"frequency_band": "1次"})]
        if _hit(q, PROFILE_AVG):
            return [LocalPlanner._q("user_loyalty_metrics",
                                    extra_filters={"metric": "人均评论数"})]
        star = _star_value(q)
        if star and _hit(q, ["占", "比例", "几成"]):
            return [LocalPlanner._q("rating_distribution", dimension="rating", value=star,
                                    limit=1)]
        if _hit(q, PROFILE_TOP_USER):
            return [LocalPlanner._q("user_profile_metrics", order_by="reviews", desc=True,
                                    limit=1)]
        if _hit(q, PROFILE_GENERIC):
            return [LocalPlanner._q("user_frequency_metrics")]
        return []

    # ---- 主入口 --------------------------------------------------------------
    def plan(self, question: str) -> list[dict]:
        q = question.strip()
        calls: list[dict] = []

        # 1. 显式 source_id -> 直接取原文
        ids = re.findall(r"yf_amazon:\d+:\d+", q)
        if ids:
            return [{"tool": "get_evidence", "params": {"review_ids": ids[:20]}}]

        aspect = next((a for a in ASPECTS if a in q), None)
        cats = detect_l1s(q)
        neg = any(w in q for w in self.NEG_WORDS)

        # 2. 要原文 / 证据 -> 只检索（evidence_* 靠这条，不查指标表）
        if _hit(q, EVIDENCE_WORDS):
            return self._with_search(calls, q, cats, aspect, neg)

        # 3. 画像（句子里没有类目 / 方面时才认，避免「用户对手机数码的差评…」被截走）
        if not cats and not aspect:
            profile = self._profile_calls(q)
            if profile:
                return self._with_search(profile, q, cats, aspect, neg)

        is_count = _hit(q, COUNT)
        structure = _hit(q, ASPECT_STRUCTURE)
        product_intent = _hit(q, PRODUCT_WORDS)
        # 商品名提示只补类目：句子里没写类目时，用「吹风机 / 酸奶机 / 耳机」推断类目
        if not cats:
            hinted = next((PRODUCT_HINTS[k] for k in PRODUCT_HINTS if k in q), None)
            if hinted:
                cats = [hinted]
        cat = cats[0] if cats else None
        multi = len(cats) > 1

        # 4. 计数：点名了方面就查方面行，否则查品类行
        if is_count and aspect and cat:
            calls.append(self._q("aspect_l1_metrics",
                                 extra_filters={"cat_l1": cat, "aspect": aspect},
                                 order_by="negative_rate", desc=True, limit=1))
            return self._with_search(calls, q, cats, aspect, neg)
        if is_count and aspect and not cat:
            calls.append(self._q("aspect_l1_metrics", extra_filters={"aspect": aspect},
                                 order_by="negative_rate", desc=True, limit=N_CATEGORIES))
            return self._with_search(calls, q, cats, aspect, neg)

        # 5. 方面：点名了某方面，且问到比率 / 排行才查表
        #    （「家用电器功能性能的差评」只要评论，不问数字 → 不查表，只检索）
        asks_metric = _hit(q, REPUTATION_WORDS) or _hit(q, COMPARE_WORDS) or "率" in q
        if aspect and asks_metric:
            # 点名了某方面
            if cat:
                # 有类目 + 点名某方面：只要这一行
                calls.append(self._q("aspect_l1_metrics",
                                     extra_filters={"cat_l1": cat, "aspect": aspect},
                                     order_by="negative_rate", desc=True, limit=1))
            else:
                # 没有类目 + 点名某方面：跨类目看哪个类目在这个方面最差
                calls.append(self._q("aspect_l1_metrics", extra_filters={"aspect": aspect},
                                     order_by="negative_rate", desc=True, limit=N_CATEGORIES))
            return self._with_search(calls, q, cats, aspect, neg)

        # 6. 商品榜：必须有商品意图词，仅凭类目 / 商品名不算
        if product_intent and not structure:
            # T19：句子里点了商品名（吹风机 / 酸奶机 / 移动电源）就按商品名过滤，
            # 否则「吹风机哪个牌子口碑最好」给的是整个家用电器榜（榜首是酸奶机）
            term = next((PRODUCT_NAME_TERMS[k] for k in PRODUCT_NAME_TERMS if k in q), None)
            name_filter = {"product_name": term} if term else None
            if neg:
                # 差评榜：带样本门槛，避免 1 条评分的商品以差评率 1.0 刷榜
                calls.append(self._q("product_rank_metrics", order_by="negative_rate", desc=True,
                                     limit=20, min_total=NEG_RANK_MIN_TOTAL,
                                     extra_filters={"cat_l1": cat} if cat else None,
                                     contains=name_filter))
            else:
                # 口碑榜：rank_score 为 NULL（样本不足）的自然排在后面，不需要门槛
                calls.append(self._q("product_rank_metrics", order_by="rank_score", desc=True,
                                     limit=20, extra_filters={"cat_l1": cat} if cat else None,
                                     contains=name_filter))
            return self._with_search(calls, q, cats, aspect, neg)

        # 7. 单个类目自身的口碑 / 条数：只要这一行
        wants_row = is_count or _hit(q, REPUTATION_WORDS)
        if cat and not multi and not structure and not _hit(q, COMPARE_WORDS) and wants_row:
            calls.append(self._q("category_l1_metrics", dimension="cat_l1", value=cat, limit=1))
            return self._with_search(calls, q, cats, aspect, neg)

        # 8. 类目之间比
        if multi and not structure:
            # 句子里点了多个类目：各查一行再比
            for c in cats:
                calls.append(self._q("category_l1_metrics", dimension="cat_l1", value=c, limit=1))
            return self._with_search(calls, q, cats, aspect, neg)
        if structure:
            # 问「哪些方面 / 集中在哪」，没点名某方面：方面表全查
            if cat and not multi:
                calls.append(self._q("aspect_l1_metrics", extra_filters={"cat_l1": cat},
                                     order_by="negative_rate", desc=True, limit=8))
            else:
                for c in cats:
                    calls.append(self._q("aspect_l1_metrics", extra_filters={"cat_l1": c},
                                         order_by="negative_rate", desc=True, limit=8))
            return self._with_search(calls, q, cats, aspect, neg)

        if not cat and _unknown_latin_category(q):
            # 「X 类目 / X 品类」的 X 是不认识的英文写法（12 题协议评测的负例「 Books 类目」）：
            # 数据集的类目名全是中文，点了英文名一定查不到。这不是在问「类目之间比」，
            # 不拿 15 个类目的全量数字硬答，走第 9 步只检索。
            # T17 重写后这类问法被下面的排行分支截走，引用率 12/12 → 11/12（T22 回归时发现、修回）。
            return self._with_search(calls, q, cats, aspect, neg)

        if not cat and _hit(q, RANK_TRIGGER):
            # 没点名类目，问的是类目之间的好坏 / 多少：15 个全查，「差距」题看得到两端
            if _hit(q, VOLUME):
                calls.append(self._q("category_l1_metrics", order_by="total", desc=True,
                                     limit=N_CATEGORIES))
            else:
                calls.append(self._q("category_l1_metrics", order_by="positive_rate",
                                     desc=self._reputation_descending(q), limit=N_CATEGORIES))
            return self._with_search(calls, q, cats, aspect, neg)

        # 9. 都不是 → 不查表，只检索
        return self._with_search(calls, q, cats, aspect, neg)

    @staticmethod
    def _reputation_descending(q: str) -> bool:
        """品类按好评率降序还是升序？= 想看「最好的在前」就降序，想看「最差的在前」就升序。

        两步判断：先看主语说的是差评还是好评，再看要「最高 / 最多」还是「最低 / 最少」。
        改造前这里写死升序，「口碑最好」给出的是最差类目；「好评率最低」又因为含「好评」
        被排成降序。默认（没说哪头）按最差在前，和 W3 行为一致。
        """
        if _hit(q, ["最差", "最烂", "垫底"]):
            return False                      # 明说要最差 → 升序
        if _hit(q, ["最好", "最强"]):
            return True                       # 明说要最好 → 降序
        high = _hit(q, ["最高", "最多", "最大"])
        low = _hit(q, ["最低", "最少"])
        bad_subject = _hit(q, ["差评", "差评率"])
        good_subject = _hit(q, ["好评", "好评率", "口碑"])
        if bad_subject and not good_subject:
            # 差评最多 / 差评率最高 → 最差在前；差评最少 / 差评率最低 → 最好在前
            return low and not high
        if good_subject:
            # 好评率最高 / 口碑最好 → 最好在前；好评率最低 → 最差在前
            return high and not low
        return False

    def _with_search(self, calls, q, cats, aspect, neg):
        """照旧补一次检索（护栏要求结论必须挂编号）。每个问题最多一次检索。"""
        if not self.enforce_citation_plan:
            return calls
        if any(c["tool"] == "search_reviews" for c in calls):
            return calls
        # 检索词取「类目 + 方面 + 差评」，避免把整句问话直接丢给 FTS 造成跨类目误召回
        # T19：点了商品名的问题，证据也找这款商品的——否则「吹风机哪款好」引用的是
        # 整个家用电器类目的泛泛评论（实测「吹风」「酸奶机」都能召回相关原话）
        named = next((c["params"]["contains"]["product_name"] for c in calls
                      if c["tool"] == "query_metrics" and c["params"].get("contains")), None)
        kw = " ".join(x for x in [named or (cats[0] if cats else ""), aspect or "",
                                  "差评" if neg else ""] if x).strip()
        params = {"query": kw or q[:200], "top_k": 10}
        if neg:
            params["label"] = 0
        if aspect:
            params["aspect"] = aspect
        if cats:
            params["cat_l1"] = cats[0]
        elif any(c["tool"] == "query_metrics" and c["params"]["table"] == "category_l1_metrics"
                 for c in calls):
            worst = worst_category()
            if worst:
                params["cat_l1"] = worst
        calls.append({"tool": "search_reviews", "params": params})
        return calls
