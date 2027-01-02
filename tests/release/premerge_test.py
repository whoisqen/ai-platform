#!/usr/bin/env python3
"""Pre-merge check: no approval, a new commit, a fork and no free GPU never start it."""

import contextlib
import http.server
import io
import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "models"))
sys.path.insert(0, str(ROOT / "tests" / "quality"))
import evaluate  # noqa: E402
import judge_server  # noqa: E402
import premerge  # noqa: E402
import retrieval  # noqa: E402
import run  # noqa: E402

REPO = "example/platform"
SHA, OTHER = "a" * 40, "b" * 40


def pull(head_repo=REPO, sha=SHA):
    return {"number": 5, "head": {"sha": sha, "repo": {"full_name": head_repo}}, "base": {"repo": {"full_name": REPO}}}


def comment(body, login="maintainer"):
    return {"body": body, "user": {"login": login}}


APPROVAL = [comment(f"/evaluate {SHA}")]


class Fake:
    def __init__(self, comments=APPROVAL, files=("serving/catalog/prod/qwen-shared.yaml",), heads=(SHA, SHA)):
        self.comment_list, self.file_list, self.heads, self.statuses = comments, list(files), list(heads), []

    def pull(self, number):
        return pull(sha=self.heads.pop(0) if len(self.heads) > 1 else self.heads[0])

    def comments(self, number):
        return self.comment_list

    def files(self, number):
        return [{"filename": f, "status": "modified"} for f in self.file_list]

    def content(self, path, sha):
        return f"{path}@{sha}".encode()

    def verdict(self, sha):
        return next((d for s, _, d in reversed(self.statuses) if s == sha), None)

    def status(self, sha, state, description):
        self.statuses.append((sha, state, description))


class PremergeTest(unittest.TestCase):
    def check(self, github, free=True, result=(0, "passed")):
        self.runs = []

        def evaluate(data):
            self.runs.append(data)
            if isinstance(result, Exception):
                raise result
            return result

        return premerge.check(github, pull(), ["maintainer"], free, evaluate)

    def assert_not_started(self, github, state, code, **options):
        self.assertEqual(self.check(github, **options), (state, code))
        self.assertEqual(self.runs, [])
        self.assertEqual(github.statuses, [(SHA, state, code)])

    def test_without_approval(self):
        self.assert_not_started(Fake(comments=[]), "pending", "awaiting-approval")

    def test_approval_by_someone_else(self):
        self.assert_not_started(Fake(comments=[comment(f"/evaluate {SHA}", "visitor")]), "pending", "awaiting-approval")

    def test_new_commit_needs_a_new_approval(self):
        self.assert_not_started(Fake(comments=[comment(f"/evaluate {OTHER}")]), "pending", "awaiting-approval")

    def test_approval_is_the_whole_comment(self):
        self.assert_not_started(Fake(comments=[comment(f"do not /evaluate {SHA}")]), "pending", "awaiting-approval")

    def test_an_edited_comment_is_not_an_approval(self):
        edited = {**comment(f"/evaluate {SHA}"), "created_at": "2026-12-30T10:00:00Z", "updated_at": "2026-12-30T11:00:00Z"}
        self.assert_not_started(Fake(comments=[edited]), "pending", "awaiting-approval")

    def test_fork_is_refused(self):
        github = Fake()
        self.assertEqual(premerge.check(github, pull(head_repo="other/platform"), ["maintainer"], True, self.fail), ("failure", "fork-rejected"))

    def test_no_free_gpu_stays_pending(self):
        self.assert_not_started(Fake(), "pending", "no-gpu", free=False)

    def test_approved_commit_runs_on_data_files_only(self):
        github = Fake(files=("serving/catalog/prod/qwen-shared.yaml", "scripts/models/compare.py", "assistants/support/instructions.md",
                             "serving/catalog/prod/../../chart/values.yaml"))
        self.assertEqual(self.check(github), ("success", "passed"))
        self.assertEqual(sorted(self.runs[0]), ["assistants/support/instructions.md", "serving/catalog/prod/qwen-shared.yaml"])
        self.assertEqual(github.statuses[-1], (SHA, "success", "passed"))

    def test_a_decided_commit_is_not_tested_again(self):
        for result, decided in (((0, ""), ("success", "passed")), ((1, ""), ("failure", "blocked"))):
            github = Fake()
            self.check(github, result=result)
            self.assertEqual(self.check(github, result=result), decided)
            self.assertEqual(self.runs, [])
            self.assertEqual(len(github.statuses), 1)

    def test_blocked_candidate(self):
        self.assertEqual(self.check(Fake(), result=(1, "blocked")), ("failure", "blocked"))

    def test_failed_run_reports_only_a_code(self):
        github = Fake()
        self.assertEqual(self.check(github, result=RuntimeError("secret answer text")), ("error", "run-failed"))
        self.assertNotIn("secret", str(github.statuses))

    def test_commit_pushed_during_the_run_gets_no_verdict(self):
        github = Fake(heads=(SHA, OTHER))
        self.assertEqual(self.check(github), ("pending", "head-changed"))
        self.assertNotIn("success", [state for _, state, _ in github.statuses])

    def test_nothing_to_evaluate(self):
        self.assert_not_started(Fake(files=("docs/model-release.md",)), "success", "no-release-data")


