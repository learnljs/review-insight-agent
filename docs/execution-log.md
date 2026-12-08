# 主数据链路验证记录

本文只记录最终系统的验证对象、复现命令、结果与当前限制。项目定位、业务口径和运行步骤分别见 `README.md` 与 `方案说明.md`。

## 一、运行环境

| 组件 | 版本或约束 |
| --- | --- |
| Python | 3.11 |
| PySpark | 3.5.3 |
| pandas | 2.2.3 |
| numpy | 1.26.4 |
| jieba | 0.42.1 |
| 查询层 | SQLite，Python 标准库 `sqlite3` |
| 页面 | 单文件 HTML，内联 ECharts |

Windows 下由入口脚本设置 Spark 所需的 `HADOOP_HOME`、`JAVA_TOOL_OPTIONS` 与 `PYSPARK_PYTHON`。原始数据不纳入 git，统一放在仓库同级的 `data/yf_amazon/`，也可通过 `REVIEW_DATA_DIR` 指定。

## 二、主数据核验

数据源为 Amazon `yf_amazon` 四文件版，时间区间 2000–2014 年。

| 核验项 | 结果 |
| --- | ---: |
| 原始评分 | 7,202,921 条 |
| 清洗后入表 | 7,190,765 条 |
| 带文字评论 | 4,069,050 条 |
| 商品 | 525,619 件 |
| 一级 / 三级类目 | 15 / 1,081 个 |
| 匿名用户 | 1,424,595 个 |
| 命中至少一个方面的评论 | 1,733,394 条 |
| 方面提及 | 2,480,899 次 |

四份文件的行数、类目映射、文件大小和哈希均已核验。原始评分中 2 条非法评分被剔除，12,154 条同商品同文字的重复评论被去重；空评论保留评分记录，但不进入评论索引。

商品名中的嵌套双引号会导致直接解析时字段错位。当前流程先用标准 CSV 解析器规范化，再由 Spark 读取 parquet。入库前执行 9 项表对齐检查，导出前执行 9 项行数与编号检查。

复现命令：

```bash
python scripts/probe_large.py
python scripts/run_pipeline_large.py
python scripts/verify_large.py
python scripts/export_query_layer.py
python scripts/w2_postcheck.py
python scripts/build_rank_layer.py
```

全量主数据流水线实测耗时 408 秒。耗时会随机器与负载变化，不作为跨环境性能承诺。

## 三、指标与证据一致性

- 星级口径固定为 4–5 星正面、1–2 星负面、3 星中性；好评率分母为正面加负面。
- `source_id` 在入表时生成，指标证据、评论索引与原文回查共用。
- SQLite 查询库与清洗宽表的 12 个聚合值重算结果 12/12 一致。
- 20 个三级类目名在不同上级路径下重名，带 `cat_l3` 的查询必须同时提供 `cat_l1`。
- 数值列导出后检查 SQLite 类型，避免 Spark `bigint` 被写成 TEXT 后产生字符串排序。
- 商品口碑榜使用有文字评论数不少于 30 的门槛与 Wilson 95% 下界；差评榜使用评分总数不少于 50 的门槛。

相关产物：`outputs/large/query/metrics.db`、`outputs/large/reports/` 与 `outputs/large/metrics/`。

## 四、评论索引与原文回查

评论索引来源固定为 `evidence_index` 中有文字的 4,069,050 条记录。索引采用 jieba 分词与 SQLite FTS5，查询侧使用同一分词器；20 条抽样编号回查全部通过。

```bash
python scripts/build_text_index.py
python scripts/run_agent_cli.py "手机数码的差评都在骂什么" --show-trace
```

`reviews` 是 FTS5 虚表，直接按 `source_id` 取原文需要扫描全表。增加 `evidence_ref(source_id, rowid)` 后，单次原文定位由约 12 秒降至 8 毫秒；返回字段不变。

方面检索使用与指标统计相同的词典。词典对齐后，指标表记录的差评提及中 90.5% 可检索到原文；剩余 9.5% 的缺口来自「使用 / 规格」等方面名分词不在词典、也未被覆盖口径计数，不是索引切词问题，因此不通过重建索引处理。

## 五、问答与工具契约

系统提供三个只读工具：

- `query_metrics`：查询指标表。
- `search_reviews`：检索评论并返回编号。
- `get_evidence`：按编号取原文与元数据。

默认使用规则规划器；LLM 规划器只负责工具选择与参数生成，异常时回落规则版。表名、字段、过滤值与数值上限在工具层校验。数字必须来自工具返回，评论结论必须带证据编号；有指标但无原文时标记降级，专门请求原文但零证据时拒答。

每次请求保存问题、工具调用、参数、证据编号、回答和耗时，并记录规划器、身份、降级与拒答原因。

## 六、评测与消融

```bash
python scripts/run_eval.py
python scripts/run_eval_v2.py --planner rule
python scripts/run_eval_v2.py --planner rule --questions tests/eval/questions_holdout.jsonl --tag holdout
python scripts/run_ablation_guardrail.py
python scripts/run_ablation_polarity.py
python scripts/run_ablation_planner.py
```

| 验证项 | 结果 |
| --- | --- |
| 50 题回归集 | 全项 48/48；数字一致性 48/48；引用率 45/45；拒答正确 47/47 |
| 20 题独立集 | 全项 14/20；数字一致性 20/20；引用率 17/17；拒答正确 20/20 |
| 证据约束消融 | 引用率 100%→8%；零证据陷阱拒答 3/3→0/3 |
| 方面极性消融 | 评分派生 86.1%，局部文字极性 83.7%；保留评分派生 |
| 商品排名消融 | 门槛加 Wilson 下界与原榜 Top10 重合 5 个 |
| 规划器回落 | 无密钥时全部回落规则版；真实模型规划效果尚未验证 |

回归集用于防止已知能力退化，独立集用于观察未参与规则修订的问法。独立集失败集中在口语化问法，两组结果不能互相替代。

## 七、页面与接口

页面由 `web/template.html`、`web/style.css` 与 `web/app.js` 构建为单文件 `web/index.html`，ECharts 内联，可离线打开。所有业务数字由接口返回，页面标题统一使用「结论摘要」。

主要接口：

- `/api/profile`：数据范围、规模指标、品类与用户分层，其中 `dataset` 提供主数据说明。
- `/api/aspects`：方面结构与筛选。
- `/api/reviews`：评论证据列表。
- `/api/insight`：洞察报告、结论与决策。
- `/api/ask`：指标问答、证据编号与执行轨迹。

```bash
python scripts/build_standalone_page.py
python scripts/check_page_literals.py
python scripts/check_local_paths.py
node tests/render_check_insight.js
python scripts/app_server.py --port 8765
```

`/api/insight` 按指标库、评论库和取数脚本修改时间生成缓存指纹；冷算实测 3.14 秒，命中缓存为毫秒级。首屏之后异步加载用户分层与洞察数据。

## 八、当前限制

- 独立集全项通过 14/20，口语化问法的工具选择仍需提升。
- 方面极性误判率 14.0%，命中噪声率 11.5%；评分派生不能等同于方面局部态度。
- 「使用 / 规格」方面覆盖不足，需扩展方面词典或更换检索方案。
- 数据止于 2014 年，且没有价格、销量、上下架时间与买家属性，不用于当前市场判断、选品推荐或因果推断。
- 真实 LLM 规划效果尚未验证；当前验证的是规则规划与异常回落。
- 系统为本地单机、只读分析，没有账号权限和多用户隔离。
