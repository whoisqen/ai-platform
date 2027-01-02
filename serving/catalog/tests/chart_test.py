#!/usr/bin/env python3
"""Рендерить serving/chart/ для записів каталогу й перевіряє параметри серверів моделей."""

import copy
import hashlib
import pathlib
import re
import subprocess
import tempfile
import unittest

import yaml

from catalog_test import REVIEWED_REMOTE_CODE

TESTS = pathlib.Path(__file__).resolve().parent
CATALOG = TESTS.parent
CHART = CATALOG.parent / "chart"
CHAT = yaml.safe_load((TESTS / "valid" / "example-chat.yaml").read_text(encoding="utf-8"))
EMBED = yaml.safe_load((TESTS / "valid" / "example-embed.yaml").read_text(encoding="utf-8"))

# новий прапорець додається сюди лише після звірки з джерелами закріпленої версії
VLLM_VERSION = "v0.36.0"
VLLM_FLAGS = {
    "--model",
    "--served-model-name",
    "--host",
    "--port",
    "--max-model-len",
    "--gpu-memory-utilization",
    "--tensor-parallel-size",
    "--no-enable-log-requests",
    "--kv-cache-dtype",
    "--override-generation-config",
    "--limit-mm-per-prompt",
    "--media-io-kwargs",
    "--speculative-config",
    "--reasoning-parser",
    "--scheduling-policy",
    "--max-num-seqs",
    "--shutdown-timeout",
    "--trust-remote-code",
}


def helm(*records):
    """Повертає результат helm template; кожен словник стає окремим файлом значень."""
    with tempfile.TemporaryDirectory() as directory:
        args = ["helm", "template", "release", str(CHART), "--namespace", "models"]
        for index, record in enumerate(records):
            path = pathlib.Path(directory) / f"{index}.yaml"
            path.write_text(yaml.safe_dump(record), encoding="utf-8")
            args += ["--values", str(path)]
        return subprocess.run(args, capture_output=True, encoding="utf-8", check=False)


def render(*records):
    result = helm(*records)
    if result.returncode:
        raise AssertionError(result.stderr)
    return {d["kind"]: d for d in yaml.safe_load_all(result.stdout) if d}


def pod(objects):
    return objects["Deployment"]["spec"]["template"]["spec"]


def server(objects):
    (container,) = pod(objects)["containers"]
    return container


def options(args):
    """Перетворює список аргументів на {прапорець: значення або None}."""
    found, flag = {}, None
    for arg in args:
        if arg.startswith("-"):
            flag = arg
            assert flag not in found, f"повторний прапорець {flag}"
            found[flag] = None
        else:
            found[flag] = arg
    return found


def simulator():
    record = copy.deepcopy(CHAT)
    record["engine"] = "simulator"
    return record