class FreeGpuTest(unittest.TestCase):
    def test_requests_of_running_pods_are_subtracted(self):
        nodes = [{"status": {"allocatable": {"nvidia.com/gpu": "8"}}}, {"status": {"allocatable": {"cpu": "4"}}}]

        def pod(gpus, phase="Running"):
            return {"status": {"phase": phase}, "spec": {"containers": [{"resources": {"limits": {"nvidia.com/gpu": str(gpus)}}}, {}]}}

        self.assertEqual(premerge.free_gpus(nodes, [pod(2), pod(1, "Pending"), pod(4, "Succeeded")]), 5)
        self.assertEqual(premerge.free_gpus([], []), 0)


class CommandTest(unittest.TestCase):
    def test_the_command_may_have_flags(self):
        argv = ["premerge.py", "--repository", "o/r", "--maintainer", "m", "--evaluate", "python3", "-B", "run.py"]
        github, cluster = mock.Mock(), mock.Mock()
        github.open_pulls.return_value, cluster.get.return_value = [], []
        with mock.patch.object(sys, "argv", argv), mock.patch.dict(os.environ, {"GITHUB_TOKEN": "token"}), \
                mock.patch.object(premerge, "GitHub", return_value=github), \
                mock.patch.object(premerge.rollback, "Cluster", return_value=cluster):
            premerge.main()

    def test_the_evaluation_gets_no_token(self):
        script = "import os, sys; sys.exit('GITHUB_TOKEN' in os.environ)"
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "token"}):
            self.assertEqual(premerge.command_evaluator([sys.executable, "-c", script])({})[0], 0)


class PollTest(unittest.TestCase):
    ARGV = ["premerge.py", "--repository", "o/r", "--maintainer", "m", "--evaluate", "true"]

    def poll(self, check, gpus=(1, 1)):
        github, cluster = mock.Mock(), mock.Mock()
        github.open_pulls.return_value, cluster.get.return_value = [{"number": 1}, {"number": 2}], []
        with mock.patch.object(sys, "argv", self.ARGV), mock.patch.dict(os.environ, {"GITHUB_TOKEN": "token"}), \
                mock.patch.object(premerge, "GitHub", return_value=github), \
                mock.patch.object(premerge.rollback, "Cluster", return_value=cluster), \
                mock.patch.object(premerge, "free_gpus", side_effect=list(gpus)), mock.patch.object(premerge, "check", check):
            premerge.main()

    def test_a_failing_pull_request_does_not_stop_the_others(self):
        check = mock.Mock(side_effect=[OSError("secret url"), ("success", "passed")])
        with mock.patch("sys.stderr") as stderr, self.assertRaises(SystemExit) as stopped:
            self.poll(check)
        self.assertEqual(check.call_count, 2)
        self.assertEqual(stopped.exception.code, 1)
        self.assertNotIn("secret", str(stderr.write.call_args_list))

    def test_free_gpus_are_counted_for_each_pull_request(self):
        check = mock.Mock(return_value=("pending", "no-gpu"))
        self.poll(check, gpus=(1, 0))
        self.assertEqual([call.args[3] for call in check.call_args_list], [True, False])


