"""T09 —— 检索命中率与纯度实验（诚实命名：不是严格意义的 recall）。

要回答的问题：只靠「中文分词 + FTS5 + bm25」的关键词检索，命中质量到底怎么样？
给「为什么不上向量库」补一份可复核的实测，而不是在报告里写一句断言。

三个指标（都按「返回的评论条数」做微平均，不是查全率）：
- aspect_hit_rate：返回评论的正文里，命中该方面词典任一词的比例 —— 衡量「召回的评论真的在说这个方面」；
- cat_purity：返回评论的 cat_l1 等于目标类目的比例 —— 衡量「有没有跨类目乱召回」；
- label_purity：返回评论 label=0 的比例 —— 这条**主要是回归检查**：工具带了 label 过滤就必然 100%，
  不等于检索好不好；只有不带过滤的 D 臂才是真实测量。

四臂对照（同一批 30 个「类目 × 方面」组合，top_k=10）：
- A 现网用法：query=方面名，带 aspect 过滤 + label + cat_l1；
- B 多加一个词：query="方面名 差评"，过滤同 A；
- C 去掉 aspect 过滤：query="方面名 差评"，只带 label + cat_l1；
- D 只按文本搜：query="方面名 差评"，不带任何结构化过滤（含 label）。

为什么要 D：A/B/C 都带 cat_l1 与 label 的 SQL 过滤，纯度必然 100%，那是「过滤生效」的证明，
不是检索质量的成绩。只有 D 能回答「不靠过滤、纯关键词搜，杂质有多少」——这正是选型要看的差别。

可选 rerank（不加依赖、不重建索引）：对 C 臂取 top_k=20，按「方面词典词在正文里的命中个数」重排，
相同个数时以原 bm25 序位为次序（工具契约没返回 bm25 原始分数，只有序位；不另写一套 SQL 取数）。

输出：
    outputs/large/reports/eval/retrieval_eval.json
    outputs/large/reports/eval/retrieval_eval.md

用法：
    python scripts/eval_retrieval.py                # 30 组合 × 4 臂 + rerank
    python scripts/eval_retrieval.py --limit 5      # 先跑 5 个组合试通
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

from src.data_layer.aspect import ASPECT_DICT          # 方面词典（与指标表同源）
from src.tools.search_reviews import search_reviews, SearchReviewsError

METRICS_DB = REPO / "outputs" / "large" / "query" / "metrics.db"
OUT_DIR = REPO / "outputs" / "large" / "reports" / "eval"
OUT_JSON = OUT_DIR / "retrieval_eval.json"
OUT_MD = OUT_DIR / "retrieval_eval.md"


def repo_placeholder(path):
    """仓库内的路径写成 `<repo>/...`：报告要入库、仓库是公开的，不贴本机绝对路径。

    每次运行都会重写报告，所以脱敏必须发生在生成这一步，而不是事后手改。
    """
    try:
        return "<repo>/" + Path(path).resolve().relative_to(REPO).as_posix()
    except ValueError:
        return str(path)

MIN_MENTIONS = 500          # 组合抽样门槛（任务卡规定）
N_COMBOS = 30
TOP_K = 10
RERANK_POOL = 20            # rerank 候选池（工具上限 20）


# ---------------------------------------------------------------- 抽样
def pick_combos(n=N_COMBOS, min_mentions=MIN_MENTIONS):
    """确定性地选 n 个「类目 × 方面」组合。

    规则（写进报告，保证可复现、不挑好看的）：
      1. 只看 aspect_l1_metrics 里 mentions >= min_mentions 的组合（当前 108 个）；
      2. 每个类目先取 mentions 最多的前 2 个方面（14 个类目 → 28 个）；
         并列时按方面名升序，避免依赖表的物理顺序；
      3. 仍不足 n 时，从剩余组合里按 mentions 从大到小补（并列按类目名、方面名升序）。
    「机票/充值/票务/虚拟」没有任何方面的 mentions 达到门槛，因此天然不入选。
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

    用途：解释「带 aspect 过滤为何仍有个别返回不命中词典」。T18 起过滤条件是
    「方面词典的词 ∪ 这些方面名词」；其中不在词典里的名词（如「使用」「规格」）
    是为了对旧条件保持超集才保留的，只含这些词的评论会被放行，但不计为命中。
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
    {"id": "A", "name": "query=方面名 + aspect 过滤（现网用法）",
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
    except SearchReviewsError as e:      # 参数问题要看见，不要吞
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
    ap = argparse.ArgumentParser(description="T09 检索命中率与纯度实验")
    ap.add_argument("--limit", type=int, default=N_COMBOS, help="只跑前 N 个组合（试通）")
    ap.add_argument("--top-k", type=int, default=TOP_K)
    ap.add_argument("--no-rerank", action="store_true", help="跳过 rerank 对照")
    ap.add_argument("--render-only", action="store_true",
                    help="不重跑检索，只按已有 JSON 重渲染 Markdown")
    args = ap.parse_args(argv)

    if args.render_only:
        if not OUT_JSON.exists():
            raise SystemExit(f"没有可用的 JSON：{OUT_JSON}，先跑一次全量")
        payload = json.loads(OUT_JSON.read_text(encoding="utf-8"))
        OUT_MD.write_text(render_md(payload), encoding="utf-8")
        print(f"已按 {OUT_JSON.name} 重渲染：{OUT_MD}")
        return 0

    combos = pick_combos()[:args.limit]
    # 小批试通不覆盖全量产物：--limit 小于全量组合数时写到 *_smoke.*，
    # 否则一次「试跑 2 个组合」会把 30 组合的报告冲掉（本任务就踩过一次）。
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
    L.append("# 检索命中率与纯度实验（T09）\n")
    L.append(f"- 生成时间：{p['generated_at']}")
    L.append(f"- 指标库：`{p['metrics_db']}`")
    L.append(f"- 索引库：`{p['index_db']}`")
    L.append(f"- 组合数：{p['config']['combos']}（门槛 `mentions >= {p['config']['min_mentions']}`）｜"
             f"`top_k = {p['config']['top_k']}`")
    L.append("")
    L.append("> **命名口径（先看这段）**：本实验测的是「返回结果里有多少条真的在说这个方面、"
             "有多少条落在别的类目」，属于**命中率 / 纯度**，不是信息检索意义上的 recall"
             "（recall 需要「该方面全部相关评论」这个分母，公开数据没有该标注，算不出来）。"
             "报告里一律不写 recall 这个词，也不拿它当召回率用。\n")

    L.append("## 一、四臂对照（同一批组合，微平均）\n")
    L.append("| 臂 | 检索构造 | 返回条数 | 方面命中率 | 类目纯度 | 差评纯度 | 空结果组合 | 平均延迟 |")
    L.append("| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |")
    for a in p["arms"]:
        s = S[a["id"]]
        L.append(f"| {a['id']} | {a['name']} | {s['returned']} | {s['aspect_hit_rate']} | "
                 f"{s['cat_purity']} | {s['label_purity']} | {s['empty_combos']} | "
                 f"{s['avg_latency_ms']} ms |")
    L.append("")
    L.append("**纯度必须读懂再引用**：A / B / C 三臂在 SQL 里直接带了 `cat_l1 = ?` 与 `label = 0`，"
             "所以「类目纯度 100%」「差评纯度 100%」是**过滤生效的证明**，不是检索质量的成绩；"
             "只有 D 臂（不带任何结构化过滤、纯按文本搜）的纯度才是真实测量。"
             "把 A 臂的 100% 当成「检索很准」写进报告，是把结构性通过当成果，属夸大。\n")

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
        L.append("## 三、轻量 rerank（可选实验）\n")
        L.append(f"- 构造：对 C 臂取 `top_k={R['pool_size']}` 候选池，按「方面词典词在正文中的命中个数」降序重排，"
                 "个数相同时保持原 bm25 序位，取前 10。")
        L.append("- 为什么用序位而不是 bm25 原始分数：`search_reviews` 的返回字段按契约（方案说明附录 A.4/A.5）"
                 "冻结，不含 `score`；为了不引入第二套取数 SQL，这里只把 bm25 的**排序**当次序用。"
                 "因此这次 rerank 是「词重叠 + bm25 序位」，不是「词重叠 + bm25 权重」。")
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

    L.append("## 四、这些数字能说明什么、不能说明什么\n")
    L.append("**能说明**：")
    A, B, C, D = S["A"], S["B"], S["C"], S["D"]
    L.append(f"- 带上 `aspect` 过滤后，返回的评论 {A['returned']} 条里有 "
             f"{A['aspect_hit_rate']:.2%} 命中该方面词典（B 臂 {B['aspect_hit_rate']:.2%}，差别在 1 条量级内），"
             "说明「方面词 + 结构化过滤」这套构造在**当前查询形态**下有效：不需要语义模型就能拿到该方面的评论。")
    L.append(f"- 一旦去掉 `aspect` 过滤（C 臂），命中率掉到 {C['aspect_hit_rate']:.2%}：工具把 query 分出的词用 `OR` 连接，"
             "`差评` 这个高频词把相关度排序带偏了。")
    L.append(f"- 连类目过滤也去掉（D 臂），类目纯度只有 {D['cat_purity']:.2%}、差评纯度 {D['label_purity']:.2%}："
             "纯关键词搜会跨类目乱召回、也会把好评当差评捞回来。这是「结构化过滤必须在 SQL 层做」的直接证据。")
    L.append("")
    L.append("**不能说明**：")
    L.append("- 不能等价于 recall / 召回率：分母应是「该方面该类的全部相关评论」，公开数据没有这个标注；"
             "本实验的分母是「返回的前 10 条」，本质是**精确率视角的纯度检查**。")
    L.append("- 不能说明「向量库没用」：本实验只证明「当前查询形态（方面词 + 过滤）下关键词检索够用」；"
             "对「同义改写、口语化长句、跨语言」这类查询，关键词会掉，需要另做实验才能下结论。")
    L.append("- 命中率是**词典命中**，不是「作者真的在评价这个方面」：词典命中存在噪声，"
             "`方案说明.md` 附录 B 的人工抽检给出的命中噪声率是 11.5%，这两个数字不要混着引用。")
    L.append("")
    # 第五节：带过滤仍有漏网的原因（由数据算出，不靠印象）
    low = [c for c in p["combos"] if c["arms"]["A"]["aspect_hit_rate"] < 0.95]
    L.append("## 五、带 `aspect` 过滤为何仍有漏网（顺带发现的口径空隙）\n")
    if not low:
        L.append("A 臂 30 个组合的命中率均 >= 0.95，未发现空隙。\n")
    else:
        miss_total = sum(c["arms"]["A"]["returned"]
                         - round(c["arms"]["A"]["aspect_hit_rate"] * c["arms"]["A"]["returned"])
                         for c in low)
        L.append(f"A 臂有 {len(low)} 个组合命中率低于 0.95，涉及 {miss_total} 条返回未命中词典。"
                 "逐条看文本后确认原因：自 T18 起 `aspect` 过滤用「方面词典的词 ∪ 方面名切出来的词」构造，"
                 "与指标表统计方面时用的是同一本词典（改前只按方面名词查，指标表记的差评提及只有 38.6% 能检索到原文；"
                 "T18 后为 90.5%）。仍会漏网的只剩方面名里**不在词典中**的词（如「使用」「规格」）："
                 "只含这些词的评论会被过滤放行，却不被 `aspect_hit_rate` 计为命中。\n")
        L.append("| 类目 | 方面 | A 臂命中 | 方面名分词 | 词典收录（前 6 个） | 分词里不在词典的片段 |")
        L.append("| --- | --- | ---: | --- | --- | --- |")
        for c in low:
            toks = aspect_tokens(c["aspect"])
            words = ASPECT_DICT.get(c["aspect"], [])
            missing = [t for t in toks if t not in words]
            L.append(f"| {c['cat_l1']} | {c['aspect']} | {c['arms']['A']['aspect_hit_rate']} | "
                     f"{'/'.join(toks)} | {'、'.join(words[:6])}… | {'/'.join(missing) or '—'} |")
        L.append("")
        L.append("**明知不在词典里，为什么还留着这些词**：它们是 T18 之前旧条件的一部分，留着才能保证新条件是旧条件的"
                 "**超集**——任何以前查得到的评论现在仍然查得到。实测去掉它们会让 4 个组合/态度的可检索数比旧条件还少"
                 "（如 电脑/办公 · 使用体验 · 差评：2,225 → 1,960）。代价是「使用体验」「尺寸规格」两个方面的"
                 "证据比指标表口径略宽。要收紧到「只认词典词」，正确顺序是「词典补词 → 重跑方面指标表 → 再收紧过滤」，"
                 "单独评测后再改，不要只动过滤这一头。\n")
    L.append("## 六、复现\n")
    L.append("```bash")
    L.append("# 全量：30 组合 × 4 臂 + rerank")
    L.append("python scripts/eval_retrieval.py")
    L.append("# 试通：只跑前 5 个组合")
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
