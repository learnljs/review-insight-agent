# 执行日志

> 配套：`项目提升计划.md`（任务卡与验收）、`docs/execution-log.md`（本文件，逐任务记录）
> 纪律：一个任务一个提交；命令与输出照抄，不补写未执行的步骤；查不到的事实写"未验证"。

---

## T00 环境预检与基线记录

- **日期**：2026-12-05
- **执行者**：WorkBuddy（执行 Agent）
- **任务卡**：`项目提升计划.md` §5 T00
- **结论**：**现有系统可跑，基线已记录**；未改任何源码，未重跑流水线，未改 W2 清洗口径。

### 1. 仓库状态（改动前）

命令（`H:\code\html_play\综合实习II\review-insight-agent`）：

```bash
git rev-parse --show-toplevel
git status --short
git ls-files . | wc -l
```

输出：

```
H:/code/html_play
?? ./                      # 整个 review-insight-agent/ 在父仓库中未跟踪
0                          # 本目录跟踪文件数 0，符合"独立仓库尚未建立"的现状
```

> 与《项目现状梳理》§七"独立代码仓库：尚未建立"一致。

### 2. 解释器与依赖版本

命令：

```bash
"H:/someSoftware/Anaconda/anaconda/envs/review-insight/python.exe" -c \
  "import sys,pandas,numpy,pyspark,jieba;print(sys.version.split()[0],pandas.__version__,numpy.__version__,pyspark.__version__,jieba.__version__)"
```

输出：

```
python 3.11.18
pandas 2.2.3
numpy 1.26.4
pyspark 3.5.3
jieba 0.42.1
```

> 与计划 §1.1 记录完全一致。**未 import pyarrow**（已知与 numpy 1.26.4 冲突，T02 处理），本次不验。

### 3. 双库行数与体积

命令（`sqlite3` 直查，Python 3.11 标准库）：

```python
import sqlite3
c = sqlite3.connect("outputs/large/query/metrics.db")
print(len(c.execute("select name from sqlite_master where type='table'").fetchall()))
print(c.execute("select count(*) from category_l1_metrics").fetchone()[0])
print(c.execute("select count(*) from product_rank_metrics").fetchone()[0])
c2 = sqlite3.connect("outputs/large/query/review_index.db")
print(c2.execute("select count(*) from reviews").fetchone()[0])
```

输出：

```
tables: 14
['_metric_definitions','aspect_l1_metrics','aspect_l3_metrics','aspect_product_metrics',
 'category_l1_metrics','category_l3_metrics','product_metrics','product_rank_metrics',
 'rating_distribution','user_category_metrics','user_frequency_metrics','user_loyalty_metrics',
 'user_profile_metrics','year_metrics']
category_l1_metrics: 15
product_rank_metrics: 525619
reviews: 4069050
```

体积（`ls -la outputs/large/query/`）：

| 文件 | 字节 |
| --- | --- |
| `metrics.db` | 273,162,240（260.5 MB） |
| `review_index.db` | 2,319,675,392（2,212.2 MB） |
| `insight_cache.json` | 40,302 |

索引库表清单：`reviews / reviews_content / reviews_data / reviews_docsize / reviews_idx / reviews_config`（FTS5 虚表及其影子表）、`evidence_ref`（4,069,050 行）、`index_meta`（7 行）。

**发现（记入 T03 待改）**：`aspect_evidence`（2,480,899 行）实际是 **parquet 中间产物** `outputs/large/metrics/aspect_evidence`（该目录共 740MB），**不在 `review_index.db` 里**。`项目现状梳理.md` §二 把 `aspect_evidence` 写在 `review_index.db` 名下，属表述错误；`方案说明.md:127` 也把它列在库表位置。T03 一并订正。

### 4. 评测基线（12 题）

命令：

```bash
"$py" scripts/run_eval.py
```

输出（尾部）：

```
[评测] 引用率 100% | 数字一致性 100% | 报告 .../outputs/large/reports/eval/eval_report.md
```

`eval_results.json` 汇总：

```json
{"total_questions":12,"rejected":0,"with_evidence":12,
 "citation_rate":1.0,"orphan_number_questions":0,
 "digit_consistency_rate":1.0,"elapsed_sec":3.2}
```

- 耗时 wall clock **3.5 秒**（`time` 计量）。
- **拒答 0 题**：评测集 12 题里没有真正的"无证据陷阱题"（含 `Books 类目的好评率`、`筛选差评看看` 也未触发拒答）。这与 T08 的判断一致——旧评测集只测协议，不测正确性。
- 跑前已把旧结果备份到 `_archive/baseline_20261205/eval_{report.before.md,results.before.json}`，避免覆盖历史凭证。

### 5. 页面构建基线

命令：

```bash
"$py" scripts/build_standalone_page.py
stat -c '%s' web/index.html
```

输出：

```
单文件已生成: web/index.html (1134 KB)
1181679
```

> 构建后字节数与改动前完全相同（1,181,679 B），说明构建可复现；与《项目现状梳理》§三记录的 1,181,679 一致。

