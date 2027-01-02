# policies

Kyverno and Cilium rules grouped by topic. Policy tests live next to the rules.

`exceptions/prod/` holds pod policy exceptions of prod that the profile file in `clusters/` does not cover.

A profile adds image policy exceptions in `clusters/<profile>/image-policies.yaml`: `ci` trusts the temporary key of one run, `local` the developer key, both for the registry next to the cluster. `prod` and `local-lite` have none. The public key replaces `__SIGNER_PUBLIC_KEY__` when the file is applied.

`make test-policy-profiles` signs images in a temporary registry and checks every profile (Docker, cosign and kyverno).

`gateway/` allows `spec.lua` only in the `models` `EnvoyExtensionPolicy`, and `EnvoyProxy` objects only as `models` or `models-cache` (the semantic cache gateway, 005 T047), all applied by Argo CD; the `gateway-admission` application of every profile installs it.
