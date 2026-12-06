# 消融：规则版规划器 vs LLM 规划器

- 题数：12；总耗时 7.0 秒；退化路线仍全部可用。
- LLM 模型：（未指定）；回落 12/12 题。

> **本次没有真实 LLM 参与**：未配置 `LLM_API_KEY`，LLM 版每题都回落到规则版，
> 因此下表两组数字必然相同，只能证明「回落等价」，不能证明「LLM 选得更准」。
> 真实对比需配置密钥后重跑本脚本，脚本会自动改成真实数字。

| 指标 | 规则版 | LLM 版 |
| --- | --- | --- |
| 引用率（挂 source_id 的题占比） | 100% | 100% |
| 数字一致性（无孤立数字的题占比） | 100% | 100% |
| 平均规划延迟 | 6.9 ms | 3.5 ms |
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

## 怎么看这张对比

- **护栏不随规划器变化**：引用率与数字一致性由工具层与护栏决定，换规划器不应改变，两组相同恰好说明护栏是独立于模型的硬约束。
- **规划器只影响「先查哪张表、要不要召回原话」**：工具序列不一致的题才是 LLM 真正起作用的地方；无 key 时这个数字没有意义。
- 规划延迟是纯调度开销，不含工具执行；引用它比较两种规划器的响应成本。
