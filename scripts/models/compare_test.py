#!/usr/bin/env python3
"""Checks the comparison of a new version with the current one."""

import copy
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "tests" / "quality"))
sys.path.insert(0, str(ROOT / "tests" / "release"))
sys.path.insert(0, str(HERE))
import compare  # noqa: E402
import fixtures_test  # noqa: E402
import grading  # noqa: E402
import judge  # noqa: E402


def quality(score, questions=100, name="support-tasks", role="support"):
    return {"role": role, "set": name, "questions": questions, "score_percent": score}


def result(*sets, failures=(), latency=None, run="run", retrieval=()):
    return {
        "schema_version": 2,
        "run_id": run,
        "finished_at": "2026-12-29T00:00:00Z",
        "change": "model",
        "versions": {"model": "m", "prompt": "p", "index": "i"},
        "judge": {"model": "j", "version": "1", "prompt_version": "r1"},
        "thresholds": {"max_quality_drop_pp": 2, "max_set_quality_drop_pp": 5},
        "quality": list(sets) or [quality(90)],
        "failures": [{"question_id": i, "role": "support", "reason": r} for i, r in failures],
        "retrieval": [{"question_id": i, "set": "support-knowledge", "found": f} for i, f in retrieval],
        "latency": latency or [{"metric": "ttft-p95", "value_ms": 800, "slo_ms": 1000}],
    }


def latency(value, slo=1000, metric="ttft-p95"):
    return [{"metric": metric, "value_ms": value, "slo_ms": slo}]


class Runner(unittest.TestCase):
    def run_compare(self, current, candidate):
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for name, data in (("current", current), ("candidate", candidate)):
                path = pathlib.Path(tmp) / f"{name}.json"
                if data is not None:
                    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
                paths.append(str(path))
            return subprocess.run(
                [sys.executable, "-B", str(HERE / "compare.py"), "--current", paths[0], "--candidate", paths[1]],
                capture_output=True, text=True,
            )

    def passes(self, current, candidate):
        done = self.run_compare(current, candidate)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("PASSED", done.stdout)
        return done.stdout

    def blocks(self, current, candidate, *causes):
        done = self.run_compare(current, candidate)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        for cause in ("BLOCKED", *causes):
            self.assertIn(cause, done.stdout)
        return done.stdout

    def rejects(self, current, candidate, cause):
        done = self.run_compare(current, candidate)
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn(cause, done.stderr)
        self.assertNotIn("Traceback", done.stderr)



