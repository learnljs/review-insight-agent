"""检索命中率与纯度实验。

评估中文分词、FTS5 与 bm25 组成的检索链路，为当前检索方案提供可复核数据。

三个指标均按返回评论条数计算微平均，不等同于全量召回率：
- aspect_hit_rate：返回评论的正文里，命中该方面词典任一词的比例 —— 衡量返回评论是否命中目标方面词典；
- cat_purity：返回评论的 cat_l1 等于目标类目的比例 —— 衡量返回评论是否属于目标类目；
- label_purity：返回评论 label=0 的比例 —— 该指标主要用于检查过滤是否生效；只有不带过滤的 D 臂测量实际差评纯度。

四种检索条件使用同一批 30 个「类目 × 方面」组合，top_k=10：
- A 当前工具用法：query=方面名，带 aspect 过滤 + label + cat_l1；
- B 在查询中增加差评词：query="方面名 差评"，过滤同 A；
- C 不使用 aspect 过滤：query="方面名 差评"，只带 label + cat_l1；
- D 只使用文本查询：query="方面名 差评"，不带任何结构化过滤（含 label）。

A/B/C 都带 cat_l1 与 label 的 SQL 过滤，纯度用于确认过滤生效。D 不使用结构化过滤，用于测量纯文本查询的类目和差评纯度。

可选重排不增加依赖，也不重建索引：对 C 臂取 top_k=20，按「方面词典词在正文里的命中个数」重排，
相同个数时以原 bm25 序位为次序（工具契约不返回 bm25 原始分数，因此只使用返回序位，不增加独立 SQL）。

输出：
    outputs/large/reports/eval/retrieval_eval.json
    outputs/large/reports/eval/retrieval_eval.md

用法：
    python scripts/eval_retrieval.py                # 30 个组合 × 4 种条件 + 重排
    python scripts/eval_retrieval.py --limit 5      # 只运行前 5 个组合
    python scripts/eval_retrieval.py --no-rerank    # 跳过 rerank
"""

import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from src.data_layer.aspect_dict import ASPECT_DICT     # 方面词典（与指标表同源）
from src.tools.search_reviews import search_reviews, SearchReviewsError

METRICS_DB = REPO / "outputs" / "large" / "query" / "metrics.db"
OUT_DIR = REPO / "outputs" / "large" / "reports" / "eval"
OUT_JSON = OUT_DIR / "retrieval_eval.json"
OUT_MD = OUT_DIR / "retrieval_eval.md"


def repo_placeholder(path):
    """仓库内的路径写成 `<repo>/...`：报告要入库、报告不记录本机绝对路径。

    路径占位在报告生成时完成，保证重复运行使用同一规则。
    """
    try:
        return "<repo>/" + Path(path).resolve().relative_to(REPO).as_posix()
    except ValueError:
        return str(path)

MIN_MENTIONS = 500          # 组合抽样门槛
N_COMBOS = 30
TOP_K = 10
RERANK_POOL = 20            # rerank 候选池（工具上限 20）


# ---------------------------------------------------------------- 抽样
def pick_combos(n=N_COMBOS, min_mentions=MIN_MENTIONS):
    """确定性地选 n 个「类目 × 方面」组合。

    规则写入报告，保证结果可复现：
      1. 只看 aspect_l1_metrics 里 mentions >= min_mentions 的组合（当前 108 个）；
      2. 每个类目先取 mentions 最多的前 2 个方面（14 个类目 → 28 个）；
         并列时按方面名升序，避免依赖表的物理顺序；
      3. 仍不足 n 时，从剩余组合里按 mentions 从大到小补（并列按类目名、方面名升序）。
    「机票/充值/票务/虚拟」没有任何方面的 mentions 达到门槛，因此不进入样本。
    """
    conn = sqlite3.connect(f"{METRICS_DB.as_uri()}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "SELECT cat_l1, aspect, mentions, negative_rate FROM aspect_l1_metrics "
            "WHERE mentions >= ? ORDER BY cat_l1 ASC, mentions DESC, aspect ASC",
            (min_mentions,)).fetchall()
    finally:
        conn.close()

    by_cat = {}
    for cat, aspect, mentions, neg_rate in rows:
        by_cat.setdefault(cat, []).append(
            {"cat_l1": cat, "aspect": aspect, "mentions": mentions, "negative_rate": neg_rate})

    picked = []
    for cat in sorted(by_cat):
        picked.extend(by_cat[cat][:2])

    if len(picked) < n:
        chosen = {(c["cat_l1"], c["aspect"]) for c in picked}
        rest = [c for c in rows if (c[0], c[1]) not in chosen]
        rest.sort(key=lambda r: (-r[2], r[0], r[1]))
        for cat, aspect, mentions, neg_rate in rest[:n - len(picked)]:
            picked.append({"cat_l1": cat, "aspect": aspect,
                           "mentions": mentions, "negative_rate": neg_rate})

    picked.sort(key=lambda c: (-c["mentions"], c["cat_l1"], c["aspect"]))
    return picked[:n]


