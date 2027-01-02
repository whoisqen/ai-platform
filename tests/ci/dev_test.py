#!/usr/bin/env python3
"""Checks scripts/local/dev.sh on a temporary repository; the registry, cluster and signing tools are stubs."""

import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

REPO = pathlib.Path(__file__).resolve().parents[2]
RECORD = """#!/usr/bin/env bash
echo "$(basename "$0") PROFILE=${PROFILE:-} $*" >>"$STUB_LOG"
"""
COSIGN = RECORD + """prefix=cosign
while (($#)); do [[ $1 != --output-key-prefix ]] || prefix=$2; shift; done
echo "key-$RANDOM-$RANDOM" >"$prefix.key"
echo public >"$prefix.pub"
"""
BUILT = RECORD + """while (($#)); do [[ $1 != --images ]] || echo "$2" >>"$STUB_LOG.images"; shift; done
"""


class DevTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="dev-")
        self.addCleanup(temporary.cleanup)
        work = pathlib.Path(temporary.name)
        self.repo = work / "repo"
        self.stubs = work / "bin"
        self.log = work / "log"
        script = REPO / "scripts" / "local" / "dev.sh"
        self.assertTrue(script.is_file(), "scripts/local/dev.sh is missing")
        for path, text in (
            ("scripts/local/dev.sh", script.read_text(encoding="utf-8")),
            ("scripts/ci/changed-images.py", (REPO / "scripts/ci/changed-images.py").read_text(encoding="utf-8")),
            ("scripts/ci/image.sh", BUILT), ("scripts/local/git.sh", RECORD), ("scripts/local/up.sh", RECORD),
            ("scripts/local/chat-images.sh", RECORD),
            ("images/kept/Dockerfile", "FROM scratch\n"), ("images/edited/Dockerfile", "FROM scratch\n"),
            (".gitignore", ".local/\n"), ("clusters/local/root.yaml", ""),
        ):
            self.write(self.repo / path, text)
        for name, text in (("cosign", COSIGN), ("kubectl", RECORD)):
            self.write(self.stubs / name, text)
        self.git("init", "-q", "-b", "main")
        self.commit()
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.git("switch", "-qc", "feature")
        self.write(self.repo / "images/edited/Dockerfile", "FROM scratch\nLABEL a=b\n")
        self.commit()
        self.write(self.repo / ".local/ai-platform-local/kubeconfig", "")

    @staticmethod
    def write(path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)

    def git(self, *args):
        identity = ["-c", "user.name=test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false"]
        subprocess.run(["git", "-C", str(self.repo), *identity, *args], check=True, capture_output=True)

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "change")

    def dev(self, **extra):
        env = {**os.environ, "PATH": f"{self.stubs}:{os.environ['PATH']}", "STUB_LOG": str(self.log), "PROFILE": "local", **extra}
        env.pop("KUBECONFIG", None)
        return subprocess.run(["bash", str(self.repo / "scripts/local/dev.sh")], env=env, capture_output=True,
                              encoding="utf-8", check=False, timeout=60)

    def calls(self):
        return self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []

    def test_builds_the_changed_images_signed_and_deploys_the_branch(self):
        result = self.dev()
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.calls()
        order = ["up.sh PROFILE=local model-image", "chat-images.sh PROFILE=local publish", "image.sh PROFILE=local", "git.sh PROFILE=local push HEAD main",
                 "kubectl PROFILE=local apply -f", "kubectl PROFILE=local -n argocd annotate"]
        positions = [next((i for i, line in enumerate(calls) if line.startswith(start)), -1) for start in order]
        self.assertNotIn(-1, positions, calls)
        self.assertEqual(positions, sorted(positions))
        self.assertIn(f"--key {self.repo}/.local/cosign/dev.key", "\n".join(calls))
        images = pathlib.Path(f"{self.log}.images").read_text(encoding="utf-8")
        self.assertIn("images/edited", images)
        self.assertNotIn("images/kept", images)

    def test_the_key_is_created_once_and_stays_private(self):
        key = self.repo / ".local/cosign/dev.key"
        self.assertEqual(self.dev().returncode, 0)
        first = key.read_text(encoding="utf-8")
        self.assertEqual(self.dev().returncode, 0)
        self.assertEqual(key.read_text(encoding="utf-8"), first)
        self.assertEqual(key.stat().st_mode & 0o077, 0)

    def test_without_a_cluster_or_in_ci_nothing_happens(self):
        for extra in ({"PROFILE": "ci"}, {"PROFILE": "prod"}, {"AIP_CLUSTER": "ai-platform-absent"}):
            with self.subTest(extra):
                self.assertNotEqual(self.dev(**extra).returncode, 0)
                self.assertEqual(self.calls(), [])

    def test_uncommitted_changes_are_reported(self):
        self.write(self.repo / "images/edited/extra", "x")
        result = self.dev()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("uncommitted", result.stderr)


if __name__ == "__main__":
    unittest.main()
