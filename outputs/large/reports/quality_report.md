# 数据质量报告 · yf_amazon

## G1 校验（重定义口径 A）

- 01_row_chain_additive: PASS
- 02_drop_has_reason: PASS
- 03_source_id_traceable: PASS
- 04_clean_rules_executed: PASS
- **all_pass: PASS**

## 逐层行数

| 步骤 | 入 | 出 | 丢弃 | 原因 |
| --- | --- | --- | --- | --- |
| 00_ingest | 7202921 | 7202921 | 0 | 采集落盘，四文件拼接后的宽表原样读入 |
| 01_validate_rating | 7202921 | 7202919 | 2 | 评分必须是 1–5 星；0 星 / 无法解析的脏行丢弃（实测 2 条） |
| 02_normalize | 7202919 | 7202919 | 0 | 文本规整：去首尾空白、压缩连续空白（不丢行） |
| 03_mark_empty | 7202919 | 7202919 | 0 | 口径 A：空评论标记 has_comment=False，不丢弃 |
| 04_mark_long | 7202919 | 7202919 | 0 | 长度 >10000 字标记 is_long=True，不丢弃 |
| 05_mask_pii | 7202919 | 7202919 | 0 | 邮箱/手机号/长数字串脱敏（不丢行） |
| 06_derive_dimensions | 7202919 | 7202919 | 0 | 星级派生情感（4–5 正 / 1–2 负 / 3 中性）、时间戳派生年份（不丢行） |
| 07_dedup | 7202919 | 7190765 | 12154 | 仅对有文字评论按 (商品, 文本) 去重，保留分片行号最小一条；空评论是独立评分事务，全部保留不参与去重 |
| 08_project | 7190765 | 7190765 | 0 | 投影为统一 schema，供指标表与证据表共用 |

## 采集信息

- 源文件: H:\code\html_play\综合实习II\data\yf_amazon\ratings.csv
- SHA256: 9f10495a6084954c2ec3ea63bea6111010b214a1d66bda40d10e31526eef166e
- source_id 模式: `yf_amazon:{partition}:{row_in_partition}`