class VllmArgumentsTest(unittest.TestCase):
    def test_arguments_follow_the_catalog_record(self):
        self.assertEqual(
            options(server(render(CHAT))["args"]),
            {
                "--model": "/models",
                "--served-model-name": "example-chat",
                "--host": "0.0.0.0",
                "--port": "8000",
                "--max-model-len": "256000",
                "--gpu-memory-utilization": "0.72",
                "--tensor-parallel-size": "1",
                "--no-enable-log-requests": None,
                "--shutdown-timeout": "900",
                "--kv-cache-dtype": "nvfp4",
                "--override-generation-config": '{"max_new_tokens":32000}',
                "--limit-mm-per-prompt": '{"audio":0,"image":50,"video":1}',
                "--media-io-kwargs": '{"video":{"num_frames":128}}',
            },
        )

    def test_flags_are_known_for_the_pinned_version(self):
        container = server(render(CHAT))
        self.assertIn(f":{VLLM_VERSION}@sha256:", container["image"])
        self.assertLessEqual(set(options(container["args"])), VLLM_FLAGS)

    def test_memory_fraction_is_rounded_down_and_uses_the_card_size(self):
        args = server(render(CHAT, {"cardMemoryGiB": 141}))["args"]
        self.assertEqual(options(args)["--gpu-memory-utilization"], "0.49")
        args = server(render(CHAT, {"gpu": {"count": 2, "memoryGiB": 90}}))["args"]
        self.assertEqual(options(args)["--gpu-memory-utilization"], "0.93")
        self.assertEqual(options(args)["--tensor-parallel-size"], "2")

    def test_memory_above_the_card_is_rejected(self):
        result = helm(CHAT, {"cardMemoryGiB": 48})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("gpu.memoryGiB", result.stderr)

    def test_vllm_without_a_weights_volume_is_rejected(self):
        result = helm(CHAT, {"weights": {"claimName": ""}})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("weights.claimName", result.stderr)

    def test_inputs_not_listed_are_closed(self):
        args = server(render({**CHAT, "inputs": ["text"], "limits": {"images": 0}}))["args"]
        self.assertEqual(options(args)["--limit-mm-per-prompt"], '{"audio":0,"image":0,"video":0}')
        self.assertNotIn("--media-io-kwargs", options(args))

    def test_audio_input_is_limited_by_count_and_clip_size(self):
        record = {**CHAT, "inputs": ["text", "audio"], "limits": {"audioMB": 100}}
        container = server(render(record))
        self.assertEqual(options(container["args"])["--limit-mm-per-prompt"], '{"audio":1,"image":0,"video":0}')
        self.assertIn({"name": "VLLM_MAX_AUDIO_CLIP_FILESIZE_MB", "value": "100"}, container["env"])

    def test_audio_input_without_a_clip_size_is_rejected(self):
        for limits in (None, {}, {"audioMB": 0}):
            with self.subTest(limits=limits):
                record = {k: v for k, v in CHAT.items() if k != "limits"}
                record["inputs"] = ["text", "audio"]
                if limits is not None:
                    record["limits"] = limits
                result = helm(record)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("limits.audioMB", result.stderr)

    def test_no_clip_size_without_audio_input(self):
        env = server(render(CHAT))["env"]
        self.assertNotIn("VLLM_MAX_AUDIO_CLIP_FILESIZE_MB", [v["name"] for v in env])

    def test_speculative_decoding_follows_the_record(self):
        self.assertNotIn("--speculative-config", server(render(CHAT))["args"])
        args = server(render(CHAT, {"speculative": {"method": "mtp", "tokens": 3}}))["args"]
        self.assertEqual(options(args)["--speculative-config"], '{"method":"mtp","num_speculative_tokens":3}')

    def test_cache_offload_to_ram_is_rejected(self):
        result = helm(CHAT, {"cache": {"format": "auto", "offload": True}})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cache.offload", result.stderr)

    def test_reasoning_parser_and_scheduling_policy_follow_the_record(self):
        found = options(server(render(CHAT))["args"])
        self.assertNotIn("--reasoning-parser", found)
        self.assertNotIn("--scheduling-policy", found)
        record = {**CHAT, "reasoningParser": "qwen4", "schedulingPolicy": "priority"}
        found = options(server(render(record))["args"])
        self.assertEqual(found["--reasoning-parser"], "qwen4")
        self.assertEqual(found["--scheduling-policy"], "priority")

    def test_extra_arguments_are_appended(self):
        args = server(render(CHAT, {"extraArgs": ["--runner", "pooling"]}))["args"]
        self.assertEqual(args[-2:], ["--runner", "pooling"])

    def test_extra_arguments_cannot_override_managed_flags(self):
        for flag in (
            "--gpu-memory-utilization=0.99",
            "--gpu_memory_utilization",
            "--max-model",
            "--enable-log-requests",
            "--config",
            "-tp",
            "-sc",
            "--kv-cache-dtype=nvfp4",
            "--kv-offloading-size",
            "--cpu-offload-gb",
            "--kv-transfer-config",
            "--generation-config",
            "--override-generation-config.max_new_tokens",
            "--limit-mm-per-prompt.image",
            "--media-io-kwargs",
            "--spec-method",
            "--reasoning-parser=qwen3",
            "--reasoning-config",
            "--scheduling-policy",
            "--shutdown-timeout=0",
        ):
            with self.subTest(flag=flag):
                result = helm(CHAT, {"extraArgs": [flag]})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("extraArgs", result.stderr)

    def test_missing_catalog_fields_fail_the_render(self):
        for field in ("name", "engine", "replicas", "context", "gpu"):
            with self.subTest(field=field):
                record = {k: v for k, v in CHAT.items() if k != field}
                result = helm(record)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(field, result.stderr)

    def test_unknown_engine_fails_the_render(self):
        result = helm(CHAT, {"engine": "ollama"})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("engine", result.stderr)


