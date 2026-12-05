# 大样本流水线总账 · yf_amazon

> 模式 full｜原始评分 7,202,921 行｜本次进入清洗 7,202,921 行

## 闸门一 · 动工前验表对齐

- ratings_row_count_matches_official: PASS
- ratings_productId_unique_per_row: PASS
- products_productId_unique: PASS
- categories_catId_unique: PASS
- categories_name_not_empty: PASS
- links_productId_unique: PASS
- links_products_aligned: PASS
- all_catIds_resolved: PASS
- all_ratings_have_product: PASS
- **闸门一总校验: PASS**

## 四维度覆盖（非空行占比）

- name: 100.00%
- cat_l1: 100.00%
- cat_l2: 100.00%
- cat_l3: 99.78%
- timestamp: 100.00%

## 入库前的解析修复（有凭证）

- 发现的问题：products.csv 约 100 行商品名含嵌套双引号，Spark 直读会把书名片段错读进 catIds
- 处理方式：入库前用 Python 标准 csv 模块解析并写成 parquet，Spark 只读 parquet
- 规范化后行数：{'products': 525619, 'categories': 1175}（复用已有缓存：True）
- 规范化后类目链里的非数字项：0（应为 0）
- 评分表 / 对照表：纯 ASCII / 已验证行数一致，仍由 Spark 直读原始 CSV

## 各站凭证

- 00_ingest: 进 7,202,921 / 出 7,202,921 / 丢 0 — 采集落盘，四文件拼接后的宽表原样读入
- 01_validate_rating: 进 7,202,921 / 出 7,202,919 / 丢 2 — 评分必须是 1–5 星；0 星 / 无法解析的脏行丢弃（实测 2 条）
- 02_normalize: 进 7,202,919 / 出 7,202,919 / 丢 0 — 文本规整：去首尾空白、压缩连续空白（不丢行）
- 03_mark_empty: 进 7,202,919 / 出 7,202,919 / 丢 0 — 口径 A：空评论标记 has_comment=False，不丢弃
- 04_mark_long: 进 7,202,919 / 出 7,202,919 / 丢 0 — 长度 >10000 字标记 is_long=True，不丢弃
- 05_mask_pii: 进 7,202,919 / 出 7,202,919 / 丢 0 — 邮箱/手机号/长数字串脱敏（不丢行）
- 06_derive_dimensions: 进 7,202,919 / 出 7,202,919 / 丢 0 — 星级派生情感（4–5 正 / 1–2 负 / 3 中性）、时间戳派生年份（不丢行）
- 07_dedup: 进 7,202,919 / 出 7,190,765 / 丢 12,154 — 仅对有文字评论按 (商品, 文本) 去重，保留分片行号最小一条；空评论是独立评分事务，全部保留不参与去重
- 08_project: 进 7,190,765 / 出 7,190,765 / 丢 0 — 投影为统一 schema，供指标表与证据表共用

## 交付台 · 九张表

- category_l1_metrics: 15 行
- category_l3_metrics: 1,081 行
- product_metrics: 525,619 行
- year_metrics: 161 行
- evidence_index: 4,069,050 行
- aspect_l1_metrics: 120 行
- aspect_l3_metrics: 6,944 行
- aspect_product_metrics: 96,512 行
- aspect_evidence: 2,480,899 行

## 数字一致性校验（G3 前置）

- 清洗段 G1 全过: PASS
- 一级类目总账可加总: PASS
- 三级类目总账可加总: PASS
- 商品总账可加总: PASS
- 年度总账可加总: PASS
- 证据表 = 有文字评论数: PASS
- 方面证据 = 方面提及数: PASS
- 方面一级总账 = 方面提及数: PASS
- 四维度均非全空: PASS
- **总校验: PASS**

## 口径说明

- 好评率 = 正面 /（正面 + 负面）；4–5 星正面、1–2 星负面、3 星中性单独计数。
- 空评论按口径 A 不丢弃，进指标表、不进证据表与向量库。
- 身份证格式 `yf_amazon:{分片号}:{分片内行号}`，入库落盘后固化不再变化。
- 商品名为数据集原始英文标题，未翻译、未改写。
