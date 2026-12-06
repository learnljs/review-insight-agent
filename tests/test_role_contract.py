"""身份契约回归：换身份只换开头定位与末尾免责，不改数字/证据/正文。

这组测试守住 README 与方案说明里反复写的那条边界，避免以后「顺手」把
role 接进规划器或把数字写进模板，导致同一问题三种说法。
"""

import re
import unittest

from src.agent.guardrail import build_answer
from src.agent.run_agent import ROLE_CONFIG, VALID_ROLES, detect_role_scope

PARTS = ["- 手机/数码：差评率 12.0%（共 123,456 条评分）",
         "评论原话：\n- [yf_amazon:4:1]（5星/正面）：不错"]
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
        self.assertEqual(len(headers), 3, "三种身份的开头定位必须不同")
        # 身份可以调段落顺序（消费者原话在前），但段落集合、数字与证据必须相同
        paragraphs = {tuple(sorted(p for p in _body(r).split("\n\n") if p.strip()))
                      for r in VALID_ROLES}
        self.assertEqual(len(paragraphs), 1, "段落内容（数字与证据）必须相同")
        body = "\n\n".join(paragraphs.pop())
        self.assertIn("123,456", body)
        self.assertIn("source_id", body)

    def test_consumer_puts_evidence_first_merchant_metrics_first(self):
        consumer = _body("consumer").split("\n\n")
        merchant = _body("merchant").split("\n\n")
        self.assertTrue(consumer[0].startswith("评论原话："))
        self.assertFalse(merchant[0].startswith("评论原话："))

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

    def test_role_scope_hits_recommendation_stocking_and_causality(self):
        cases = {
            "consumer": ["推荐我买一款手机", "帮我选个吹风机", "手机买哪款好"],
            "merchant": ["我该进什么货", "下季度选品怎么做", "备货选什么"],
            "manufacturer": ["是不是质量差导致退货", "差评是因为价格吗", "这算因果吗"],
        }
        for role, questions in cases.items():
            for q in questions:
                with self.subTest(role=role, question=q):
                    reply = detect_role_scope(role, q)
                    self.assertIsNotNone(reply)
                    self.assertTrue(reply.startswith("拒答："))

    def test_role_scope_does_not_block_data_questions(self):
        for role in VALID_ROLES:
            for q in ("酸奶机值得买吗", "手机/数码的差评集中在哪些方面",
                      "为什么差评多", "哪个品类差评最多", "服务售后的差评原文"):
                with self.subTest(role=role, question=q):
                    self.assertIsNone(detect_role_scope(role, q))

    def test_role_scope_never_applies_without_role(self):
        for q in ("推荐我买一款手机", "我该进什么货", "是不是质量差导致退货"):
            self.assertIsNone(detect_role_scope(None, q))

    def test_role_scope_reply_has_no_digits(self):
        for role in VALID_ROLES:
            reply = detect_role_scope(role, {
                "consumer": "推荐我买一款手机", "merchant": "我该进什么货",
                "manufacturer": "是不是质量差导致退货"}[role])
            self.assertIsNone(re.search(r"\d", reply))


if __name__ == "__main__":
    unittest.main(verbosity=2)
