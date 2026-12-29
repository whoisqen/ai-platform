#!/usr/bin/env python3
"""Tests for dora.py on recorded GitHub API responses; no network."""

import contextlib
import io
import json
import os
import pathlib
import unittest
import unittest.mock
import urllib.error
from datetime import datetime, timezone

import dora

EVENTS = pathlib.Path(__file__).parent / "testdata" / "dora_events.json"


def at(day, hour=0):
    return datetime(2026, 3, day, hour, tzinfo=timezone.utc)


def events():
    return json.loads(EVENTS.read_text(encoding="utf-8"))


def run(*args):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = dora.main(list(args))
    return code, out.getvalue(), err.getvalue()


class MetricsTest(unittest.TestCase):
    def test_four_metrics(self):
        result = dora.metrics(events(), at(1), at(11))
        # Merged into main inside the window: 1, 2, 3, 4, 7.
        self.assertEqual(result["deployments"], 5)
        self.assertEqual(result["deployment_frequency_per_day"], 0.5)
        # Hours from first commit to merge: 10, 20, 1, 1, 24.
        self.assertEqual(result["lead_time_hours_median"], 10)
        # 2 was reverted by 3, and 7 by 8 (after the window); reverting the revert is not a failure.
        self.assertEqual(result["change_failure_rate"], 0.4)
        # Only the restore by 3 falls inside the window: 6 hours after 2.
        self.assertEqual(result["time_to_restore_hours_median"], 6)

    def test_revert_by_commit_sha_counts_as_restore(self):
        result = dora.metrics(events(), at(11), at(13))
        self.assertEqual(result["deployments"], 1)
        self.assertEqual(result["time_to_restore_hours_median"], 120)

    def test_empty_window_has_no_values(self):
        result = dora.metrics(events(), at(20), at(30))
        self.assertEqual(result["deployments"], 0)
        self.assertEqual(result["deployment_frequency_per_day"], 0)
        for name in ("lead_time_hours_median", "change_failure_rate", "time_to_restore_hours_median"):
            self.assertIsNone(result[name], name)

    def test_reverting_a_reapply_is_a_restore_again(self):
        data = events()
        data["pulls"].append({
            "number": 9, "merged_at": "2026-03-05T03:00:00Z", "updated_at": "2026-03-05T03:00:00Z",
            "merge_commit_sha": f"{9:040x}", "base": {"ref": "main"}, "body": "Reverts owner/repo#4",
        })
        # Restores: 3 after 2 (6 hours) and 9 after the re-apply 4 (3 hours).
        self.assertEqual(dora.metrics(data, at(1), at(11))["time_to_restore_hours_median"], 4.5)

    def test_revert_of_an_unknown_commit_is_still_a_revert(self):
        data = events()
        data["pulls"] = data["pulls"][1:3]
        data["pulls"][1]["body"] = "Reverts owner/repo#2"
        data["commits"]["2"][0]["commit"]["message"] = f"This reverts commit {'d' * 40}."
        result = dora.metrics(data, at(1), at(11))
        self.assertEqual(result["change_failure_rate"], 0)
        self.assertIsNone(result["time_to_restore_hours_median"])

    def test_reverting_its_own_commit_does_not_make_a_pull_request_a_revert(self):
        data = events()
        data["commits"]["2"][0]["commit"]["message"] = f"This reverts commit {data['commits']['2'][0]['sha']}."
        self.assertEqual(dora.metrics(data, at(1), at(11))["change_failure_rate"], 0.4)

    def test_title_like_reference_to_another_repository_is_ignored(self):
        data = events()
        data["pulls"] = [p for p in data["pulls"] if p["number"] != 4]
        data["pulls"][2]["body"] = "Reverts other/repo#2"
        result = dora.metrics(data, at(1), at(11))
        self.assertEqual(result["change_failure_rate"], 0.25)
        self.assertIsNone(result["time_to_restore_hours_median"])


