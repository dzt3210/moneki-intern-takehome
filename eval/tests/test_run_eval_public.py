#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""公开题库本身的体检 + 标准答案假服务的满分验证。

运行：

    cd 候选人作业包/eval/tests
    python3 -m unittest test_run_eval_public -v

这里检查的是**随作业包一起发出去的那份题库文件**：

* 结构合法、题号不重复、分值合计、每个类别的题量；
* 题干里不出现文档编号，不出现两道一模一样的问句；
* 引用检查和检索金标里的每一个 `doc_id` 都真的在知识库里（否则是出题错误）；
* 一个按题目要求作答的假服务能拿到 100%（评测脚本不会冤枉正确答案）；
* 随便改坏一个回答，分数就掉（评测脚本也不会放过错误答案）。
"""

from __future__ import annotations

import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import run_eval as R                                   # noqa: E402
from test_run_eval import (KB_DIR, PUBLIC_QUESTIONS,   # noqa: E402
                           FakeArgs, ParaphrasingStub, Service, Stub)

# 本次公开题库的类别与分值。
EXPECTED_COUNTS = {"metrics": 6, "retrieval": 15, "health": 1}
TOTAL_POINTS = 22


class PublicSetCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.questions = R.load_questions(PUBLIC_QUESTIONS)
        cls.kb = R.KnowledgeBase(KB_DIR)


class TestPublicQuestionFile(PublicSetCase):
    def test_counts_per_category(self):
        counts = {}
        for q in self.questions:
            counts[q["category"]] = counts.get(q["category"], 0) + 1
        self.assertEqual(EXPECTED_COUNTS, counts)

    def test_total_points(self):
        self.assertEqual(TOTAL_POINTS, sum(q["points"] for q in self.questions))

    def test_ids_are_unique(self):
        ids = [q["id"] for q in self.questions]
        self.assertEqual(len(ids), len(set(ids)))

    def test_every_retrieval_question_requires_exactly_top_k(self):
        """契约 §4：索引片段数远多于 top_k，所以必须恰好返回 top_k 条。"""
        count = 0
        for q in self.questions:
            if q["category"] != "retrieval":
                continue
            count += 1
            self.assertEqual(q["top_k"], q.get("results_count"), q["id"])
        self.assertEqual(EXPECTED_COUNTS["retrieval"], count)

    def test_health_expects_documents_not_files(self):
        """契约 §1：`kb_docs` 是进索引的文档数，不是目录里的文件数。

        目录里有 `README.md` 这种不是文档的文件，所以文件数会比文档数多。
        """
        health = [q for q in self.questions if q["category"] == "health"]
        self.assertEqual(1, len(health))
        expected = health[0]["expect"]["kb_docs"]["value"]
        self.assertEqual(len(self.kb.docs), expected)
        files = sum(1 for _, _, names in os.walk(KB_DIR)
                    for n in names if not n.startswith("."))
        self.assertGreaterEqual(files, expected)
        if files != expected:
            self.assertNotEqual(files, expected,
                                "目录里的文件数不等于文档数——这是正常的，"
                                "kb_docs 不能改成数文件")

    def test_every_question_has_something_to_check(self):
        for q in self.questions:
            with self.subTest(q["id"]):
                if q["category"] == "retrieval":
                    self.assertTrue(q.get("gold_all") or q.get("gold_any"))
                elif q["category"] in ("metrics", "health"):
                    self.assertTrue(q.get("expect") or q.get("expect_days"))
                else:
                    self.assertTrue(q.get("turns"))
                    for turn in q["turns"]:
                        self.assertTrue(turn.get("checks"))
                        self.assertTrue(turn.get("question", "").strip())

    def test_no_doc_ids_in_question_text(self):
        for q in self.questions:
            for turn in q.get("turns") or []:
                self.assertNotIn("KB-", turn["question"], q["id"])
            self.assertNotIn("KB-", q.get("query", ""), q["id"])

    def test_no_duplicate_question_text(self):
        seen = {}
        for q in self.questions:
            for i, turn in enumerate(q.get("turns") or []):
                key = turn["question"]
                self.assertNotIn(key, seen,
                                 "%s 第 %d 轮与 %s 问法完全相同" % (q["id"], i + 1,
                                                                seen.get(key)))
                seen[key] = q["id"]

    def test_every_referenced_document_exists(self):
        for q in self.questions:
            for key in ("gold_all", "gold_any"):
                for doc_id in q.get(key) or []:
                    self.assertIn(doc_id, self.kb.docs, "%s -> %s" % (q["id"], doc_id))
            for turn in q.get("turns") or []:
                for key in ("cite_all", "cite_any", "cite_none"):
                    for doc_id in (turn["checks"].get(key) or []):
                        self.assertIn(doc_id, self.kb.docs,
                                      "%s -> %s" % (q["id"], doc_id))

    def test_public_set_only_references_documents_that_ship(self):
        """公开题库只允许提到随包发出的那些文档。

        （评测时 `knowledge_base/` 会被换成另一份，文档有增有改；换了以后哪些
        文档在、哪些不在，这里不做任何假设。）
        """
        with open(PUBLIC_QUESTIONS, encoding="utf-8") as fh:
            body = fh.read()
        for doc_id in set(re.findall(r"KB-\d{3}", body)):
            self.assertIn(doc_id, self.kb.docs, doc_id)

    def test_tolerances_are_sane(self):
        for q in self.questions:
            for spec in (q.get("expect") or {}).values():
                self.assertIn("value", spec)
                self.assertGreaterEqual(spec.get("tol", 0), 0)
            for turn in q.get("turns") or []:
                for key in ("numbers_all", "numbers_any", "numbers_none"):
                    for spec in turn["checks"].get(key) or []:
                        self.assertIsInstance(spec["value"], (int, float))
                        self.assertGreaterEqual(spec["tol"], 0)


class TestPerfectAnswersScoreFull(PublicSetCase):
    stub_class = Stub

    def run_public(self, variation=None):
        stub = self.stub_class(self.questions, self.kb, variation)
        service = Service(stub)
        try:
            client = R.Client(service.url, timeout=10)
            evaluator = R.Evaluator(client, self.questions, self.kb)
            evaluator.run()
            report = R.build_report(evaluator.results, evaluator,
                                    FakeArgs(PUBLIC_QUESTIONS, KB_DIR))
            report["_facts_via_quote"] = stub.facts_via_quote
            return report
        finally:
            service.stop()

    def test_perfect_stub_scores_100_percent(self):
        report = self.run_public()
        failed = [(q["id"], c["name"], c["reason"])
                  for q in report["questions"] for t in q["turns"]
                  for c in t["checks"] if not c["passed"]]
        self.assertEqual([], failed)
        self.assertEqual(TOTAL_POINTS, report["total"]["earned"])
        self.assertEqual(1.0, report["total"]["ratio"])
        for entry in report["per_category"].values():
            self.assertEqual(1.0, entry["ratio"])


    def test_incorrect_metric_loses_points(self):
        report = self.run_public(variation="expect.net_revenue")
        self.assertLess(report["total"]["earned"], TOTAL_POINTS)

    def test_missing_retrieval_document_loses_points(self):
        report = self.run_public(variation="gold_all")
        self.assertLess(report["total"]["earned"], TOTAL_POINTS)


class TestParaphrasedAnswersScoreFull(TestPerfectAnswersScoreFull):
    """同样答对、但每一处都换一种说法，也必须 100%。

    这份 stub 使用相同的指标与检索响应，验证另一种响应构造方式也能通过。
    """

    stub_class = ParaphrasingStub

    def test_perfect_stub_scores_100_percent(self):
        report = self.run_public()
        failed = [(q["id"], c["name"], c["reason"])
                  for q in report["questions"] for t in q["turns"]
                  for c in t["checks"] if not c["passed"]]
        self.assertEqual([], failed)
        self.assertEqual(TOTAL_POINTS, report["total"]["earned"])
        self.assertEqual(1.0, report["total"]["ratio"])


if __name__ == "__main__":
    unittest.main()