class OtherEnginesTest(unittest.TestCase):
    def test_llamacpp_context_is_given_to_every_slot(self):
        args = server(render(EMBED, {"llamacpp": {"parallel": 4}}))["args"]
        found = options(args)
        self.assertEqual(found["--model"], "/models/model.gguf")
        self.assertEqual(found["--alias"], "example-embed")
        self.assertEqual(found["--parallel"], "4")
        self.assertEqual(found["--ctx-size"], "32000")
        self.assertEqual(found["--port"], "8000")
        self.assertIn("--offline", found)

    def test_llamacpp_host_memory_and_threads_are_bounded(self):
        found = options(server(render(EMBED))["args"])
        self.assertEqual(found["--cache-ram"], "0")
        self.assertEqual(found["--ctx-checkpoints"], "4")
        self.assertEqual(found["--threads"], "4")
        for flag in ("--cache-ram", "-cram", "--ctx-checkpoints", "-ctxcp", "--swa-checkpoints", "--threads", "-t"):
            with self.subTest(flag=flag):
                result = helm(EMBED, {"extraArgs": [flag, "8"]})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("extraArgs", result.stderr)

    def test_llamacpp_can_use_weights_baked_into_the_image(self):
        objects = render(
            EMBED,
            {"weights": {"claimName": ""}, "llamacpp": {"modelPath": "/models/chat.gguf"}},
        )
        self.assertEqual(options(server(objects)["args"])["--model"], "/models/chat.gguf")
        self.assertNotIn("weights", [v["name"] for v in pod(objects)["volumes"]])

    def test_simulator_arguments(self):
        self.assertEqual(
            options(server(render(simulator()))["args"]),
            {
                "--model": "Example-Chat-1B",
                "--served-model-name": "example-chat",
                "--port": "8000",
                "--max-model-len": "256000",
            },
        )

    def test_vllm_only_fields_are_not_passed_to_other_servers(self):
        # the simulator v1.1.0 exits on both flags
        fields = {"reasoningParser": "qwen4", "schedulingPolicy": "priority"}
        for record in (simulator(), EMBED):
            with self.subTest(engine=record["engine"]):
                self.assertEqual(server(render(record, fields))["args"], server(render(record))["args"])

    def test_simulator_gets_the_pod_address(self):
        env = server(render(simulator()))["env"]
        self.assertIn({"name": "POD_IP", "valueFrom": {"fieldRef": {"fieldPath": "status.podIP"}}}, env)
        for record in (CHAT, EMBED):
            with self.subTest(engine=record["engine"]):
                self.assertNotIn("POD_IP", [v["name"] for v in server(render(record))["env"]])

    def test_simulator_kv_cache_is_opt_in(self):
        # типові 1024 блоки по 16 токенів відхиляють довший запит, тому прапорець задають через extraArgs
        self.assertNotIn("--enable-kvcache", server(render(simulator()))["args"])
        extra = ["--enable-kvcache", "--kv-cache-size", "16000"]
        args = server(render(simulator(), {"extraArgs": extra}))["args"]
        self.assertEqual(args[-3:], extra)

    def test_simulator_has_no_weights(self):
        names = [v["name"] for v in pod(render(simulator()))["volumes"]]
        self.assertNotIn("weights", names)


class WeightsCheckTest(unittest.TestCase):
    """Под стартує лише з позначкою перевірених ваг."""

    def check(self, marker):
        (init,) = pod(render(CHAT))["initContainers"]
        *command, directory, expected = init["command"]
        self.assertEqual(directory, f"/weights/example-chat/{CHAT['revision']}")
        with tempfile.TemporaryDirectory() as temporary:
            if marker is not None:
                (pathlib.Path(temporary) / ".verified").write_text(marker)
            return subprocess.run([*command, temporary, expected], capture_output=True).returncode

    def test_marker_of_the_catalog_sum_passes(self):
        self.assertEqual(self.check(CHAT["sha256"] + "\n"), 0)

    def test_missing_or_foreign_marker_blocks_the_pod(self):
        for marker in (None, "", "0" * 64 + "\n", CHAT["sha256"][:-1]):
            with self.subTest(marker=marker):
                self.assertNotEqual(self.check(marker), 0)

    def test_check_is_read_only_and_restricted(self):
        (init,) = pod(render(CHAT))["initContainers"]
        self.assertEqual(
            init["volumeMounts"], [{"name": "weights", "mountPath": "/weights", "readOnly": True}]
        )
        self.assertRegex(init["image"], r"@sha256:[0-9a-f]{64}$")
        self.assertIs(init["securityContext"]["readOnlyRootFilesystem"], True)
        self.assertIs(init["securityContext"]["allowPrivilegeEscalation"], False)
        self.assertEqual(init["securityContext"]["capabilities"], {"drop": ["ALL"]})
        self.assertIn("limits", init["resources"])

    def test_no_check_without_a_weights_volume(self):
        baked = render(EMBED, {"weights": {"claimName": ""}})
        for objects in (baked, render(simulator())):
            self.assertNotIn("initContainers", pod(objects))


