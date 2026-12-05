"""为典型用户补充真实评论标题（不是昵称，数据集没有昵称字段）。

数据口径：ratings.csv 的 title 列是用户给商品的评论标题，非用户昵称。
本脚本按 userId 取每位用户最近一条非空标题，写入画像快照。

运行：python scripts/enrich_user_titles.py
产出：web/profile-data.json / web/profile-data.js
"""

import json
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
RATINGS = ROOT.parent / "data" / "yf_amazon" / "ratings.csv"
MAX_TITLE = 24


def main() -> None:
    data = json.loads((WEB / "profile-data.json").read_text(encoding="utf-8"))
    users = {}
    records = []  # 同一用户可能同时出现在两张表里，两份都要补
    for group in data["typical_users"].values():
        for u in group:
            uid = int(u["userId"])
            users[uid] = u
            records.append((uid, u))
    wanted = set(users)
    print("典型用户", len(wanted))

    # 分块扫描，只留下目标用户，避免一次性载入 720 万行
    hits = {uid: [] for uid in wanted}
    for chunk in pd.read_csv(
        RATINGS,
        usecols=["userId", "timestamp", "title", "comment"],
        chunksize=400_000,
    ):
        sub = chunk[chunk["userId"].isin(wanted)]
        if sub.empty:
            continue
        for uid, ts, title, comment in sub[
            ["userId", "timestamp", "title", "comment"]
        ].itertuples(index=False, name=None):
            t = str(title).strip() if pd.notna(title) else ""
            c = str(comment).strip() if pd.notna(comment) else ""
            # 标题优先；没有标题就用评论的前一小段，保证每个典型用户都有代表发言
            text = t if t and t.lower() != "nan" else c[:MAX_TITLE]
            if text:
                hits[int(uid)].append((int(ts) if pd.notna(ts) else 0, text))

    for uid, u in records:
        rows = sorted(hits.get(uid, []), key=lambda x: x[0], reverse=True)
        # 优先取短而有态度的评论标题；长商品名/型号不算代表发言
        nice = [x for x in rows if 2 <= len(x[1]) <= MAX_TITLE]
        text = (nice or rows)[0][1] if rows else ""
        if len(text) > MAX_TITLE:
            text = text[:MAX_TITLE] + "…"
        u["sample_title"] = text
        u["sample_count"] = len(rows)

    filled = sum(1 for u in users.values() if u.get("sample_title"))
    print("取到代表发言", filled, "/", len(users))

    (WEB / "profile-data.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8"
    )
    (WEB / "profile-data.js").write_text(
        "window.PROFILE_DATA = "
        + json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        + ";\n",
        encoding="utf-8",
    )
    for u in list(users.values())[:3]:
        print(u["userId"], "->", u.get("sample_title", ""))
    print("已更新 profile-data.json / profile-data.js")


if __name__ == "__main__":
    main()
