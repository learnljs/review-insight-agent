# 主数据处理报告 · yf_amazon

> 模式 full｜原始评分 7,202,921 行｜本次进入清洗 7,202,921 行

## 处理前表对齐校验

- ratings_row_count_matches_official: PASS
- ratings_productId_unique_per_row: PASS
- products_productId_unique: PASS
- categories_catId_unique: PASS
- categories_name_not_empty: PASS
- links_productId_unique: PASS
- links_products_aligned: PASS
- all_catIds_resolved: PASS
- all_ratings_have_product: PASS
- **处理前校验总计: PASS**

## 四维度覆盖（非空行占比）

- name: 100.00%
- cat_l1: 100.00%
- cat_l2: 100.00%
- cat_l3: 99.78%
- timestamp: 100.00%

## 入库前解析规范化

- 发现的问题：products.csv 约 100 行商品名含嵌套双引号，Spark 直接读取会将书名片段误写入 catIds
- 处理方式：入库前用 Python 标准 csv 模块解析并写成 parquet，Spark 只读 parquet
- 规范化后行数：{'products': 525619, 'categories': 1175}（复用已有缓存：True）
- 规范化后类目链里的非数字项：0（应为 0）
- 评分表 / 对照表：纯 ASCII / 已验证行数一致，仍由 Spark 直读原始 CSV

## 处理步骤与行数

- 00_ingest: 输入 7,202,921 / 输出 7,202,921 / 剔除 0 — 读取四文件关联后的入库宽表
- 01_validate_rating: 输入 7,202,921 / 输出 7,202,919 / 剔除 2 — 非 1–5 星或无法解析的评分记录剔除
- 02_normalize: 输入 7,202,919 / 输出 7,202,919 / 剔除 0 — 去除首尾空白并压缩连续空白，不删除记录
- 03_mark_empty: 输入 7,202,919 / 输出 7,202,919 / 剔除 0 — 空评论标记 has_comment=False，保留评分记录
- 04_mark_long: 输入 7,202,919 / 输出 7,202,919 / 剔除 0 — 长度 >10000 字标记 is_long=True，保留记录
- 05_mask_pii: 输入 7,202,919 / 输出 7,202,919 / 剔除 0 — 邮箱、手机号与长数字串脱敏，不删除记录
- 06_derive_dimensions: 输入 7,202,919 / 输出 7,202,919 / 剔除 0 — 派生正面、负面、中性标签与年份，不删除记录
- 07_dedup: 输入 7,202,919 / 输出 7,190,765 / 剔除 12,154 — 仅对有文字评论按 (商品, 文本) 去重，保留分片行号最小一条；空评论是独立评分事务，全部保留不参与去重
- 08_project: 输入 7,190,765 / 输出 7,190,765 / 剔除 0 — 转换为统一 schema，供指标表与评论证据共用

## 输出表与行数

- category_l1_metrics: 15 行
- category_l3_metrics: 1,081 行
- product_metrics: 525,619 行
- year_metrics: 161 行
- evidence_index: 4,069,050 行
- aspect_l1_metrics: 120 行
- aspect_l3_metrics: 6,944 行
- aspect_product_metrics: 96,512 行
- aspect_evidence: 2,480,899 行

## 数字一致性校验

- 清洗校验: PASS
- 一级类目汇总一致: PASS
- 三级类目汇总一致: PASS
- 商品汇总一致: PASS
- 年度汇总一致: PASS
- 证据表 = 有文字评论数: PASS
- 方面证据 = 方面提及数: PASS
- 方面一级汇总 = 方面提及数: PASS
- 四维度均非全空: PASS
- **总校验: PASS**

## 口径说明

- 好评率 = 正面 /（正面 + 负面）；4–5 星正面、1–2 星负面、3 星中性单独计数。
- 空评论保留评分并进入指标表，不进入评论证据表与全文索引。
- 评论编号格式 `yf_amazon:{分片号}:{分片内行号}`，入库落盘后固化不再变化。
- 商品名为数据集原始英文标题，未翻译、未改写。
