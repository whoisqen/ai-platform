#!/usr/bin/env python3
"""Checks the Argo CD application set of every profile without a cluster."""

import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
CLUSTERS = ROOT / "clusters"
PROFILES = ("local", "local-lite", "ci", "prod")
# Argo CD reads the Git storage next to the cluster everywhere except prod.
GIT_STORAGE = "git://10.5.0.231/ai-platform.git"
GITHUB = "https://github.com/whoisqen/ai-platform.git"
# The vector index of spec 007 runs only in local so far.
KNOWLEDGE_APPS = {"qdrant"}
# Sign-in, chat and document search of the local demo; indexer, mcp and librechat need the index.
SEARCH_APPS = {"indexer", "mcp", "librechat"}
CHAT_APPS = SEARCH_APPS | {"keycloak"}
LOCAL_ADDRESS = re.compile(r"\b10\.5\.0\.\d+")
# Releases of serving/chart: the application and its catalog record have one name.
MODEL_CHART = "serving/chart"
PROD_SERVICES = {
    "prometheus", "keda", "ingress", "agent-router", "gateway", "kyverno", "postgres", "external-secrets",
    "openbao", "loki", "grafana", "alertmanager", "datadog", "gpu-operator", "storage", "keycloak", "gateway-admission",
    "cluster-autoscaler",
}