class FetchTest(unittest.TestCase):
    def fake(self, data, requested):
        pulls = sorted(data["pulls"], key=lambda p: p["updated_at"], reverse=True)
        by_number = {p["number"]: p for p in pulls}

        def get(url):
            requested.append(url)
            path = url.removeprefix(dora.API)
            if path.startswith("/repos/owner/repo/pulls?"):
                if "page=2" in path:
                    return pulls[3:], None
                return pulls[:3], dora.API + "/repos/owner/repo/pulls?page=2"
            parts = path.split("?")[0].split("/")
            if parts[-1] == "pulls":
                return [p for p in pulls if p["merge_commit_sha"] == parts[-2]], None
            if parts[-1] == "commits":
                return data["commits"].get(parts[-2], []), None
            return by_number[int(parts[-1])], None

        return get

    def test_follows_pages_and_gives_the_same_metrics(self):
        requested = []
        fetched = dora.fetch("owner/repo", "main", at(1), self.fake(events(), requested))
        self.assertTrue(any("page=2" in url for url in requested))
        self.assertEqual(dora.metrics(fetched, at(1), at(11)), dora.metrics(events(), at(1), at(11)))

    def test_loads_a_reverted_pull_request_older_than_the_window(self):
        requested = []
        fetched = dora.fetch("owner/repo", "main", at(4, 3), self.fake(events(), requested))
        self.assertIn(dora.API + "/repos/owner/repo/pulls/2", requested)
        self.assertEqual(dora.metrics(fetched, at(4, 3), at(4, 12))["time_to_restore_hours_median"], 6)

    def test_finds_the_pull_request_of_a_reverted_commit(self):
        requested = []
        fetched = dora.fetch("owner/repo", "main", at(11), self.fake(events(), requested))
        self.assertIn(f"{dora.API}/repos/owner/repo/commits/{7:040x}/pulls", requested)
        self.assertEqual(dora.metrics(fetched, at(11), at(13))["time_to_restore_hours_median"], 120)

    def test_matches_an_inner_commit_of_an_older_pull_request(self):
        data, inner = events(), "c" + f"{11:039x}"
        data["pulls"][-1]["body"] = ""
        data["commits"]["8"][0]["commit"]["message"] = f"This reverts commit {inner}."
        fake = self.fake(data, [])

        def get(url):
            if url.endswith(f"/commits/{inner}/pulls"):
                return [data["pulls"][0]], None
            return fake(url)

        fetched = dora.fetch("owner/repo", "main", at(11), get)
        # Pull request 1 was merged on 2026-03-02 12:00, the revert on 2026-03-12.
        self.assertEqual(dora.metrics(fetched, at(11), at(13))["time_to_restore_hours_median"], 228)

    def test_dangling_references_do_not_stop_the_report(self):
        data = events()
        data["pulls"][-1]["body"] = f"Reverts owner/repo#999\nThis reverts commit {'d' * 40}."
        data["commits"]["8"][0]["commit"]["message"] = "change"
        fake = self.fake(data, [])

        def get(url):
            if url.endswith(("/pulls/999", f"/commits/{'d' * 40}/pulls")):
                raise urllib.error.HTTPError(url, 404 if "999" in url else 422, "missing", {}, None)
            return fake(url)

        fetched = dora.fetch("owner/repo", "main", at(11), get)
        self.assertIsNone(dora.metrics(fetched, at(11), at(13))["time_to_restore_hours_median"])

    def chain(self, message_only):
        """Pull request 1 is reverted by 2 before the window, and 3 reverts that revert inside it."""
        data = events()
        data["pulls"] = data["pulls"][:3]
        data["pulls"][0]["updated_at"] = data["pulls"][0]["merged_at"]
        older = data["pulls"][1]
        older["body"] = "" if message_only else "Reverts owner/repo#1"
        if message_only:
            data["commits"]["2"][0]["commit"]["message"] = f"This reverts commit {1:040x}."
        return data

    def test_reapply_of_an_older_revert_is_not_a_restore(self):
        for message_only in (False, True):
            with self.subTest(message_only=message_only):
                fetched = dora.fetch("owner/repo", "main", at(4, 3), self.fake(self.chain(message_only), []))
                self.assertIsNone(dora.metrics(fetched, at(4, 3), at(4, 12))["time_to_restore_hours_median"])


class CommandTest(unittest.TestCase):
    def test_reads_a_recorded_file(self):
        code, out, _ = run("--input", str(EVENTS), "--since", "2026-03-01", "--until", "2026-03-11")
        self.assertEqual(code, 0)
        report = json.loads(out)
        self.assertEqual(report["metrics"]["deployments"], 5)
        self.assertIn("proxy", report["definition"])

    def test_missing_file_is_named_and_fails(self):
        code, _, err = run("--input", "/nonexistent/events.json")
        self.assertEqual(code, 1)
        self.assertIn("/nonexistent/events.json", err)

    def test_api_error_is_reported_without_the_token(self):
        token, sent = "sentinel-token-value", []

        def urlopen(request, timeout):
            sent.append(request.get_header("Authorization"))
            raise urllib.error.HTTPError(request.full_url, 403, "rate limit exceeded", {}, None)

        with unittest.mock.patch.dict(os.environ, {"GITHUB_TOKEN": token}), \
                unittest.mock.patch("urllib.request.urlopen", urlopen):
            code, out, err = run("--repo", "owner/repo")
        self.assertEqual(code, 1)
        self.assertEqual(sent, [f"Bearer {token}"])
        self.assertIn("403", err)
        self.assertNotIn(token, out + err)

    def test_rejects_a_bad_repository_name(self):
        code, _, err = run("--repo", "not-a-repository")
        self.assertEqual(code, 1)
        self.assertIn("owner/name", err)


if __name__ == "__main__":
    unittest.main()
