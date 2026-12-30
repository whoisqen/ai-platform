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
| `checks` | Pre-commit hooks, secret scan of the history, repository structure, `make checks-test`, and chart checks for changed services |
| `manifests` | Chart renders for every profile, manifest schemas, the public image policy, secrets in forks |
| `infra` | OpenTofu format, validation and mocked tests, infrastructure policies |
| `models` | Model catalog and serving chart |
| `images-changed` | Build of the images whose sources changed |
| `nightly` | Scheduled run that brings up a real `local` cluster, outside pull requests |

The branch ruleset that makes these checks mandatory is described in [infra/modules/github](../infra/modules/github/README.md). The module is not applied yet.

## Images

`image.yml` builds each own image for amd64 and arm64, scans it with Trivy and writes an SBOM. Only a run on `main` publishes to GHCR, signs the image with Cosign and attaches the SBOM. Public images are pinned by digest and must come from an allowed registry. Renovate proposes version updates as pull requests.

The admission policies are in `policies/images/`. CI tests them, but no application installs them into the `local` cluster yet; only the Kyverno controller is deployed.

## Clusters

In `local`, `make local` installs Argo CD, pushes the current commit to a Git storage next to the cluster and applies `clusters/local/root.yaml`. The `root` application creates the others in the order of [sync waves](../platform/delivery/argocd/waves.md). Argo CD prunes removed resources and reverts manual changes. Commands are in the [Argo CD README](../platform/delivery/argocd/README.md), rollback in the [runbook](runbooks/rollback.md).

Only the `local` profile has Argo CD applications. The `ci` and `prod` application sets and a temporary cluster for pull requests are not there yet.

## Cloud infrastructure

`infra-apply` is started by hand from `main`: it stores an encrypted plan and applies it after a person approves it. `infra-drift` compares the state with the code daily once enabled. Neither has run against a real cloud; see [infra-apply.md](runbooks/infra-apply.md).

## Measurements

`make dora-report` derives delivery metrics from GitHub pull requests. Direct pushes and fixes without a revert are not visible to it. Rollback time has not been measured.
