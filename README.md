# 可追溯的电商评论洞察分析平台

对 720 万条公开电商评论做离线批处理，产出指标库与评论证据库；前端以指标看板呈现结论，问答入口按固定规则调用只读工具回答，**每个数字可回溯到指标表、每条结论可回溯到原始评论编号**。

面向两类问题，共用一套数据：消费者视角「哪款口碑好」、商户视角「这个类目买家最在意哪几个方面、哪款在这几方面表现最好」。

## 核心约束

| 约束 | 落地方式 |
| --- | --- |
| 数字只从指标表出 | 回答中的数值一律由 `query_metrics` 从 SQLite 指标库读出，模型不改写、不心算、不外推 |
| 结论必须挂评论编号 | 判断句必须附 `source_id`（`yf_amazon:{分片}:{行号}`），凭编号可回查原文 |
| 只归纳不造事实 | 方面抽取为规则词典；结论由指标表极值直接拼装，语言模型不参与数字生成 |

## 界面

自写前后端单页，ECharts 本地化，离线可演示。数据全部经后端 `/api/*` 现取，不内联静态快照。

- **数据看板**：结论摘要 → 四项规模指标 → 多维分析四阶段（品类概览 / 方面结构 / 评论原文 / 商品排名）→ 右侧指标问答栏。
- **洞察报告**：9 块编号卡（`01` 服务售后 / `01b` 方面情感构成 / `02` 品类痛点结构性差异 / `03` 活跃度与评分倾向 / `04` 三级类目口碑 / `05` 用户集中度 / `06` 类目内部异质性 / `07` 数据质量与口径 / `08` 品类×方面热力图），之后是**结论与决策**区：Q1 改进优先级四象限（差评率 × 提及量）、Q2 品类×方面交叉 Top5，以及 C1–C6 六张决策卡；每块标注来源表并可点开证据原文。
- **身份切换（消费者 / 商家·运营 / 厂家·产品）**：问答栏顶部三个身份页签。它只改变回答的开头定位、示例问法与末尾免责口径，**不改变工具调用、检索权重与任何数字**；身份随请求传给后端，非法值按「未选择」处理。
- **交互**：四项规模指标卡可点击下钻到对应钻取阶段（或选中差评率最高的类目）；品类/方面表带 Wilson 95% 差评率区间列（由已返回的差评数与样本量现算，纯展示）；表格统一支持点击表头排序、关键词搜索、分页、导出 CSV；品类图可导出 PNG；深浅两套主题切换并记忆偏好；窄屏下问答栏变为可上滑抽屉；术语处为悬浮气泡说明（挂在 `body` 上，不被卡片裁切）。
- 视觉为中性灰底 + 白面板 + 深海军蓝主色，语义色仅保留红（异常）与绿（通过）；表格数字右对齐、异常值红字。
- 指标问答的回答结构固定为「指标表 → 证据编号 → 执行轨迹」，提问不命中指标表时走拒答分支。

启动方式：

```bash
python scripts/app_server.py --port 8765     # 或双击仓库根目录的 启动评论洞察系统.bat
# 浏览器打开 http://127.0.0.1:8765
```

服务只监听 `127.0.0.1`。`/api/insight` 的结果落本地缓存（`outputs/large/query/insight_cache.json`），按指标库、评论库与取数脚本三者的 mtime 生成戳，任一变化即失效；服务启动时后台线程预热，冷算实测 **3.14 秒**，命中缓存为毫秒级。

## 数据规模与实测结果

主数据 yf_amazon 官方四文件版（2000–2014 年，15 个一级类目）：

| 项目 | 数值 |
| --- | --- |
| 评分事务 | 7,202,921 条进 → 7,190,765 条出（2 条脏评分 + 12,154 条重复文本被丢弃，逐条有因） |
| 有文字评论 | 4,069,050 条（占 56.5%），全量进评论检索索引与证据表 |
| 方面命中 | 1,733,394 条评论命中至少一个方面，累计 2,480,899 次提及 |
| 维度 | 一级类目 15 / 三级类目 1,081 / 商品 525,619 / 年份 161 |
| 用户 | 1,424,595 个匿名用户，人均评论 5.06 条 |
| 全量耗时 | 408 秒（PySpark 本地模式） |

流水线验收：闸门一 9 项、数字一致性 9 项、身份证回查 6 项全部 PASS。

主要结论（均取自指标表，可在页面点开原文）：