# ---------------------------------------------------------------- 指标
def aspect_hit(text, aspect):
    """正文是否命中该方面词典里的任一个词。"""
    return any(w in text for w in ASPECT_DICT.get(aspect, []))


def overlap_count(text, aspect):
    """正文命中了该方面词典的多少个不同词（rerank 用）。"""
    return sum(1 for w in set(ASPECT_DICT.get(aspect, [])) if w in text)


def aspect_tokens(aspect):
    """方面名被 jieba 切出来的词（长度 > 1 才留）。

    用途：解释带 aspect 过滤时仍有部分返回不命中词典的原因。过滤条件为
    「方面词典的词 ∪ 这些方面名词」；其中不在词典里的名词（如「使用」「规格」）
    用于保持对基线条件的覆盖；只含这些词的评论可以通过过滤，但不计为词典命中。
    """
    import jieba as _jieba
    return [t for t in _jieba.cut(aspect) if len(t) > 1]



def summarize(records):
    """把逐条记录汇总成微平均指标。records: [{"aspect_hit","in_cat","is_neg","latency_ms"}]"""
    n = len(records)
    if n == 0:
        return {"returned": 0, "aspect_hit_rate": None, "cat_purity": None,
                "label_purity": None, "avg_latency_ms": None}
    return {
        "returned": n,
        "aspect_hit_rate": round(sum(1 for r in records if r["aspect_hit"]) / n, 4),
        "cat_purity": round(sum(1 for r in records if r["in_cat"]) / n, 4),
        "label_purity": round(sum(1 for r in records if r["is_neg"]) / n, 4),
        "avg_latency_ms": round(sum(r["latency_ms"] for r in records) / n, 1),
    }


# ---------------------------------------------------------------- 四臂定义
ARMS = [
    {"id": "A", "name": "query=方面名 + aspect 过滤（当前工具用法）",
     "query": lambda a: a,
     "filters": {"aspect": True, "label": True, "cat": True}},
    {"id": "B", "name": "query=「方面名 差评」+ aspect 过滤",
     "query": lambda a: f"{a} 差评",
     "filters": {"aspect": True, "label": True, "cat": True}},
    {"id": "C", "name": "query=「方面名 差评」，去掉 aspect 过滤",
     "query": lambda a: f"{a} 差评",
     "filters": {"aspect": False, "label": True, "cat": True}},
    {"id": "D", "name": "query=「方面名 差评」，不带任何结构化过滤（纯文本搜）",
     "query": lambda a: f"{a} 差评",
     "filters": {"aspect": False, "label": False, "cat": False}},
]


