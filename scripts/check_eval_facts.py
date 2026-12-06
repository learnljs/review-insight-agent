"""T21 评测事实值体检：题库 facts 在期望表的哪一行（只提示，不改题）。

为什么需要它（`fuzzy_08` 的真实教训）：
- 题库 facts 是 2026-12-05 从 metrics.db 抄下来的字符串，评测靠字符串匹配。
- `fuzzy_08` 曾写 `0.921`——它**确实在 category_l1_metrics 里**，但属于「电脑/办公」，
  题注要的是两端「机票 0.9245 / 服饰 0.8711」。所以「库里有」不等于「这道题对」。
- 本脚本对每条 fact 打印它在期望表里的**命中行身份**（类目 / 商品名 / 方面等），
  让「数值在别人的行上」一眼可见；找不到或多处散落则标可疑，供人工复核。

不自动改题、不改数据库、不参与评测打分；只打印清单。

用法：
    python scripts/check_eval_facts.py
    python scripts/check_eval_facts.py --questions tests/eval/questions.jsonl
"""

import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

DEFAULT_DB = REPO / "outputs" / "large" / "query" / "metrics.db"
DEFAULT_QUESTIONS = REPO / "tests" / "eval" / "questions.jsonl"
MAX_SHOW = 6  # 一个 fact 最多展示多少处命中，避免刷屏
# 行的「身份列」：打印命中值时带上，才能看出数值属于哪个类目 / 商品 / 方面
IDENTITY_COLS = ("cat_l1", "cat_l3", "aspect", "product_name", "frequency_band",
                 "metric", "rating", "userId", "product_id", "year")


def as_number(s):
    """能当数字就用数值比较（0.921 vs 0.9210），否则返回 None 走文本匹配。"""
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def load_questions(path: Path) -> list[dict]:
    if not path.exists():
        raise SystemExit(f"题库不存在：{path}")
    return [json.loads(line) for line in
            path.read_text(encoding="utf-8").splitlines() if line.strip()]


def find_in_table(conn: sqlite3.Connection, table: str, fact: str) -> list[str]:
    """在单表里找 fact，返回「身份=… 列=值」形式的命中描述（最多 MAX_SHOW 条）。"""
    info = list(conn.execute(f"PRAGMA table_info({table})"))
    cols = [r[1] for r in info]
    ids = [c for c in IDENTITY_COLS if c in cols]
    sel = ", ".join([f'"{c}"' for c in cols])
    num = as_number(fact)
    hits = []
    for col in cols:
        if num is not None:
            # 数值列按数值相等，兼容 5 / 5.0 两种写法
            where, args = f'CAST("{col}" AS REAL) = ?', (num,)
        else:
            # 文本列做包含匹配（商品名 / 类目名 / 编号都按字符串匹配）
            where, args = f'CAST("{col}" AS TEXT) LIKE ?', (f"%{fact}%",)
        for row in conn.execute(
                f"SELECT {sel} FROM \"{table}\" WHERE {where} LIMIT ?",
                args + (MAX_SHOW,)):
            rec = dict(zip(cols, row))
            who = " ".join(f"{c}={rec[c]}" for c in ids if rec[c] is not None)
            val = str(rec[col])
            if len(val) > 40:
                val = val[:40] + "…"
            hits.append(f"{table}.{col}={val}" + (f" [{who[:120]}]" if who else ""))
            if len(hits) >= MAX_SHOW:
                return hits
    return hits


def main():
    ap = argparse.ArgumentParser(description="评测事实值体检（只提示不改题）")
    ap.add_argument("--db", default=str(DEFAULT_DB))
    ap.add_argument("--questions", default=str(DEFAULT_QUESTIONS))
    args = ap.parse_args()

    db = Path(args.db)
    if not db.exists():
        raise SystemExit(f"数据库不存在：{db}（本脚本只读已建好的 metrics.db）")
    items = load_questions(Path(args.questions))
    conn0 = sqlite3.connect(str(db))
    tables = [r[0] for r in conn0.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    conn0.close()

    conn = sqlite3.connect(str(db))
    checked, suspicious = 0, []
    try:
        for it in items:
            table = (it.get("expect") or {}).get("table")
            facts = (it.get("expect") or {}).get("facts") or []
            if not table or not facts:
                continue  # 证据题 / 探针题没有指标表事实，跳过
            if table not in tables:
                suspicious.append((it["id"], "<表不存在>", table, []))
                continue
            # 题注里写的小数（如「两端 0.9245 与 0.8711」）应能在 facts 里找到；
            # fuzzy_08 的旧错值正是题注 0.8711、facts 0.921，这条能直接抓到。
            note_nums = set(re.findall(r"\d+\.\d+", str(it.get("notes") or "")))
            missing_in_facts = sorted(note_nums - {str(f) for f in facts})
            if missing_in_facts:
                suspicious.append((it["id"], f"题注数值 {','.join(missing_in_facts)} 未在 facts 中",
                                   table, [f"facts={facts}"]))

            for fact in facts:
                checked += 1
                hits = find_in_table(conn, table, str(fact))
                if not hits:
                    # 期望表里找不到 → 全库找，提示是不是写错类目 / 列
                    elsewhere = []
                    for t in tables:
                        if t == table:
                            continue
                        elsewhere += find_in_table(conn, t, str(fact))
                        if len(elsewhere) >= MAX_SHOW:
                            break
                    suspicious.append((it["id"], str(fact), table, elsewhere[:MAX_SHOW]))
                elif len(hits) > 1:
                    # 多处命中：数值可能在错误的类目行上，标出来人工核对
                    suspicious.append((it["id"], str(fact), table, hits))
                else:
                    print(f"[命中] {it['id']}: {fact} → {hits[0]}")
    finally:
        conn.close()

    print(f"\n# 评测事实值体检：{len(items)} 题，{checked} 条 facts，"
          f"需复核 {len(suspicious)} 条（只提示，不改题）")
    if not suspicious:
        print("未发现可疑项。")
        return
    print("\n以下 facts 在期望表里找不到、或多处散落，请对照题注人工复核：")
    for qid, fact, table, elsewhere in suspicious:
        loc = "；".join(elsewhere) if elsewhere else "全库未出现"
        print(f"- {qid}: {fact!r} @ {table} ｜ 命中/其它位置：{loc}")
    print("\n注意：命中 ≠ 期望正确。请确认数值所在行的类目/商品与题注一致。")


if __name__ == "__main__":
    main()
