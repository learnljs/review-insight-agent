"""生成用户画像指标表（公开数据集 yf_amazon，userId 为匿名编号）。

口径：
- 用户 = 数据集匿名 userId，不做真实身份识别。
- 常买类目 = 该用户评论数最多的一级类目（catIds 首级 -> categories.csv）。
- 用户活跃度分层按评论次数：1 / 2-3 / 4-10 / 11-50 / 50+。
- 数字全部来自 ratings.csv + products.csv + categories.csv 聚合，落 SQLite 指标表。
- 分块流式读取，控制内存峰值（7.2M 行一次性 groupby 会触发 OOM）。

运行：python scripts/build_user_profile.py
"""

import json
import sqlite3
from collections import defaultdict
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
BASE = ROOT.parent / "data" / "yf_amazon"
DB = ROOT / "outputs" / "large" / "query" / "metrics.db"
WEB = ROOT / "web"


def main() -> None:
    cats = pd.read_csv(BASE / "categories.csv")
    catmap = dict(zip(cats["catId"], cats["category"]))
    prod = pd.read_csv(BASE / "products.csv", usecols=["productId", "catIds"])
    prod["cat1"] = pd.to_numeric(
        prod["catIds"].astype(str).str.split(",").str[0].str.strip(), errors="coerce"
    )
    prod["cat_l1"] = prod["cat1"].map(catmap)
    pmap = dict(zip(prod["productId"], prod["cat_l1"]))
    del prod
    print(f"[1/6] 商品类目映射 {len(pmap):,}", flush=True)

    # 分块流式聚合：userId -> [reviews, sum_rating, neg, {cat: count}]
    stat: dict[int, list] = defaultdict(lambda: [0, 0, 0, defaultdict(int)])
    total_rows = 0
    mapped = 0
    for chunk in pd.read_csv(
        BASE / "ratings.csv",
        usecols=["userId", "productId", "rating", "timestamp"],
        chunksize=400_000,
    ):
        total_rows += len(chunk)
        chunk = chunk.dropna(subset=["userId"])
        for uid, pid, rating in zip(
            chunk["userId"].to_numpy(),
            chunk["productId"].to_numpy(),
            chunk["rating"].to_numpy(),
        ):
            cat = pmap.get(pid)
            if cat is None:
                continue
            s = stat[int(uid)]
            s[0] += 1
            s[1] += int(rating)
            if rating <= 2:
                s[2] += 1
            s[3][cat] += 1
            mapped += 1
        print(f"  已读 {total_rows:,} 行，用户 {len(stat):,}", flush=True)
    print(f"[2/6] 聚合完成：{mapped:,} 行可映射 / {total_rows:,} 行", flush=True)

    rows = []
    uc_rows = []
    for uid, (n, rsum, neg, catcount) in stat.items():
        top_cat, top_n = max(catcount.items(), key=lambda kv: kv[1])
        rows.append(
            {
                "userId": uid,
                "reviews": n,
                "avg_rating": round(rsum / n, 4),
                "neg_rate": round(neg / n, 4),
                "top_cat": top_cat,
                "top_cat_n": top_n,
                "n_cats": len(catcount),
            }
        )
        for cat, cn in catcount.items():
            if cn >= 2:
                uc_rows.append((uid, cat, cn))
    profile = pd.DataFrame(rows)
    uc = pd.DataFrame(uc_rows, columns=["userId", "cat_l1", "n"])
    del stat
    print(f"[3/6] 用户画像 {len(profile):,} / 用户×类目 {len(uc):,}", flush=True)

    conn = sqlite3.connect(DB)
    profile.to_sql("user_profile_metrics", conn, if_exists="replace", index=False)
    uc.to_sql("user_category_metrics", conn, if_exists="replace", index=False)
    conn.commit()
    conn.close()
    print("[4/6] 落表完成", flush=True)

    a = profile[profile["reviews"] >= 10].nlargest(8, "reviews")
    b = profile[profile["reviews"] >= 10].nlargest(6, "n_cats")
    cols = ["userId", "reviews", "avg_rating", "neg_rate", "top_cat", "top_cat_n", "n_cats"]

    out = json.loads((WEB / "profile-data.json").read_text(encoding="utf-8"))
    out["typical_users"] = {
        "most_reviews": a[cols].to_dict("records"),
        "most_categories": b[cols].to_dict("records"),
    }
    out["mapped_reviews"] = mapped
    (WEB / "profile-data.json").write_text(
        json.dumps(out, ensure_ascii=False), encoding="utf-8"
    )
    (WEB / "profile-data.js").write_text(
        "window.PROFILE_DATA = "
        + json.dumps(out, ensure_ascii=False, separators=(",", ":"))
        + ";\n",
        encoding="utf-8",
    )
    print("[5/6] 典型用户:", a.head(3)[cols].to_dict("records"), flush=True)
    print("[6/6] 完成", flush=True)


if __name__ == "__main__":
    main()
