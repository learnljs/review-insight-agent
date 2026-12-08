"""深层洞察数据快照：从指标表导出页面中尚未展示的六组结论。

约束：数字只从 metrics.db 的指标表出，不在前端现算、不编造。
证据原文从 review_index.db 按 source_id 取回，可逐条回溯。

运行：python scripts/build_insight_data.py
产出：web/insight-data.json / web/insight-data.js
"""

import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
DB = ROOT / "outputs" / "large" / "query" / "metrics.db"
INDEX = ROOT / "outputs" / "large" / "query" / "review_index.db"

# 结论要挂的真实评论编号（取自 review_index.db，均为差评）
EVIDENCE_IDS = {
    "service": [
        "yf_amazon:5:748549", "yf_amazon:7:141980",
        "yf_amazon:7:142019", "yf_amazon:2:425130",
    ],
    "finance": ["yf_amazon:6:499720", "yf_amazon:7:129449"],
    "quality": ["yf_amazon:3:281078"],  # 标注噪音样例：1 星配好评文字
}


def build_payload() -> dict:
    c = sqlite3.connect(str(DB))
    c.row_factory = sqlite3.Row

    out = {}

    # 1) 一级品类差评率排行（好评率分母只含正+负）
    out["category_bad"] = [
        {"cat": r["cat_l1"], "total": r["total"],
         "bad_rate": round(1 - r["positive_rate"], 4)}
        for r in c.execute(
            "SELECT cat_l1,total,positive_rate FROM category_l1_metrics "
            "ORDER BY positive_rate ASC"
        )
    ]

    # 2) 三级细分品类两极（评论量门槛 5000）
    l3 = list(c.execute(
        "SELECT cat_l1,cat_l3,total,positive_rate FROM category_l3_metrics "
        "WHERE total>=5000 ORDER BY positive_rate"
    ))
    fmt = lambda rs: [
        {"cat": r["cat_l1"] + "/" + r["cat_l3"], "total": r["total"],
         "bad_rate": round(1 - r["positive_rate"], 4)}
        for r in rs
    ]
    out["l3_worst"] = fmt(l3[:8])
    out["l3_best"] = fmt(list(reversed(l3[-8:])))
    out["l3_threshold"] = 5000
    out["l3_count"] = len(l3)

    # 3) 八方面差评率（按正+负提及数汇总加权）
    # 正/中/负三档数量一并导出，供「方面情感正负中分布」堆叠图使用。
    out["aspects"] = [
        {"aspect": r["aspect"], "mentions": r["m"],
         "positive": r["p"], "negative": r["n"], "neutral": r["neu"],
         "pos_pct": round(r["p"] / r["m"], 4) if r["m"] else None,
         "neu_pct": round(r["neu"] / r["m"], 4) if r["m"] else None,
         "neg_pct": round(r["n"] / r["m"], 4) if r["m"] else None,
         "bad_rate": round(1 - r["pr"], 4)}
        for r in c.execute(
            "SELECT aspect,SUM(mentions) m,SUM(positive) p,SUM(negative) n,"
            "SUM(neutral) neu,"
            "ROUND(1.0*SUM(positive)/(SUM(positive)+SUM(negative)),4) pr "
            "FROM aspect_l1_metrics GROUP BY aspect ORDER BY pr"
        )
    ]

    # 4) 各品类最痛的方面（提及数门槛 500，取差评率最高 2 个）
    pain = []
    for cat in ["手机/数码", "电脑/办公", "美妆个护", "服饰服装", "家居生活", "图书音像"]:
        rows = c.execute(
            "SELECT aspect,mentions,positive_rate FROM aspect_l1_metrics "
            "WHERE cat_l1=? AND mentions>=500 ORDER BY positive_rate LIMIT 2", (cat,)
        ).fetchall()
        if rows:
            pain.append({
                "cat": cat,
                "items": [{"aspect": r["aspect"], "mentions": r["mentions"],
                           "bad_rate": round(1 - r["positive_rate"], 4)} for r in rows],
            })
    out["category_pain"] = pain

    # 4b) 三级类目口碑离散度：一级类目内部各三级类目好评率的极差
    # 评论量门槛 5000，降低样本量过低对极差的影响
    spread = c.execute(
        "SELECT cat_l1,MIN(positive_rate) lo,MAX(positive_rate) hi,COUNT(*) n "
        "FROM category_l3_metrics WHERE total>=5000 GROUP BY cat_l1 "
        "ORDER BY (MAX(positive_rate)-MIN(positive_rate)) DESC"
    ).fetchall()
    out["spread"] = [
        {"cat": r["cat_l1"], "range": round(r["hi"] - r["lo"], 4),
         "n": r["n"], "worst": round(1 - r["lo"], 4), "best": round(1 - r["hi"], 4)}
        for r in spread
    ]

    # 5) 用户活跃度 × 评分倾向（从 142 万用户指标表分层聚合）
    q = """SELECT CASE WHEN reviews=1 THEN '只评1条' WHEN reviews<=10 THEN '2-10条'
             WHEN reviews<=100 THEN '11-100条' ELSE '100条以上' END band,
             COUNT(*) u, ROUND(AVG(avg_rating),3) ar, ROUND(AVG(neg_rate),4) nr,
             MIN(reviews) ord
           FROM user_profile_metrics GROUP BY band ORDER BY ord"""
    out["activity"] = [
        {"band": r["band"], "users": r["u"], "avg_rating": r["ar"],
         "bad_rate": r["nr"]}
        for r in c.execute(q)
    ]

    # 6) 用户涉猎类目数分布（只留前 5 + 15，其余合并）
    nc = {r[0]: r[1] for r in c.execute(
        "SELECT n_cats,COUNT(*) FROM user_profile_metrics GROUP BY n_cats"
    )}
    out["breadth"] = [
        {"n": k, "users": nc[k]}
        for k in [1, 2, 3, 4, 5, 15] if k in nc
    ]
    out["breadth_total"] = sum(nc.values())
    out["breadth_one"] = nc.get(1, 0)
    out["breadth_all"] = nc.get(15, 0)

    # 9) 年份趋势：逐年评分量与差评率（分母只含正+负，与全站口径一致）
    # 低样本年份（总评分<5000）打标，前端据此提示"仅供参考"，不据其判断口碑走向。
    yr = c.execute(
        "SELECT year,SUM(total) total,SUM(positive) p,SUM(negative) n "
        "FROM year_metrics GROUP BY year ORDER BY year"
    ).fetchall()
    out["year_trend"] = [
        {"year": r["year"], "total": r["total"],
         "bad_rate": round(1 - r["p"] * 1.0 / (r["p"] + r["n"]), 4)
                     if (r["p"] + r["n"]) else None,
         "low_sample": r["total"] < 5000}
        for r in yr
    ]
    out["year_low_sample_limit"] = 5000

    # 10) 品类 × 年份矩阵（year_metrics 现成 161 行）
    # 每格给出该品类该年的差评率与样本量；样本 < 5000 的格子前端淡化，不据此判断口碑走向。
    cy = c.execute(
        "SELECT cat_l1,year,total,positive,negative FROM year_metrics"
    ).fetchall()
    out["cat_year"] = [
        {"cat": r["cat_l1"], "year": r["year"], "total": r["total"],
         "bad_rate": round(r["negative"] / (r["positive"] + r["negative"]), 4)
                     if (r["positive"] + r["negative"]) else None,
         "low_sample": r["total"] < 5000}
        for r in cy
    ]

    # 11) 品类 × 方面矩阵（aspect_l1_metrics 现成 120 个组合）
    # 差评率分母只含正+负，与全站口径一致；mentions 供悬浮提示看样本量。
    ca = c.execute(
        "SELECT cat_l1,aspect,mentions,positive,negative,neutral,confident "
        "FROM aspect_l1_metrics"
    ).fetchall()
    out["cat_aspect"] = [
        {"cat": r["cat_l1"], "aspect": r["aspect"], "mentions": r["mentions"],
         "bad_rate": round(r["negative"] / (r["positive"] + r["negative"]), 4)
                     if (r["positive"] + r["negative"]) else None,
         "confident": bool(r["confident"])}
        for r in ca
    ]

    # 12) 结论对照基线（全站/同品类均值、四象限分割阈值），全部从指标表现算，
    # 页面只读不做口径计算；避免前端现算导致报告与指标表口径分叉。
    site = c.execute(
        "SELECT SUM(positive) p,SUM(negative) n FROM category_l1_metrics"
    ).fetchone()
    out["site_bad_rate"] = round(site["n"] / (site["p"] + site["n"]), 4)
    # 同品类均值：该品类 8 个方面的差评率均值（各品类等权，分母只含正+负）
    cm = c.execute(
        "SELECT cat_l1, AVG(1.0*negative/(positive+negative)) m "
        "FROM aspect_l1_metrics WHERE positive+negative>0 GROUP BY cat_l1"
    ).fetchall()
    out["cat_mean"] = {r["cat_l1"]: round(r["m"], 4) for r in cm}
    # 四象限阈值：x=提及量中位数，y=全站差评率（上面已算）
    ms = sorted(x["mentions"] for x in out["cat_aspect"])
    out["quad_mid"] = ms[len(ms) // 2] if ms else None
    c.close()

    # 7) 证据原文（按编号从评论库取回，逐条可回溯）
    # reviews 是 FTS5 虚表，source_id 为 UNINDEXED，直接按编号过滤会全表扫描
    # （单条约 7 秒，7 条累计约 65 秒，会拖垮页面首屏）。
    # 统一走 get_evidence 工具：它用 evidence_ref 映射表把编号换成 rowid，毫秒级返回。
    sys.path.insert(0, str(ROOT))
    from src.tools.get_evidence import get_evidence
    ev = {}
    for group, ids in EVIDENCE_IDS.items():
        res = get_evidence(ids)
        ev[group] = [
            {k: e[k] for k in ("source_id", "text", "rating", "label",
                               "cat_l1", "product_name", "year")}
            for e in res.get("evidence", [])
        ]
    out["evidence"] = ev

    # 8) 数据质量披露（口径来自指标表实测，写进页面注记）
    cov = c2 = sqlite3.connect(str(DB))
    rates = list(c2.execute(
        "SELECT cat_l1,total,with_comment FROM category_l1_metrics "
        "ORDER BY 1.0*with_comment/total"
    ))
    out["coverage"] = [
        {"cat": r[0], "pct": round(r[2] / r[1], 4)} for r in [rates[0], rates[-1]]
    ]
    out["comparable"] = c2.execute(
        "SELECT count(*) FROM product_rank_metrics WHERE sample_ok=1"
    ).fetchone()[0]
    out["products_total"] = c2.execute(
        "SELECT count(*) FROM product_rank_metrics"
    ).fetchone()[0]
    out["dup_names"] = c2.execute(
        "SELECT COUNT(*) FROM (SELECT product_name FROM product_rank_metrics "
        "GROUP BY product_name HAVING COUNT(*)>1)"
    ).fetchone()[0]
    c2.close()
    return out


def main() -> None:
    out = build_payload()
    txt = json.dumps(out, ensure_ascii=False, separators=(",", ":"))
    (WEB / "insight-data.json").write_text(
        json.dumps(out, ensure_ascii=False), encoding="utf-8"
    )
    (WEB / "insight-data.js").write_text(
        "window.INSIGHT_DATA = " + txt + ";\n", encoding="utf-8"
    )
    print("洞察快照已导出:", len(out), "组")
    print("  品类", len(out["category_bad"]), "细分两极", len(out["l3_worst"]),
          "+", len(out["l3_best"]), "方面", len(out["aspects"]),
          "品类痛点", len(out["category_pain"]), "活跃度", len(out["activity"]))
    print("  证据", sum(len(v) for v in out["evidence"].values()), "条")


if __name__ == "__main__":
    main()
