# OpenTofu environments

Environment values are here. The modules in `../modules/` contain no environment values.

## Directories

Each state has its own root directory. There is one cloud environment: `prod`.

| File | Purpose |
| --- | --- |
| `terraform.tfvars.example` | made-up variable values: location `region`, GPU type `gpu_platform` and `gpu_preset`, and others |
| `backend.tfbackend.example` | bucket, key, region and endpoint of the state |

```bash
tofu -chdir=prod/cluster init -backend-config=<path>/cluster.tfbackend
tofu -chdir=prod/cluster apply -var-file=<path>/cluster.tfvars
```

OpenTofu only passes `gpu_platform` and `gpu_preset` on as outputs: the autoscaler creates the GPU pools from its own `config.yaml`.

Tests without the cloud: `./tests/cluster/infra_envs_test.sh`.

## Two states

The `prod` environment has two separate states (FR-006).

| State | Directory | Contents | Key in the state bucket |
| --- | --- | --- | --- |
| `cluster` | `<environment>/cluster/` | network, system pool, VPN server, storage, DNS, service accounts | `<environment>/cluster.tfstate` |
| `services` | `<environment>/services/` | service resources for a ready cluster | `<environment>/services.tfstate` |

Tools outside the cloud infrastructure have roots of their own, with the same backend and encryption, so that their credentials stay out of the `cluster` and `services` runs. `prod/apply.sh` does not handle them: run `tofu init -backend-config=<file>` and `tofu apply -var-file=<file>` in the directory.

| Directory | Contents | Credentials | Key in the state bucket |
| --- | --- | --- | --- |
| `prod/netbird-rules/` | [NetBird rules](../modules/netbird/README.md); after the VPN server of `cluster` runs | `NB_PAT`, `TF_VAR_oidc` | `prod/netbird-rules.tfstate` |
| `prod/github/` | [protection of `main`](../modules/github/README.md) | `GITHUB_OWNER`, `GITHUB_TOKEN` | `prod/github.tfstate` |
| `prod/datadog/` | [monitors](../modules/datadog/README.md) | `DD_API_KEY`, `DD_APP_KEY` | `prod/datadog.tfstate` |

Apart from these there is a one-time root `prod/keycloak-bootstrap/`: a person applies it between the Keycloak deployment and the first `services`, its state is local and encrypted ([steps](../modules/keycloak/README.md)).

`cluster` is applied first. `services` reads only its outputs and changes nothing in it. GPU pools belong to neither state: Cluster Autoscaler creates them.

The real prod values are in the private repository `ai-platform-config`, not here.

## Storage access keys

OpenTofu creates the accounts of `cluster` and their rights; a person creates each access key and puts it where its user reads it, so that no secret enters the state.

| Account | May | Used by |
| --- | --- | --- |
| `<name>-backup-writer` | upload under `6h/`, `daily/`, `weekly/`, `openbao/` of the backup bucket | `Secret` `backup-s3`, `netbird_secrets` |
| `<name>-audit-archiver` | upload, read and delete under `audit/` of the backup bucket | `audit archive` of `apps/mcp-servers` |
| `<name>-access-log-writer` | upload under `access-log/` of the access log bucket | `Secret` `access-log-s3` of the log collector |
| `<name>-langfuse` | read and write objects of the `<name>-langfuse` bucket | `Secret` `langfuse-s3` |

The lifecycle rules of all these buckets belong to OpenTofu; no account above changes them.

## Timed apply

`prod/apply.sh cluster|services` plans one state, asks for `yes`, applies exactly the saved plan and reports the time against the 2 hour limit of SC-007. Run it by hand, not in CI, with `tofu`, `trivy` and `python3` on PATH (`mise exec --`). The terminal output is sensitive: do not copy it to issues or pull requests.

```bash
export CONFIG_DIR=<private config>/infra/envs/prod   # <state>.tfbackend and <state>.tfvars
export TF_ENCRYPTION=...                             # plus the state S3 keys and provider credentials
mise exec -- infra/envs/prod/apply.sh cluster
# manual step: Keycloak bootstrap, see ../modules/keycloak/README.md
export KEYCLOAK_CLIENT_SECRET=...
mise exec -- infra/envs/prod/apply.sh services
```

- First `cluster` run: add `backend_override.tf` as in the first-run steps below (`First run`); the script then skips the backend config. Migrate the state afterwards and delete the local state files: without the override the script refuses to run while `terraform.tfstate` is there.
- Counted: init, plan and apply of every run that reached apply, failed ones included. Not counted: the wait at the prompt, the Keycloak step and the state migration.
- Times are kept in `.local/infra-apply-times`. Delete it before a new measurement.

