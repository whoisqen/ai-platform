# Protection of the main branch

A GitHub ruleset for the `main` branch of the repository (002 T018, SC-006): changes only through a pull request, required checks on an up-to-date branch, deletion and force push forbidden, no exceptions.

The root [`infra/envs/prod/github/`](../../envs/prod/github/) calls the module; GitHub enforces the ruleset once that root is applied. The repository owner and the token are set by the provider in the environment (`GITHUB_OWNER`, `GITHUB_TOKEN`); the token needs the repository administration permission.

## Required checks

`checks`, `infra`, `manifests`, `models`, `secrets`: the jobs that run on every pull request. `tofu test` compares these names with `.github/workflows/`. A new workflow of this kind adds its job name to `required_checks`.

Image builds (`images-changed.yml`) are not required: their names depend on the changed image, so a failed build does not block the merge.

## Approvals

`required_approvals = 0`: there is one responsible person, and GitHub does not let authors approve their own pull request. Approval by a person remains a step of the process (principle IX); the ruleset does not require it. With a second maintainer the value must be raised.

## Check

```bash
make test-infra
```