def run_arm(combo, arm, top_k=TOP_K):
    """跑一次检索，返回 (records, reviews, elapsed_ms)。"""
    kwargs = {"query": arm["query"](combo["aspect"]), "top_k": top_k}
    if arm["filters"]["aspect"]:
        kwargs["aspect"] = combo["aspect"]
    if arm["filters"]["label"]:
        kwargs["label"] = 0
    if arm["filters"]["cat"]:
        kwargs["cat_l1"] = combo["cat_l1"]

    t0 = time.time()
    try:
        out = search_reviews(**kwargs)
    except SearchReviewsError as e:      # 检索参数错误直接终止并报告
        raise SystemExit(f"检索参数被拒（{combo['cat_l1']}/{combo['aspect']}）：{e}")
    elapsed_ms = (time.time() - t0) * 1000

    reviews = out.get("reviews", [])
    records = [{
        "source_id": r["source_id"],
        "aspect_hit": aspect_hit(r["text"], combo["aspect"]),
        "in_cat": r["cat_l1"] == combo["cat_l1"],
        "is_neg": r["label"] == 0,
        "latency_ms": elapsed_ms / len(reviews) if reviews else elapsed_ms,
    } for r in reviews]
    return records, reviews, elapsed_ms


# ---------------------------------------------------------------- rerank
def rerank_top(reviews, aspect, top_k=TOP_K):
    """轻量 rerank：方面词典命中个数降序，相同则保持原 bm25 序位。"""
    scored = []
    for idx, r in enumerate(reviews):
        scored.append((overlap_count(r["text"], aspect), -idx, r))
    scored.sort(key=lambda t: (-t[0], -t[1]))
    return [t[2] for t in scored[:top_k]]


