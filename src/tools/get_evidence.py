"""工具 3：get_evidence —— 凭 source_id 取回原文片段。

护栏（方案说明.md 附录 A 第 A.4、A.5 节）：
- source_id 逐个匹配 ^yf_amazon:\\d+:\\d+$，单次最多 20 个。
- 不存在的 ID 逐条列出「未找到」，不静默跳过、不猜近似 ID。
- 返回字段严格按契约清单：source_id/text/rating/label/product_id/product_name/
  cat_l1/cat_l2/cat_l3/year；aspect 可选；is_long/has_comment 两个标记位一并带出。
- 不返回脱敏前原文、不返回原始时间戳数值。
"""

import re
import sqlite3
from pathlib import Path

INDEX_DB = Path(__file__).resolve().parents[2] / "outputs" / "large" / "query" / "review_index.db"
ID_PATTERN = re.compile(r"^yf_amazon:\d+:\d+$")

RETURN_FIELDS = ("source_id", "text", "rating", "label", "product_id", "product_name",
                 "cat_l1", "cat_l2", "cat_l3", "year", "is_long", "has_comment")


class GetEvidenceError(ValueError):
    """参数校验失败。"""


def get_evidence(review_ids: list[str]) -> dict:
    """按编号取原文；长文本标记 is_long，有文字标记 has_comment。"""
    if not isinstance(review_ids, list) or not review_ids:
        raise GetEvidenceError("review_ids 必须是非空列表")
    if len(review_ids) > 20:
        raise GetEvidenceError("单次最多 20 个 source_id")
    bad = [sid for sid in review_ids if not isinstance(sid, str) or not ID_PATTERN.match(sid)]
    if bad:
        raise GetEvidenceError(f"编号格式非法: {bad[:3]}")

    conn = sqlite3.connect(str(INDEX_DB))
    try:
        placeholders = ",".join(["?"] * len(review_ids))
        # reviews 是 FTS5 虚表，source_id 为 UNINDEXED 列，直接按 source_id 过滤会全表扫描。
        # 优先走 evidence_ref（source_id -> rowid 映射表，离线一次性建立），缺失时回退到扫描。
        rows = []
        rid_to_sid = {}
        try:
            ref = conn.execute(
                f"SELECT source_id, rid FROM evidence_ref WHERE source_id IN ({placeholders})",
                review_ids,
            ).fetchall()
        except sqlite3.OperationalError:
            ref = None
        if ref:
            rid_to_sid = {r[1]: r[0] for r in ref}
            if rid_to_sid:
                rid_ph = ",".join(["?"] * len(rid_to_sid))
                rows = conn.execute(
                    f"SELECT rowid, source_id, text, rating, label, product_id, product_name, "
                    f"cat_l1, cat_l2, cat_l3, year FROM reviews WHERE rowid IN ({rid_ph})",
                    list(rid_to_sid.keys()),
                ).fetchall()
        if ref is None:
            rows = [(None, *r) for r in conn.execute(
                f"SELECT source_id, text, rating, label, product_id, product_name, "
                f"cat_l1, cat_l2, cat_l3, year FROM reviews WHERE source_id IN ({placeholders})",
                review_ids,
            ).fetchall()]

        found = {r[1]: r for r in rows}

        evidence, missing = [], []
        for sid in review_ids:
            if sid not in found:
                missing.append(sid)
                continue
            r = found[sid]
            text = r[2] or ""
            evidence.append({
                "source_id": sid, "text": text, "rating": r[3], "label": r[4],
                "product_id": r[5], "product_name": r[6],
                "cat_l1": r[7], "cat_l2": r[8], "cat_l3": r[9], "year": r[10],
                # is_long 与清洗规则一致：max_text_len=10000（config.CleanConfig）
                "is_long": len(text) > 10000,
                "has_comment": bool(text.strip()),
            })
        return {
            "ok": True, "found_count": len(evidence), "missing_count": len(missing),
            "missing": missing, "evidence": evidence, "fields": list(RETURN_FIELDS),
        }
    finally:
        conn.close()
