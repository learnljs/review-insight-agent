"""LLM 作答器：数据仍从库里取，模型只负责「怎么说」，模板版兜底。

分工（与 `llm_planner.py` 各管一段）：
- `llm_planner` 决定**调哪个工具、带什么参数**；
- 本模块决定**拿到工具结果以后怎么讲**；
- `guardrail.py` 决定**能不能讲**（拒答 / 降级 / 数字一致性），它是确定性的，排在两边。

四条红线（`方案说明.md` 第七节，与 W3 一致，不因为接了模型而放松）：
1. **数字只能来自工具返回**。模型看到的材料就是模板版原本要印的那些行（同一份
   `format_rows` 产物）+ 证据原文，它不碰数据库、不碰 SQL、不做算术。回答里的每个
   数字都要能在「指标返回 / 证据原文 / 用户问句」三者之一找到，否则整段作废回落模板。
2. **编号只能来自本次证据**。回答里出现 `yf_amazon:片:行` 就必须是 `evidence_ids`
   里真实存在的；有证据却不挂任何编号，同样算不合格。
3. **评论原话不由模型转述**。证据段仍由 `run_agent` 用工具返回值逐字拼
   （`- [source_id]（星级/情感）：原文前 80 字`），模型只写解读段 —— 转述会改字，
   改字就回查不到原文，反而破坏可追溯性。
4. **失败一律回落，不硬执行**。无 key、超时、HTTP 非 200、返回不是 JSON、
   校验不过 —— 都用模板版，原因记进 trace 的 `answerer_fallback_reason`，
   所以「这一次为什么没用上模型」在 trace 里看得见。

为什么把「拒答」留在确定性规则里：数据边界（2000–2014）、身份越界（推荐 / 选品 /
因果）都是可枚举的问法，前置规则拦掉，模型根本没机会绕。这也是本模块不做
「让模型自己判断该不该拒」的原因。
"""

import json
import os
import re
import time
import urllib.error
import urllib.request

from src.agent.guardrail import collect_metric_numbers

DEFAULT_BASE_URL = "https://api.openai.com/v1"

# 模型写给谁看：只影响措辞，不影响材料。role=None 是评测与默认路径，不额外限定。
ROLE_BRIEF = {
    None: "",
    "consumer": "读者是准备下单的普通消费者，关心具体踩什么坑；不要给购买建议。",
    "merchant": "读者是商家，关心问题集中在哪里、先改哪个环节；不要给选品建议。",
    "manufacturer": "读者是厂家，关心缺陷线索；只能描述线索，不能下因果结论。",
}

SYSTEM_PROMPT = (
    "你是电商评论洞察分析员。用户会给出一个问题，以及系统从数据库查到的材料：\n"
    "【指标】若干行「对象：字段+数字」；【评论原文】若干条，每条带 source_id。\n"
    "请用简洁中文写 2–4 句话解读，正面回答用户的问题。\n"
    "硬性要求：\n"
    "1. 只能使用材料里出现的数字，照抄原样：材料写 0.1113 就写 0.1113，"
    "不要换算成 11.13%，不要四舍五入，不要加千分位，不要加减乘除，不要估算。\n"
    "2. 不要写材料之外的数字，也不要用「第1条」「三个方面」这类序号计数。\n"
    "3. 有【评论原文】时，至少有一句话用 [source_id] 标出依据，编号必须照抄材料里的。\n"
    "4. 只陈述材料能直接支持的事实：不做因果归因、不做推荐、不比较材料外的商品。\n"
    "5. 纯文本：不要 Markdown、不要标题、不要列表、不要复述材料全文、不要写免责声明。\n"
    "6. 材料不足以回答时，直接说材料里没有，不要推测。"
)

