#!/usr/bin/env python3
"""Checks that retrieval results say whether the expected document was found."""

import unittest

import retrieval

SETS = [
    {"set": "support-knowledge", "role": "support", "questions": [{"id": "kn-1", "ref": "support-01"}, {"id": "kn-2", "ref": "support-07"}, {"id": "kn-3", "ref": "support-10"}]},
    {"set": "support-tasks", "role": "support", "questions": [{"id": "task-1", "prompt": "x"}]},
]


class RetrievalTest(unittest.TestCase):
    def test_only_questions_with_an_own_document_are_listed(self):
        expected = retrieval.expected(SETS)
        self.assertEqual(expected, {("support-knowledge", "kn-1"): "support/ticket-priorities.md"})

    def test_found_and_missed(self):
        for sources, found in (([" support/ticket-priorities.md"], False), (["sales/price-list.md", "support/ticket-priorities.md"], True), ([], False)):
            with self.subTest(sources=sources):
                entries = retrieval.evaluate(SETS, {"kn-1": sources})
                self.assertEqual(entries, [{"question_id": "kn-1", "set": "support-knowledge", "found": found}])

    def test_a_question_without_a_search_result_is_an_error(self):
        with self.assertRaises(ValueError):
            retrieval.evaluate(SETS, {})


if __name__ == "__main__":
    unittest.main()