def load(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def apps(profile):
    return {path.stem: load(path) for path in sorted((CLUSTERS / profile / "apps").glob("*.yaml"))}


def helm(app):
    return app["spec"]["source"].get("helm", {})


def wave(app):
    return app["metadata"].get("annotations", {}).get("argocd.argoproj.io/sync-wave")


def canary_apps():
    """The canary release of spec 008: the candidate of canary.yaml and the application of its route, only in local."""
    return {load(ROOT / "apps" / "gateway" / "canary.yaml")["canary"]["candidate"], "model-canary"}


def catalog(profile):
    return {path.stem for path in (ROOT / "serving" / "catalog" / profile).glob("*.yaml")}


def render_own_templates(app):
    """Objects of the chart of an application without its dependencies, so the render is offline."""
    with tempfile.TemporaryDirectory() as work:
        chart = pathlib.Path(work) / "chart"
        shutil.copytree(ROOT / app["spec"]["source"]["path"], chart, ignore=shutil.ignore_patterns("charts", "Chart.lock"))
        metadata = load(chart / "Chart.yaml")
        metadata.pop("dependencies", None)
        (chart / "Chart.yaml").write_text(yaml.safe_dump(metadata), encoding="utf-8")
        command = ["helm", "template", app["metadata"]["name"], str(chart),
                   "--namespace", app["spec"]["destination"]["namespace"]]
        for values in helm(app).get("valueFiles", []):
            command += ["-f", str(chart / values)]
        out = subprocess.run(command, capture_output=True, encoding="utf-8", check=True).stdout
    return [doc for doc in yaml.safe_load_all(out) if doc]


class ProfileTest(unittest.TestCase):
    def test_every_profile_has_a_root_that_creates_its_applications(self):
        for profile in PROFILES:
            with self.subTest(profile):
                path = CLUSTERS / profile / "root.yaml"
                self.assertTrue(path.is_file(), f"{path} is missing")
                spec = load(path)["spec"]
                self.assertEqual(spec["source"]["path"], f"clusters/{profile}/apps")
                self.assertEqual(spec["syncPolicy"]["automated"], {"prune": True, "selfHeal": True})
                self.assertGreater(spec["syncPolicy"]["retry"]["limit"], 5)
                self.assertTrue(apps(profile), "no applications")

    def test_applications_point_at_existing_charts_and_values(self):
        for profile in PROFILES:
            url = GITHUB if profile == "prod" else GIT_STORAGE
            items = dict(apps(profile))
            if (CLUSTERS / profile / "root.yaml").is_file():
                items["root"] = load(CLUSTERS / profile / "root.yaml")
            for name, app in items.items():
                with self.subTest(f"{profile}/{name}"):
                    spec = app["spec"]
                    self.assertEqual(app["kind"], "Application")
                    self.assertEqual(app["metadata"]["name"], name)
                    self.assertEqual(spec["source"]["repoURL"], url)
                    self.assertEqual(spec["source"]["targetRevision"], "main")
                    self.assertEqual(spec["syncPolicy"]["automated"], {"prune": True, "selfHeal": True})
                    if name == "root":
                        continue
                    chart = ROOT / spec["source"]["path"]
                    if spec["source"]["path"].startswith("policies/"):
                        self.assertTrue(list(chart.glob("*.yaml")), f"no rules in {chart}")
                        continue
                    self.assertTrue((chart / "Chart.yaml").is_file(), f"no chart in {chart}")
                    for values in helm(app).get("valueFiles", []):
                        self.assertTrue((chart / values).is_file(), f"no values file {values}")

    def test_application_sets_follow_the_profile_table(self):
        canary = canary_apps()
        self.assertLessEqual(canary, set(apps("local")))
        self.assertLessEqual(KNOWLEDGE_APPS, set(apps("local")))
        self.assertLessEqual(CHAT_APPS, set(apps("local")))
        local = set(apps("local")) - canary - KNOWLEDGE_APPS - CHAT_APPS
        self.assertEqual(set(apps("local-lite")), local - {"local-simulator"})
        self.assertEqual(set(apps("ci")), local - {"local-chat"})
        self.assertEqual(set(apps("prod")), PROD_SERVICES | catalog("prod"))

    def test_local_runs_one_qdrant_after_the_platform_path(self):
        app = apps("local")["qdrant"]
        self.assertEqual(app["spec"]["source"]["path"], "platform/data/qdrant")
        self.assertEqual(app["spec"]["destination"]["namespace"], "qdrant")
        self.assertIn("CreateNamespace=true", app["spec"]["syncPolicy"]["syncOptions"])
        # The root waits for each wave, so a failing index must not hold back any other application.
        others = [int(wave(a)) for name, a in apps("local").items() if name not in SEARCH_APPS | {"qdrant"}]
        self.assertGreater(int(wave(app)), max(others))
        for name in SEARCH_APPS:
            self.assertGreater(int(wave(apps("local")[name])), int(wave(app)), name)
        self.assertEqual(load(ROOT / "platform" / "data" / "qdrant" / "values.yaml")["qdrant"]["replicaCount"], 1)

    def test_the_gateway_routes_only_to_deployed_models(self):
        shared = load(ROOT / "apps" / "gateway" / "routes.yaml")
        defaults = load(ROOT / "apps" / "gateway" / "chart" / "values.yaml")["auth"]["enabled"]
        for profile in PROFILES:
            with self.subTest(profile):
                items = apps(profile)
                models = {n for n, a in items.items() if a["spec"]["source"]["path"] == MODEL_CHART}
                self.assertIn("gateway", items)
                # the candidate is routed by canary.yaml of the model-canary application
                if "model-canary" in items:
                    candidate = load(ROOT / "apps" / "gateway" / "canary.yaml")["canary"]["candidate"]
                    self.assertIn("../canary.yaml", helm(items["model-canary"])["valueFiles"])
                    self.assertIn(candidate, models)
                    models = models - {candidate}
                values = helm(items["gateway"])
                inline = values.get("valuesObject", {})
                chart = ROOT / items["gateway"]["spec"]["source"]["path"]
                auth = defaults
                for name in values.get("valueFiles", []):
                    auth = (load(chart / name) or {}).get("auth", {}).get("enabled", auth)
                # with the token check the chart routes by department backends and ignores routes
                if inline.get("auth", {}).get("enabled", auth):
                    self.assertIn("../routes.yaml", values.get("valueFiles", []))
                    self.assertNotIn("departments", inline)
                    self.assertEqual(set(shared["departments"]["backends"]), models)
                    continue
                routes = inline.get("routes")
                if routes is None:
                    self.assertIn("../routes.yaml", values.get("valueFiles", []))
                    routes = shared["routes"]
                self.assertEqual({r["model"] for r in routes}, models)

    def test_each_model_uses_its_own_catalog_record(self):
        for profile in PROFILES:
            for name, app in apps(profile).items():
                if app["spec"]["source"]["path"] != MODEL_CHART:
                    continue
                with self.subTest(f"{profile}/{name}"):
                    records = "prod" if profile == "prod" else "local"
                    self.assertIn(f"../catalog/{records}/{name}.yaml", helm(app)["valueFiles"])

    def test_prod_has_nothing_of_a_local_cluster(self):
        self.assertTrue(apps("prod"))
        for path in [CLUSTERS / "prod" / "root.yaml", *(CLUSTERS / "prod").glob("apps/*.yaml")]:
            with self.subTest(path.name):
                text = path.read_text(encoding="utf-8")
                self.assertIsNone(LOCAL_ADDRESS.search(text))
                self.assertNotIn("values-local", text)
                self.assertNotIn("values-ci", text)

    def test_ci_pulls_nothing_from_the_local_registry(self):
        for name, app in apps("ci").items():
            with self.subTest(name):
                self.assertNotIn("10.5.0.230", yaml.safe_dump(app))

    def test_kyverno_reaches_the_registry_only_where_the_policies_trust_it(self):
        with tempfile.TemporaryDirectory() as work:
            chart = pathlib.Path(work) / "kyverno"
            shutil.copytree(ROOT / "platform" / "security" / "kyverno", chart, ignore=shutil.ignore_patterns("charts", "Chart.lock"))
            # without the dependency the render is offline and holds only the own templates
            metadata = load(chart / "Chart.yaml")
            metadata.pop("dependencies")
            (chart / "Chart.yaml").write_text(yaml.safe_dump(metadata), encoding="utf-8")
            for profile in PROFILES:
                with self.subTest(profile):
                    command = ["helm", "template", "kyverno", str(chart)]
                    for values in helm(apps(profile)["kyverno"]).get("valueFiles", []):
                        command += ["-f", str(chart / values)]
                    out = subprocess.run(command, capture_output=True, encoding="utf-8", check=True).stdout
                    egress = [
                        (to["ipBlock"]["cidr"], port["port"])
                        for doc in yaml.safe_load_all(out) if doc
                        for rule in doc["spec"].get("egress", []) for to in rule.get("to", []) if "ipBlock" in to
                        for port in rule["ports"] if port["port"] == 5000
                    ]
                    trusted = (CLUSTERS / profile / "image-policies.yaml").is_file()
                    self.assertEqual(egress, [("10.5.0.230/32", 5000)] if trusted else [])

    def test_every_application_has_the_same_wave_in_every_profile(self):
        waves = {}
        for profile in PROFILES:
            for name, app in apps(profile).items():
                with self.subTest(f"{profile}/{name}"):
                    self.assertIsNotNone(wave(app))
                    self.assertEqual(waves.setdefault(name, wave(app)), wave(app))
        documented = (ROOT / "platform" / "delivery" / "argocd" / "waves.md").read_text(encoding="utf-8")
        for name in sorted(waves):
            with self.subTest(f"waves.md/{name}"):
                self.assertIn(f"`{name}`", documented)

    def test_prod_deploys_the_nebius_adapter_with_mutual_tls(self):
        app = apps("prod")["cluster-autoscaler"]
        self.assertEqual(app["spec"]["destination"]["namespace"], "cluster-autoscaler")
        # certificates need cert-manager, and models need the nodes that the autoscaler adds
        self.assertGreater(int(wave(app)), int(wave(apps("prod")["ingress"])))
        for name in catalog("prod"):
            self.assertLess(int(wave(app)), int(wave(apps("prod")[name])), name)
        objects = render_own_templates(app)
        # pool, machine and credential objects are created outside Git
        self.assertNotIn("Secret", {o["kind"] for o in objects})
        (deployment,) = [o for o in objects if o["kind"] == "Deployment"]
        (service,) = [o for o in objects if o["kind"] == "Service"]
        self.assertEqual(service["metadata"]["name"], "nebius-autoscaler")
        self.assertEqual([p["port"] for p in service["spec"]["ports"]], [8086])
        self.assertEqual(service["spec"]["selector"], {"app.kubernetes.io/name": "nebius-autoscaler"})
        pod = deployment["spec"]["template"]["spec"]
        self.assertEqual(deployment["spec"]["template"]["metadata"]["labels"], service["spec"]["selector"])
        # two adapters at once could order the same server twice
        self.assertEqual((deployment["spec"]["replicas"], deployment["spec"]["strategy"]), (1, {"type": "Recreate"}))
        self.assertFalse(pod["automountServiceAccountToken"])
        self.assertTrue(pod["securityContext"]["runAsNonRoot"])
        self.assertEqual(pod["securityContext"]["seccompProfile"], {"type": "RuntimeDefault"})
        (container,) = pod["containers"]
        self.assertRegex(container["image"], r"^ghcr\.io/whoisqen/ai-platform/nebius-autoscaler@sha256:[0-9a-f]{64}$")
        self.assertTrue(container["securityContext"]["readOnlyRootFilesystem"])
        self.assertFalse(container["securityContext"]["allowPrivilegeEscalation"])
        self.assertEqual(container["securityContext"]["capabilities"], {"drop": ["ALL"]})
        self.assertEqual(set(container["resources"]["limits"]), {"cpu", "memory"})
        flags = dict(arg.split("=", 1) for arg in container["args"])
        self.assertEqual(flags["--listen"], ":8086")
        sources = {v["name"]: v for v in pod["volumes"]}
        mounts = {m["mountPath"]: sources[m["name"]] for m in container["volumeMounts"]}
        self.assertTrue(all(m["readOnly"] for m in container["volumeMounts"]))
        for flag, secret in (("--tls-cert", "nebius-autoscaler-server-tls"), ("--tls-key", "nebius-autoscaler-server-tls"),
                             ("--tls-client-ca", "nebius-autoscaler-server-tls"),
                             ("--credentials-file", "nebius-autoscaler-credentials")):
            self.assertEqual(mounts[str(pathlib.PurePosixPath(flags[flag]).parent)]["secret"]["secretName"], secret, flag)
        config = mounts[str(pathlib.PurePosixPath(flags["--config"]).parent)]
        self.assertEqual(config["configMap"]["name"], "nebius-autoscaler-pools")
        self.assertEqual(mounts["/etc/machine-configs"]["secret"]["secretName"], "nebius-autoscaler-machine-configs")
        (cloud,) = [o for o in objects if o["kind"] == "ConfigMap" and o["metadata"]["name"] == "cluster-autoscaler-cloud-config"]
        # the default of 5 seconds is too short for the adapter's three attempts
        self.assertIn("grpc_timeout: 60s", cloud["data"]["cloud-config"])

    def test_make_local_applies_the_root_of_its_profile(self):
        text = (ROOT / "scripts" / "local" / "up.sh").read_text(encoding="utf-8")
        self.assertIn('kubectl apply -f "$repo/clusters/$profile/root.yaml"', text)


if __name__ == "__main__":
    unittest.main()
