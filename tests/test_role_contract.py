"""身份契约回归：换身份只换开头定位与末尾免责，不改数字/证据/正文。

这组测试守住 README 与方案说明里反复写的那条边界，避免以后「顺手」把
role 接进规划器或把数字写进模板，导致同一问题三种说法。
"""

import re
import unittest

from src.agent.guardrail import build_answer
from src.agent.run_agent import ROLE_CONFIG, VALID_ROLES

PARTS = ["- 手机/数码：差评率 12.0%（共 123,456 条评分）"]
METRIC_RESULTS = [{"table": "aspect_l1_metrics",
                   "rows": [{"aspect": "服务售后", "negative_rate": 0.367}]}]
EVIDENCE_IDS = ["yf_amazon:4:1"]
DISCLAIMERS = {
    "consumer": "不构成购买建议",
    "merchant": "选品请结合销量与价格",
    "manufacturer": "非因果归因",
}


def _build(role):
    return build_answer(PARTS, ROLE_CONFIG[role], METRIC_RESULTS, EVIDENCE_IDS, True)


def _body(role):
    answer = _build(role)
    header = ROLE_CONFIG[role]["header"]
    note = ROLE_CONFIG[role]["note"]
    body = answer[len(header):].strip()
    if note:
        body = body[:-len(note)].rstrip()
    return body


class TestRoleContract(unittest.TestCase):
    def test_roles_are_exactly_three_plus_none(self):
        self.assertEqual(set(ROLE_CONFIG), {None, "consumer", "merchant", "manufacturer"})
        self.assertEqual(set(VALID_ROLES), {"consumer", "merchant", "manufacturer"})

    def test_header_differs_body_and_numbers_do_not(self):
        headers = {ROLE_CONFIG[r]["header"] for r in VALID_ROLES}
        bodies = {_body(r) for r in VALID_ROLES}
        self.assertEqual(len(headers), 3, "三种身份的开头定位必须不同")
        self.assertEqual(len(bodies), 1, "正文（数字与证据）必须逐字相同")
        body = bodies.pop()
        self.assertIn("123,456", body)
        self.assertIn("source_id", body)

    def test_note_differs_and_carries_the_disclaimer(self):
        for role in VALID_ROLES:
            note = ROLE_CONFIG[role]["note"]
            self.assertTrue(note.startswith("（"), role)
            self.assertIn(DISCLAIMERS[role], note, role)

    def test_role_wording_has_no_digits(self):
        # 模板里写数字会被数字一致性检查当成「无出处数字」，这条边界用测试钉住
        for role, cfg in ROLE_CONFIG.items():
            with self.subTest(role=role):
                self.assertIsNone(re.search(r"\d", cfg["header"] + cfg["note"]))

    def test_default_role_is_unchanged_template(self):
        default = _build(None)
        self.assertTrue(default.startswith("根据指标表与评论证据："))
        self.assertNotIn("不构成购买建议", default)


if __name__ == "__main__":
    unittest.main(verbosity=2)
