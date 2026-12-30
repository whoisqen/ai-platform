# policies

Правила Kyverno й Cilium, згруповані за темами.
Тести політик лежать поруч із правилами.

`gateway/` allows `spec.lua` only in the `models` `EnvoyExtensionPolicy`, and `EnvoyProxy` objects only as `models`, both applied by Argo CD; it is the only directory installed by an application (`gateway-admission`).
