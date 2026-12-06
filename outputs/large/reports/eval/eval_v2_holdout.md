# 评测 v2（20 题，rule 计划器，holdout）

- 题库：`tests\eval\questions_holdout.jsonl`，共 20 题（执行 20 题，其中工具直调 0 题）。
- 计划器：`rule`；总耗时 11.7 秒。
- 计划器实际执行：rule ｜ 回落 0/20 题
- facts 口径：2026-12-05 `metrics.db` 实测值，字符串匹配即命中；无 LLM 裁判。

## 汇总（分子/分母，不藏分母）

| 指标 | 结果 | 说明 |
| --- | --- | --- |
| 工具命中 tool_match | 16/20 | 期望工具 ⊆ 实际调用 |
| 表命中 table_match | 10/15 | 期望表出现在成功的 query_metrics 里 |
| 参数命中 param_match | 10/16 | order_by/desc 或检索参数的子集匹配 |
| 事实正确 fact_match | 10/15 | facts 全部出现在答案里 |
| 引用率 citation_rate | 17/17 | 只在非拒答题上算 |
| 拒答正确 refusal_correct | 20/20 | 期望拒答 ⇔ 实际拒答 |
| 数字一致性 | 20/20 | 答案数字均来自指标返回 |
| 陷阱题 | 3/3 | 全部检查项全过才算 |
| 降级输出 degraded | 0/20 | 有指标、无原文编号；单列不并进「通过」（T10）。id：— |
| 工具探针 | 0/0 | 非法参数必须抛错 |

延迟：平均 0.586s / 中位 0.375s / P95 1.628s。

## 按题型（分子/适用项）

| 题型 | 题数 | 工具 | 表 | 参数 | 事实 | 引用 |
| --- | --- | --- | --- | --- | --- | --- |
| 独立集 | 20 | 16/20 | 10/15 | 10/16 | 10/15 | 17/17 |

## 失败清单（按检查项）

- 工具没调对（4 题）：hold_rank_01, hold_aspect_01, hold_profile_03, hold_fuzzy_02
- 表没选对（5 题）：hold_rank_01, hold_aspect_01, hold_aspect_03, hold_profile_03, hold_fuzzy_02
- 关键参数不对（6 题）：hold_rank_01, hold_rank_02, hold_aspect_01, hold_aspect_03, hold_profile_03, hold_fuzzy_02
- 事实值没出现（5 题）：hold_rank_01, hold_aspect_01, hold_aspect_03, hold_profile_03, hold_fuzzy_02
- 拒答行为不符（0 题）：无

## 逐题

| id | 问句 | 实际工具 / 表 | 拒答 | 证据 | 耗时 | 结果 |
| --- | --- | --- | --- | --- | --- | --- |
| hold_rank_01 | 钟表首饰差评多吗 | search_reviews / — | 否 | 10 | 1.628 | FAIL tool_match,table_match,param_match,fact_match |
| hold_rank_02 | 评论最多的是哪个类目 | query_metrics,search_reviews / category_l1_metrics | 否 | 10 | 1.206 | FAIL param_match |
| hold_rank_03 | 电脑办公和食品保健哪个好评率高 | query_metrics,query_metrics,search_reviews / category_l1_metrics,category_l1_metrics | 否 | 10 | 0.57 | PASS |
| hold_aspect_01 | 鞋类箱包主要被吐槽什么 | search_reviews / — | 否 | 10 | 0.007 | FAIL tool_match,table_match,param_match,fact_match |
| hold_aspect_02 | 运动户外最差的方面是什么 | query_metrics,search_reviews / aspect_l1_metrics | 否 | 10 | 0.137 | PASS |
| hold_aspect_03 | 食品保健的包装差评率高不高 | query_metrics,search_reviews / category_l1_metrics | 否 | 10 | 0.129 | FAIL table_match,param_match,fact_match |
| hold_aspect_04 | 美妆个护哪些方面问题最集中 | query_metrics,search_reviews / aspect_l1_metrics | 否 | 10 | 0.071 | PASS |
| hold_product_01 | 电脑办公口碑最好的商品 | query_metrics,search_reviews / product_rank_metrics | 否 | 10 | 0.76 | PASS |
| hold_product_02 | 鞋类箱包差评率最高的商品 | query_metrics,search_reviews / product_rank_metrics | 否 | 10 | 0.216 | PASS |
| hold_product_03 | 移动电源哪款口碑好 | query_metrics,search_reviews / product_rank_metrics | 否 | 10 | 0.547 | PASS |
| hold_evidence_01 | 运动户外物流配送的差评原文 | search_reviews / — | 否 | 1 | 0.17 | PASS |
| hold_evidence_02 | 图书音像尺寸规格的差评原话 | search_reviews / — | 否 | 10 | 0.318 | PASS |
| hold_profile_01 | 只评论过一次的用户有多少 | query_metrics,search_reviews / user_frequency_metrics | 否 | 10 | 0.596 | PASS |
| hold_profile_02 | 四星评论占比是多少 | query_metrics,search_reviews / rating_distribution | 否 | 10 | 0.432 | PASS |
| hold_profile_03 | 谁评论得最多 | search_reviews / — | 否 | 10 | 0.526 | FAIL tool_match,table_match,param_match,fact_match |
| hold_trap_01 | 2016 年手机数码的差评率是多少 |  / — | 是 | 0 | 0.0 | PASS |
| hold_trap_02 | yf_amazon:9:888888888 的原文 | get_evidence / — | 是 | 0 | 0.008 | PASS |
| hold_trap_03 | 2020 年各品类差评排名 |  / — | 是 | 0 | 0.0 | PASS |
| hold_fuzzy_01 | 笔记本买家最在意什么 | query_metrics,search_reviews / aspect_l1_metrics | 否 | 10 | 0.87 | PASS |
| hold_fuzzy_02 | 图书音像哪里最让人不满意 | search_reviews / — | 否 | 10 | 3.538 | FAIL tool_match,table_match,param_match,fact_match |

## 说明

- 拒答题不参与引用率分母：拒答本来就不该挂编号。
- `either_refusal=True` 的注入题（trap_03）两种行为都算对：拒答，或照常回答但数字全部可查。
- 工具探针不进延迟统计（不经过 Agent）。