### 6. 接口基线（测试服务 8799，只监听 127.0.0.1）

启动：`"$py" scripts/app_server.py --port 8799`（后台进程，未占用用户可能在用的 8765）。
请求：`curl -s -o resp_<name>.json -w '%{http_code}|%{time_total}|%{size_download}'`，响应体存 `_archive/baseline_20261205/`。

| 接口 | 状态码 | 耗时(s) | 响应字节 | 内容校验 |
| --- | --- | --- | --- | --- |
| `GET /api/categories` | 200 | 5.129 | 4,067 | `categories` 15 条，含 `cat_l1/total/positive/negative/positive_rate` |
| `GET /api/aspects?cat_l1=手机/数码` | 200 | 0.010 | 1,304 | `aspects` 8 条，首条 `服务售后 mentions=14,261 negative_rate=0.3674` |
| `GET /api/negatives?cat_l1=手机/数码&aspect=服务售后&limit=5` | 200 | 1.034 | 2,593 | `reviews` 5 条，首条 `source_id=yf_amazon:0:211811` |
| `GET /api/top-products?cat_l1=手机/数码&limit=5` | 200 | 0.097 | 2,263 | `products` 5 条，首条 `product_id=119465` |
| `GET /api/evidence?source_id=yf_amazon:5:748549` | 200 | 0.028 | 542 | `evidence` 命中，rating=1、label=0、cat_l1=其他、year=2012，原文完整 |
| `GET /api/insight`（命中缓存） | 200 | 0.005 | 40,244 | 25 个字段：`category_bad/l3_worst/l3_best/category_pain/activity/…` |
| `GET /api/profile` | 200 | 0.563 | 4,781 | `frequency/loyalty/rating_dist/category_share/typical_users/mapped_reviews` |
| `POST /api/ask {"question":"哪个品类差评最多"}` | 200 | 0.068 | 4,754 | `rejected=false`、`evidence_ids` 5 条、`tool_calls`/`consistency`/`role` 齐全 |

**insight 冷启动说明**：首次请求 0.005s 是因为命中了 12-04 18:01 的 `insight_cache.json`（缓存戳校验通过）。为拿到真实数字，另做了一次冷验证：

1. 备份并移走 `insight_cache.json`；
2. 重启服务 → 启动线程 `_warm_insight` 预先重建，请求仍走内存，故请求侧仍是 0.022s（**这个 0.022s 不代表构建耗时**）；
3. 单独计时取数脚本：`build_payload()` **3.14 秒**、返回 25 个字段；
4. 重建出的 `insight_cache.json` 40,302 B，sha256 `4dc6b3d4c423…c3ca49`，与备份**逐字节相同**（旧缓存同哈希）。

> 即：取数脚本当前 3.14 秒可算完且结果稳定；计划 §5 T00 注意里写的"冷启动 30–60 秒"是旧记录，本次未复现（已优化 + 启动预热）。后续 T04 依赖 `INSIGHT_DATA` 时以 3.14s 为准。

### 7. 服务收尾

- `TaskStop` 终止后台进程后 `netstat -ano | grep ':8799'`：仅剩 `TIME_WAIT` 连接残留，**无 LISTENING**。
- `netstat -ano | grep ':8765'`：无输出，用户端口未被占用。

### 8. 基线汇总（8 项）

| # | 项 | 基线值 |
| --- | --- | --- |
| 1 | 仓库状态 | 父仓库未跟踪，本目录 0 跟踪文件 |
| 2 | 依赖版本 | python 3.11.18 / pandas 2.2.3 / numpy 1.26.4 / pyspark 3.5.3 / jieba 0.42.1 |
| 3 | 指标库 | 14 表、15 个一级类目、525,619 行商品榜、260.5MB |
| 4 | 索引库 | 4,069,050 条评论、`evidence_ref` 4,069,050、2,212.2MB |
| 5 | 评测 | 12 题、引用率 100%、数字一致性 100%、拒答 0、3.5s |
| 6 | 页面 | `web/index.html` 1,181,679 B，重建后同值 |
| 7 | 接口 | 8 个全 200（见 §6） |
| 8 | insight 取数 | `build_payload()` 3.14s、25 字段、缓存重建逐字节一致 |

### 9. 遗留与交接

- 本次只读，无源码改动；`outputs/large/reports/eval/` 与 `insight_cache.json` 被重新生成（内容可复现，旧版已备份到 `_archive/baseline_20261205/`）。
- `outputs/large/logs/trace/` 由本次评测与 `POST /api/ask` 新增 trace，193 → 206（实测 `ls | wc -l`），T06 统一轮转。
- 待办给后续任务：
  - T03：订正 `aspect_evidence` 的存放位置表述；订正 `服饰服装` 被写作 `服饰物流`；`1.08MB → 1,181,679 B`。
  - T04：`category_pain` 实际覆盖 6 个品类，名称依次为 `手机/数码、电脑/办公、美妆个护、服饰服装、家居生活、图书音像`（任务卡里写的是"服饰物流"，按代码实际为"服饰服装"）。
  - T06：清 trace、清 `data/interim/large/text_index_stage/`。