Test without cloud: `make test-infra-timed-apply`.

## Encryption

OpenTofu itself encrypts the state and the plan before they are sent to S3. This is required because the Talos configuration and the cloud-init of the VPN server end up in the state.

The environment code only requires encryption:

```hcl
terraform {
  encryption {
    state {
      enforced = true
    }
    plan {
      enforced = true
    }
  }
}
```

The key provider, the method and the passphrase are passed only through the `TF_ENCRYPTION` environment variable:

```hcl
key_provider "pbkdf2" "state" {
  passphrase = "<passphrase from the root key storage>"
}
method "aes_gcm" "state" {
  keys = key_provider.pbkdf2.state
}
state {
  method = method.aes_gcm.state
}
plan {
  method = method.aes_gcm.state
}
remote_state_data_sources {
  default {
    method = method.aes_gcm.state
  }
}
```

- The `services` directory needs the `remote_state_data_sources` block: without it, it cannot read the encrypted `cluster` state.
- Without `TF_ENCRYPTION` OpenTofu stops with an `Invalid expression` error in the `state` and `plan` blocks: verified on `plan`; `init -backend=false` and `validate` pass.
- The passphrase is not committed, not written to `.tfvars` and not printed to logs. Losing the passphrase means losing the state, so a copy of it is kept outside the cloud together with the other root keys.

## Storage and locking

The state is in a versioned Object Storage bucket, which the `../modules/storage/` module describes.

```hcl
terraform {
  backend "s3" {
    bucket       = "<state bucket>"
    key          = "<environment>/cluster.tfstate"
    region       = "<region>"
    endpoints    = { s3 = "https://storage.<region>.nebius.cloud" }
    use_lockfile = true

    skip_credentials_validation = true
    skip_region_validation      = true
    skip_requesting_account_id  = true
    skip_metadata_api_check     = true
  }
}
```

- Access keys are taken from `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`. The key is created by hand, not by OpenTofu, so that the secret does not end up in the state.
- `use_lockfile = true` locks the state with a file next to it; a second concurrent run gets an error.
- `-lock=false` is not used.

## Versions and copy

- Database copies: retention by prefix is in `../modules/storage/retention.tf`; the group `<name>-backup-writer` may only upload. Its access key is created by hand. The archive of the action log under `audit/` expires 320 days after upload. Not verified on Nebius: that `storage.uploader` cannot delete and that a bucket policy accepts a group of another project.
- Previous state versions are kept for 90 days: the `noncurrent_version_expiration` rule in the storage module.
- For a copy of the state, the storage module creates the `<name>-state-replica` bucket in another EU region and in a separate project.
- `nebius_storage_v1_transfer` (`../modules/storage/replication.tf`) does the copying while `state_replication` is set.

## State replication

1. The first `apply` without `state_replication` creates the buckets and the `<name>-state-transfer` service account with rights to read the main bucket and write to the replica.
2. Create an access key for it by hand. The source and the destination may use the same key.
3. The second `apply`: the key identifiers in `state_replication`, the secrets only through the `TF_VAR_state_replication_secrets` variable.

- Secret keys are passed through write-only fields and are not recorded in the state or the plan; the key identifiers are in the state.
- After replacing a key, increase `secrets_version`, otherwise the secret change goes unnoticed.
- Only the current version of each object is copied; the replica accumulates its own versions from the time replication is set up.
- Deletions are not propagated, so a `.tflock` may remain in the replica: after switching to the copy it has to be removed (`tofu force-unlock`).
- The copy interval is the Nebius default (15 minutes); that much of the state can be lost.

## First run

The state bucket cannot store state before it is created.

1. Apply `cluster` with local state, with encryption already enabled.
2. For this, before the first `apply`, put an uncommitted `backend_override.tf` (contents below) into the directory of the environment. Do not change `versions.tf` itself. Then delete the file and run `tofu init -migrate-state -backend-config=<file>`.

   ```hcl
   terraform {
     backend "local" {}
   }
   ```
3. Make sure the object has appeared in the bucket, and delete the local state files.

## Recovery

- Corrupted state: restore the previous version of the object in the bucket.
- Lost region: point `backend` at the copy in the other region (`-backend-config` with the replica bucket, `tofu init -reconfigure`).

## Not verified

Encryption, and reading the encrypted `cluster` state from `services`, were verified locally on `terraform_data` with local state. Not verified without a cloud account: the `apply` of the environments itself, role rights at bucket level, state replication, `use_lockfile` locking in Nebius Object Storage (it needs S3 conditional writes), compatibility of S3 checksums with OpenTofu, and moving the local state into the bucket.