class WorkloadTest(unittest.TestCase):
    def records(self):
        return {"vllm": CHAT, "llamacpp": EMBED, "simulator": simulator()}

    def test_images_are_pinned_by_digest(self):
        for engine, record in self.records().items():
            with self.subTest(engine=engine):
                self.assertRegex(
                    server(render(record))["image"],
                    r"^(docker\.io|ghcr\.io)/[a-z0-9./-]+:[A-Za-z0-9._-]+@sha256:[0-9a-f]{64}$",
                )

    def test_pod_is_unprivileged_and_bounded(self):
        for engine, record in self.records().items():
            with self.subTest(engine=engine):
                objects = render(record)
                spec, container = pod(objects), server(objects)
                security = container["securityContext"]
                self.assertIs(spec["securityContext"]["runAsNonRoot"], True)
                self.assertGreater(spec["securityContext"]["runAsUser"], 0)
                self.assertEqual(spec["securityContext"]["seccompProfile"], {"type": "RuntimeDefault"})
                self.assertIs(spec["automountServiceAccountToken"], False)
                self.assertIs(spec["enableServiceLinks"], False)
                self.assertIs(security["allowPrivilegeEscalation"], False)
                self.assertIs(security["readOnlyRootFilesystem"], True)
                self.assertEqual(security["capabilities"], {"drop": ["ALL"]})
                for kind in ("requests", "limits"):
                    self.assertLessEqual({"cpu", "memory"}, set(container["resources"][kind]))
                for probe in ("readinessProbe", "livenessProbe"):
                    self.assertEqual(container[probe]["httpGet"]["port"], "http")
                # the vllm startup probe is the warm-up script (006 T009)
                self.assertIn("exec" if engine == "vllm" else "httpGet", container["startupProbe"])

    def test_gpu_is_requested_only_when_the_record_has_it(self):
        self.assertEqual(server(render(CHAT))["resources"]["limits"]["nvidia.com/gpu"], 1)
        self.assertNotIn("nvidia.com/gpu", server(render(EMBED))["resources"]["limits"])

    def test_two_replicas_of_a_gpu_model_never_share_a_card(self):
        # 005 T017: pools below DeepSeek have one card per node, so one replica per node is one per card
        rule = pod(render(CHAT))["affinity"]["podAntiAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]
        labels = render(CHAT)["Deployment"]["spec"]["selector"]["matchLabels"]
        self.assertEqual(rule, [{"topologyKey": "kubernetes.io/hostname", "labelSelector": {"matchLabels": labels}}])
        # no GPU request, no card to protect
        self.assertNotIn("affinity", pod(render(EMBED)))

    def test_a_stopping_replica_finishes_its_answers(self):
        # 005 T026, 006 FR-004: up to 15 minutes of draining
        self.assertEqual(options(server(render(CHAT))["args"])["--shutdown-timeout"], "900")
        for engine, record in self.records().items():
            with self.subTest(engine=engine):
                objects = render(record)
                delay = server(objects)["lifecycle"]["preStop"]["sleep"]["seconds"]
                self.assertGreater(delay, 0)
                self.assertGreater(pod(objects)["terminationGracePeriodSeconds"], 900 + delay)

    def test_weights_are_read_only_and_tied_to_the_revision(self):
        objects = render(CHAT)
        (mount,) = [m for m in server(objects)["volumeMounts"] if m["name"] == "weights"]
        self.assertEqual(mount["mountPath"], "/models")
        self.assertEqual(mount["subPath"], f"example-chat/{CHAT['revision']}")
        self.assertIs(mount["readOnly"], True)

    def test_replicas_follow_the_minimum_including_zero(self):
        self.assertEqual(render(CHAT)["Deployment"]["spec"]["replicas"], 1)
        objects = render(CHAT, {"replicas": {"min": 0, "max": 4}})
        self.assertEqual(objects["Deployment"]["spec"]["replicas"], 0)

    def test_canary_hold_keeps_the_previous_replica(self):
        # 008 T015: the previous release must not scale to zero before canary ends
        for minimum, expected in ((0, 1), (1, 1), (3, 3)):
            with self.subTest(minimum=minimum):
                record = {**CHAT, "replicas": {"min": minimum, "max": 4}}
                held = render(record, {"canaryHold": True})["Deployment"]["spec"]["replicas"]
                self.assertEqual(held, expected)

    def test_canary_hold_changes_nothing_but_the_replica_count(self):
        record = {**CHAT, "replicas": {"min": 0, "max": 4}}
        plain, held = render(record), render(record, {"canaryHold": True})
        self.assertEqual(plain["Deployment"]["spec"].pop("replicas"), 0)
        self.assertEqual(held["Deployment"]["spec"].pop("replicas"), 1)
        self.assertEqual(plain, held)

    def test_service_targets_the_model_pods(self):
        objects = render(CHAT)
        self.assertEqual(objects["Service"]["metadata"]["name"], "example-chat")
        labels = objects["Deployment"]["spec"]["template"]["metadata"]["labels"]
        self.assertLessEqual(objects["Service"]["spec"]["selector"].items(), labels.items())

    def test_vllm_service_is_headless_for_replica_affinity(self):
        self.assertEqual(render(CHAT)["Service"]["spec"]["clusterIP"], "None")
        # clusterIP is immutable, so the Services already running in local stay as they are
        for record in (EMBED, simulator()):
            with self.subTest(engine=record["engine"]):
                self.assertNotIn("clusterIP", render(record)["Service"]["spec"])

    def test_each_kind_has_its_own_template(self):
        output = helm(CHAT).stdout
        sources = dict(
            (kind, source)
            for source, kind in re.findall(r"# Source: model-server/templates/(\S+)\n(?:.*\n)*?kind: (\w+)", output)
        )
        self.assertEqual(
            sources,
            {"Deployment": "deployment.yaml", "Service": "service.yaml", "NetworkPolicy": "network-policy.yaml"},
        )

    def test_network_is_closed_until_allowed(self):
        spec = render(CHAT)["NetworkPolicy"]["spec"]
        self.assertEqual(spec["policyTypes"], ["Ingress", "Egress"])
        self.assertEqual(spec["ingress"], [])
        self.assertEqual(spec["egress"], [])
        peer = {"podSelector": {"matchLabels": {"app": "example-gateway"}}}
        spec = render(CHAT, {"network": {"ingressFrom": [peer]}})["NetworkPolicy"]["spec"]
        self.assertEqual(spec["ingress"], [{"from": [peer], "ports": [{"port": 8000, "protocol": "TCP"}]}])


class ProdRenderTest(unittest.TestCase):
    def test_server_flags_the_gateway_relies_on(self):
        parsers = {"deepseek": "deepseek_v41", "qwen-shared": "qwen4", "qwen-closed": "qwen4"}
        for name, parser in parsers.items():
            with self.subTest(record=name):
                record = yaml.safe_load((CATALOG / "prod" / f"{name}.yaml").read_text(encoding="utf-8"))
                objects = render(record)
                found = options(server(objects)["args"])
                self.assertEqual(found.get("--reasoning-parser"), parser)
                self.assertEqual(found.get("--scheduling-policy"), "priority")
                self.assertEqual(objects["Service"]["spec"]["clusterIP"], "None")

    def test_weights_chart_accepts_every_vllm_record_with_its_list(self):
        for path in sorted(CATALOG.glob("prod/*.yaml")):
            record = yaml.safe_load(path.read_text(encoding="utf-8"))
            listing = CATALOG.parent / "weights" / "sums" / f"{record['sourceRepo'].split('/')[1]}.sha256"
            with self.subTest(record=path.stem):
                result = subprocess.run(
                    ["helm", "template", "release", str(CATALOG.parent / "weights"), "--values", str(path),
                     "--set-file", f"sums={listing}"],
                    capture_output=True, encoding="utf-8", check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_deepseek_memory_share_uses_the_h200_card(self):
        args = server(render(yaml.safe_load((CATALOG / "prod" / "deepseek.yaml").read_text(encoding="utf-8"))))["args"]
        self.assertEqual(options(args)["--gpu-memory-utilization"], "0.63")
        self.assertEqual(options(args)["--tensor-parallel-size"], "8")


def autoscaled(*records):
    """Render with autoscaling on; returns a list because there are two Services."""
    result = helm(*records, {"autoscaling": {"enabled": True}})
    if result.returncode:
        raise AssertionError(result.stderr)
    return [d for d in yaml.safe_load_all(result.stdout) if d]


def of_kind(objects, kind):
    return [d for d in objects if d["kind"] == kind]


def local_record(name):
    return yaml.safe_load((CATALOG / "local" / f"{name}.yaml").read_text(encoding="utf-8"))


class QueueAutoscalingTest(unittest.TestCase):
    def test_disabled_by_default(self):
        self.assertNotIn("ScaledObject", render(local_record("local-simulator")))

    def scaled(self, *records):
        (scaled,) = of_kind(autoscaled(*records), "ScaledObject")
        return scaled

    def queries(self, spec):
        """Maps the vllm metric of each prometheus trigger to the trigger."""
        return {
            re.search(r"vllm:(\w+)", t["metadata"]["query"])[1]: t
            for t in spec["triggers"] if t["type"] == "prometheus"
        }

    def test_simulator_scales_from_one_to_three_on_load(self):
        scaled = self.scaled(local_record("local-simulator"))
        spec = scaled["spec"]
        self.assertEqual(scaled["apiVersion"], "keda.sh/v1alpha1")
        self.assertEqual(spec["scaleTargetRef"], {"name": "local-simulator"})
        self.assertEqual((spec["minReplicaCount"], spec["maxReplicaCount"]), (1, 3))
        found = self.queries(spec)
        self.assertEqual(set(found), {"num_requests_waiting", "num_requests_running", "kv_cache_usage_perc"})
        self.assertEqual(len(spec["triggers"]), 3)
        for metric, trigger in found.items():
            with self.subTest(metric):
                self.assertEqual(trigger["metricType"], "AverageValue")
                self.assertEqual(trigger["metadata"]["serverAddress"], "http://prometheus.monitoring.svc:9090")
                self.assertEqual(
                    trigger["metadata"]["query"],
                    f'sum(vllm:{metric}{{namespace="models",model_name="local-simulator"}})',
                )
        self.assertEqual(found["num_requests_waiting"]["metadata"]["threshold"], "2")
        self.assertEqual(found["kv_cache_usage_perc"]["metadata"]["threshold"], "0.7")
        # cached blocks alone must not keep a model awake
        self.assertEqual(found["kv_cache_usage_perc"]["metadata"]["activationThreshold"], "3")

    def test_a_replica_is_added_at_seventy_percent_of_the_slots(self):
        record = local_record("local-simulator")
        cases = (
            ({}, "44.8"),
            ({"autoscaling": {"slotsPerReplica": 10}}, "7"),
            ({"extraArgs": ["--max-num-seqs", "2"]}, "1.4"),
            ({"extraArgs": ["--max-num-seqs=20"]}, "14"),
        )
        for override, expected in cases:
            with self.subTest(override=override):
                trigger = self.queries(self.scaled(record, override)["spec"])["num_requests_running"]
                self.assertEqual(trigger["metadata"]["threshold"], expected)

    def test_the_server_has_the_slots_the_rule_counts(self):
        for record in (local_record("local-simulator"), CHAT):
            with self.subTest(engine=record["engine"]):
                (deployment,) = of_kind(autoscaled(record), "Deployment")
                args = server({"Deployment": deployment})["args"]
                self.assertEqual(args.count("--max-num-seqs"), 1)
                self.assertEqual(args[args.index("--max-num-seqs") + 1], "64")
        (deployment,) = of_kind(
            autoscaled(local_record("local-simulator"), {"extraArgs": ["--max-num-seqs", "2"]}), "Deployment"
        )
        args = server({"Deployment": deployment})["args"]
        self.assertEqual((args.count("--max-num-seqs"), args[-2:]), (1, ["--max-num-seqs", "2"]))
        self.assertNotIn("--max-num-seqs", server(render(CHAT))["args"])

    def test_without_prometheus_the_replica_count_is_kept(self):
        spec = self.scaled(local_record("local-simulator"))["spec"]
        self.assertNotIn("fallback", spec)
        for trigger in spec["triggers"]:
            self.assertEqual(trigger["metadata"]["ignoreNullValues"], "false")
            self.assertNotIn("vector(", trigger["metadata"]["query"])

    def test_canary_hold_keeps_one_replica_with_load_rules(self):
        record = {**CHAT, "pool": "closed", "replicas": {"min": 0, "max": 4}}
        schedule = yaml.safe_load((CATALOG.parent / "schedule.yaml").read_text(encoding="utf-8"))
        for hold, expected in ((False, 0), (True, 1)):
            with self.subTest(hold=hold):
                spec = self.scaled(record, schedule, {"canaryHold": hold})["spec"]
                self.assertEqual(spec["minReplicaCount"], expected)

    def test_headless_service_exposes_every_replica(self):
        objects = autoscaled(local_record("local-simulator"))
        services = {d["metadata"]["name"]: d for d in of_kind(objects, "Service")}
        self.assertEqual(set(services), {"local-simulator", "local-simulator-metrics"})
        headless = services["local-simulator-metrics"]["spec"]
        self.assertEqual(headless["clusterIP"], "None")
        self.assertEqual(headless["selector"], services["local-simulator"]["spec"]["selector"])

    def test_prometheus_is_allowed_in_addition_to_the_listed_peers(self):
        prometheus = {
            "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "monitoring"}},
            "podSelector": {"matchLabels": {"app.kubernetes.io/name": "prometheus"}},
        }
        gateway = {"podSelector": {"matchLabels": {"app": "example-gateway"}}}
        for peers in ([], [gateway]):
            with self.subTest(peers=peers):
                objects = autoscaled(local_record("local-simulator"), {"network": {"ingressFrom": peers}})
                (policy,) = of_kind(objects, "NetworkPolicy")
                (rule,) = policy["spec"]["ingress"]
                self.assertEqual(rule["from"], [*peers, prometheus])
                self.assertEqual(policy["spec"]["egress"], [])

    def test_unsupported_settings_fail_the_render(self):
        simulator_record = local_record("local-simulator")
        cases = {
            "llamacpp": (EMBED, {}),
            "replicas.min": (simulator_record, {"replicas": {"min": 0, "max": 3}}),
        }
        for message, (record, override) in cases.items():
            with self.subTest(message=message):
                result = helm(record, override, {"autoscaling": {"enabled": True}})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"autoscaling: {message}", result.stderr)


class CatalogRenderTest(unittest.TestCase):
    def test_every_catalog_record_renders(self):
        paths = sorted(CATALOG.glob("local/*.yaml")) + sorted(CATALOG.glob("prod/*.yaml"))
        print(f"записів каталогу: {len(paths)}")
        for path in paths:
            with self.subTest(record=str(path.relative_to(CATALOG))):
                record = yaml.safe_load(path.read_text(encoding="utf-8"))
                container = server(render(record))
                if record["engine"] == "vllm":
                    flags = set(options(container["args"]))
                    self.assertTrue(all(re.match(r"--[a-z]", f) for f in flags))
                    self.assertLessEqual(flags, VLLM_FLAGS)

TALOS = CATALOG.parents[1] / "talos" / "prod"


def prod_record(name):
    return yaml.safe_load((CATALOG / "prod" / f"{name}.yaml").read_text(encoding="utf-8"))


def prod_release(name):
    """Renders a prod record with the values its Application adds."""
    application = CATALOG.parents[1] / "clusters" / "prod" / "apps" / f"{name}.yaml"
    source = yaml.safe_load(application.read_text(encoding="utf-8"))["spec"]["source"]["helm"]
    files = [yaml.safe_load((CHART / path).read_text(encoding="utf-8")) for path in source["valueFiles"]]
    return render(*files, source["valuesObject"])


class RemoteCodeTest(unittest.TestCase):
    """005 T050: code from the weights repository runs only in the reviewed model servers."""

    FLAG = "--trust-remote-code"

    def assert_refused(self, result, reason):
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(reason, result.stderr)

    def test_only_the_reviewed_records_render_the_flag(self):
        flagged = set()
        for profile in ("local", "prod"):
            for path in sorted((CATALOG / profile).glob("*.yaml")):
                record = yaml.safe_load(path.read_text(encoding="utf-8"))
                if self.FLAG in server(render(record))["args"]:
                    flagged.add(record["name"])
        self.assertEqual(flagged, set(REVIEWED_REMOTE_CODE))

    def test_the_flag_needs_the_field(self):
        for value in ({}, {"trustRemoteCode": False}):
            record = {k: v for k, v in prod_record("qwen-shared").items() if k != "trustRemoteCode"}
            self.assertNotIn(self.FLAG, server(render({**record, **value}))["args"])

    def test_another_record_or_engine_is_refused(self):
        records = [CHAT, prod_record("deepseek")]
        records += [{**prod_record("qwen-shared"), "engine": engine} for engine in ("llamacpp", "simulator")]
        for record in records:
            with self.subTest(name=record["name"], engine=record["engine"]):
                self.assert_refused(helm({**record, "trustRemoteCode": True}), "trustRemoteCode")

    def test_a_value_that_is_not_boolean_is_refused(self):
        for value in ("true", "false", 1):
            with self.subTest(value=value):
                self.assert_refused(helm({**prod_record("qwen-shared"), "trustRemoteCode": value}), "trustRemoteCode")

    def test_extra_arguments_cannot_set_the_flag(self):
        flags = (self.FLAG, "--trust_remote_code", f"{self.FLAG}=true", "--trust-remote", "--trust_remote", "--trust")
        for record in (CHAT, prod_record("qwen-shared")):
            for flag in flags:
                with self.subTest(name=record["name"], flag=flag):
                    self.assert_refused(helm(record, {"extraArgs": [flag]}), f"{self.FLAG} ")

    def test_releases_run_the_reviewed_files_without_egress(self):
        for name, (_, revision, sha256) in REVIEWED_REMOTE_CODE.items():
            with self.subTest(name=name):
                objects = prod_release(name)
                self.assertIn(self.FLAG, server(objects)["args"])
                mounts = {m["name"]: m for m in server(objects)["volumeMounts"]}
                self.assertEqual(mounts["weights"]["subPath"], f"{name}/{revision}")
                self.assertTrue(mounts["weights"]["readOnly"])
                (check,) = pod(objects)["initContainers"]
                self.assertEqual(check["command"][-1], sha256)
                policy = objects["NetworkPolicy"]["spec"]
                self.assertIn("Egress", policy["policyTypes"])
                self.assertEqual(policy["egress"], [])

    def test_the_weight_job_egress_does_not_select_model_servers(self):
        record = CATALOG / "prod" / "qwen-shared.yaml"
        listing = f"{'a' * 64}  model.safetensors\n"
        with tempfile.TemporaryDirectory() as directory:
            sums = pathlib.Path(directory) / "SHA256SUMS"
            sums.write_text(listing, encoding="utf-8")
            result = subprocess.run(
                ["helm", "template", "weights", str(CATALOG.parent / "weights"), "--values", str(record),
                 "--set", f"sha256={hashlib.sha256(listing.encode()).hexdigest()}", "--set-file", f"sums={sums}"],
                capture_output=True, encoding="utf-8", check=True)
        policies = [d for d in yaml.safe_load_all(result.stdout) if d and d["kind"] == "CiliumNetworkPolicy"]
        self.assertTrue(policies)
        for policy in policies:
            labels = policy["spec"]["endpointSelector"]["matchLabels"]
            self.assertEqual(labels["app.kubernetes.io/name"], "model-weights")


class PlacementTest(unittest.TestCase):
    """A GPU server runs only on nodes of its pool and tolerates their GPU taint."""

    @classmethod
    def setUpClass(cls):
        script = (TALOS / "generate.sh").read_text(encoding="utf-8")
        (cls.label,) = re.findall(r"^  (\S+/pool): \$name$", script, re.MULTILINE)
        documents = yaml.safe_load_all((TALOS / "gpu-worker.yaml").read_text(encoding="utf-8"))
        (cls.taint,) = [
            t for d in documents if d["kind"] == "KubeletConfig" for t in d["config"]["registerWithTaints"]
        ]

    def toleration(self):
        return {"key": self.taint["key"], "operator": "Exists", "effect": self.taint["effect"]}

    def test_prod_models_select_their_pool(self):
        for path in sorted((CATALOG / "prod").glob("*.yaml")):
            with self.subTest(path.stem):
                record = yaml.safe_load(path.read_text(encoding="utf-8"))
                spec = pod(render(record))
                self.assertEqual(spec["nodeSelector"], {self.label: record["pool"]})
                self.assertEqual(spec["tolerations"], [self.toleration()])

    def test_extra_placement_is_kept_and_cannot_move_the_pool(self):
        own = {"key": "example", "operator": "Exists"}
        spec = pod(render(CHAT, {"nodeSelector": {"zone": "a", self.label: "other"}, "tolerations": [own]}))
        self.assertEqual(spec["nodeSelector"], {"zone": "a", self.label: CHAT["pool"]})
        self.assertEqual(spec["tolerations"], [own, self.toleration()])

    def test_models_without_a_gpu_are_not_pinned(self):
        for path in sorted((CATALOG / "local").glob("*.yaml")):
            with self.subTest(path.stem):
                record = yaml.safe_load(path.read_text(encoding="utf-8"))
                self.assertNotIn("gpu", record)
                spec = pod(render(record))
                self.assertNotIn("nodeSelector", spec)
                self.assertNotIn("tolerations", spec)


if __name__ == "__main__":
    unittest.main()
