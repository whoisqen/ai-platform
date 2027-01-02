import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

SCRIPT = pathlib.Path(__file__).resolve().parent / "changed-images.py"
ZERO = "0" * 40


class ChangedImagesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = pathlib.Path(tmp.name)
        self.git("init", "-q", "-b", "main")
        self.write("images/one/Dockerfile")
        self.write("apps/two/Dockerfile")
        self.write("apps/config-only/routes.yaml")
        self.write("images/README.md")
        self.start = self.commit()

    def git(self, *args):
        command = ["git", "-c", "user.name=t", "-c", "user.email=t@localhost"]
        command += ["-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"]
        return subprocess.run(
            command + list(args),
            cwd=self.repo,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def write(self, path, text="x\n"):
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "c")
        return self.git("rev-parse", "HEAD")

    def run_script(self, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            cwd=self.repo,
            capture_output=True,
            text=True,
            check=False,
        )

    def names(self, *args):
        result = self.run_script(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return [image["name"] for image in json.loads(result.stdout)]

    def test_context_is_image_directory(self):
        result = self.run_script()
        self.assertEqual(
            json.loads(result.stdout),
            [
                {"name": "one", "context": "images/one"},
                {"name": "two", "context": "apps/two"},
            ],
        )

    def test_all_without_usable_base(self):
        for base in ("", ZERO, "f" * 40):
            with self.subTest(base=base):
                self.assertEqual(self.names("--base", base), ["one", "two"])

    def test_only_changed_across_several_commits(self):
        self.write("images/one/data/file.txt")
        self.commit()
        self.write("apps/config-only/routes.yaml", "y\n")
        self.write("images/README.md", "y\n")
        self.commit()
        self.assertEqual(self.names("--base", self.start), ["one"])

    def test_chart_of_a_service_does_not_rebuild_its_image(self):
        # a promoted digest in the chart must not build the next image, which would have another digest
        self.write("apps/two/chart/values-prod.yaml")
        self.commit()
        self.assertEqual(self.names("--base", self.start), [])
        self.write("apps/two/internal/chart/main.go")
        self.commit()
        self.assertEqual(self.names("--base", self.start), ["two"])

    def test_nothing_changed(self):
        self.write("docs/x.md")
        self.commit()
        self.assertEqual(self.names("--base", self.start), [])

    def test_deleted_image_is_skipped(self):
        (self.repo / "images/one/Dockerfile").unlink()
        self.commit()
        self.assertEqual(self.names("--base", self.start), [])

    def test_merge_base_ignores_changes_of_the_base_branch(self):
        self.git("checkout", "-q", "-b", "topic")
        self.write("apps/two/main.go")
        topic = self.commit()
        self.git("checkout", "-q", "main")
        self.write("images/one/new")
        main = self.commit()
        self.assertEqual(
            self.names("--base", main, "--head", topic, "--merge-base"), ["two"]
        )

    def test_duplicate_name_is_an_error(self):
        self.write("apps/one/Dockerfile")
        self.commit()
        result = self.run_script()
        self.assertEqual(result.returncode, 1)
        self.assertIn("one", result.stderr)

    def test_invalid_name_is_an_error(self):
        self.write("images/Bad Name/Dockerfile")
        self.commit()
        result = self.run_script()
        self.assertEqual(result.returncode, 1)
        self.assertIn("Bad Name", result.stderr)


if __name__ == "__main__":
    unittest.main()