# 数字扫描：与护栏同一套口径（整数/小数/百分号），另做千分位与全角数字归一
_NUM = re.compile(r"\d+(?:\.\d+)?%?")
_ID = re.compile(r"yf_amazon:\d+:\d+")
_THOUSANDS = re.compile(r"(?<=\d),(?=\d{3}(?!\d))")
_FULLWIDTH = str.maketrans("０１２３４５６７８９", "0123456789")
MARK = "评论原话："

# 序号 / 枚举容忍：0–10 的裸整数不当统计数字看（「两个方面」不该把整段判死）。
# 只放宽裸整数，带百分号或超过 10 的数字一律要在材料里有出处。
_ORDINALS = {str(i) for i in range(0, 11)}

MAX_CHARS = 1200
MIN_CHARS = 8


class AnswerFallback(Exception):
    """内部信号：这次不满足「值得采用」的条件，改用模板版。"""


def _normalize(text: str) -> str:
    return (text or "").translate(_FULLWIDTH)


def allowed_numbers(results: list, evidence_items: list, question: str) -> set:
    """回答里允许出现的数字集合：指标返回 ∪ 证据原文 ∪ 用户问句 ∪ 序号。"""
    nums = collect_metric_numbers(results)
    for item in evidence_items or []:
        nums.update(_NUM.findall(_normalize(item.get("text"))))
        rating = item.get("rating")
        if isinstance(rating, (int, float)) and not isinstance(rating, bool):
            nums.add(str(rating))
    nums.update(_NUM.findall(_normalize(question)))
    return nums | _ORDINALS


def validate_narrative(narrative: str, *, question: str = "", results: list | None = None,
                       evidence_items: list | None = None, evidence_ids: list | None = None,
                       require_citation: bool | None = None) -> dict:
    """模型写的那段解读是否可以直接用（纯函数，无 I/O）。

    返回 `{ok, reason, cited, orphan_numbers}`；`ok=False` 时调用方回落模板版。
    检查项按「红线」顺序排，第一条不过就返回，方便 trace 定位。
    """
    results = results or []
    evidence_ids = [i for i in (evidence_ids or []) if i]
    text = (narrative or "").strip()

    if not text:
        return {"ok": False, "reason": "解读为空", "cited": [], "orphan_numbers": []}
    if text.startswith("拒答"):
        # 拒答是确定性规则的活，模型自己说不算
        return {"ok": False, "reason": "解读自行拒答（拒答只由护栏给出）",
                "cited": [], "orphan_numbers": []}
    if len(text) < MIN_CHARS:
        return {"ok": False, "reason": f"解读过短（{len(text)} 字）",
                "cited": [], "orphan_numbers": []}
    if len(text) > MAX_CHARS:
        return {"ok": False, "reason": f"解读过长（{len(text)} 字 > {MAX_CHARS}）",
                "cited": [], "orphan_numbers": []}
    if MARK in text:
        # 证据段由 run_agent 逐字拼，模型重复这个标记会把两段揉在一起
        text = text.split(MARK)[0].strip()

    norm = _THOUSANDS.sub("", _normalize(text))
    cited = _ID.findall(norm)
    bogus = [c for c in cited if c not in evidence_ids]
    if bogus:
        return {"ok": False, "reason": f"引用了不存在的 source_id: {bogus[0]}",
                "cited": cited, "orphan_numbers": []}

    must_cite = bool(evidence_ids) if require_citation is None else require_citation
    if must_cite and not cited:
        return {"ok": False, "reason": "有原文证据但解读未挂 source_id",
                "cited": [], "orphan_numbers": []}

    # 编号里的数字不是年份、不是指标，先摘掉再查数字
    allowed = allowed_numbers(results, evidence_items or [], question)
    orphan = [n for n in _NUM.findall(_ID.sub(" ", norm)) if n not in allowed]
    if orphan:
        return {"ok": False, "reason": f"解读含无出处数字: {', '.join(sorted(set(orphan))[:5])}",
                "cited": cited, "orphan_numbers": sorted(set(orphan))}
    return {"ok": True, "reason": "", "cited": cited, "orphan_numbers": []}