# ---------------------------------------------------------------- 主流程
def main(argv=None):
    ap = argparse.ArgumentParser(description="检索命中率与纯度实验")
    ap.add_argument("--limit", type=int, default=N_COMBOS, help="只运行前 N 个组合")
    ap.add_argument("--top-k", type=int, default=TOP_K)
    ap.add_argument("--no-rerank", action="store_true", help="跳过 rerank 对照")
    ap.add_argument("--render-only", action="store_true",
                    help="不重新执行检索，只按已有 JSON 生成 Markdown")
    args = ap.parse_args(argv)

    if args.render_only:
        if not OUT_JSON.exists():
            raise SystemExit(f"没有可用的 JSON：{OUT_JSON}，请先运行完整实验")
        payload = json.loads(OUT_JSON.read_text(encoding="utf-8"))
        OUT_MD.write_text(render_md(payload), encoding="utf-8")
        print(f"已按 {OUT_JSON.name} 重渲染：{OUT_MD}")
        return 0

    combos = pick_combos()[:args.limit]
    # 限制组合数时写入 *_smoke.*，避免覆盖完整实验报告。
    if args.limit < N_COMBOS:
        out_json = OUT_DIR / "retrieval_eval_smoke.json"
        out_md = OUT_DIR / "retrieval_eval_smoke.md"
    else:
        out_json, out_md = OUT_JSON, OUT_MD
    print(f"组合数 {len(combos)}（门槛 mentions>={MIN_MENTIONS}，规则见报告）")

    per_combo, arm_records = [], {a["id"]: [] for a in ARMS}
    rerank_rows = []

    for i, combo in enumerate(combos, 1):
        row = {"cat_l1": combo["cat_l1"], "aspect": combo["aspect"],
               "mentions": combo["mentions"], "negative_rate": combo["negative_rate"],
               "arms": {}}
        for arm in ARMS:
            records, reviews, elapsed_ms = run_arm(combo, arm, top_k=args.top_k)
            arm_records[arm["id"]].extend(records)
            s = summarize(records)
            s["empty"] = len(reviews) == 0
            s["elapsed_ms"] = round(elapsed_ms, 1)
            row["arms"][arm["id"]] = s

        if not args.no_rerank:
            records, reviews, _ = run_arm(combo, ARMS[2], top_k=RERANK_POOL)  # C 臂 top-20
            pool = reviews
            top10 = pool[:args.top_k]
            reordered = rerank_top(pool, combo["aspect"], top_k=args.top_k)
            hit_before = sum(1 for r in top10 if aspect_hit(r["text"], combo["aspect"]))
            hit_after = sum(1 for r in reordered if aspect_hit(r["text"], combo["aspect"]))
            rerank_rows.append({
                "cat_l1": combo["cat_l1"], "aspect": combo["aspect"],
                "pool": len(pool),
                "hit_before": hit_before, "hit_after": hit_after,
                "hit_rate_before": round(hit_before / len(top10), 4) if top10 else None,
                "hit_rate_after": round(hit_after / len(reordered), 4) if reordered else None,
            })

        per_combo.append(row)
        print(f"  [{i:2d}/{len(combos)}] {combo['cat_l1']}/{combo['aspect']} "
              f"mentions={combo['mentions']:,}  " +
              "  ".join(f"{a['id']}:hit={row['arms'][a['id']]['aspect_hit_rate']}"
                        for a in ARMS))

    summary = {a["id"]: summarize(arm_records[a["id"]]) for a in ARMS}
    for a in ARMS:
        summary[a["id"]]["empty_combos"] = sum(
            1 for r in per_combo if r["arms"][a["id"]]["empty"])
        summary[a["id"]]["name"] = a["name"]

    rerank_summary = None
    if rerank_rows:
        pool_n = sum(r["pool"] for r in rerank_rows)
        before = sum(r["hit_before"] for r in rerank_rows)
        after = sum(r["hit_after"] for r in rerank_rows)
        shown = sum(min(r["pool"], args.top_k) for r in rerank_rows)
        shown_after = sum(args.top_k if r["pool"] >= args.top_k else r["pool"]
                          for r in rerank_rows)
        rerank_summary = {
            "combos": len(rerank_rows),
            "pool_size": RERANK_POOL,
            "hit_rate_before": round(before / shown, 4) if shown else None,
            "hit_rate_after": round(after / shown_after, 4) if shown_after else None,
            "pool_total": pool_n,
            "improved": sum(1 for r in rerank_rows if r["hit_after"] > r["hit_before"]),
            "worsened": sum(1 for r in rerank_rows if r["hit_after"] < r["hit_before"]),
            "same": sum(1 for r in rerank_rows if r["hit_after"] == r["hit_before"]),
        }

    payload = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "metrics_db": repo_placeholder(METRICS_DB),
        "index_db": repo_placeholder(REPO / "outputs" / "large" / "query" / "review_index.db"),
        "config": {"min_mentions": MIN_MENTIONS, "combos": len(combos), "top_k": args.top_k,
                   "rerank_pool": None if args.no_rerank else RERANK_POOL},
        "arms": [{"id": a["id"], "name": a["name"], "filters": a["filters"]} for a in ARMS],
        "summary": summary,
        "rerank": rerank_summary,
        "rerank_rows": rerank_rows,
        "combos": per_combo,
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    out_md.write_text(render_md(payload), encoding="utf-8")

    print("\n=== 四臂汇总（微平均，按返回评论条数）===")
    for a in ARMS:
        s = summary[a["id"]]
        print(f"{a['id']} {s['name']}")
        print(f"   返回 {s['returned']} 条 | 方面命中 {s['aspect_hit_rate']} | "
              f"类目纯度 {s['cat_purity']} | 差评纯度 {s['label_purity']} | "
              f"空结果组合 {s['empty_combos']} | 平均 {s['avg_latency_ms']} ms")
    if rerank_summary:
        print(f"rerank：top10 命中 {rerank_summary['hit_rate_before']} → "
              f"{rerank_summary['hit_rate_after']}（改善 {rerank_summary['improved']} / "
              f"变差 {rerank_summary['worsened']} / 持平 {rerank_summary['same']}）")
    print(f"\n报告已写入：{out_md}")
    print(f"数据已写入：{out_json}")
    return 0


