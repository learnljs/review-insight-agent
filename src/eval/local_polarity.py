"""W4 消融 D 用：命中词窗口内的局部极性判断（规则版，可复现）。

和现行口径的区别：
- 现行：整条评论星级派生态度（4-5 星正 / 1-2 星负），方面只是「被提到」。
- 本模块：只看 aspect 关键词附近的文字，在窗口内找态度词，判这个方面的局部极性。

这是**对照组实现**，不是已上线的口径。规则刻意保持简单、无学习、无人工调参：
关键词直接复用 aspect.py 的领域词典，避免为 200 条样本过拟合。
"""

import re

from src.data_layer.aspect import ASPECT_DICT

# 态度词表：只收边界清楚的词，刻意不收单字「好」（「快递」里的「快」会被误命中）
NEG_CUES = [
    "不怎么好", "不给力", "不满意", "不推荐", "不好", "太差", "很差", "差评", "失望",
    "投诉", "退货", "退换", "破损", "坏了", "损坏", "慢", "拖", "延误", "推迟", "延迟",
    "没到", "未到", "没收到", "等了很久", "态度差", "敷衍", "没人理", "没回应", "不值",
    "坑人", "粗糙", "劣质", "次品", "瑕疵", "故障", "问题", "麻烦", "遗憾", "糟糕",
    "后悔", "过时", "缺货", "少页", "有缺损",
]
POS_CUES = [
    "很快", "及时", "迅速", "给力", "不错", "很好", "挺好", "满意", "好评", "推荐",
    "态度好", "受理", "解决", "放心", "喜欢", "完美", "超值", "划算", "实惠", "便宜",
    "结实", "精致", "方便", "好用", "舒适", "清晰", "到位", "省心", "还行", "快",
]
# 否定前缀：命中负面词但前面有这些词，意思是「没有这个问题」
NEG_PREFIX = ("不像", "没有", "并非", "没", "不", "无", "别", "勿")
# 紧跟关键词的时间状语：此时关键词只是背景，态度词必须离得更近才算评价这个方面
TEMPORAL = ("以后", "之后", "后", "时", "之前", "的时候")
_CLAUSE_SPLIT = re.compile(r"[，。！？；,.!?;]+")


def _spans(patterns: list[str], text: str) -> list[tuple[int, int, str]]:
    """返回所有命中片段 (start, end, 词)，按位置排序。"""
    spans = []
    for w in patterns:
        start = 0
        while True:
            i = text.find(w, start)
            if i < 0:
                break
            spans.append((i, i + len(w), w))
            start = i + 1
    return sorted(spans)


def _negated(text: str, pos: int, back: int = 6) -> bool:
    seg = text[max(0, pos - back):pos]
    return any(p in seg for p in NEG_PREFIX)


def judge_local(text: str, aspect: str) -> str:
    """判一条评论对某个方面的局部极性：正 / 负 / 无关。

    规则：
    1. 只在该方面关键词附近取窗口（前后各 40 字）；关键词后紧跟时间状语时收窄到 6 字。
    2. 窗口内找态度词；否定前缀（「不像…损坏」）不算负面。
    3. 同时有正负时按文本里最后一次出现的态度词定调；一次都没有判「无关」。
    """
    words = ASPECT_DICT.get(aspect, [])
    if not text or not words:
        return "无关"

    kws = _spans(words, text)
    if not kws:
        return "无关"

    # 关键词本身不能当态度词：「快递」里的「快」、「解决」在词表里都不算评价
    kw_ranges = [(s, e) for s, e, _ in kws]
    cues = []
    for polarity, patterns in (("负", NEG_CUES), ("正", POS_CUES)):
        for s, e, w in _spans(patterns, text):
            if any(s >= ks and e <= ke for ks, ke in kw_ranges):
                continue
            if _negated(text, s):
                continue
            cues.append((s, polarity, w))

    accepted = []
    for ks, ke, _ in kws:
        tail = text[ke:ke + 4]
        if any(tail.startswith(t) for t in TEMPORAL):
            lo, hi = max(0, ks - 20), ke + 6  # 时间状语：只认紧跟关键词的态度
        else:
            lo, hi = max(0, ks - 40), ke + 40
        accepted.extend(c for c in cues if lo <= c[0] <= hi)

    if not accepted:
        return "无关"
    accepted.sort()
    return accepted[-1][1]


def judge_star(rating: int) -> str:
    """现行口径：4-5 星正 / 1-2 星负 / 3 星中性。抽检全是 4-5 星，故恒为正。"""
    if rating >= 4:
        return "正"
    if rating <= 2:
        return "负"
    return "中性"
