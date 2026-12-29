import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

import structure

ROOT = pathlib.Path(__file__).resolve().parents[2]
SPEC = (ROOT / "docs" / "structure.md").read_text(encoding="utf-8")

ALLOWED = [
    "README.md",
    "Makefile",
    "mise.toml",
    ".gitignore",
    ".pre-commit-config.yaml",
    ".github/workflows/checks.yml",
    ".claude/rules/go.md",
    ".specify/templates/x.md",
    "specs/001-cluster-foundation/contracts/autoscaler.md",
    "clusters/README.md",
    "infra/README.md",
    "specs/README.md",
    "clusters/local/users.yaml",
    "clusters/local/root.yaml",
    "clusters/local/policies.yaml",
    "clusters/prod/apps/postgres.yaml",
    "platform/data/postgres/backup.yaml",
    "platform/data/postgres/values-local-lite.yaml",
    "platform/network/cilium/Chart.yaml",
    "platform/network/cilium/templates/a/b.yaml",
    "platform/data/storage/local/network-policy.yaml",
    "platform/data/storage/local/storageclass.yaml",
    "platform/delivery/argocd/waves.md",
    "apps/gateway/routes.yaml",
    "apps/gateway/chart/values.yaml",
    "apps/nebius-autoscaler/internal/provider/server.go",
    "apps/new-service/Dockerfile",
    "images/new-image/Dockerfile",
    "infra/modules/storage/main.tf",
    "infra/envs/prod/cluster/main.tf",
    "serving/catalog/prod/qwen-shared.yaml",
    "assistants/support/prompt.md",
    "policies/pods/tests/a.yaml",
    "observability/alerts/cost.yaml",
    "scripts/local/doctor.sh",
    "tests/newtopic/x_test.py",
    "docs/runbooks/rollback.md",
    "docs/verification/deepseek.md",
    "docs/conventions.md",
]

REJECTED = [
    "foo/x",
    "foo/README.md",
    ".vscode/settings.json",
    "go.mod",
    "apps/x.yaml",
    "apps/gateway/random.yaml",
    "platform/data/x.yaml",
    "platform/network/cilium/random.yaml",
    "platform/network/cilium/values-qa.yaml",
    "clusters/local/random.yaml",
    "clusters/local/apps/sub/x.yaml",
    "clusters/local/apps/x.txt",
    "clusters/qa/root.yaml",
    "scripts/x.sh",
    "tests/x_test.py",
    "talos/random.yaml",
    "serving/catalog/qwen.yaml",
    "docs/random.md",
    "docs/runbooks/sub/x.md",
]


class RulesTest(unittest.TestCase):
    def test_allowed(self):
        self.assertEqual(structure.check(SPEC, ALLOWED), [])

    def test_rejected(self):
        for path in REJECTED:
            with self.subTest(path=path):
                found = structure.check(SPEC, [path])
                self.assertEqual(len(found), 1)
                self.assertIn(path, found[0])

    def test_missing_readme(self):
        tops = sorted(
            top
            for top in structure.Rules(SPEC).top_dirs()
            if not top.startswith(".")
        )
        paths = [f"{top}/README.md" for top in tops if top != "infra"]
        found = structure.missing_readmes(SPEC, paths + [".github/x"])
        self.assertEqual(len(found), 1)
        self.assertIn("infra/README.md", found[0])

    def test_broken_spec_is_an_error(self):
        with self.assertRaises(structure.SpecError):
            structure.check("# empty\n", ["README.md"])


class CommandTest(unittest.TestCase):
    def test_exit_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = pathlib.Path(tmp)
            (repo / "docs").mkdir()
            shutil.copy(ROOT / "docs" / "structure.md", repo / "docs")
            for top in structure.Rules(SPEC).top_dirs():
                if not top.startswith("."):
                    (repo / top).mkdir(exist_ok=True)
                    (repo / top / "README.md").write_text("# x\n", encoding="utf-8")
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True)

            def run():
                script = ROOT / "scripts" / "checks" / "structure.py"
                return subprocess.run(
                    [sys.executable, str(script)],
                    cwd=repo,
                    capture_output=True,
                    text=True,
                    check=False,
                )

            self.assertEqual(run().returncode, 0)
            # README.md was the only file of the directory.
            (repo / "apps" / "README.md").unlink()
            result = run()
            self.assertEqual(result.returncode, 1)
            self.assertIn("apps/README.md", result.stdout)
            (repo / "apps" / "README.md").write_text("# x\n", encoding="utf-8")
            (repo / "café").mkdir()
            (repo / "café" / "x").write_text("x", encoding="utf-8")
            result = run()
            self.assertEqual(result.returncode, 1)
            self.assertIn("café/x", result.stdout)


if __name__ == "__main__":
    unittest.main()