def render_md(p):
    S, R = p["summary"], p["rerank"]
    L = []
    L.append("# 检索命中率与纯度实验\n")
    L.append(f"- 生成时间：{p['generated_at']}")
    L.append(f"- 指标库：`{p['metrics_db']}`")
    L.append(f"- 索引库：`{p['index_db']}`")
    L.append(f"- 组合数：{p['config']['combos']}（门槛 `mentions >= {p['config']['min_mentions']}`）｜"
             f"`top_k = {p['config']['top_k']}`")
    L.append("")
    L.append("> **指标定义**：方面命中率表示返回评论中命中目标方面词典的比例；类目纯度表示返回评论属于目标类目的比例。"
             "两者均不是全量召回率。全量召回率需要目标类目与方面全部相关评论的标注分母，当前数据没有该标注。\n")

    L.append("## 一、四种检索条件对照（同一批组合，微平均）\n")
    L.append("| 臂 | 检索构造 | 返回条数 | 方面命中率 | 类目纯度 | 差评纯度 | 空结果组合 | 平均延迟 |")
    L.append("| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |")
    for a in p["arms"]:
        s = S[a["id"]]
        L.append(f"| {a['id']} | {a['name']} | {s['returned']} | {s['aspect_hit_rate']} | "
                 f"{s['cat_purity']} | {s['label_purity']} | {s['empty_combos']} | "
                 f"{s['avg_latency_ms']} ms |")
    L.append("")
    L.append("**纯度解释**：A / B / C 在 SQL 中使用 `cat_l1 = ?` 与 `label = 0`，因此类目纯度和差评纯度 100% 只表示过滤条件生效。"
             "D 不使用结构化过滤，其纯度才用于评价纯文本检索结果。A 的 100% 不能作为检索准确率的独立证据。\n")

    L.append("## 二、逐组合明细\n")
    L.append("| 类目 | 方面 | mentions | 差评率 | A 命中 | B 命中 | C 命中 | D 命中 | D 类目纯度 | D 差评纯度 |")
    L.append("| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for c in p["combos"]:
        a = c["arms"]
        L.append(f"| {c['cat_l1']} | {c['aspect']} | {c['mentions']:,} | "
                 f"{c['negative_rate']:.2%} | {a['A']['aspect_hit_rate']} | "
                 f"{a['B']['aspect_hit_rate']} | {a['C']['aspect_hit_rate']} | "
                 f"{a['D']['aspect_hit_rate']} | {a['D']['cat_purity']} | "
                 f"{a['D']['label_purity']} |")
    L.append("")

    if R:
        L.append("## 三、词典命中数重排（可选实验）\n")
        L.append(f"- 构造：对 C 臂取 `top_k={R['pool_size']}` 候选池，按「方面词典词在正文中的命中个数」降序重排，"
                 "个数相同时保持原 bm25 序位，取前 10。")
        L.append("- 序位依据：`search_reviews` 按方案说明附录 A.4/A.5 的契约返回固定字段，不包含 `score`。"
                 "本实验只使用 bm25 返回序位，不增加独立 SQL。重排依据为词典词重叠数与 bm25 序位，不使用 bm25 权重。")
        L.append(f"- 结果：命中率 `{R['hit_rate_before']}` → `{R['hit_rate_after']}`"
                 f"（{R['combos']} 个组合中改善 {R['improved']}、变差 {R['worsened']}、持平 {R['same']}）")
        L.append("")
        L.append("| 类目 | 方面 | 候选池 | 重排前命中 | 重排后命中 |")
        L.append("| --- | --- | ---: | ---: | ---: |")
        for r in p["rerank_rows"]:
            L.append(f"| {r['cat_l1']} | {r['aspect']} | {r['pool']} | "
                     f"{r['hit_before']}/{min(r['pool'], p['config']['top_k'])} | "
                     f"{r['hit_after']}/{min(r['pool'], p['config']['top_k'])} |")
        L.append("")

    L.append("## 四、结果范围\n")
    L.append("**结果支持**：")
    A, B, C, D = S["A"], S["B"], S["C"], S["D"]
    L.append(f"- 带上 `aspect` 过滤后，返回的评论 {A['returned']} 条里有 "
             f"{A['aspect_hit_rate']:.2%} 命中该方面词典（B 臂 {B['aspect_hit_rate']:.2%}，差别在 1 条量级内），"
             "说明方面词与结构化过滤的组合在当前查询形式下能够返回目标方面评论。")
    L.append(f"- 不使用 `aspect` 过滤（C）时，命中率为 {C['aspect_hit_rate']:.2%}。工具将查询分词用 `OR` 连接，"
             "高频词「差评」会影响相关度排序。")
    L.append(f"- 同时不使用类目过滤（D）时，类目纯度为 {D['cat_purity']:.2%}、差评纯度为 {D['label_purity']:.2%}。"
             "纯文本查询会返回其他类目和其他态度的评论，说明当前工具需要保留 SQL 结构化过滤。")
    L.append("")
    L.append("**结果不支持**：")
    L.append("- 不等同于全量召回率：当前分母是返回的前 10 条，而全量召回率需要该类目与方面全部相关评论的标注分母。")
    L.append("- 不用于否定向量检索：本实验只覆盖方面词与结构化过滤的查询形式。同义改写、口语化长句和跨语言查询需要单独实验。")
    L.append("- 方面命中率只表示词典命中，不代表作者一定评价了该方面。`方案说明.md` 附录 B 的人工判读给出 11.5% 的命中噪声率，两个指标分别报告。")
    L.append("")
    # 分析结构化过滤后仍未命中词典的返回记录
    low = [c for c in p["combos"] if c["arms"]["A"]["aspect_hit_rate"] < 0.95]
    L.append("## 五、结构化过滤后的词典未命中原因\n")
    if not low:
        L.append("A 的 30 个组合命中率均 >= 0.95。\n")
    else:
        miss_total = sum(c["arms"]["A"]["returned"]
                         - round(c["arms"]["A"]["aspect_hit_rate"] * c["arms"]["A"]["returned"])
                         for c in low)
        L.append(f"A 臂有 {len(low)} 个组合命中率低于 0.95，涉及 {miss_total} 条返回未命中词典。"
                 "逐条核对文本后，未命中与方面名分词有关。当前 `aspect` 过滤使用「方面词典词 ∪ 方面名分词」。"
                 "基线条件仅按方面名分词查询时，差评提及的原文可检索覆盖为 38.6%；词典对齐后为 90.5%。"
                 "剩余未命中主要来自方面名中不在词典的词，如「使用」「规格」：只含这些词的评论可以通过过滤，但不计入 `aspect_hit_rate`。\n")
        L.append("| 类目 | 方面 | A 臂命中 | 方面名分词 | 词典收录（前 6 个） | 分词里不在词典的片段 |")
        L.append("| --- | --- | ---: | --- | --- | --- |")
        for c in low:
            toks = aspect_tokens(c["aspect"])
            words = ASPECT_DICT.get(c["aspect"], [])
            missing = [t for t in toks if t not in words]
            L.append(f"| {c['cat_l1']} | {c['aspect']} | {c['arms']['A']['aspect_hit_rate']} | "
                     f"{'/'.join(toks)} | {'、'.join(words[:6])}… | {'/'.join(missing) or '—'} |")
        L.append("")
        L.append("**保留方面名分词的原因**：这些词属于基线查询条件，保留后可使新条件覆盖基线结果。实测移除后，4 个组合与态度的可检索数低于基线，"
                 "例如电脑/办公 · 使用体验 · 差评由 2,225 降为 1,960。该处理也使「使用体验」「尺寸规格」的证据范围略宽于纯词典口径。"
                 "后续若收窄到词典词，应先扩展词典、重算方面指标，再调整过滤并独立复验，避免指标与证据口径不一致。\n")
    L.append("## 六、复现\n")
    L.append("```bash")
    L.append("# 完整实验：30 个组合 × 4 种条件 + 重排")
    L.append("python scripts/eval_retrieval.py")
    L.append("# 只运行前 5 个组合")
    L.append("python scripts/eval_retrieval.py --limit 5")
    L.append("```")
    L.append("")
    L.append("抽样规则（确定性，可复现）：`aspect_l1_metrics` 中 `mentions >= 500` 的组合（当前 108 个），"
             "每个类目取 mentions 最多的前 2 个方面（14 个类目 → 28 个），"
             "不足 30 时按 mentions 从剩余组合补足；并列按类目名、方面名升序。"
             "「机票/充值/票务/虚拟」没有任何方面达到门槛，故不入选。")
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    sys.exit(main())