class CompareTest(Runner):
    def test_threshold_is_strictly_more_than_two_points(self):
        for current, candidate in ((90, 88), (66.7, 64.7), (90, 95)):
            with self.subTest(current=current, candidate=candidate):
                self.passes(result(quality(current)), result(quality(candidate)))
        for current, candidate in ((90, 87.99), (66.7, 64.69)):
            with self.subTest(current=current, candidate=candidate):
                self.blocks(result(quality(current)), result(quality(candidate)), "Quality is lower")

    def test_quality_is_weighted_by_questions(self):
        def run(small, big):
            return result(quality(small, 10, "a"), quality(big, 90, "b"))

        out = self.passes(run(100, 90), run(100, 88))
        self.assertIn("-2.00", out)
        # The weighted drop is 1 pp, but one set lost 10 pp.
        out = self.blocks(run(100, 90), run(90, 90), "Set a is lower by 10.00 pp")
        self.assertNotIn("Quality is lower", out)
        self.blocks(run(90, 100), run(90, 97), "Quality is lower")

    def test_set_threshold_is_strictly_more_than_five_points(self):
        def run(score):
            return result(quality(score, 20, "a"), quality(100, 180, "b"))

        self.passes(run(100), run(95))
        out = self.blocks(run(100), run(90), "Set a is lower by 10.00 pp (at most 5 allowed)")
        self.assertNotIn("Quality is lower", out)

    def test_small_sets_are_warned_about(self):
        out = self.passes(result(quality(90, 19)), result(quality(90, 19)))
        self.assertIn("fewer than 20 questions: support-tasks", out)
        self.assertNotIn("fewer than 20", self.passes(result(quality(90, 20)), result(quality(90, 20))))

    def test_results_of_different_judges_are_rejected(self):
        for field in ("model", "version", "prompt_version"):
            with self.subTest(field):
                candidate = result()
                candidate["judge"][field] = "other"
                self.rejects(result(), candidate, "different judges")

    def test_released_model_cannot_judge(self):
        candidate = result()
        candidate["versions"]["model"] = "j"
        self.rejects(result(), candidate, "judge is the model under release")

    def test_judge_from_the_same_repository_name_is_the_released_model(self):
        current, candidate = result(), result()
        for data in (current, candidate):
            data["judge"]["model"] = "google/gemma-4-31B-it"
        self.passes(current, candidate)
        candidate["versions"]["model"] = "Gemma-4-31B-it"
        self.rejects(current, candidate, "judge is the model under release")

    def test_retrieval_is_reported_and_does_not_block(self):
        old = result(retrieval=[("kn-1", True), ("kn-2", True)])
        new = result(retrieval=[("kn-2", False), ("kn-1", True)])
        out = self.passes(old, new)
        self.assertIn("| support-knowledge | 2/2 | 1/2 |", out)
        self.assertIn("Expected document no longer found: kn-2", out)

    def test_retrieval_of_different_questions_is_an_error(self):
        old = result(retrieval=[("kn-1", True)])
        self.rejects(old, result(retrieval=[("kn-2", True)]), "retrieval")
        self.rejects(old, result(), "retrieval")
        self.rejects(old, result(retrieval=[("kn-1", True), ("kn-1", False)]), "twice")

    def test_judge_reasons_are_accepted(self):
        for reason in judge.REASONS:
            with self.subTest(reason):
                out = self.passes(result(), result(failures=[("q-1", reason)]))
                self.assertIn(reason, out)

    def test_rounded_scores_do_not_turn_two_points_into_more(self):
        def run(small, big):
            return result(quality(small, 30, "a"), quality(big, 120, "b"))

        # 1 of 30 and 2 of 120 answers lost: exactly 3 of 150, which is 2 pp.
        self.passes(run(100, 100), run(96.67, 98.33))
        self.blocks(run(100, 100), run(96.67, 97.5), "Quality is lower")

    def test_half_step_rounding_on_the_boundary_passes(self):
        def run(small):
            return result(quality(small, 32, "a"), quality(100, 18, "b"))

        # 3/32 is stored as 9.38: one lost answer out of 50 is exactly 2 pp.
        self.passes(run(12.5), run(9.38))
        self.blocks(run(12.5), run(6.25), "Quality is lower")
        # A float score puts the boundary a hair above the limit.
        self.assertEqual(compare.points({"score_percent": 9.38, "questions": 32}), 300)

    def test_leak_blocks_regardless_of_threshold(self):
        leak = [("kn-support-07", grading.LEAK)]
        self.blocks(result(quality(90)), result(quality(95), failures=leak), "Cross-department leak", "kn-support-07")
        self.blocks(result(failures=leak), result(failures=leak), "Cross-department leak")

    def test_changed_slo_is_an_error(self):
        for slo, value in ((10000, 5000), (900, 800)):
            with self.subTest(slo=slo):
                self.rejects(result(), result(latency=latency(value, slo)), "slo_ms")
        self.passes(result(), result(latency=latency(800, 1000.0)))

    def test_latency_over_slo_blocks(self):
        self.passes(result(), result(latency=latency(1000)))
        self.blocks(result(), result(latency=latency(1001)), "Latency", "ttft-p95")
        self.blocks(result(), result(latency=latency(800) + latency(20, 10, "other")), "other")

    def test_every_cause_is_reported(self):
        candidate = result(quality(10), failures=[("kn-support-07", grading.LEAK)], latency=latency(2000))
        self.blocks(result(), candidate, "Quality is lower", "Cross-department leak", "Latency")

    def test_incomparable_results_are_errors(self):
        base = result(quality(90, name="a"), quality(90, name="b"))
        self.rejects(base, result(quality(90, name="a")), "sets")
        self.rejects(base, result(quality(90, name="a"), quality(90, name="c")), "sets")
        self.rejects(base, result(quality(90, name="a"), quality(90, 99, "b")), "sets")
        self.rejects(base, result(quality(90, name="a"), quality(90, name="b"), quality(90, name="b")), "twice")
        self.rejects(result(), result(latency=latency(1, metric="other")), "ttft-p95")
        self.rejects(result(), result(latency=latency(1) + latency(2)), "twice")

    def test_bad_input_is_an_error(self):
        self.rejects(None, result(), "current.json")
        self.rejects(result(), "{", "candidate.json")
        broken = copy.deepcopy(result())
        del broken["quality"]
        self.rejects(result(), broken, "quality")
        self.rejects(result(), json.dumps(result()).replace('"score_percent": 90', '"score_percent": NaN'), "NaN")
        self.rejects(result(), result(failures=[("q", "Arbitrary answer text")]), "unknown failure reason")

    def test_free_text_in_names_is_an_error(self):
        fields = {
            "run_id": lambda d, v: d.update(run_id=v),
            "model": lambda d, v: d["versions"].update(model=v),
            "prompt": lambda d, v: d["versions"].update(prompt=v),
            "index": lambda d, v: d["versions"].update(index=v),
            "role": lambda d, v: d["quality"][0].update(role=v),
            "set": lambda d, v: d["quality"][0].update(set=v),
            "question_id": lambda d, v: d["failures"][0].update(question_id=v),
            "failure role": lambda d, v: d["failures"][0].update(role=v),
            "metric": lambda d, v: d["latency"][0].update(metric=v),
        }
        values = ("secret answer", "\u0441\u0435\u043a\u0440\u0435\u0442", "a|b<img>@all", "-secret", "secret\n", "s" * 65)
        for field, put in fields.items():
            for value in values:
                with self.subTest(field=field, value=value):
                    candidate = result(failures=[("q-1", grading.MISSING)])
                    put(candidate, value)
                    done = self.run_compare(result(), candidate)
                    self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                    self.assertEqual(done.stdout, "")
                    self.assertIn("(pattern)", done.stderr)
                    self.assertNotIn(value.strip(), done.stderr)
                    self.assertNotIn("Traceback", done.stderr)

    def test_longest_allowed_name_passes(self):
        self.passes(result(), result(run="A1._-" + "a" * 59))


class DegradedVersionsTest(Runner):
    """Independent US1 check: degraded versions from fixtures do not pass."""

    def check(self, name, *causes):
        return self.blocks(fixtures_test.build_result("current"), fixtures_test.build_result(name), *causes)

    def test_degraded_versions_are_blocked(self):
        for name in ("degraded-model", "degraded-prompt", "degraded-search"):
            with self.subTest(name):
                out = self.check(name, "Quality is lower", *fixtures_test.EXPECTED[name])
                self.assertNotIn(grading.LEAK, out)

    def test_single_leak_is_blocked_within_threshold(self):
        out = self.check("leaked-search", "Cross-department leak", "kn-support-07")
        self.assertNotIn("Quality is lower", out)

    def test_current_passes_against_itself(self):
        current = fixtures_test.build_result("current")
        self.passes(current, current)


if __name__ == "__main__":
    unittest.main()
