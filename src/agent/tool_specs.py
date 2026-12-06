"""三只读工具的「说明书」——给模型看的清单，与执行函数分开。

为什么单独一个文件：`run_agent` 要执行函数（TOOL_FUNCS），`llm_planner` 只需要清单。
若 `llm_planner` 从 `run_agent` 导入清单，就会绕回 `tools -> agent` 形成循环导入。

两份清单：
- `TOOL_SPECS`：中文自然语言说明，给人和日志看（W3 起沿用，内容不变）。
- `OPENAI_TOOLS`：OpenAI 兼容 `/chat/completions` 的 `tools` 参数，JSON Schema 形式，
  枚举与上下限与工具层校验保持一致——模型给的值再离谱，最终仍由工具层拒绝。

红线：清单里不含任何评论原文，规划阶段只把用户问题发出去。
"""

TOOL_SPECS = [
    {
        "name": "query_metrics",
        "description": "查指标表得到数字。数字的唯一来源。",
        "parameters": {
            "table": "白名单 8 张指标表",
            "dimension": "可选过滤维度",
            "value": "维度值",
            "order_by": "排序数值列",
            "desc": "是否降序",
            "limit": "1-100",
            "extra_filters": "附加等值过滤",
            "min_total": "可选，total 下限（1-1000000 的整数）。只用于商品差评榜，挡小样本刷榜",
            "contains": "可选，{列名: 文字}，列里包含这段文字（如 {\"product_name\": \"吹风\"}）",
        },
    },
    {
        "name": "search_reviews",
        "description": "按关键词召回评论片段，态度过滤在检索层。返回每条带 source_id。",
        "parameters": {
            "query": "1-200 字", "top_k": "1-20", "aspect": "方面词",
            "label": "1/0/2", "cat_l1": "一级类目", "year": "年份",
        },
    },
    {
        "name": "get_evidence",
        "description": "凭 source_id 取回原文，每条带星级、商品、类目等元数据。",
        "parameters": {"review_ids": "编号列表，单次最多 20 个"},
    },
]

ALLOWED_TOOLS = tuple(spec["name"] for spec in TOOL_SPECS)

# 与 src/tools 的白名单同源（表名/维度/排序键/方面词/态度值），此处只用于告诉模型
# 「有哪些合法取值」；真正的校验仍在工具层，这里写错也不会放过非法参数。
_TABLES = [
    "category_l1_metrics", "category_l3_metrics", "product_metrics", "year_metrics",
    "aspect_l1_metrics", "aspect_l3_metrics", "aspect_product_metrics", "product_rank_metrics",
    "user_frequency_metrics", "user_loyalty_metrics", "user_profile_metrics",
    "user_category_metrics", "rating_distribution",
]
_DIMENSIONS = ["cat_l1", "cat_l2", "cat_l3", "product_id", "year", "aspect", "userId", "metric", "rating"]
_ORDER_COLS = [
    "total", "positive", "negative", "neutral", "with_comment", "positive_rate",
    "negative_rate", "mentions", "wilson_lower", "wilson_upper", "rank_score", "net_sentiment",
    "reviews", "avg_rating", "neg_rate", "n_cats", "top_cat_n", "value", "users",
    "user_pct", "review_pct", "n", "rating",
]
_ASPECTS = ["价格性价比", "质量做工", "物流配送", "服务售后", "外观包装", "使用体验",
            "尺寸规格", "功能性能"]

OPENAI_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "query_metrics",
            "description": (
                "查指标表得到数字，是回答中所有数字的唯一来源。"
                "品类排名用 category_l1_metrics（按 positive_rate 升序=差评率降序）；"
                "某品类看方面用 aspect_l1_metrics 并带 extra_filters={'cat_l1': 类目}；"
                "商品口碑用 product_rank_metrics。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "table": {"type": "string", "enum": _TABLES,
                              "description": "指标表白名单表名"},
                    "dimension": {"type": "string", "enum": _DIMENSIONS,
                                  "description": "可选：按该维度等值过滤"},
                    "value": {"type": "string", "description": "与 dimension 搭配的取值"},
                    "order_by": {"type": "string", "enum": _ORDER_COLS,
                                 "description": "排序使用的数值列"},
                    "desc": {"type": "boolean", "description": "是否降序，默认 true"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
                    "extra_filters": {
                        "type": "object",
                        "description": "附加等值过滤，如 {\"cat_l1\": \"手机/数码\"}",
                        "additionalProperties": {"type": "string"},
                    },
                    "min_total": {"type": "integer", "minimum": 1, "maximum": 1000000,
                                  "description": "可选：只要 total 不低于该值的行。只用于商品差评榜"
                                                 "（negative_rate 排序）的样本门槛，避免「1 条评分、"
                                                 "差评率 1.0」的小样本刷榜；口碑榜（rank_score）不要传"},
                    "contains": {
                        "type": "object",
                        "description": "可选：按「列里包含这段文字」过滤，如 {\"product_name\": \"吹风\"}",
                        "additionalProperties": {"type": "string", "minLength": 1, "maxLength": 100},
                    },
                },
                "required": ["table"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_reviews",
            "description": (
                "按关键词召回评论片段，每条带 source_id（可回查原文）。"
                "态度过滤在检索层：label=0 只要差评、1 只要好评、2 中性；不传则不限。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "minLength": 1, "maxLength": 200,
                              "description": "检索词，建议「类目 + 方面 + 差评」"},
                    "top_k": {"type": "integer", "minimum": 1, "maximum": 20, "default": 10},
                    "aspect": {"type": "string", "enum": _ASPECTS},
                    "label": {"type": "integer", "enum": [0, 1, 2],
                              "description": "0=负面，1=正面，2=中性"},
                    "cat_l1": {"type": "string", "description": "一级类目全称，如「手机/数码」"},
                    "year": {"type": "integer", "minimum": 2000, "maximum": 2014},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_evidence",
            "description": "凭 source_id 取回评论原文与元数据（星级、商品名、类目、年份）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "review_ids": {
                        "type": "array", "maxItems": 20,
                        "items": {"type": "string", "pattern": r"^yf_amazon:\d+:\d+$"},
                        "description": "source_id 列表，形如 yf_amazon:5:748549",
                    },
                },
                "required": ["review_ids"],
            },
        },
    },
]
