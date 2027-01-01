# Applying and checking the `prod` state

`infra-apply` is run by hand from `main`, separately for `cluster` and `services` (`cluster` first). `infra-drift` compares both states with the code daily. None of this has been run on real GitHub and Nebius.

## Setup

A person does this once in the repository Settings. An environment must be created before the first run: GitHub creates a missing one by itself, without protection.

| Environment | Branches | Reviewers | Used by |
| --- | --- | --- | --- |
| `prod-plan` | `main` only | none | the `plan` job and `infra-drift` |
| `prod` | `main` only | required | the `apply` job |

Secrets are set **at environment level**, not repository level, with the same names in both environments.

| Secret | Contents |
| --- | --- |
| `CONFIG_REPO` | `<owner>/<private configuration repository>` |
| `CONFIG_REPO_TOKEN` | read contents and write issues, in that repository only |
| `TF_ENCRYPTION` | as in [infra/envs](../../infra/envs/README.md), including `remote_state_data_sources` |
| `STATE_ACCESS_KEY_ID`, `STATE_SECRET_ACCESS_KEY` | S3 key of the state |
| `NEBIUS_IAM_TOKEN` | access to the Nebius API, see the limitation below |
| `SYSTEM_USER_DATA`, `VPN_USER_DATA` | server user data |
| `STATE_REPLICATION_SECRETS` | optional, state replication keys |
| `PLAN_BUCKET`, `PLAN_S3_ENDPOINT`, `PLAN_S3_REGION` | bucket for plans and for states saved after a failure (`drift` does not read them) |

The repository (not environment) variable `INFRA_PIPELINES` with the value `true` enables the daily `infra-drift`.

The private repository must contain `infra/envs/prod/{cluster,services}.tfbackend` and `.tfvars`.

### A separate identity for `prod-plan`

`prod-plan` does not wait for approval, so its credentials must be separate and must not allow changing resources: a view-only Nebius role. The S3 key must read the state and write only lock files and `plans/`. Such service accounts are not yet described in `infra/modules/iam`, and whether the key can be restricted by prefix is not verified. Note: `TF_ENCRYPTION` and `SYSTEM_USER_DATA` in `prod-plan` still allow reading cluster secrets.

### Nebius authentication is not solved

`NEBIUS_IAM_TOKEN` is temporary. A GitHub secret holding it will expire: `drift` will start failing, and an `apply` that waited for approval may fail to run. Until there are service account credentials, do not enable `INFRA_PIPELINES`, and refresh the token before `apply`. Whether the provider reads this variable without parameters in `provider "nebius"` is not verified.

## Reviewing the plan before approval

The public log shows only `changes: yes|no`, the plan key and the `sha256`. Do not approve `prod` without these steps.

1. Switch to the same commit as the run (`git checkout <sha>`).
2. Download the plan and compare the hash with the log of the `plan` job:

   ```bash
   umask 077
   aws --endpoint-url <endpoint> s3 cp s3://<bucket>/plans/<stack>/<run>-<attempt>.tfplan .local/review.tfplan
   sha256sum .local/review.tfplan
   ```

3. Set `TF_ENCRYPTION` and the state keys, then:

   ```bash
   tofu -chdir=infra/envs/prod/<stack> init -lockfile=readonly -backend-config=<configuration>/<stack>.tfbackend
   tofu -chdir=infra/envs/prod/<stack> show "$PWD/.local/review.tfplan"
   ```

4. Delete `.local/review.tfplan`. The `tofu show` output is sensitive: do not copy it into an issue, pull request or chat.

Rejected and abandoned plans stay in the bucket: there is no retention rule for `plans/` yet.

## Recovery after `recovery needed`

`apply` changed the resources, but the backend did not accept the new state. An encrypted copy is in `errored/<stack>/` of the plan bucket, and the used plan has been deleted. **Do not run `apply` until the state is restored.**

`tofu state push` does not read an encrypted file (verified on 1.13.13), so it must first be decrypted in a temporary directory. Set `TF_ENCRYPTION` and the state keys, from the repository root:

```bash
umask 077
root="$PWD"; work="$(mktemp -d)"
aws --endpoint-url <endpoint> s3 cp s3://<bucket>/errored/<stack>/<file>.tfstate "$work/terraform.tfstate"
printf 'terraform {\n  encryption {\n    state {\n      enforced = true\n    }\n  }\n}\n' >"$work/main.tf"
(cd "$work" && tofu init && tofu state pull >plain.tfstate)
tofu -chdir="$root/infra/envs/prod/<stack>" init -backend-config=<configuration>/<stack>.tfbackend
tofu -chdir="$root/infra/envs/prod/<stack>" state push "$work/plain.tfstate"
rm -rf "$work"
```

- `plain.tfstate` is unencrypted and contains secrets: do not copy it, and delete it immediately.
- If `push` refuses because of `serial` or `lineage`, someone has already changed the state. Do not use `-force` without comparing both.
- If a lock remains: `tofu force-unlock <ID>`, after making sure no other run is in progress.
- After the recovery, run `infra-drift` and delete the object from `errored/`.

`STATE NOT SAVED` means there is no copy: compare the resources in the Nebius console with the state, and import or delete the extra ones before the next `apply`.
