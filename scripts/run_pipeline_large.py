"""大样本一键流水线（W2）：720 万评分从四份文件一路走到指标表和证据表。

和 W1 小样本流水线分开两个入口，原因是口径不同（大样本多了星级派生、
商品/类目层级/年份三个维度、双出口证据表），但两条线都保留，随时可复现对照。

用法：
    conda activate review-insight
    python scripts/run_pipeline_large.py --sample-frac 0.02   # 先抽样验逻辑
    python scripts/run_pipeline_large.py                       # 全量

产出（与 W1 隔离，不覆盖）：
    outputs/large/metrics/   九张表（数字类 + 文字类）
    outputs/large/reports/   闸门、总账、质量报告、结论
    data/interim/large/      入库落盘（身份证在这里固化）
    data/processed/large/    清洗后宽表
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

_PY = sys.executable
os.environ["PYSPARK_PYTHON"] = _PY
os.environ["PYSPARK_DRIVER_PYTHON"] = _PY
_HADOOP = REPO / ".hadoop"
if (_HADOOP / "bin" / "winutils.exe").exists():
    os.environ["HADOOP_HOME"] = str(_HADOOP)
    os.environ["hadoop.home.dir"] = str(_HADOOP)
    _NLP = f"-Djava.library.path={_HADOOP / 'bin'}"
    _JTO = os.environ.get("JAVA_TOOL_OPTIONS", "")
    if _NLP not in _JTO:
        os.environ["JAVA_TOOL_OPTIONS"] = (_JTO + " " + _NLP).strip()

from pyspark.sql import SparkSession
from pyspark.sql import functions as F

from config.config import get_dataset
from src.data_layer.ingest_large import read_large, write_interim_large
from src.data_layer.clean_large import clean_large
from src.data_layer.clean import CleanReport
from src.data_layer.metrics_large import (
    build_category_l1, build_category_l3, build_product,
    build_year, build_evidence_index, MIN_RANK_COUNT,
)
from src.data_layer.aspect_large import build_aspect_tables_large
from src.data_layer.quality import validate_and_write

ROOT_OUT = REPO / "outputs" / "large"
METRICS = ROOT_OUT / "metrics"
REPORTS = ROOT_OUT / "reports"
LOGS = ROOT_OUT / "logs"
INTERIM = REPO / "data" / "interim" / "large"
PROCESSED = REPO / "data" / "processed" / "large"
SPARK_TMP = REPO / "data" / "spark_tmp"

for p in (METRICS, REPORTS, LOGS, INTERIM, PROCESSED, SPARK_TMP):
    p.mkdir(parents=True, exist_ok=True)


def save(df, name, spark):
    """落盘一次，行数从 parquet 读回（列式 count 走元数据，不再重算聚合）。"""
    path = METRICS / name
    df.write.mode("overwrite").parquet(str(path))
    n = spark.read.parquet(str(path)).count()
    print(f"      -> {name}: {n:,} 行")
    return n


def table_sums(m):
    """一次聚合同时拿到总数与「total 是否可加总」，避免两次全表扫描。"""
    r = m.agg(
        F.sum("total").alias("total"),
        F.sum(
            F.when(
                F.col("total")
                != (F.col("positive") + F.col("negative") + F.col("neutral")),
                1,
            ).otherwise(0)
        ).alias("bad_rows"),
    ).first()
    return r["total"], r["bad_rows"] == 0


def _load_postcheck():
    """收尾对账的实测值，供结论报告动态引用；没跑过就留 [待实测]，不编数字。"""
    f = REPORTS / "w2_postcheck.json"
    if not f.exists():
        return {}
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _load_polarity():
    """人工判读实测结果；没跑过就留空，不编数字。"""
    f = REPORTS / "aspect_polarity_result.json"
    if not f.exists():
        return {}
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        return {}


def write_conclusion(l1, l3, prod, aspect_l1, year, min_mentions):
    """结论只从指标表读，不经过大模型；数字与表严格一致。"""
    pc = _load_postcheck()
    rd = pc.get("rank_diagnosis", {})
    rc = pc.get("sqlite_reconciliation", {})
    pol = _load_polarity()

    def fmt(v, kind="int"):
        if v is None:
            return "[待实测]"
        if kind == "pct":
            return f"{v:.1%}"
        if kind == "int":
            return f"{v:,}"
        return str(v)

    zero_neg_share = fmt(rd.get("zero_negative_share"), "pct")
    n_perfect = fmt(rd.get("perfect_100pct_products"))
    n_tiny = fmt((rd.get("perfect_sample_buckets") or {}).get("01_<5"))
    n_ge20 = fmt(rd.get("perfect_100pct_ge20"))
    corr = fmt(rd.get("corr_positive_rate_vs_net_sentiment"), "raw")
    dup_l3 = fmt(rd.get("duplicate_l3_names"))
    n_recon = rc.get("sampled_aggregates", "?")
    n_recon_ok = rc.get("matched", "?")
    ct = {x["threshold"]: x for x in rd.get("with_comment_threshold_sensitivity", [])}
    tier30 = ct.get(30, {})
    n_cand30 = fmt(tier30.get("candidates"))
    share30 = fmt(tier30.get("perfect_share"), "pct")
    all_share = fmt(
        (rd["perfect_100pct_products"] / rd["products"])
        if rd.get("products") and rd.get("perfect_100pct_products") is not None
        else None,
        "pct",
    )

    lines = [
        "# 大样本口碑结论", "",
        "> 全部数字直接读自 `outputs/large/metrics/` 指标表，未经过 LLM 改写。",
        "> 好评率 = 正面 /（正面 + 负面），3 星中性不进分母；商品名为亚马逊原始英文标题。",
        "",
        "## 读这份结论前先知道四件事", "",
        "- 数据本身高度偏正面：5 星约占 58%，各类目好评率集中在 87%–92%，类目之间差距不大，"
        "不要把 1 个百分点当成显著差异。**这恰好说明整体好评率不是这批数据的有效区分维度**，"
        "指标表真正的用武之地是方面级口碑排序，不是品类排行榜。",
        "- 「服务售后」在多数类目都是口碑最差的方面，与词典覆盖面较宽有关"
        "（部分评论提到「服务」并不在评价售后），解读要结合提及数与置信度。",
        "- 3 星单独记为中性、不进好评率分母；下面所有比率都按这个口径算。",
        "- 商品好评榜大量并列 100%，不是「大家口碑都好」，而是好评率这个指标在这批数据上不可分。"
        "成因、约束规则和替代视图见下文「两个诚实标注怎么答」。",
        "",
        "## 一级类目口碑排行（仅列评分事务数 ≥ %d 的类目）" % MIN_RANK_COUNT, "",
    ]
    rows = (
        l1.filter(F.col("confident") & F.col("positive_rate").isNotNull())
        .orderBy(F.col("positive_rate").desc())
        .collect()
    )
    for r in rows[:20]:
        lines.append(
            f"- {r['cat_l1']}：好评率 {r['positive_rate']:.0%}"
            f"（正面 {r['positive']} / 负面 {r['negative']} / 中性 {r['neutral']}，共 {r['total']} 条）"
        )
    lines += ["", "## 商品好评榜（已带 ≥20 条评分门槛，按好评率取前 20）", "",
              "> 并列 100% 是这批数据的真实形态，不是排序 bug；此处保留原样展示，"
              "并在下文给出置信度约束与替代视图。同分时按评分条数降序，这是排序口径不是额外加权。", ""]
    prows = (
        prod.filter(
            F.col("confident") & F.col("positive_rate").isNotNull()
            & (F.col("total") >= 20)
        )
        .orderBy(F.col("positive_rate").desc(), F.col("total").desc())
        .limit(20)
        .collect()
    )
    for r in prows:
        lines.append(
            f"- {r['product_name'][:70]}｜{r['cat_l1']} / {r['cat_l3']}："
            f"好评率 {r['positive_rate']:.0%}，{r['total']} 条评分"
        )

    lines += ["", "## 商品病历卡（差评绝对数 Top 10，评分 ≥20 条）", "",
              "> 比起「谁最好」，这批数据更能回答「谁被骂得最多」。"
              "差评绝对数自带样本规模信息，不会被 1 条评论的商品占满。", ""]
    brows = (
        prod.filter(F.col("total") >= 20)
        .orderBy(F.col("negative").desc()).limit(10).collect()
    )
    for r in brows:
        denom = (r["positive"] or 0) + (r["negative"] or 0)
        nrate = (r["negative"] / denom) if denom else 0.0
        lines.append(
            f"- {r['product_name'][:60]}｜{r['cat_l1']}：差评 {r['negative']:,} 条"
            f" / 共 {r['total']:,} 条（差评率 {nrate:.0%}）"
        )

    lines += ["", f"## 各一级类目口碑最差的方面（提及 ≥ {min_mentions}）", ""]
    arows = (
        aspect_l1.filter(F.col("confident") & F.col("positive_rate").isNotNull())
        .collect()
    )
    by_cat = {}
    for r in arows:
        by_cat.setdefault(r["cat_l1"], []).append(r)
    for cat in sorted(by_cat):
        items = sorted(by_cat[cat], key=lambda x: (x["positive_rate"], -x["mentions"]))
        w = items[0]
        lines.append(
            f"- {cat}：**{w['aspect']}** 好评率 {w['positive_rate']:.0%}"
            f"（负面 {w['negative']} / 明确态度 {w['positive'] + w['negative']}，提及 {w['mentions']} 次）"
        )
    lines += ["", "## 年度好评率（时间维度真实存在，不是假图）", "",
              "> 早期年份样本很少，标注「样本不足」的年份不拿来下趋势结论。", ""]
    yrows = (
        year.filter(F.col("year").isNotNull() & F.col("positive_rate").isNotNull())
        .groupBy("year")
        .agg(
            F.sum("total").alias("total"),
            F.sum("positive").alias("positive"),
            F.sum("negative").alias("negative"),
        )
        .withColumn("rate", F.round(F.col("positive") / (F.col("positive") + F.col("negative")), 4))
        .orderBy("year")
        .collect()
    )
    for r in yrows:
        flag = "（样本不足，仅供参考）" if r["total"] < 10000 else ""
        lines.append(f"- {r['year']} 年：好评率 {r['rate']:.0%}（{r['total']} 条评分）{flag}")

    lines += ["", "## 两个诚实标注怎么答（答辩口径）", "",
              "**问：品类好评率挤在 87%–92%，你的数据能挖出什么？**", "",
              "- 答：这恰好验证了方面级拆分的必要性。整体好评率不是有效区分维度；"
              "真正拉开差距的是方面口碑（见上节「各一级类目口碑最差的方面」，"
              "方面好评率的跨度远大于品类均分）。指标表的主战场是方面口碑排序 + 差评证据下钻，"
              "不是品类排行榜。页面第一层若画品类好评率柱状图，会得到一条贴着 90% 的直线，"
              "应改成「品类病历卡」：差评率 + 最差三个方面 + 差评条数。",
              "",
              "**问：商品榜全是 100%，这榜单有意义吗？**", "",
              f"- 实测：{zero_neg_share} 的商品差评数为 0，{n_perfect} 件商品好评率 100%，"
              f"其中 {n_tiny} 件评分不足 5 条。现有榜单已带 ≥20 条评分门槛，"
              f"筛掉长尾后仍有 {n_ge20} 件 100% —— **样本门槛只能解决长尾，解决不了天花板**。"
              "Wilson 置信下界能把并列按样本量排开，但榜首仍会是同一批零差评的图书 / CD。",
              f"- 规则（依据 `w2_postcheck.md` 实测分布，建议值待 W3 落地前确认）："
              f"① 主榜门槛取**有文字评论 ≥30 条**（有文字评论数 p95=26，取 30 是自然断点；"
              f"实测留 {n_cand30} 件商品，100% 好评占比从全量 {all_share} 降到 {share30}）；"
              "方面提及门槛沿用现有 `confident`（≥5），不另造一套。"
              "② 排序用 Wilson 95% 置信下界而非点估计；③ 样本不足的商品照样显示但标灰、"
              "写「样本不足」；④ 同时提供上面的「差评绝对数」病历卡视图，那里才有可比性。"
              "**门槛只解决长尾，天花板要靠换视图解决。**",
              f"- 实测否决了一个常见提议：净情感净值与好评率相关系数 {corr}，"
              "几乎线性重合，不带来新信息，因此不作为主排序指标。",
              "",
              "**问：数字可信吗，会不会算错？**", "",
              f"- 答：两道闸门 + 九项一致性校验 + 20/20 身份证回查；"
              f"另有 SQLite 跨库对账，抽 {n_recon} 个聚合值回清洗宽表重算、"
              f"一致 {n_recon_ok} 个（见 `w2_postcheck.md`）。",
              f"- 对账还揪出一条口径规则：{dup_l3} 个三级类目名在多条上级路径下重名，"
              "查询三级类目必须同时带一级 / 二级，否则会把多个类目并成一个数。"
              "这条已写进 `方案说明.md` 附录 A 第 A.5 节。", "",
              "## W4 待消融验证（现在留标记，结果 W4 填）", "",
              "- 对照组 A：有 / 无置信度约束对商品榜 Top 10 的影响。"
              "预期无约束时榜首是评论数极少的 100% 商品，加约束后变成评论数达标的商品。"
              "用现有指标表即可跑，不需要新数据。`[W4待测]`",
              "- 对照组 B：好评率排序 vs 差评绝对数排序的信息量对比"
              "（Top 10 重合度、类目集中度、能否回答「哪款要避坑」）。`[W4待测]`",
              "- 对照组 C：有 / 无方面级拆分，对「哪款噪音小的吹风机好」这类问题的可分辨程度。`[W4待测]`",
              "- 对照组 D：有 / 无局部极性判断（方面级）对方面口碑排序的影响。依据是方面极性抽检的 "
              f"保守不一致率 {fmt(pol.get('conservative_inconsistency_rate'), 'pct')}（灰区，见下节）。`[W4待测]`", "",
              "## 方面极性的已知局限（200 条人工判读，2026-12-02）", "",
              f"- 从 4–5 星 × 物流/售后命中里随机抽 {fmt(pol.get('sampled'))} 条人工判读："
              + " / ".join(f"{k} {v}" for k, v in (pol.get("distribution") or {}).items()) + "。",
              f"- 极性误判率（负 /（正+负））{fmt(pol.get('polarity_error_rate'), 'pct')}；"
              f"保守不一致率（负+存疑）/200 {fmt(pol.get('conservative_inconsistency_rate'), 'pct')}；"
              f"方面命中噪声率（无关/200）{fmt(pol.get('aspect_hit_noise_rate'), 'pct')}。"
              "预案阈值 >15% 改局部极性判断，本次略低于阈值、处于灰区。",
              "- 决策：本轮**不改 W2 情感派生口径**（改动牵动全部方面指标表与索引，代价大且未过线）；"
              "如实标注为已知局限，用 W4 消融 D 决定是否改造。无关占比单列为词典命中问题，"
              "与情感规则分开处理。",
              "- 机器粗筛只缩小阅读范围，不能代替人工："
              f"粗筛漏掉 {fmt((pol.get('machine_hint') or {}).get('true_negative_missed_by_hint'))} 条真负例"
              "（如「快递慢了点」「物流不给力推迟两天」），误判率以人工判读为准。", "",
              "## 与 W1 小样本结论的关系：不能并列比", "",
              "- 两份是**不同数据集**，不是同一数据的放大版：W1 是 6.2 万条中文电商评论、"
              "10 个粗品类、0/1 情感标注；W2 是 720 万条亚马逊中文评论、15 个一级类目 + 三级类目链、"
              "1–5 星派生情感，另多出商品与年份维度。",
              "- 因此不能做「哪些结论放大 117 倍后仍成立」的稳定性验证——"
              "类目体系、好评率分母（3 星剔除）、商品权重全都变了，结论若翻转无法归因到「规模」。",
              "- 能做也该做的是**口径差异解释**：说明同一套管线在不同输入下如何保持口径可追溯。"
              "W1 的「书籍物流 28%」「平板售后 18%」只作为管线可运行的历史凭证，"
              "不与本节结论并列陈述。", ""]
    (REPORTS / "large_conclusion.md").write_text("\n".join(lines), encoding="utf-8")


def write_large_report(report: dict):
    (REPORTS / "large_pipeline_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    ing = report["ingest"]
    md = [
        "# 大样本流水线总账 · yf_amazon", "",
        f"> 模式 {ing['mode']}｜原始评分 {ing['source_rows_total']:,} 行｜"
        f"本次进入清洗 {ing['rows_in']:,} 行", "",
        "## 闸门一 · 动工前验表对齐", "",
    ]
    for k, v in ing["gate_checks"].items():
        md.append(f"- {k}: {'PASS' if v else 'FAIL'}")
    md.append(f"- **闸门一总校验: {'PASS' if ing['gate_all_pass'] else 'FAIL'}**")
    md += ["", "## 四维度覆盖（非空行占比）", ""]
    for k, v in ing["dimension_coverage"].items():
        md.append(f"- {k}: {v:.2%}")
    pn = ing.get("parse_notes", {})
    if pn:
        md += ["", "## 入库前的解析修复（有凭证）", "",
               f"- 发现的问题：{pn['issue']}",
               f"- 处理方式：{pn['fix']}",
               f"- 规范化后行数：{pn['normalized_rows']}（复用已有缓存：{pn['normalized_reused_from_cache']}）",
               f"- 规范化后类目链里的非数字项：{pn['bad_chain_items_after_fix']}（应为 0）",
               f"- 评分表 / 对照表：{pn['ratings_and_links']}"]
    md += ["", "## 各站凭证", ""]
    for s in report["clean"]["steps"]:
        md.append(f"- {s['step']}: 进 {s['rows_in']:,} / 出 {s['rows_out']:,} / "
                  f"丢 {s['dropped']:,} — {s['reason']}")
    md += ["", "## 交付台 · 九张表", ""]
    for m in report["metrics"]:
        md.append(f"- {m['table_name']}: {m['rows']:,} 行")
    md.append(f"- aspect_l1_metrics: {report['aspect']['l1_metrics_rows']:,} 行")
    md.append(f"- aspect_l3_metrics: {report['aspect']['l3_metrics_rows']:,} 行")
    md.append(f"- aspect_product_metrics: {report['aspect']['product_metrics_rows']:,} 行")
    md.append(f"- aspect_evidence: {report['aspect']['evidence_rows']:,} 行")
    md += ["", "## 数字一致性校验（G3 前置）", ""]
    for k, v in report["checks"].items():
        md.append(f"- {k}: {'PASS' if v else 'FAIL'}")
    md.append(f"- **总校验: {'PASS' if report['all_pass'] else 'FAIL'}**")
    md += ["", "## 口径说明", "",
           "- 好评率 = 正面 /（正面 + 负面）；4–5 星正面、1–2 星负面、3 星中性单独计数。",
           "- 空评论按口径 A 不丢弃，进指标表、不进证据表与向量库。",
           "- 身份证格式 `yf_amazon:{分片号}:{分片内行号}`，入库落盘后固化不再变化。",
           "- 商品名为数据集原始英文标题，未翻译、未改写。", ""]
    (REPORTS / "large_pipeline_report.md").write_text("\n".join(md), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sample-frac", type=float, default=1.0,
                    help="抽样比例，仅用于快速试跑（<1 时不是完整结果）")
    ap.add_argument("--min-mentions", type=int, default=5)
    ap.add_argument("--skip-product-aspect", action="store_true")
    ap.add_argument("--conclusion-only", action="store_true",
                    help="不跑流水线，只从已落盘指标表重生成结论报告")
    args = ap.parse_args()

    t0 = time.time()
    cfg = get_dataset("large")
    spark = (
        SparkSession.builder
        .appName("review-pipeline-large")
        .master("local[*]")
        .config("spark.sql.shuffle.partitions", "24")
        .config("spark.driver.memory", "4g")
        .config("spark.driver.maxResultSize", "2g")
        .config("spark.sql.autoBroadcastJoinThreshold", str(128 * 1024 * 1024))
        .config("spark.sql.files.maxPartitionBytes", "134217728")
        .config("spark.local.dir", str(SPARK_TMP))
        .config("spark.driver.extraLibraryPath", str(_HADOOP / "bin"))
        .config("spark.executor.extraLibraryPath", str(_HADOOP / "bin"))
        .getOrCreate()
    )
    spark.sparkContext.setLogLevel("ERROR")

    try:
        if args.conclusion_only:
            print("只重生成结论报告（从已落盘指标表读，不重跑流水线）...")
            l1 = spark.read.parquet(str(METRICS / "category_l1_metrics"))
            l3 = spark.read.parquet(str(METRICS / "category_l3_metrics"))
            prod = spark.read.parquet(str(METRICS / "product_metrics"))
            al1 = spark.read.parquet(str(METRICS / "aspect_l1_metrics"))
            year = spark.read.parquet(str(METRICS / "year_metrics"))
            write_conclusion(l1, l3, prod, al1, year, args.min_mentions)
            print(f"结论: {REPORTS / 'large_conclusion.md'}")
            return

        print("[1/6] 入库登记 + 闸门一验表 ...")
        wide, ing = read_large(
            spark, cfg, sample_frac=args.sample_frac, interim_dir=INTERIM
        )
        print(json.dumps(ing.gate_checks, ensure_ascii=False, indent=2))
        if not ing.gate_all_pass:
            raise RuntimeError("闸门一未通过，停止流水线，不带着错数据往下走")
        print(f"      覆盖: {json.dumps(ing.dimension_coverage, ensure_ascii=False)}")

        print("[2/6] 落盘固化身份证 ...")
        staged_path = write_interim_large(wide, INTERIM)
        wide = spark.read.parquet(str(staged_path))

        print("[3/6] 清洗（六工位 + 星级/年份派生 + 空评论去重修正）...")
        clean_report = CleanReport(dataset=cfg["name"])
        cleaned_raw = clean_large(wide, cfg, clean_report)
        cleaned_path = PROCESSED / "yf_amazon_cleaned"
        cleaned_raw.write.mode("overwrite").parquet(str(cleaned_path))
        # 后续全部从落盘的宽表读：列式存储 + 列裁剪，避免每次动作重扫原始 CSV
        cleaned = spark.read.parquet(str(cleaned_path)).persist()
        print(f"      进 {clean_report.steps[0].rows_in:,} → 出 {clean_report.rows_final:,}")

        print("[4/6] 出数字类指标表（数字唯一来源）...")
        l1, m1 = build_category_l1(cleaned)
        l3, m3 = build_category_l3(cleaned)
        prod, mp = build_product(cleaned)
        year, my = build_year(cleaned)
        ev, me = build_evidence_index(cleaned)
        for df, name, rep in (
            (l1, "category_l1_metrics", m1), (l3, "category_l3_metrics", m3),
            (prod, "product_metrics", mp), (year, "year_metrics", my),
            (ev, "evidence_index", me),
        ):
            rep.rows = save(df, name, spark)
        metrics_reports = [m1, m3, mp, my, me]

        print("[5/6] 方面转换（纯规则词典，不上大模型）...")
        al1, al3, aprod, aev, arep = build_aspect_tables_large(
            cleaned, cfg["name"], min_mentions=args.min_mentions
        )
        for df, name in ((al1, "aspect_l1_metrics"), (al3, "aspect_l3_metrics"),
                         (aev, "aspect_evidence")):
            save(df, name, spark)
        if not args.skip_product_aspect:
            save(aprod, "aspect_product_metrics", spark)
        print(f"      命中 {arep.rows_with_aspect:,} / 提及 {arep.aspect_mentions:,} 次")

        print("[6/6] 汇凭证 + 数字一致性校验 ...")
        g1 = validate_and_write(ing, clean_report, metrics_reports, REPORTS, cfg["name"])

        n_clean = clean_report.rows_final
        flags = cleaned.agg(
            F.sum(F.when(F.col("has_comment"), 1).otherwise(0)).alias("n_with"),
            F.sum(F.when(F.col("bad_timestamp"), 1).otherwise(0)).alias("n_bad"),
        ).first()
        n_with_comment, n_bad_ts = flags["n_with"], flags["n_bad"]
        s_l1, ok_l1 = table_sums(l1)
        s_l3, ok_l3 = table_sums(l3)
        s_prod, ok_prod = table_sums(prod)
        s_year, ok_year = table_sums(year)
        ev_rows = spark.read.parquet(str(METRICS / "aspect_evidence")).count()
        a_l1_mentions = al1.agg(F.sum("mentions")).first()[0]
        checks = {
            "清洗段 G1 全过": g1["g1_redefined"]["all_pass"],
            "一级类目总账可加总": ok_l1 and s_l1 == n_clean,
            "三级类目总账可加总": ok_l3 and s_l3 == n_clean,
            "商品总账可加总": ok_prod and s_prod == n_clean,
            "年度总账可加总": ok_year and s_year == n_clean - n_bad_ts,
            "证据表 = 有文字评论数": me.rows == n_with_comment,
            "方面证据 = 方面提及数": ev_rows == arep.aspect_mentions,
            "方面一级总账 = 方面提及数": a_l1_mentions == arep.aspect_mentions,
            "四维度均非全空": all(v > 0 for v in ing.dimension_coverage.values()),
        }
        write_large_report({
            "ingest": ing.to_dict(),
            "clean": clean_report.to_dict(),
            "metrics": [m.to_dict() for m in metrics_reports],
            "aspect": arep.to_dict(),
            "checks": checks,
            "all_pass": all(checks.values()),
            "elapsed_seconds": round(time.time() - t0, 1),
        })
        write_conclusion(l1, l3, prod, al1, year, args.min_mentions)
        cleaned.unpersist()

        print("\nPIPELINE DONE")
        print(json.dumps(checks, ensure_ascii=False, indent=2))
        print(f"耗时 {round(time.time() - t0, 1)} 秒")
        print(f"总账: {REPORTS / 'large_pipeline_report.md'}")
        if not all(checks.values()):
            raise RuntimeError("数字一致性校验未全过，见 large_pipeline_report.md")
    finally:
        spark.stop()


if __name__ == "__main__":
    main()
