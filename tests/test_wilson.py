"""T11 Wilson 区间的单测：公式、边界、镜像对称、迁移幂等。

用标准库 unittest（pytest 也能直接收集）。

运行：python tests/test_wilson.py
      pytest tests/test_wilson.py -q
"""

import sqlite3
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from src.data_layer import wilson as w

Z = 1.96


class TestFormula(unittest.TestCase):
    def test_zero_sample_is_null(self):
        self.assertEqual(w.wilson_bounds(0, 0), (None, None))

    def test_matches_spark_value_in_db(self):
        """库里 product_rank 的原始值是 Spark 算的 0.206543（pos=1, neg=0），必须对上。"""
        lo, hi = w.wilson_bounds(1, 0)
        self.assertAlmostEqual(lo, 0.206543, places=6)
        self.assertLessEqual(hi, 1.0)

    def test_all_positive_closed_form(self):
        """p=1 时下界有闭式 n/(n+z²)，用来挡住公式抄错。"""
        for n in (10, 100, 1000):
            lo, _ = w.wilson_bounds(n, 0)
            self.assertAlmostEqual(lo, n / (n + Z * Z), places=6)

    def test_all_negative_is_zero_lower(self):
        lo, hi = w.wilson_bounds(0, 50)
        self.assertEqual(lo, 0.0)
        self.assertAlmostEqual(hi, 1 - 50 / (50 + Z * Z), places=6)

    def test_interval_contains_point_estimate(self):
        for pos, neg in [(1, 0), (7, 3), (792, 208), (1454, 411)]:
            lo, hi = w.wilson_bounds(pos, neg)
            self.assertLessEqual(lo, pos / (pos + neg))
            self.assertGreaterEqual(hi, pos / (pos + neg))
            self.assertTrue(0.0 <= lo <= hi <= 1.0)

    def test_mirror_symmetry(self):
        """Wilson 对 p ↔ 1−p 对称：lower(pos,neg) = 1 − upper(neg,pos)。

        页面的「差评率区间」就是靠这条性质取镜像，不能靠巧合。
        """
        for pos, neg in [(792, 208), (1454, 411), (10, 990), (1, 0)]:
            lo, hi = w.wilson_bounds(pos, neg)
            m_lo, m_hi = w.wilson_bounds(neg, pos)
            self.assertAlmostEqual(lo, 1 - m_hi, places=9)
            self.assertAlmostEqual(hi, 1 - m_lo, places=9)


class TestMigration(unittest.TestCase):
    def _db(self, tmpdir):
        path = Path(tmpdir) / "t.db"
        conn = sqlite3.connect(str(path))
        conn.execute("CREATE TABLE category_l1_metrics (cat_l1 TEXT, total INT, "
                     "positive INT, negative INT, neutral INT)")
        conn.executemany("INSERT INTO category_l1_metrics VALUES (?,?,?,?,?)",
                         [("A", 10, 8, 2, 0), ("B", 0, 0, 0, 0)])
        conn.execute("CREATE TABLE aspect_l1_metrics (cat_l1 TEXT, aspect TEXT, "
                     "positive INT, negative INT)")
        conn.execute("INSERT INTO aspect_l1_metrics VALUES ('A','物流配送',5,5)")
        conn.execute("CREATE TABLE product_rank_metrics (product_id TEXT, positive INT, "
                     "negative INT, wilson_lower REAL)")
        conn.execute("INSERT INTO product_rank_metrics VALUES ('p1',1,0,0.206543)")
        conn.execute("CREATE TABLE _metric_definitions (table_name TEXT, definition TEXT)")
        conn.commit()
        conn.close()
        return path

    def test_add_and_fill(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            db = self._db(d)
            report = w.migrate(db)
            conn = sqlite3.connect(str(db))
            cols = {r[1] for r in conn.execute("PRAGMA table_info(category_l1_metrics)")}
            self.assertTrue({"wilson_lower", "wilson_upper"} <= cols)
            lo, hi = conn.execute(
                "SELECT wilson_lower, wilson_upper FROM category_l1_metrics WHERE cat_l1='A'"
            ).fetchone()
            exp_lo, exp_hi = w.wilson_bounds(8, 2)
            self.assertAlmostEqual(lo, round(exp_lo, 6), places=9)
            self.assertAlmostEqual(hi, round(exp_hi, 6), places=9)
            # n=0 的行必须是 NULL，不编造区间
            self.assertEqual(
                conn.execute("SELECT wilson_lower, wilson_upper FROM category_l1_metrics "
                             "WHERE cat_l1='B'").fetchone(), (None, None))
            # product_rank 的 lower 保留 Spark 原值，只补 upper
            self.assertEqual(
                conn.execute("SELECT wilson_lower FROM product_rank_metrics").fetchone()[0],
                0.206543)
            self.assertIsNotNone(
                conn.execute("SELECT wilson_upper FROM product_rank_metrics").fetchone()[0])
            # 口径说明已写入
            self.assertGreaterEqual(
                conn.execute("SELECT COUNT(*) FROM _metric_definitions").fetchone()[0], 1)
            conn.close()
            self.assertEqual(report["category_l1_metrics"]["rows"], 2)

    def test_migrate_is_idempotent(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            db = self._db(d)
            first = w.migrate(db)
            second = w.migrate(db)
            self.assertEqual(first["category_l1_metrics"]["added"],
                             ["wilson_lower", "wilson_upper"])
            self.assertEqual(second["category_l1_metrics"]["added"], [])   # 第二次不再 ALTER
            self.assertEqual(second["category_l1_metrics"]["rows"], 2)

    def test_dry_run_does_not_write(self):
        """dry-run 不许改库（这条是踩过的坑：ALTER 会被自动提交）。"""
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            db = self._db(d)
            report = w.migrate(db, dry_run=True)
            conn = sqlite3.connect(str(db))
            cols = {r[1] for r in conn.execute("PRAGMA table_info(category_l1_metrics)")}
            conn.close()
            self.assertNotIn("wilson_lower", cols)
            self.assertEqual(report["category_l1_metrics"]["added"],
                             ["wilson_lower", "wilson_upper"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