- 八个评价方面中，**服务售后差评率 21.42%**，是唯一超过 20% 的方面；其余七项落在 6.96%–8.88%。
- 一级类目中**服饰服装差评率 12.9%** 最高，但各类目好评率集中在 87%–92%，整体好评率不具备区分度，因此看板以差评率与方面结构为主排序。
- 三级类目两极：**图书音像/投资理财 18.70%** 最高，食品/保健/进口巧克力 3.64% 最低；图书音像内部极差 13.53 个百分点（50 个三级类目），说明一级类目均值会掩盖细分差异。
- 用户结构高度集中：**73.75% 的用户只在一个类目活动**；0.85% 的重度用户（50 次以上）贡献了 25.41% 的评论。

## 系统结构

```
原始四文件 ──► 入库登记 ──► 清洗（六工位）──► 宽表 ──► 维度落表 ──► 指标表 / 证据表
                 ▲ 闸门一（验表）                            ▲ 闸门二（出货校验）
                                                              │
                                     ┌────────────────────────┴───────────────────┐
                                     ▼                                            ▼
                          SQLite 指标库 metrics.db                     评论索引 review_index.db
                          （数字唯一来源，14 张表）                    （FTS5 全文索引，406.9 万条）
                                     │                                            │
                              query_metrics                                search_reviews
                                     └──────────────┬─────────────────────────────┘
                                                    ▼
                                          Agent（手写调度 + 护栏）
                                                    │  get_evidence（凭编号取原文）
                                                    ▼
                                        看板指标 / 问答回答 / 证据原文抽屉
```

- **六工位清洗**：入库登记 → 文本规整 → 空值标记 → 超长标记 → 脱敏 → 去重。前五站只记账不删行，第六站真删并逐条记录原因。
- **两道闸门**：动工前验三份表能否对齐（曾拦下 `products.csv` 约 100 行商品名嵌套引号导致类目错读的问题）；出货前验行数可加总、身份证无重复、证据表与有文字评论数一致。
- **双出口**：指标表出数字，证据表出原话，两边共用同一套 `source_id` 对齐。图表与 Agent 读同一批表，不写两套取数逻辑。

## 快速开始

**环境要求**：Python 3.11、JDK 11（Windows 下 Spark 还需 `winutils.exe`/`hadoop.dll`，已随仓库放在 `.hadoop/bin/`）。

```bash
# 推荐：一条命令建好环境（python 3.11 + jdk 11 + 四个依赖）
conda env create -f environment.yml
conda activate review-insight

# 或：已有 Python 3.11 环境时只装依赖
pip install -r requirements.txt

# 需要跑测试时
pip install -r requirements-dev.txt
```

依赖只有四项且版本锁定：`pyspark==3.5.3`、`pandas==2.2.3`、`numpy==1.26.4`、`jieba==0.42.1`。
`pyarrow` 不在依赖里——当前代码全仓没有 `import pyarrow`，且 `pyarrow>=16` 要求 `numpy>=2.0`，装上会直接让本项目的 `numpy 1.26.4` 无法工作；如需 DataFrame 级 parquet 读写请自行安装 `pyarrow<=15`。

`HADOOP_HOME`、`JAVA_TOOL_OPTIONS`、`PYSPARK_PYTHON` 三个变量由各 Spark 入口脚本在运行时自动设置并指向 `.hadoop/bin` 与当前解释器，**无需手动 export**；只需保证 `java -version` 是 11。

原始数据放在 `H:\code\html_play\综合实习II\data\`（不进版本库）：`yf_amazon/` 官方四文件、`raw/online_shopping_10_cats.csv` 6.2 万条小样本。

```bash
# W1 小样本全链路
python scripts/run_pipeline.py --dataset small

# W2 主数据全量（408 秒）
python scripts/probe_large.py
python scripts/run_pipeline_large.py
python scripts/verify_large.py
python scripts/export_query_layer.py

# W2 收尾：丢弃分布 / 排名可分性 / 跨库对账，商品可信榜派生
python scripts/w2_postcheck.py
python scripts/build_rank_layer.py

# W3 文本出口与三工具：建索引（约 13 分钟）、命令行问答、评测
python scripts/build_text_index.py
python scripts/run_agent_cli.py "手机数码的差评都在骂什么" --show-trace
python scripts/run_eval.py                     # 12 题协议回归：只测引用率 / 数字一致性
python scripts/run_eval_v2.py --planner rule   # 50 题正确性评测：带期望表 / 参数 / facts 比对