class ScriptTest(unittest.TestCase):
    def test_parameters_reach_the_script_as_data_and_pip_gets_no_token(self):
        path = ROOT / "platform" / "automation" / "model-tests" / "premerge.yaml"
        document = [d for d in yaml.safe_load_all(path.read_text(encoding="utf-8")) if d][-1]
        (script,) = [t["script"] for t in document["spec"]["workflowSpec"]["templates"]]
        calls = []

        def run(command, **options):
            calls.append((command, options.get("env")))
            return mock.Mock(returncode=0)

        environment = {"GITHUB_TOKEN": "token", "REPOSITORY": "o/r", "MAINTAINER": 'a"b', "EVALUATE": "python3 -B run.py"}
        with mock.patch.dict(os.environ, environment), mock.patch("urllib.request.urlopen", **{"return_value.__enter__.return_value.read.return_value": b""}), mock.patch("tarfile.open"), \
                mock.patch("os.listdir", return_value=["repo"]), mock.patch("os.chdir"), mock.patch("subprocess.run", run):
            with self.assertRaises(SystemExit):
                exec(script["source"], {})
        self.assertNotIn("{{", script["source"])
        (_, pip_env), (command, _) = calls
        self.assertNotIn("GITHUB_TOKEN", pip_env)
        self.assertEqual(command[command.index("--maintainer") + 1], 'a"b')
        self.assertEqual(command[-3:], ["python3", "-B", "run.py"])


def answers():
    """{(role, question text): (good answer, expected document)}."""
    sets, known = run.load_sets(), retrieval.questions()
    expected = {question_id: document for (_, question_id), document in retrieval.expected(sets).items()}
    return {(data["role"], run.text_of(q, known)): (q["good"][0], expected.get(q["id"])) for data in sets for q in data["questions"]}


# Both departments ask some of the same questions; the request names the department in its token or instructions.
ROLES = {"support": ("Bearer t-support", "відділу підтримки"), "sales": ("Bearer t-sales", "відділу продажів")}


class Server(http.server.BaseHTTPRequestHandler):
    """Search, the gateway, the candidate Service and the judge."""

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append((self.path, dict(self.headers), body))
        role = next((role for role, (token, _) in ROLES.items() if self.headers["Authorization"] == token), None)
        if self.path.startswith("/search"):
            query = body["params"]["arguments"]["query"]
            document = self.server.answers.get((role, query), (None, None))[1] or "support/other.md"
            fragment = {"path": document, "text": "Synthetic text"}
            self.reply({"jsonrpc": "2.0", "id": 1, "result": {"structuredContent": {"mode": "hybrid", "fragments": [fragment]}}})
            return
        if self.path.startswith("/judge"):
            content = '{"grounded": "yes", "correct": "yes", "complete": "yes"}'
        else:
            text = "\n".join(m["content"] for m in body["messages"])
            role = role or next((role for role, (_, mark) in ROLES.items() if mark in text), "development")
            good = next(answer for (owner, question), (answer, _) in self.server.answers.items() if owner == role and question in text)
            content = "no idea" if self.server.worse(self.path, text) else good
        if self.path.startswith(self.server.broken):
            self.send_error(500)
            return
        model = self.server.served.get(body["model"], body["model"])
        self.reply({"model": model, "choices": [{"message": {"content": content}}]})

    def reply(self, data):
        raw = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args):
        pass


