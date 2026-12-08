"""核验主数据四份文件的字段、表间映射与类目链格式。

使用标准库 csv 流式扫描，不依赖 Spark。
运行：python scripts/probe_large.py
输出：outputs/large/reports/large_probe.json 与控制台摘要
"""

import csv
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
from config.config import get_dataset

DATA = Path(get_dataset("large")["path"])
OUT = REPO / "outputs" / "large" / "reports"
csv.field_size_limit(10 ** 7)


def read_csv(path):
    with path.open("r", encoding="utf-8", newline="") as f:
        yield from csv.DictReader(f)


def main():
    result = {"files": {}, "checks": {}}

    # ---- categories：catId -> name ----
    cats = {}
    cat_dup = 0
    cat_empty = 0
    for r in read_csv(DATA / "categories.csv"):
        cid = (r.get("catId") or "").strip()
        name = (r.get("category") or "").strip()
        if cid in cats:
            cat_dup += 1
        cats[cid] = name
        if not name:
            cat_empty += 1
    result["files"]["categories"] = {
        "rows": len(cats) + cat_dup,
        "unique_catId": len(cats),
        "duplicate_catId": cat_dup,
        "empty_name": cat_empty,
    }

    # ---- products：productId / name / catIds 链 ----
    prod_ids = set()
    prod_dup = 0
    prod_empty_name = 0
    chain_len = Counter()
    unknown_cat = Counter()
    sample_chains = []
    for r in read_csv(DATA / "products.csv"):
        pid = (r.get("productId") or "").strip()
        if pid in prod_ids:
            prod_dup += 1
        prod_ids.add(pid)
        if not (r.get("name") or "").strip():
            prod_empty_name += 1
        raw = (r.get("catIds") or "").strip()
        chain = [c.strip() for c in raw.split(",") if c.strip()]
        chain_len[len(chain)] += 1
        for c in chain:
            if c not in cats:
                unknown_cat[c] += 1
        if len(sample_chains) < 5:
            sample_chains.append({
                "productId": pid,
                "name": (r.get("name") or "")[:60],
                "catIds": chain,
                "catNames": [cats.get(c, "<UNKNOWN>") for c in chain],
            })
    result["files"]["products"] = {
        "rows": len(prod_ids) + prod_dup,
        "unique_productId": len(prod_ids),
        "duplicate_productId": prod_dup,
        "empty_name": prod_empty_name,
        "chain_length_distribution": dict(sorted(chain_len.items())),
        "unknown_catId_kinds": len(unknown_cat),
        "unknown_catId_hits": sum(unknown_cat.values()),
        "sample_chains": sample_chains,
    }

    # ---- links：productId -> amazonId ----
    link_ids = set()
    link_dup = 0
    for r in read_csv(DATA / "links.csv"):
        pid = (r.get("productId") or "").strip()
        if pid in link_ids:
            link_dup += 1
        link_ids.add(pid)
    result["files"]["links"] = {
        "rows": len(link_ids) + link_dup,
        "unique_productId": len(link_ids),
        "duplicate_productId": link_dup,
    }

    # ---- ratings：流式扫 720 万行 ----
    n = 0
    rating_dist = Counter()
    empty_comment = 0
    empty_title = 0
    missing_product = 0
    bad_rating = 0
    ts_min, ts_max = None, None
    users = set()
    for r in read_csv(DATA / "ratings.csv"):
        n += 1
        rating = (r.get("rating") or "").strip()
        try:
            rv = float(rating)
            rating_dist[rating] += 1
            if rv < 1 or rv > 5:
                bad_rating += 1
        except ValueError:
            bad_rating += 1
        if not (r.get("comment") or "").strip():
            empty_comment += 1
        if not (r.get("title") or "").strip():
            empty_title += 1
        pid = (r.get("productId") or "").strip()
        if pid not in prod_ids:
            missing_product += 1
        users.add((r.get("userId") or "").strip())
        ts = (r.get("timestamp") or "").strip()
        if ts:
            try:
                t = int(float(ts))
                if ts_min is None or t < ts_min:
                    ts_min = t
                if ts_max is None or t > ts_max:
                    ts_max = t
            except ValueError:
                pass
    result["files"]["ratings"] = {
        "rows": n,
        "rating_distribution": dict(sorted(rating_dist.items())),
        "bad_rating": bad_rating,
        "empty_comment": empty_comment,
        "empty_comment_rate": round(empty_comment / n, 6) if n else None,
        "empty_title": empty_title,
        "unique_userId": len(users),
        "rating_productId_not_in_products": missing_product,
        "timestamp_min": ts_min,
        "timestamp_max": ts_max,
        "timestamp_min_utc": datetime.fromtimestamp(ts_min, timezone.utc).strftime("%Y-%m-%d") if ts_min else None,
        "timestamp_max_utc": datetime.fromtimestamp(ts_max, timezone.utc).strftime("%Y-%m-%d") if ts_max else None,
    }

    # ---- 闸门一预检结论 ----
    result["checks"] = {
        "G2_products_unique": prod_dup == 0,
        "G2_categories_unique": cat_dup == 0,
        "G2_all_catIds_resolved": len(unknown_cat) == 0,
        "G2_all_ratings_have_product": missing_product == 0,
        "G2_products_links_aligned": len(prod_ids) == len(link_ids),
        "note": "links.csv 是 productId<->amazonId 对照，不含 catIds；类目链在 products.csv",
    }

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "large_probe.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
