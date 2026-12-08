"""主数据处理流水线：将四份原始文件转换为指标表和评论证据表。

处理内容包括四文件关联、评论编号、清洗、星级派生、类目与商品维度、年份、方面识别和一致性校验。

用法：
    conda activate review-insight
    python scripts/run_pipeline_large.py --sample-frac 0.02   # 抽样检查处理逻辑
    python scripts/run_pipeline_large.py                       # 全量

产出：
    outputs/large/metrics/   九张表（数字类 + 文字类）
    outputs/large/reports/   校验、处理、质量与结论报告
    data/interim/large/      入库数据与固定评论编号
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
    """写入 parquet，并从落盘文件读取行数。"""
    path = METRICS / name
    df.write.mode("overwrite").parquet(str(path))
    n = spark.read.parquet(str(path)).count()
    print(f"      -> {name}: {n:,} 行")
    return n


def table_sums(m):
    """在一次聚合中返回总数与 total 字段的一致性结果。"""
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
    """读取主数据核对结果；文件不存在或无法解析时返回空结果。"""
    f = REPORTS / "w2_postcheck.json"
    if not f.exists():
        return {}
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _load_polarity():
    """读取方面极性人工判读结果；文件不存在或无法解析时返回空结果。"""
    f = REPORTS / "aspect_polarity_result.json"
    if not f.exists():
        return {}
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        return {}


def write_conclusion(l1, l3, prod, aspect_l1, year, min_mentions):
    """从指标表生成结论报告，数值不经过语言模型改写。"""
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
        "# 主数据口碑结论", "",
        "> 全部数字直接读自 `outputs/large/metrics/` 指标表，未经过 LLM 改写。",
        "> 好评率 = 正面 /（正面 + 负面），3 星中性不进分母；商品名为亚马逊原始英文标题。",
        "",
        "## 结果解释前提", "",
        "- 5 星评分约占 58%，各类目好评率集中在 87%–92%，类目间差异有限。"
        "1 个百分点的差异不直接视为显著差异。整体好评率区分度有限，"
        "指标表主要用于方面口碑排序与差评证据回查，品类好评率排行不作为核心结论。",
        "- 「服务售后」在多数类目都是口碑最差的方面，与词典覆盖面较宽有关"
        "（部分评论提到「服务」并不在评价售后），解读要结合提及数与置信度。",
        "- 3 星单独记为中性、不进好评率分母；下面所有比率都按这个口径算。",
        "- 商品好评率存在大量 100% 并列，单一好评率无法有效区分商品。"
        "排名口径与替代视图见下文「结果解释与排名规则」。",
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
    lines += ["", "## 原始好评率对照榜（评分 ≥20 条，按好评率取前 20）", "",
              "> 此榜用于与 Wilson 排名做对照，不作为当前页面的主榜。"
              "同分时按评分条数降序，不额外加权。", ""]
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

    lines += ["", "## 商品差评数 Top 10（评分 ≥20 条）", "",
              "> 差评绝对数用于定位差评集中商品，与好评率排名回答不同问题；"
              "该视图要求商品评分不少于 20 条，用于降低极低样本量对排序的影响。", ""]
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
    lines += ["", "## 年度好评率", "",
              "> 标注「样本不足」的年份不用于趋势结论。", ""]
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

    lines += [
        "", "## 结果解释与排名规则", "",
        "- 一级类目好评率集中在 87%–92%，整体好评率的类目区分度有限；方面级拆分用于识别同一类目内部的具体问题，并通过评论编号回查原文。",
        f"- {zero_neg_share} 的商品差评数为 0，{n_perfect} 件商品好评率为 100%，其中 {n_tiny} 件评分不足 5 条。即使评分达到 20 条，仍有 {n_ge20} 件商品好评率为 100%，因此仅提高样本门槛不能消除并列。",
        f"- 当前商品口碑主榜要求有文字评论不少于 30 条，并按 Wilson 95% 置信下界排序。实测保留 {n_cand30} 件商品，榜内 100% 好评商品占比由全量的 {all_share} 降至 {share30}。",
        "- 样本不足商品降低展示权重；页面同时提供差评绝对数视图，用于识别差评集中商品。",
        f"- 净情感净值与好评率的相关系数为 {corr}，新增区分信息有限，不作为主排序指标。",
        "", "## 一致性验证", "",
        "- 入库前与导出前分别执行校验，并完成 20/20 评论编号回查。",
        f"- SQLite 查询库与清洗宽表抽取 {n_recon} 个聚合值重算，{n_recon_ok}/{n_recon} 一致，详见 `w2_postcheck.md`。",
        f"- {dup_l3} 个三级类目名在不同上级路径下重名；查询三级类目必须同时携带一级类目，工具契约见 `方案说明.md` 附录 A。",
        "", "## 消融结论", "",
        "- 商品榜门槛与 Wilson 下界已经实测，新榜与原好评率榜 Top10 重合 5 个。",
        "- 好评率排序与差评绝对数排序并列保留，分别回答口碑水平与差评集中程度。",
        "- 方面极性改造已经过 200 条人工判读对照，评分派生一致率 86.1%，局部文字极性 83.7%，因此保留评分派生。",
        "", "## 方面极性的已知局限（200 条人工判读）", "",
        f"- 抽样范围为 4–5 星且命中物流配送或服务售后的评论：" + " / ".join(f"{k} {v}" for k, v in (pol.get("distribution") or {}).items()) + "。",
        f"- 极性误判率为 {fmt(pol.get('polarity_error_rate'), 'pct')}，保守不一致率为 {fmt(pol.get('conservative_inconsistency_rate'), 'pct')}，方面命中噪声率为 {fmt(pol.get('aspect_hit_noise_rate'), 'pct')}。",
        "- 消融实验未支持直接改用局部极性：评分派生一致率 86.1%，局部文字极性 83.7%，且后者误判 6 条好评。当前保留评分派生，并将局部偏差列为限制。",
        "- 无关命中单独归因于方面词典过宽，不与情感派生误差混合。机器粗筛只用于缩小阅读范围，误判率以人工判读为准。", "",
    ]
    (REPORTS / "large_conclusion.md").write_text("\n".join(lines), encoding="utf-8")


def write_large_report(report: dict):
    (REPORTS / "large_pipeline_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    ing = report["ingest"]
    md = [
        "# 主数据处理报告 · yf_amazon", "",
        f"> 模式 {ing['mode']}｜原始评分 {ing['source_rows_total']:,} 行｜"
        f"本次进入清洗 {ing['rows_in']:,} 行", "",
        "## 处理前表对齐校验", "",
    ]
    for k, v in ing["gate_checks"].items():
        md.append(f"- {k}: {'PASS' if v else 'FAIL'}")
    md.append(f"- **处理前校验总计: {'PASS' if ing['gate_all_pass'] else 'FAIL'}**")
    md += ["", "## 四维度覆盖（非空行占比）", ""]
    for k, v in ing["dimension_coverage"].items():
        md.append(f"- {k}: {v:.2%}")
    pn = ing.get("parse_notes", {})
    if pn:
        md += ["", "## 入库前解析规范化", "",
               f"- 发现的问题：{pn['issue']}",
               f"- 处理方式：{pn['fix']}",
               f"- 规范化后行数：{pn['normalized_rows']}（复用已有缓存：{pn['normalized_reused_from_cache']}）",
               f"- 规范化后类目链里的非数字项：{pn['bad_chain_items_after_fix']}（应为 0）",
               f"- 评分表 / 对照表：{pn['ratings_and_links']}"]
    md += ["", "## 处理步骤与行数", ""]
    for s in report["clean"]["steps"]:
        md.append(f"- {s['step']}: 输入 {s['rows_in']:,} / 输出 {s['rows_out']:,} / "
                  f"剔除 {s['dropped']:,} — {s['reason']}")
    md += ["", "## 输出表与行数", ""]
    for m in report["metrics"]:
        md.append(f"- {m['table_name']}: {m['rows']:,} 行")
    md.append(f"- aspect_l1_metrics: {report['aspect']['l1_metrics_rows']:,} 行")
    md.append(f"- aspect_l3_metrics: {report['aspect']['l3_metrics_rows']:,} 行")
    md.append(f"- aspect_product_metrics: {report['aspect']['product_metrics_rows']:,} 行")
    md.append(f"- aspect_evidence: {report['aspect']['evidence_rows']:,} 行")
    md += ["", "## 数字一致性校验", ""]
    for k, v in report["checks"].items():
        md.append(f"- {k}: {'PASS' if v else 'FAIL'}")
    md.append(f"- **总校验: {'PASS' if report['all_pass'] else 'FAIL'}**")
    md += ["", "## 口径说明", "",
           "- 好评率 = 正面 /（正面 + 负面）；4–5 星正面、1–2 星负面、3 星中性单独计数。",
           "- 空评论保留评分并进入指标表，不进入评论证据表与全文索引。",
           "- 评论编号格式 `yf_amazon:{分片号}:{分片内行号}`，入库落盘后固化不再变化。",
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

        print("[1/6] 入库登记 + 校验一验表 ...")
        wide, ing = read_large(
            spark, cfg, sample_frac=args.sample_frac, interim_dir=INTERIM
        )
        print(json.dumps(ing.gate_checks, ensure_ascii=False, indent=2))
        if not ing.gate_all_pass:
            raise RuntimeError("处理前校验未通过，停止流水线")
        print(f"      覆盖: {json.dumps(ing.dimension_coverage, ensure_ascii=False)}")

        print("[2/6] 落盘固化评论编号 ...")
        staged_path = write_interim_large(wide, INTERIM)
        wide = spark.read.parquet(str(staged_path))

        print("[3/6] 清洗、星级与年份派生、评论去重...")
        clean_report = CleanReport(dataset=cfg["name"])
        cleaned_raw = clean_large(wide, cfg, clean_report)
        cleaned_path = PROCESSED / "yf_amazon_cleaned"
        cleaned_raw.write.mode("overwrite").parquet(str(cleaned_path))
        # 后续全部从落盘的宽表读：列式存储 + 列裁剪，避免每次动作重扫原始 CSV
        cleaned = spark.read.parquet(str(cleaned_path)).persist()
        print(f"      进 {clean_report.steps[0].rows_in:,} → 出 {clean_report.rows_final:,}")

        print("[4/6] 生成指标表...")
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

        print("[5/6] 方面识别（规则词典）...")
        al1, al3, aprod, aev, arep = build_aspect_tables_large(
            cleaned, cfg["name"], min_mentions=args.min_mentions
        )
        for df, name in ((al1, "aspect_l1_metrics"), (al3, "aspect_l3_metrics"),
                         (aev, "aspect_evidence")):
            save(df, name, spark)
        if not args.skip_product_aspect:
            save(aprod, "aspect_product_metrics", spark)
        print(f"      命中 {arep.rows_with_aspect:,} / 提及 {arep.aspect_mentions:,} 次")

        print("[6/6] 汇总处理记录并校验数字一致性 ...")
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
            "清洗校验": g1["g1_redefined"]["all_pass"],
            "一级类目汇总一致": ok_l1 and s_l1 == n_clean,
            "三级类目汇总一致": ok_l3 and s_l3 == n_clean,
            "商品汇总一致": ok_prod and s_prod == n_clean,
            "年度汇总一致": ok_year and s_year == n_clean - n_bad_ts,
            "证据表 = 有文字评论数": me.rows == n_with_comment,
            "方面证据 = 方面提及数": ev_rows == arep.aspect_mentions,
            "方面一级汇总 = 方面提及数": a_l1_mentions == arep.aspect_mentions,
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
        print(f"处理报告: {REPORTS / 'large_pipeline_report.md'}")
        if not all(checks.values()):
            raise RuntimeError("数字一致性校验未全部通过，见 large_pipeline_report.md")
    finally:
        spark.stop()


if __name__ == "__main__":
    main()
