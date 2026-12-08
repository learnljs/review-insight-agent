# 数据质量报告 · yf_amazon

## 清洗规则校验

- 01_row_chain_additive: PASS
- 02_drop_has_reason: PASS
- 03_source_id_traceable: PASS
- 04_clean_rules_executed: PASS
- **all_pass: PASS**

## 处理步骤行数

| 步骤 | 输入 | 输出 | 剔除 | 处理原因 |
| --- | --- | --- | --- | --- |
| 00_ingest | 7202921 | 7202921 | 0 | 读取四文件关联后的入库宽表 |
| 01_validate_rating | 7202921 | 7202919 | 2 | 非 1–5 星或无法解析的评分记录剔除 |
| 02_normalize | 7202919 | 7202919 | 0 | 去除首尾空白并压缩连续空白，不删除记录 |
| 03_mark_empty | 7202919 | 7202919 | 0 | 空评论标记 has_comment=False，保留评分记录 |
| 04_mark_long | 7202919 | 7202919 | 0 | 长度 >10000 字标记 is_long=True，保留记录 |
| 05_mask_pii | 7202919 | 7202919 | 0 | 邮箱、手机号与长数字串脱敏，不删除记录 |
| 06_derive_dimensions | 7202919 | 7202919 | 0 | 派生正面、负面、中性标签与年份，不删除记录 |
| 07_dedup | 7202919 | 7190765 | 12154 | 仅对有文字评论按 (商品, 文本) 去重，保留分片行号最小一条；空评论是独立评分事务，全部保留不参与去重 |
| 08_project | 7190765 | 7190765 | 0 | 转换为统一 schema，供指标表与评论证据共用 |

## 数据源信息

- 源文件: data/yf_amazon/ratings.csv
- SHA256: 9f10495a6084954c2ec3ea63bea6111010b214a1d66bda40d10e31526eef166e
- source_id 模式: `yf_amazon:{partition}:{row_in_partition}`