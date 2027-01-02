"""Runs the build, smoke test and publish steps from image.yml with stubs."""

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
    # re-reading the tag could return someone else's digest
    "crane": """
echo "crane $*" >>"$LOG"
if [ "$1" = digest ]; then echo sha256:other; fi
""",
    "cosign": 'echo "cosign $*" >>"$LOG"\n',
    "git": 'echo "git $*" >>"$LOG"\nif [ "$1" = diff ]; then exit "$DIFF_STATUS"; fi\n',
}


BUILD = WORKFLOW[WORKFLOW.index("\n  build:\n") : WORKFLOW.index("\n  publish:\n")]

# docker buildx build fails the given number of times, then succeeds
BUILD_STUBS = {
    "docker": """
echo "docker $*" >>"$LOG"
if [ "$2" = build ]; then
  echo . >>"$LOG.builds"
  [ "$(wc -l <"$LOG.builds")" -gt "$FAILURES" ] || exit 1
fi
""",
    "sleep": "",
    "df": "",
    "free": "",
}


def step(name, job=None):
    match = re.search(rf"      - name: {name}\n(?:        .*\n|\n)*", job or BUILD)
    return match.group(0) if match else ""


def step_script(name="Publish, sign and attest", job=PUBLISH):
    _, _, body = step(name, job).partition("\n        run: |\n")
    return textwrap.dedent(body)


def write_stubs(work, stubs):
    for name, body in stubs.items():
        stub = work / "bin" / name
        stub.parent.mkdir(exist_ok=True)
        stub.write_text(f"#!/usr/bin/env bash\n{body}", encoding="utf-8")
        stub.chmod(0o755)


def run_step(script, work, env):
    env = {
        **os.environ,
        "PATH": f"{work / 'bin'}{os.pathsep}{os.environ['PATH']}",
        "LOG": str(work / "log"),
        "RUNNER_TEMP": str(work),
        "GITHUB_SERVER_URL": "https://example.invalid",
        "GITHUB_REPOSITORY": "Owner/Repo",
        "GITHUB_SHA": "0" * 40,
        **env,
    }
    # the same flags as in a GitHub Actions step without shell
    return subprocess.run(
        ["bash", "-e", "-c", script], cwd=work, env=env, capture_output=True, text=True, check=False
    )


class BuildTest(unittest.TestCase):
    def build(self, failures=0, arch="amd64", smoke=True):
        with tempfile.TemporaryDirectory() as tmp:
            work = pathlib.Path(tmp)
            write_stubs(work, BUILD_STUBS)
            (work / "context").mkdir()
            if smoke:
                (work / "context" / "smoke_test.sh").touch()
            env = {"ARCH": arch, "NAME": "demo", "CONTEXT": "context", "FAILURES": str(failures)}
            result = run_step(step_script("Build image", BUILD), work, env)
            lines = (work / "log").read_text(encoding="utf-8").splitlines()
            return result, lines

    @staticmethod
    def calls(lines, command):
        return [line for line in lines if line.startswith(f"docker buildx {command} ")]

    def test_failed_build_is_retried_with_the_same_builder(self):
        result, lines = self.build(failures=2)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.calls(lines, "build")), 3)
        self.assertEqual(len(self.calls(lines, "create")), 1)

    def test_build_that_always_fails_fails_the_step(self):
        result, lines = self.build(failures=99)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(self.calls(lines, "build")), 3)

    def test_amd64_image_with_smoke_test_is_also_loaded_into_docker(self):
        _, lines = self.build()
        (build,) = self.calls(lines, "build")
        self.assertIn("--output type=oci,tar=false,", build)
        self.assertIn("--output type=docker,name=demo:smoke", build)

    def test_other_builds_are_not_loaded_into_docker(self):
        for arch, smoke in (("arm64", True), ("amd64", False)):
            _, lines = self.build(arch=arch, smoke=smoke)
            (build,) = self.calls(lines, "build")
            self.assertNotIn("type=docker", build, (arch, smoke))


class SmokeTest(unittest.TestCase):
    def smoke(self, script):
        with tempfile.TemporaryDirectory() as tmp:
            work = pathlib.Path(tmp)
            write_stubs(work, BUILD_STUBS)
            (work / "context").mkdir()
            if script:
                test = work / "context" / "smoke_test.sh"
                test.write_text(f"#!/usr/bin/env bash\n{script}\n", encoding="utf-8")
                test.chmod(0o755)
            env = {"NAME": "demo", "CONTEXT": "context"}
            return run_step(step_script("Smoke test", BUILD), work, env)

    def test_script_gets_the_loaded_image(self):
        result = self.smoke('echo "image=$1"')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("image=demo:smoke", result.stdout)

    def test_failing_script_fails_the_step(self):
        self.assertNotEqual(self.smoke("exit 1").returncode, 0)

    def test_image_without_script_passes(self):
        result = self.smoke(None)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_runs_on_amd64_before_the_image_can_be_published(self):
        self.assertIn("if: matrix.arch == 'amd64'\n", step("Smoke test"))
        self.assertLess(BUILD.index("name: Build image"), BUILD.index("name: Smoke test"))
        self.assertLess(BUILD.index("name: Smoke test"), BUILD.index("name: Upload scanned image"))
        self.assertIn("needs: build", PUBLISH)


class PublishTest(unittest.TestCase):
    def publish(self, diff_status):
        with tempfile.TemporaryDirectory() as tmp:
            work = pathlib.Path(tmp)
            write_stubs(work, STUBS)
            for arch in ("amd64", "arm64"):
                layout = work / arch / "layout"
                layout.mkdir(parents=True)
                (layout / "index.json").write_text(
                    f'{{"manifests":[{{"digest":"sha256:{arch}"}}]}}', encoding="utf-8"
                )
            env = {
                "INDEX": INDEX,
                "DIFF_STATUS": str(diff_status),
                "GITHUB_STEP_SUMMARY": str(work / "summary"),
                "NAME": "demo",
                "CONTEXT": "images/demo",
            }
            result = run_step(step_script(), work, env)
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

    def test_chart_of_a_service_is_not_an_image_source(self):
        result, log = self.publish(0)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("-- images/demo :(exclude)images/demo/chart\n", log)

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
