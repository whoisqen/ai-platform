"""Виконує крок публікації з image.yml із заглушками docker, crane, cosign і git."""

import os
import pathlib
import re
import subprocess
import tempfile
import textwrap
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
WORKFLOW = (ROOT / ".github/workflows/image.yml").read_text(encoding="utf-8")
PUBLISH = WORKFLOW[WORKFLOW.index("\n  publish:\n") :]
INDEX = "sha256:" + "a" * 64

STUBS = {
    "docker": """
while [ $# -gt 0 ]; do
  if [ "$1" = --metadata-file ]; then
    printf '{"containerimage.descriptor":{"digest":"%s"}}' "$INDEX" >"$2"
  fi
  shift
done
""",
    # перечитування тегу могло б повернути чужий digest
    "crane": """
echo "crane $*" >>"$LOG"
if [ "$1" = digest ]; then echo sha256:other; fi
""",
    "cosign": 'echo "cosign $*" >>"$LOG"\n',
    "git": 'if [ "$1" = diff ]; then exit "$DIFF_STATUS"; fi\n',
}


def step_script():
    match = re.search(
        r"- name: Publish, sign and attest\n.*?\n        run: \|\n((?:          .*\n|\n)+)",
        PUBLISH,
        re.DOTALL,
    )
    return textwrap.dedent(match.group(1))


class PublishTest(unittest.TestCase):
    def publish(self, diff_status):
        with tempfile.TemporaryDirectory() as tmp:
            work = pathlib.Path(tmp)
            for name, body in STUBS.items():
                stub = work / "bin" / name
                stub.parent.mkdir(exist_ok=True)
                stub.write_text(f"#!/usr/bin/env bash\n{body}", encoding="utf-8")
                stub.chmod(0o755)
            for arch in ("amd64", "arm64"):
                layout = work / arch / "layout"
                layout.mkdir(parents=True)
                (layout / "index.json").write_text(
                    f'{{"manifests":[{{"digest":"sha256:{arch}"}}]}}', encoding="utf-8"
                )
            env = {
                **os.environ,
                "PATH": f"{work / 'bin'}{os.pathsep}{os.environ['PATH']}",
                "LOG": str(work / "log"),
                "INDEX": INDEX,
                "DIFF_STATUS": str(diff_status),
                "RUNNER_TEMP": tmp,
                "GITHUB_REPOSITORY": "Owner/Repo",
                "GITHUB_SHA": "0" * 40,
                "GITHUB_STEP_SUMMARY": str(work / "summary"),
                "NAME": "demo",
                "CONTEXT": "images/demo",
            }
            # ті самі прапорці, що й у кроці GitHub Actions без shell
            result = subprocess.run(
                ["bash", "-e", "-c", step_script()],
                cwd=work,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            return result, (work / "log").read_text(encoding="utf-8")

    def test_signs_digest_from_imagetools_metadata(self):
        result, log = self.publish(0)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"cosign sign --yes --recursive ghcr.io/owner/repo/demo@{INDEX}", log)
        self.assertNotIn("crane digest", log)

    def test_unchanged_image_gets_main_tag(self):
        result, log = self.publish(0)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("crane tag", log)

    def test_newer_change_keeps_main_tag(self):
        result, log = self.publish(1)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("crane tag", log)

    def test_git_diff_error_fails_the_job(self):
        result, log = self.publish(128)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("crane tag", log)

    def test_publish_job_installs_every_pinned_tool_it_runs(self):
        tools = re.search(r"install_args: (.+)", PUBLISH).group(1).split()
        for tool in ("cosign", "crane", "jq"):
            self.assertIn(tool, tools)


if __name__ == "__main__":
    unittest.main()