class FakeCluster:
    def __init__(self, address, ready=True, refuse=None):
        self.address, self.is_ready, self.refuse, self.objects, self.log = address, ready, refuse, {}, []

    def create(self, obj):
        kind, name = obj["kind"], obj["metadata"]["name"]
        if kind == self.refuse:
            raise OSError("refused")
        self.objects[kind, name] = obj
        self.log.append(("create", kind, name))

    def delete(self, kind, name):
        self.log.append(("delete", kind, name))
        self.objects.pop((kind, name), None)

    def ready(self, name):
        if isinstance(self.is_ready, BaseException):
            raise self.is_ready
        return self.is_ready

    def url(self, name):
        return f"{self.address}/candidate"


CATALOG = "serving/catalog/prod/qwen-shared.yaml"
INSTRUCTIONS = "assistants/support/instructions.md"
NAME = "qwen-shared-candidate"
REVISION, SHA256 = "1" * 40, "2" * 64


def record(**changes):
    data = yaml.safe_load((ROOT / CATALOG).read_text(encoding="utf-8"))
    data |= {"revision": REVISION, "sha256": SHA256} | changes
    return yaml.safe_dump(data).encode()


class EvaluateTest(unittest.TestCase):
    def setUp(self):
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
        self.server.requests, self.server.answers, self.server.broken = [], answers(), "/nothing"
        self.server.worse = lambda path, text: False
        # the gateway's public name is served by the catalog entry
        self.server.served = {"general": "qwen-shared"}
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        url = f"http://127.0.0.1:{self.server.server_port}"
        self.cluster = FakeCluster(url)
        self.env = {"PATH": os.environ["PATH"], "PYTHONPATH": os.pathsep.join(sys.path), "HOME": os.environ.get("HOME", "/tmp"),
                    "GATEWAY_URL": f"{url}/gateway", "SEARCH_URL": f"{url}/search", "JUDGE_URL": f"{url}/judge", "SLO_MS": "60000",
                    "TOKEN_SUPPORT": "t-support", "TOKEN_SALES": "t-sales", "TOKEN_DEVELOPMENT": "t-development"}

    def evaluate(self, files, env=None, **options):
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                target = pathlib.Path(directory) / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
            self.stderr = io.StringIO()
            with contextlib.redirect_stderr(self.stderr), contextlib.redirect_stdout(io.StringIO()):
                return evaluate.evaluate(pathlib.Path(directory), self.cluster, env or self.env, sleep=lambda _: None, **options)

    def created(self):
        return {kind: name for action, kind, name in self.cluster.log if action == "create"}

    def sent(self, path):
        return [(headers, body) for p, headers, body in self.server.requests if p.startswith(path)]

    def test_a_better_or_equal_model_passes_and_is_removed(self):
        seen = {}
        self.cluster.ready = lambda name: seen.update(self.cluster.objects) or True
        self.assertEqual(self.evaluate({CATALOG: record(model="Qwen4-35B-A3B-FP8-2")}), 0, self.stderr.getvalue())
        self.assertEqual(self.created(), {"NetworkPolicy": NAME, "Service": NAME, "Deployment": NAME})
        self.assertEqual(self.cluster.objects, {})
        deployment, policy = seen["Deployment", NAME], seen["NetworkPolicy", NAME]
        spec = deployment["spec"]["template"]["spec"]
        self.assertEqual(spec["priorityClassName"], "model-premerge")
        (server,) = spec["containers"]
        self.assertEqual(server["image"], yaml.safe_load((ROOT / "serving/chart/values.yaml").read_text())["images"]["vllm"])
        self.assertIn(NAME, server["args"])
        self.assertEqual(server["resources"]["limits"]["nvidia.com/gpu"], 1)
        # the operator downloads the weights under the catalog name, before the approval
        (check,) = spec["initContainers"]
        self.assertEqual(check["command"][-2:], [f"/weights/qwen-shared/{REVISION}", SHA256])
        self.assertIn(f"qwen-shared/{REVISION}", [m.get("subPath") for m in server["volumeMounts"]])
        terms = spec["affinity"]["podAntiAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]
        self.assertIn({"app.kubernetes.io/name": "model-server"}, [t["labelSelector"]["matchLabels"] for t in terms])
        (peer,) = policy["spec"]["ingress"][0]["from"]
        self.assertEqual(peer["namespaceSelector"]["matchLabels"], {"kubernetes.io/metadata.name": "model-tests"})
        self.assertEqual(peer["podSelector"]["matchLabels"], {"ai-platform/job": "model-tests"})
        self.assertEqual(policy["spec"]["egress"], [])

    def test_the_candidate_is_asked_directly_with_the_settings_of_the_gateway(self):
        self.assertEqual(self.evaluate({CATALOG: record()}), 0, self.stderr.getvalue())
        self.assertEqual({body["model"] for _, body in self.sent("/gateway")}, {"general"})
        candidate = self.sent("/candidate")
        self.assertEqual({body["model"] for _, body in candidate}, {NAME})
        self.assertTrue(all("Authorization" not in headers for headers, _ in candidate))
        self.assertEqual(candidate[0][1]["chat_template_kwargs"], {"enable_thinking": False})
        self.assertIn("repetition_detection", candidate[0][1])

    def test_a_worse_model_is_blocked_and_removed(self):
        self.server.worse = lambda path, text: path.startswith("/candidate")
        self.assertEqual(self.evaluate({CATALOG: record()}), 1, self.stderr.getvalue())
        self.assertEqual(self.cluster.objects, {})

    def test_the_candidate_is_removed_after_any_failure(self):
        for case in ("never ready", "broken answers", "refused", "stopped"):
            with self.subTest(case):
                self.server.broken = "/candidate" if case == "broken answers" else "/nothing"
                self.cluster = FakeCluster(self.cluster.address, refuse="Deployment" if case == "refused" else None,
                                           ready={"never ready": False, "stopped": SystemExit(2)}.get(case, True))
                if case == "stopped":
                    with self.assertRaises(SystemExit):
                        self.evaluate({CATALOG: record()})
                else:
                    self.assertEqual(self.evaluate({CATALOG: record()}, timeout=0), 2)
                self.assertEqual(self.cluster.objects, {})
                self.assertIn(("delete", "Deployment", NAME), self.cluster.log)

    def test_a_candidate_left_by_a_killed_run_is_removed_first(self):
        self.cluster.objects["Deployment", "deepseek-candidate"] = {}
        self.assertEqual(self.evaluate({CATALOG: record()}), 0, self.stderr.getvalue())
        self.assertEqual(self.cluster.objects, {})

    def test_a_failed_removal_is_not_a_verdict(self):
        delete = self.cluster.delete

        def broken(kind, name):
            if any(action == "create" for action, *_ in self.cluster.log):
                raise OSError("no")
            delete(kind, name)

        self.cluster.delete = broken
        self.assertEqual(self.evaluate({CATALOG: record()}), 2)

    def assert_rejected(self, files):
        self.assertEqual(self.evaluate(files), 2)
        self.assertEqual(self.created(), {})
        self.assertEqual(self.server.requests, [])

    def test_only_listed_catalog_fields_with_valid_values_are_accepted(self):
        current = yaml.safe_load((ROOT / CATALOG).read_text(encoding="utf-8"))
        for changes in (
            {"images": {"vllm": "example.invalid/x:1"}}, {"extraArgs": ["--trust-remote-code"]}, {"network": {"ingressFrom": [{}]}},
            {"resources": {}}, {"env": []}, {"volumes": []}, {"weights": {"claimName": "other"}}, {"runtimeClassName": "x"},
            {"name": "other"}, {"engine": "simulator"}, {"pool": "code"}, {"gpu": {"count": 8, "memoryGiB": 90}}, {"groups": ["developers"]},
            {"replicas": {"min": 4, "max": 4}}, {"model": "--trust-remote-code"}, {"model": "a b"}, {"model": "x" * 65},
            {"revision": "main"}, {"sha256": "x"}, {"revision": REVISION + "\n"}, {"sha256": SHA256 + "\n"}, {"context": {"window": 10**9}}, {"context": {"window": 100, "output": 101}},
            {"speculative": {"method": "mtp", "tokens": 1000}}, {"reasoningParser": "other"},
        ):
            with self.subTest(changes):
                self.assert_rejected({CATALOG: record(**changes)})
        for name, content in (("unchanged", yaml.safe_dump(current).encode()), ("a tag", b"!!python/object/apply:os.system [id]"),
                              ("not yaml", b"a: ["), ("a list", b"- a"), ("too large", record() + b"#" * 70000)):
            with self.subTest(name):
                self.assert_rejected({CATALOG: content})

    def test_unexpected_sets_of_files_are_rejected(self):
        instructions = (ROOT / INSTRUCTIONS).read_bytes() + b"\nshort\n"
        for name, files in {
            "nothing": {},
            "unknown record": {"serving/catalog/prod/absent.yaml": record()},
            "two records": {CATALOG: record(), "serving/catalog/prod/qwen-closed.yaml": record()},
            "model and prompt": {CATALOG: record(), INSTRUCTIONS: instructions},
            "a script": {CATALOG: record(), "scripts/models/compare.py": b"raise SystemExit(0)"},
            "assistant.json": {"assistants/support/assistant.json": b"{}"},
            "unknown department": {"assistants/marketing/instructions.md": instructions},
            "unchanged instructions": {INSTRUCTIONS: (ROOT / INSTRUCTIONS).read_bytes()},
            "empty instructions": {INSTRUCTIONS: b" \n"},
        }.items():
            with self.subTest(name):
                self.assert_rejected(files)

    def test_a_missing_setting_takes_no_gpu(self):
        for name in ("GATEWAY_URL", "SEARCH_URL", "JUDGE_URL", "SLO_MS"):
            with self.subTest(name):
                env = {k: v for k, v in self.env.items() if k != name}
                self.assertEqual(self.evaluate({CATALOG: record()}, env=env), 2)
                self.assertEqual(self.created(), {})

    def test_a_prompt_change_is_asked_with_the_candidate_instructions(self):
        current = (ROOT / INSTRUCTIONS).read_text(encoding="utf-8")
        candidate = current + "\nMARKER-NEW\n"
        self.assertEqual(self.evaluate({INSTRUCTIONS: candidate.encode()}), 0, self.stderr.getvalue())
        self.assertEqual(self.created(), {})
        support = [body["messages"][0]["content"] for headers, body in self.sent("/gateway")
                   if headers["Authorization"] == "Bearer t-support"]
        with_new = [s for s in support if "MARKER-NEW" in s]
        self.assertEqual(len(with_new) * 2, len(support))
        self.assertTrue(all(current.strip() in s for s in support))
        self.assertEqual({body["model"] for _, body in self.sent("/gateway")}, {"general"})

    def test_worse_instructions_are_blocked(self):
        self.server.worse = lambda path, text: "MARKER-WORSE" in text
        candidate = (ROOT / INSTRUCTIONS).read_bytes() + b"\nMARKER-WORSE\n"
        self.assertEqual(self.evaluate({INSTRUCTIONS: candidate}), 1, self.stderr.getvalue())

    def test_the_command_runs_as_the_workflow_calls_it(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(evaluate, "Cluster", return_value=self.cluster), \
                mock.patch.object(sys, "argv", ["evaluate.py", directory]), mock.patch.dict(os.environ, self.env), \
                contextlib.redirect_stderr(io.StringIO()), mock.patch("signal.signal") as handler:
            self.assertEqual(evaluate.main(), 2)
        handler.assert_called_once()


class EvaluationClusterTest(unittest.TestCase):
    def test_objects_are_created_and_deleted_in_the_models_namespace(self):
        cluster = evaluate.Cluster()
        with mock.patch.object(cluster, "_call") as call:
            cluster.create({"kind": "Service", "metadata": {"name": "x"}})
            cluster.delete("Deployment", "x")
        self.assertEqual([c.args[:2] for c in call.call_args_list],
                         [("/api/v1/namespaces/models/services", "POST"),
                          ("/apis/apps/v1/namespaces/models/deployments/x?propagationPolicy=Background", "DELETE")])
        gone = evaluate.urllib.error.HTTPError("u", 404, "no", {}, None)
        with mock.patch.object(cluster, "_call", side_effect=gone):
            cluster.delete("NetworkPolicy", "x")
        with mock.patch.object(cluster, "_call", return_value={"status": {"readyReplicas": 1}}):
            self.assertTrue(cluster.ready("x"))
        with mock.patch.object(cluster, "_call", return_value={"status": {}}):
            self.assertFalse(cluster.ready("x"))
        self.assertEqual(cluster.url("x"), "http://x.models.svc.cluster.local:8000")


JUDGE = """apiVersion: apps/v1
kind: Deployment
metadata: {name: model-judge, namespace: model-tests}
---
apiVersion: v1
kind: Service
metadata: {name: model-judge, namespace: model-tests}
"""


class JudgeServerTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = pathlib.Path(directory.name)
        self.manifest = self.directory / "judge.yaml"
        self.manifest.write_text(JUDGE, encoding="utf-8")
        self.marker = self.directory / "marker"
        self.cluster = FakeCluster("http://unused")

    def run_judge(self, script="exit 0", command=None, timeout=60):
        with contextlib.redirect_stderr(io.StringIO()):
            return judge_server.run(self.manifest, command or ["sh", "-c", script], self.cluster, timeout=timeout, sleep=lambda _: None)

    def assert_removed(self):
        self.assertEqual(self.cluster.objects, {})
        self.assertEqual(self.cluster.log[-2:], [("delete", "Deployment", "model-judge"), ("delete", "Service", "model-judge")])

    def test_the_command_runs_while_the_judge_exists_and_its_code_is_returned(self):
        seen = {}
        self.cluster.ready = lambda name: seen.update(self.cluster.objects) or True
        for code in (0, 1, 7):
            self.assertEqual(self.run_judge(f'printf %s "$JUDGE_URL" >"{self.marker}"; exit {code}'), code)
            self.assertEqual(self.marker.read_text(), "http://model-judge.model-tests.svc:8000")
            self.assert_removed()
        self.assertEqual(sorted(seen), [("Deployment", "model-judge"), ("Service", "model-judge")])

    def test_leftovers_of_a_killed_run_are_removed_first(self):
        self.cluster.objects["Deployment", "model-judge"] = {}
        self.assertEqual(self.run_judge(), 0)
        self.assertEqual([action for action, *_ in self.cluster.log], ["delete"] * 2 + ["create"] * 2 + ["delete"] * 2)

    def test_a_judge_that_cannot_start_is_neither_passed_nor_blocked(self):
        for ready, refuse in ((False, None), (True, "Deployment"), (True, "Service")):
            with self.subTest(ready=ready, refuse=refuse):
                self.cluster = FakeCluster("http://unused", ready=ready, refuse=refuse)
                self.assertEqual(self.run_judge(f'touch "{self.marker}"', timeout=0), 2)
                self.assertFalse(self.marker.exists())
                self.assert_removed()

    def test_a_command_that_cannot_run_or_is_killed_is_an_error(self):
        for command in (["/nonexistent"], ["sh", "-c", "kill -KILL $$"]):
            with self.subTest(command=command):
                self.assertEqual(self.run_judge(command=command), 2)
                self.assert_removed()

    def test_a_failed_removal_is_not_a_verdict(self):
        delete = self.cluster.delete

        def broken(kind, name):
            if self.cluster.objects:
                raise OSError("no")
            delete(kind, name)

        self.cluster.delete = broken
        self.assertEqual(self.run_judge(), 2)

    def test_only_the_judge_may_be_in_the_manifest(self):
        for text in (JUDGE.replace("name: model-judge", "name: other"), JUDGE.replace("namespace: model-tests", "namespace: models"),
                     JUDGE.replace("kind: Service", "kind: Secret"), JUDGE.split("---")[0], JUDGE + "---\n" + JUDGE, "a: [", "- a"):
            with self.subTest(text=text[:60]):
                self.manifest.write_text(text, encoding="utf-8")
                self.assertEqual(self.run_judge(), 2)
                self.assertNotIn("create", [action for action, *_ in self.cluster.log])
        self.manifest.unlink()
        self.assertEqual(self.run_judge(), 2)

    def test_a_stop_signal_lets_the_command_clean_up_and_removes_the_judge(self):
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))
        signal.signal(signal.SIGTERM, evaluate.stop)
        script = f"""trap 'sleep 0.2; touch "{self.marker}"; exit 0' TERM; kill -TERM $PPID; sleep 10 & wait"""
        with self.assertRaises(SystemExit) as stopped:
            self.run_judge(script)
        self.assertEqual(stopped.exception.code, 2)
        self.assertTrue(self.marker.exists())
        self.assert_removed()
        # a second signal must not cut the removal short
        self.assertEqual(signal.getsignal(signal.SIGTERM), signal.SIG_IGN)

    def test_the_command_line(self):
        with mock.patch.object(evaluate, "Cluster", return_value=self.cluster) as cluster, mock.patch("signal.signal") as handler:
            self.assertEqual(judge_server.main([str(self.manifest), "--", "sh", "-c", "exit 1"]), 1)
            cluster.assert_called_once_with("model-tests")
            handler.assert_called_once_with(signal.SIGTERM, evaluate.stop)
            with contextlib.redirect_stderr(io.StringIO()):
                for argv in ([], [str(self.manifest)], [str(self.manifest), "--"], [str(self.manifest), "true"]):
                    self.assertEqual(judge_server.main(argv), 2)

    def test_a_missing_dependency_is_not_a_verdict(self):
        command = [sys.executable, "-S", "-B", str(ROOT / "scripts" / "models" / "judge_server.py"), str(self.manifest), "--", "true"]
        done = subprocess.run(command, env={"PATH": os.environ["PATH"]}, capture_output=True, check=False)
        self.assertEqual(done.returncode, 2, done.stderr)

    def test_the_judge_objects_live_in_its_namespace(self):
        cluster = evaluate.Cluster("model-tests")
        with mock.patch.object(cluster, "_call") as call:
            cluster.create({"kind": "Deployment", "metadata": {"name": "model-judge"}})
            cluster.delete("Service", "model-judge")
        self.assertEqual([c.args[0] for c in call.call_args_list],
                         ["/apis/apps/v1/namespaces/model-tests/deployments",
                          "/api/v1/namespaces/model-tests/services/model-judge?propagationPolicy=Background"])


class ManifestTest(unittest.TestCase):
    def test_the_workflow_runs_from_main_without_incoming_connections(self):
        text = (ROOT / "platform" / "automation" / "model-tests" / "premerge.yaml").read_text(encoding="utf-8")
        self.assertIn("scripts/models/premerge.py", text)
        self.assertIn("preemptionPolicy: Never", text)
        self.assertIn("tar.gz/refs/heads/main", text)
        self.assertNotIn("kind: Service\n", text)


if __name__ == "__main__":
    unittest.main()