class LLMAnswerer:
    """OpenAI 兼容客户端：只发材料，收一段解读。失败自己记原因，由调用方回落。"""

    name = "llm"

    def __init__(self, model: str = "", base_url: str = DEFAULT_BASE_URL,
                 api_key: str = "", timeout: float = 30, temperature: float = 0.3):
        self.model = model
        self.base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self.api_key = api_key or ""
        self.timeout = timeout
        self.temperature = temperature

    # ---- 对外 ----
    def write(self, question: str, *, role: str | None = None, metric_text: str = "",
              evidence_items: list | None = None, degraded: bool = False) -> str:
        """返回一段解读文本；任何异常都抛 AnswerFallback（含原因），不返回半成品。"""
        if not self.api_key:
            raise AnswerFallback("未配置 LLM_API_KEY")
        if not self.model:
            raise AnswerFallback("未指定模型（LLM_MODEL）")

        payload = {
            "model": self.model,
            "temperature": self.temperature,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": self._material(
                    question, role, metric_text, evidence_items or [], degraded)},
            ],
        }
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {self.api_key}"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            raise AnswerFallback(f"HTTP {e.code}")
        except urllib.error.URLError as e:
            raise AnswerFallback(f"网络错误: {getattr(e, 'reason', e)}")
        except TimeoutError:
            raise AnswerFallback(f"超时（>{self.timeout}s）")

        try:
            data = json.loads(raw)
            content = data["choices"][0]["message"]["content"]
        except (json.JSONDecodeError, KeyError, IndexError, TypeError):
            raise AnswerFallback("返回不是可用的 chat completion")
        if not isinstance(content, str):
            raise AnswerFallback("content 不是字符串")
        return content.strip()

    # ---- 内部 ----
    def _material(self, question, role, metric_text, evidence_items, degraded) -> str:
        lines = [f"问题：{question}"]
        brief = ROLE_BRIEF.get(role)
        if brief:
            lines.append(f"读者：{brief}")
        if metric_text:
            lines.append("【指标】\n" + metric_text)
        if evidence_items:
            lines.append("【评论原文】")
            for item in evidence_items[:10]:
                sid = item.get("source_id") or ""
                star = item.get("rating")
                attitude = {1: "正面", 0: "负面", 2: "中性"}.get(item.get("label"), "")
                head = f"- [{sid}]" if sid else "- "
                lines.append(f"{head} {star}星/{attitude}：{(item.get('text') or '')[:120]}")
        if degraded:
            lines.append("注意：本轮没有可挂 source_id 的原文证据，不要写编号，也不要声称有原文。")
        return "\n".join(lines)


def build_answerer(kind: str = "auto", model: str | None = None,
                   base_url: str | None = None, timeout: float = 30,
                   api_key: str | None = None):
    """按名字取作答器。`template` 返回 None（调用方走模板版）。

    `auto` / `llm` 即使没有凭据也返回 LLMAnswerer —— 它自己回落并记原因，
    这样「无 key 时用的还是模板版」在 trace 的 answerer_fallback_reason 里看得见。

    `api_key` 显式传入时优先（页面保存的配置走这条路），否则读环境变量。
    服务端的正式入口在 `model_config.runtime_answerer()`，它先算「环境变量 / 页面配置」
    的优先级，再调这里。
    """
    mode = (kind or "auto").strip().lower()
    if mode in ("template", "rule", "off", "none"):
        return None
    key = api_key if api_key is not None else (
        os.environ.get("LLM_API_KEY") or os.environ.get("OPENAI_API_KEY") or "")
    return LLMAnswerer(
        model=model or os.environ.get("LLM_MODEL") or "",
        base_url=base_url or os.environ.get("LLM_BASE_URL")
        or os.environ.get("OPENAI_BASE_URL") or DEFAULT_BASE_URL,
        api_key=key,
        timeout=timeout,
    )
