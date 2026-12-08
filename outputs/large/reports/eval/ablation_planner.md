# 消融：规则版规划器 vs LLM 规划器

- 题数：12；总耗时 13.0 秒；规则回落路径仍可用。
- LLM 模型：（未指定）；回落 12/12 题。

> **本次没有真实 LLM 参与**：未配置 `LLM_API_KEY`，LLM 通道每题都回落到规则版，
> 下表两组数字必然相同，只验证回落等价性，不评价真实 LLM 的工具选择效果。
> 真实模型对照需配置接口后重新运行本脚本。

| 指标 | 规则版 | LLM 版 |
| --- | --- | --- |
| 引用率（包含 source_id 的题占比） | 100% | 100% |
| 数字一致性（无孤立数字的题占比） | 100% | 100% |
| 平均规划延迟 | 2.9 ms | 2.2 ms |
| 工具序列与规则版一致 | — | 12/12 |

## 逐题工具选择

- 哪个品类口碑最好（回落）：rule `query_metrics → search_reviews`｜llm `query_metrics → search_reviews`
- 哪个品类差评最多（回落）：rule `query_metrics → search_reviews`｜llm `query_metrics → search_reviews`
- 哪款商品口碑好（回落）：rule `query_metrics → search_reviews`｜llm `query_metrics → search_reviews`
- 手机数码的差评都在骂什么（回落）：rule `search_reviews`｜llm `search_reviews`
- 物流差评的原话（回落）：rule `search_reviews`｜llm `search_reviews`
- 服务售后的问题（回落）：rule `search_reviews`｜llm `search_reviews`
- 价格太贵的抱怨（回落）：rule `search_reviews`｜llm `search_reviews`
- 质量不好的评论（回落）：rule `search_reviews`｜llm `search_reviews`
- yf_amazon:4:790802 的原话（回落）：rule `get_evidence`｜llm `get_evidence`
-  Books 类目的好评率（回落）：rule `search_reviews`｜llm `search_reviews`
- 筛选差评看看（回落）：rule `query_metrics → search_reviews`｜llm `query_metrics → search_reviews`
- 有哪些关于续航的评论（回落）：rule `query_metrics → search_reviews`｜llm `query_metrics → search_reviews`

## 结果解释

- **证据约束独立于规划器**：引用率与数字一致性由工具层和证据约束处理，规划器变化不应改变这些规则。本次全部回落，因此两组相同只验证回落路径的一致性。
- **规划器影响工具与参数选择**：工具序列差异用于观察规划效果；未运行真实 LLM 时，该差异不构成模型能力证据。
- 规划延迟只包含调度开销，不包含工具执行时间。
