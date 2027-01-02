#!/usr/bin/env python3
"""Checks the CI test selection: every target is assigned once, mappings cover the reads, unknown paths run everything."""

import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))

import test_select as selection  # noqa: E402

CONFIG = {
    "inert": ["specs/", "docs/", "README.md"],
    "targets": {
        "test-gateway": {"shard": 1, "paths": ["apps/gateway/", "tests/gateway/"]},
        "test-docs": {"shard": 2, "paths": ["docs/threat-model.md"]},
        "test-layout": {"shard": 2, "paths": ["platform/*"]},
    },
}
EVERYTHING = ["test-docs", "test-gateway", "test-layout"]


def chosen(*changes):
    return selection.select(CONFIG, list(changes))


class Assignment(unittest.TestCase):
    def test_every_checks_test_target_is_assigned(self):
        config = selection.load(ROOT / "scripts" / "ci" / "test_targets.toml")
        self.assertEqual(selection.guard(config, selection.checks_test_targets(ROOT)), [])

    def test_a_new_target_fails_the_guard(self):
        errors = selection.guard(CONFIG, EVERYTHING + ["test-new"])
        self.assertEqual(errors, ["test-new: in checks-test but not in test_targets.toml"])

    def test_a_stale_entry_or_bad_shard_fails_the_guard(self):
        errors = selection.guard(CONFIG, ["test-docs", "test-gateway"])
        self.assertEqual(errors, ["test-layout: in test_targets.toml but not in checks-test"])
        bad = {"inert": [], "targets": {"test-a": {"shard": 9, "paths": ["a/"]}}}
        self.assertEqual(selection.guard(bad, ["test-a"]), ["test-a: shard must be 1..4"])

    def test_shards_hold_every_target_exactly_once(self):
        config = selection.load(ROOT / "scripts" / "ci" / "test_targets.toml")
        targets = selection.checks_test_targets(ROOT)
        shards = [name for entry in selection.matrix(config, targets) for name in entry["targets"].split()]
        self.assertEqual(sorted(shards), sorted(targets))


class Selection(unittest.TestCase):
    def test_a_mapped_path_selects_its_targets(self):
        self.assertEqual(chosen(("M", "apps/gateway/routes.yaml")), ["test-gateway"])

    def test_an_inert_path_selects_nothing_else(self):
        self.assertEqual(chosen(("M", "specs/002-gitops-delivery/tasks.md")), [])
        self.assertEqual(chosen(("M", "docs/threat-model.md")), ["test-docs"])

    def test_an_unknown_path_runs_everything(self):
        self.assertEqual(chosen(("M", "apps/gateway/a"), ("A", "surprise/file")), EVERYTHING)

    def test_build_and_selector_files_run_everything(self):
        for path in (".github/workflows/image.yml", "Makefile", "mise.toml", "mise.lock",
                     "scripts/checks/structure.py", "scripts/ci/test_select.py", "scripts/ci/test_targets.toml"):
            self.assertEqual(chosen(("M", path)), EVERYTHING, path)

    def test_a_listed_directory_sees_new_and_removed_files_at_any_depth(self):
        self.assertEqual(chosen(("M", "platform/index.yaml")), ["test-layout"])
        self.assertEqual(chosen(("A", "platform/new/app.yaml")), ["test-layout"])
        self.assertEqual(chosen(("M", "platform/old/app.yaml")), EVERYTHING)


    def test_a_whole_tree_target_does_not_make_an_unknown_path_known(self):
        config = {"inert": ["docs/"], "targets": dict(CONFIG["targets"], **{"test-tree": {"shard": 1, "paths": ["**"]}})}
        self.assertEqual(selection.select(config, [("M", "docs/a.md")]), ["test-tree"])
        self.assertEqual(selection.select(config, [("M", "surprise")]), sorted(config["targets"]))
        self.assertEqual(selection.uncovered(config, "test-tree", {"surprise"}, {".", "docs"}), [])


class Coverage(unittest.TestCase):
    ROOT = "/repo"

    def reads(self, *lines):
        return selection.parse_trace(lines, self.ROOT)

    def test_opens_stats_and_listings_are_reads(self):
        files, listed = self.reads(
            '12 openat(AT_FDCWD</repo>, "apps/a.py", O_RDONLY) = 3</repo/apps/a.py>',
            '12 newfstatat(AT_FDCWD</repo/tests>, "../docs/x.md", <unfinished ...>',
            '12 execve("/repo/scripts/run.sh", ["run.sh"], 0x1 /* 3 vars */) = 0',
            '12 getdents64(4</repo/platform>, 0x1 /* 3 entries */, 32768) = 80',
            '12 openat(AT_FDCWD</repo>, "/usr/lib/x", O_RDONLY) = 3',
        )
        self.assertEqual(files, {"apps/a.py", "docs/x.md", "scripts/run.sh"})
        self.assertEqual(listed, {"platform"})

    def test_writes_are_not_reads(self):
        files, _ = self.reads('1 openat(AT_FDCWD</repo>, "out/x", O_WRONLY|O_CREAT|O_TRUNC, 0666) = 3')
        self.assertEqual(files, set())

    def test_lookups_of_make_itself_are_ignored(self):
        files, listed = self.reads(
            '9<make> getdents64(3</repo>, 0x1 /* 3 entries */, 32768) = 80',
            '9<make> newfstatat(AT_FDCWD</repo>, "RCS", 0x1, 0) = -1 ENOENT',
            '10<python3> openat(AT_FDCWD</repo>, "apps/a.py", O_RDONLY) = 3',
        )
        self.assertEqual((files, listed), ({"apps/a.py"}, set()))

    def test_an_uncovered_read_is_reported(self):
        missing = selection.uncovered(CONFIG, "test-gateway", {"tests/gateway/a.py", "platform/x.yaml"}, {"docs"})
        self.assertEqual(missing, ["docs/*", "platform/x.yaml"])

    def test_covered_reads_and_build_files_are_accepted(self):
        self.assertEqual(selection.uncovered(CONFIG, "test-layout", {"platform/x", "Makefile"}, {"platform"}), [])


if __name__ == "__main__":
    unittest.main()