# 真实模型规划（T07）：没有 key 或调用失败会自动回落规则版，trace 记回落原因
#   set LLM_API_KEY=...  （只走环境变量，不写进代码）
python scripts/run_agent_cli.py "哪个品类差评最多" --planner llm --model gpt-4o-mini
python scripts/run_eval.py --planner llm
python scripts/run_ablation_planner.py          # 规则 vs LLM 对比表

# W4 消融
python scripts/run_ablation_guardrail.py
python scripts/run_ablation_polarity.py

# 页面：构建单文件产物（内联 ECharts）→ 自检 → 起服务
python scripts/build_standalone_page.py
python scripts/check_page_literals.py      # 防回归：页面源码不许写死业务数字
node tests/render_check_insight.js         # 需 node：证明「数据变 → 页面文字变」
python scripts/app_server.py --port 8765
```

## 交付物

**指标库** `outputs/large/query/metrics.db`

| 表 | 行数 | 用途 |
| --- | --- | --- |
| `category_l1_metrics` | 15 | 一级类目总账 |
| `category_l3_metrics` | 1,081 | 三级类目总账 |
| `product_metrics` | 525,619 | 商品总账 |
| `year_metrics` | 161 | 年度总账 |
| `aspect_l1_metrics` | 120 | 一级类目 × 方面 |
| `aspect_l3_metrics` | 6,944 | 三级类目 × 方面 |
| `aspect_product_metrics` | 96,512 | 商品 × 方面 |
| `product_rank_metrics` | 525,619 | 商品可信榜（Wilson 95% 下界 + 样本门槛） |
| `_metric_definitions` | 10 | 口径说明，回答中的定义从此读取 |
| `user_*` / `rating_distribution` | 5 张 | 顾客画像扩展表（活跃度分层、忠诚度、星级分布、用户明细、用户×类目） |

**评论索引** `outputs/large/query/review_index.db`：4,069,050 条，jieba 分词 + SQLite FTS5，含 `evidence_ref` 编号映射表（按 `source_id` 取原文 8 毫秒）。

**报告** `outputs/large/reports/`：闸门总账、质量报告、验收报告、口碑结论、收尾对账、可信榜、方面极性抽检与判读结论、文本索引说明、评测与消融（`eval/`）、每次问答的 trace（`logs/trace/*.json`）。

## 评测

| 实验 | 结果 |
| --- | --- |
| 12 题标准评测（协议回归） | 引用率 100%、数字一致性 100% |
| 50 题正确性评测（规则版） | 工具命中 41/48、表命中 20/33、事实 6/32、引用 44/45、拒答 46/47、数字一致性 48/48、陷阱题 5/6；失败集中在 4 类根因，见 `outputs/large/reports/eval/eval_v2.md` |
| 50 题 rule vs llm（无 key） | 48 题全部回落规则版（原因：未配置 `LLM_API_KEY`），各项指标与 rule 版逐项相同，见 `eval_v2_llm.md` |
| 有 / 无证据链护栏 | 常规题挂编号 12/12 → 1/12；无证据陷阱题正确拒答 3/3 → 0/3 |
| 商品榜门槛 + Wilson vs 旧榜 | Top10 重合 5 个 |
| 星级派生 vs 局部极性 | 有效集一致率 86.1% vs 83.7%，局部规则误伤 6 条好评，按预设门槛否决改造 |
| 规则版 vs LLM 规划器 | 无 key 时 12/12 题回落规则版、工具序列一致 12/12（回落等价性已验；真实 LLM 对比待配置密钥后重跑） |
| 检索命中率与纯度（30 组合 × 4 臂） | A 臂（方面词 + `aspect` 过滤）方面词典命中 97.0%、类目/差评纯度 100%（由 SQL 过滤保证，非检索成绩）；去掉类目过滤的 D 臂类目纯度 8.0%、差评纯度 56.0%；轻量 rerank 命中 52.0% → 84.3%。口径是「命中率/纯度」，不是 recall，见 `outputs/large/reports/eval/retrieval_eval.md` |

## 目录

```
config/            路径、清洗规则、数据集切换
src/data_layer/    small 与 large 两套独立实现：采集、清洗、指标表、质量报告、方面转换
src/tools/         Function Calling 三工具：query_metrics / search_reviews / get_evidence
src/agent/         手写调度、证据链护栏、可插拔模型接口、规则版与 LLM 规划器
src/eval/          评测与消融规则
scripts/           运行入口：probe / pipeline / verify / export / postcheck / rank / index / server
web/               前端源码（template.html + style.css + app.js）与构建产物 index.html
tests/             W1 验收、方面口径等价性验证、页面渲染自检（node）、`eval/questions.jsonl` 50 题题库
outputs/           W1 指标表、报告、日志
outputs/large/     W2/W3 指标库、评论索引、报告、trace
docs/              执行日志与报告（docs/screenshots/ 放页面截图）
```

## 运维

- **trace 轮转**：`python scripts/prune_traces.py`（演练，只打印不删）/ 加 `--apply` 真删。默认保留最近 200 条且不早于 30 天，只处理 `outputs/large/logs/trace/` 直接子级的 `*.json`；幂等，可重复执行。
- **索引中间产物已清理**：`data/interim/large/text_index_stage/`（Spark 分片，1.39 GB / 4,069,050 行）只是 `build_text_index.py` 的临时落盘目录，已删除以释放空间。查询用的是 `outputs/large/query/review_index.db`，不受影响；确需重建索引时重跑 `python scripts/build_text_index.py`，该目录会自动重新生成，约 13 分钟。

## 口径要点

完整口径、字段定义、工具校验规则与决策记录见 **[方案说明.md](方案说明.md)**。常用几条：

- **情感派生**：4–5 星正面、1–2 星负面、3 星中性单独计数；`positive_rate = positive / (positive + negative)`，中性不进分母。
- **去重**：空评论是独立评分事务，全部保留、不参与去重；只对有文字评论按（商品, 文本）去重。
- **置信门槛**：总账表 `total ≥ 5`、方面表 `mentions ≥ 5`、商品榜有文字评论 `≥ 30` 条，不足不进排名。
- **三级类目名全局不唯一**（20 个名称在多条上级路径下重名），带 `cat_l3` 的查询必须同时带 `cat_l1`。
- **商品名为数据集原始英文标题**，未翻译、未改写；数据集自身的商品类目标注存在噪声，页面按原样展示、不人工纠正。

## 已知局限

- **有指标、但检索零召回时会标注为「降级输出」**：例如「机票/充值/票务/虚拟」这类有评分、但检索词在该类目评论文本里命不中的组合，回答只给指标，页面顶部标「降级输出：仅有指标，没有可回查的原文编号」，不冒充有证据；评测里单列为「降级」，不并进通过率。
- **身份切换只是口径层**：三类身份只决定回答的开头定位、示例问法与免责文字，不改变工具调用、检索权重、数字与排序。它解决的是「同一份数据按消费者 / 商家 / 厂家的关注点怎么表述」，不构成个性化推荐。
- **数据只覆盖 2000–2014 年**：所有结论描述的是这段历史区间的公开评论，不外推到当前市场；早期年份样本极少（2000 年仅 18 条），因此不做时间趋势图，避免被误读为口碑逐年改善。
- 公开数据集只有匿名 `userId`，无昵称；页面「代表发言」取自该用户的真实评论标题，不是昵称。
- 情感由整体星级派生，不逐方面判断；200 条人工判读实测极性误判率 14.0%，属已披露的口径误差。
- 方面抽取为关键词规则，存在命中噪声（200 条抽检中 11.5% 属「命中但未评价该方面」）。
- 问答默认为规则版规划器（无需密钥、可复现），语义理解能力有限；接入真实模型时按同一工具签名替换即可。

## 文档

- `README.md`（本文）——项目概况、运行方式、交付物与结果，面向展示。
- `方案说明.md`——问题定义、口径、字段与工具契约（附录 A）、方面极性判读标准与实测（附录 B）、AI 辅助逐环节记录（附录 C）、界面演进、技术取舍、决策记录与证据状态。
- `outputs/large/reports/`——所有跑批凭证与评测报告，与代码严格一致。

## AI 辅助说明

项目全程使用 AI 辅助编程，代码以 AI 生成为主（约 85–90%），人工负责口径拍板、结论判断与验收；逐环节的参与范围见方案说明附录 C。数据处理全链路不含大模型：方面抽取是规则词典，结论直接从指标表读出；语言模型仅用于把数据讲成自然语言，且不允许引入表外事实。
