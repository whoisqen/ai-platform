# Delivery

How a change travels from a pull request to a cluster. The requirements are in [the stage 002 specification](../specs/002-gitops-delivery/spec.md).

```text
pull request -> GitHub Actions checks -> merge to main -> Git read by Argo CD -> cluster
                                              |
                                              +-> image build, scan, SBOM, signature -> GHCR
```

## Checks

Runners are hosted by GitHub; no runner lives inside a platform cluster. Pull requests from forks get no secrets.

| Workflow | What it checks |
| --- | --- |
| `checks` | Pre-commit hooks, secret scan of the history, repository structure, the `checks-test` targets that the changed paths select (all of them on `main` and for unmapped paths), and chart checks for changed services |
| `cluster-ci` | A temporary `ci` cluster with the changed components of a pull request or a push to `main`, delivered by commit id; not run yet |
| `manifests` | Chart renders for every profile, manifest schemas, the public image policy, secrets in forks |
| `infra` | OpenTofu format, validation and mocked tests, infrastructure policies |
| `models` | Model catalog and serving chart |
| `images-changed` | Build of the images whose sources changed |
| `nightly` | Scheduled run of every `checks-test` target and of a real `local` cluster, outside pull requests |

`scripts/ci/test_targets.toml` gives every `checks-test` target a shard and the paths it reads. CI runs the targets under `strace` and fails on a read outside those paths, so a new target or a new input needs an entry there.

The branch ruleset that makes these checks mandatory is described in [infra/modules/github](../infra/modules/github/README.md). The module is not applied yet.

## Images

`image.yml` builds each own image for amd64 and arm64, scans it with Trivy and writes an SBOM. Only a run on `main` publishes to GHCR, signs the image with Cosign and attaches the SBOM. Public images are pinned by digest and must come from an allowed registry. Renovate proposes version updates as pull requests.

The admission policies are in `policies/images/`. CI tests them, but no application installs them into the `local` or `prod` cluster yet; only the Kyverno controller is deployed. In `ci`, `scripts/ci/deploy.sh` applies them together with `clusters/ci/image-policies.yaml`.

A pull request image is built by `scripts/ci/image.sh` into a registry next to the `ci` cluster and signed with a key of that run. `make dev` does the same in `local` with a key created once in `.local/cosign/`, then delivers the current branch to the running cluster. `prod` rejects both keys and both registries.

## Clusters

In `local`, `make local` installs Argo CD, pushes the current commit to a Git storage next to the cluster and applies `clusters/local/root.yaml`. The `root` application creates the others in the order of [sync waves](../platform/delivery/argocd/waves.md). Argo CD prunes removed resources and reverts manual changes. Commands are in the [Argo CD README](../platform/delivery/argocd/README.md), rollback in the [runbook](runbooks/rollback.md).

Every profile has its application set in `clusters/<profile>/`; see [the profiles](../clusters/README.md). Only `local` has run on a cluster. `ci` accepts `ingress` and `gateway` as `Progressing`, because it has no load balancer.

## Cloud infrastructure

`infra-apply` is started by hand from `main`: it stores an encrypted plan and applies it after a person approves it. `infra-drift` compares the state with the code daily once enabled. Neither has run against a real cloud; see [infra-apply.md](runbooks/infra-apply.md).

## Measurements

`make dora-report` derives delivery metrics from GitHub pull requests. Direct pushes and fixes without a revert are not visible to it. `AIP_LIVE=1 tests/gitops/rollback_test.sh` measures the rollback time on the local cluster; it has not been run there yet.
