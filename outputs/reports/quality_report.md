# 数据质量报告 · online_shopping_10_cats

## G1 校验（重定义口径 A）

- 01_row_chain_additive: PASS
- 02_drop_has_reason: PASS
- 03_source_id_traceable: PASS
- 04_clean_rules_executed: PASS
- **all_pass: PASS**

## 逐层行数

| 步骤 | 入 | 出 | 丢弃 | 原因 |
| --- | --- | --- | --- | --- |
| 00_ingest | 62774 | 62774 | 0 | 采集落盘，原样读入 |
| 01_normalize | 62774 | 62774 | 0 | 文本规整：去首尾空白、压缩连续空白（不丢行） |
| 02_mark_empty | 62774 | 62774 | 0 | 口径 A：空评论标记 has_comment=False，不丢弃 |
| 03_mark_long | 62774 | 62774 | 0 | 长度 >10000 字标记 is_long=True，不丢弃 |
| 04_mask_pii | 62774 | 62774 | 0 | 邮箱/手机号/长数字串脱敏（不丢行） |
| 05_dedup | 62774 | 62756 | 18 | 按 (text, category) 完全去重，保留 row_index 最小的一条 |
| 06_project | 62756 | 62756 | 0 | 投影为统一 schema |

## 采集信息

- 源文件: H:\code\html_play\综合实习II\data\raw\online_shopping_10_cats.csv
- SHA256: f6c5b724122d8547b700ac4524898eb7e28abbee63f798e95a8faa408829afdb
- source_id 模式: `{dataset}:{row_index}`