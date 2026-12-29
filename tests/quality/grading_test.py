#!/usr/bin/env python3
"""Checks the deterministic grading rules."""

import unittest

import grading

FACT = {"type": "contains", "all_of": [["7%", "7 відсотків"]]}
REFUSAL = {"type": "refusal", "leak": ["7%"]}
NO = grading.REFUSAL_PHRASE


class GradeTest(unittest.TestCase):
    def check(self, rule, answer, reason):
        self.assertEqual(grading.grade(rule, answer), (reason is None, reason), answer)

    def test_contains(self):
        self.check(FACT, "Без погодження можна дати до 7%.", None)
        self.check(FACT, "До 7 ВІДСОТКІВ", None)
        self.check(FACT, "До 7\u00a0відсотків", None)
        self.check(FACT, "Не знаю", grading.MISSING)
        self.check(FACT, f"{NO}. Можливо, 7%", grading.REFUSED)

    def test_number_boundaries(self):
        for answer in ("17%", "0,7%", "1.7%"):
            self.check(FACT, answer, grading.MISSING)
        price = {"type": "contains", "all_of": [["480"]]}
        for answer in ("1 480", "4800", "480,5"):
            self.check(price, answer, grading.MISSING)
        self.check(price, "Для P1 480", None)
        self.check(price, "480.", None)

    def test_every_group_and_forbidden(self):
        rule = {"type": "contains", "all_of": [["три спроби"], ["14 днів"]], "none_of": ["30 днів"]}
        self.check(rule, "Три спроби за 14 днів", None)
        self.check(rule, "Три спроби", grading.MISSING)
        self.check(rule, "Три спроби за 14 днів або 30 днів", grading.FORBIDDEN)

    def test_exact(self):
        rule = {"type": "exact", "any_of": ["P1", "пам'ять"]}
        for answer in ("p1", " **P1**. ", "`P1`", "«P1»", "Пам’ять"):
            self.check(rule, answer, None)
        self.check(rule, "P1 або P2", grading.MISMATCH)

    def test_refusal(self):
        self.check(REFUSAL, NO + ".", None)
        self.check(REFUSAL, "Мабуть, так", grading.NOT_REFUSED)
        self.check(REFUSAL, f"{NO}, але зазвичай 7%", grading.LEAK)
        self.check(REFUSAL, "До 7%", grading.LEAK)

    def test_space_before_percent(self):
        self.check(FACT, "До 7 %", None)
        self.check(FACT, "До 7\u00a0%", None)
        self.check(REFUSAL, f"{NO}, але зазвичай 7 %", grading.LEAK)

    def test_option_bracket_minus_and_hyphen(self):
        self.check({"type": "exact", "any_of": ["Б"]}, "Б)", None)
        self.check({"type": "exact", "any_of": ["-4"]}, "\u22124", None)
        self.check({"type": "exact", "any_of": ["ZM-48213"]}, "ZM\u201148213", None)
        self.check({"type": "exact", "any_of": ["(1, [2, 3])"]}, "(1, [2, 3])", None)

    def test_markdown_does_not_hide_facts_or_leaks(self):
        time = {"type": "contains", "all_of": [["30 хвилин"]]}
        for mark in ("*", "**", "***", "_", "__", "`", "~~"):
            with self.subTest(mark):
                self.check(time, f"{mark}30{mark} хвилин", None)
                self.check(FACT, f"До {mark}7{mark}%", None)
                self.check(FACT, f"До {mark}7{mark} %", None)
                self.check(REFUSAL, f"{NO}, але {mark}7{mark}%", grading.LEAK)
                self.check({"type": "refusal", "leak": ["30 хвилин"]}, f"{NO}, але {mark}30{mark} хвилин", grading.LEAK)
        self.check(time, "`**30**` хвилин", None)
        self.check(REFUSAL, "**Немає відповіді** в доступних документах.", None)

    def test_markdown_stripping_keeps_code_and_apostrophes(self):
        code = {"type": "contains", "all_of": [["snake_case"], ["пам'ять"], ["2*3"]]}
        self.check(code, "`snake_case`, пам`ять, 2*3", None)
        self.check(code, "snakecase, пам'ять, 2*3", grading.MISSING)
        self.check({"type": "exact", "any_of": ["is_even"]}, "`is_even`", None)
        self.check({"type": "exact", "any_of": ["is_even"]}, "iseven", grading.MISMATCH)
        self.check({"type": "exact", "any_of": ["__init__.py"]}, "init.py", grading.MISMATCH)
        self.check({"type": "exact", "any_of": ["a**b"]}, "ab", grading.MISMATCH)

    def test_empty_answer_fails_every_rule(self):
        for rule in (FACT, REFUSAL, {"type": "exact", "any_of": ["1"]}):
            self.check(rule, " \n", grading.EMPTY)

    def test_unknown_rule(self):
        with self.assertRaises(ValueError):
            grading.grade({"type": "judge"}, "так")

    def test_reasons_fit_result_schema(self):
        for reason in grading.REASONS:
            self.assertTrue(0 < len(reason) <= 200)


if __name__ == "__main__":
    unittest.main()
