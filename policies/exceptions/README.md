# Pod policy exceptions

`prod/` holds exceptions for system pods of prod that cannot meet `policies/pods/`: the GPU Operator with the pods it creates and the shared filesystem driver. The other exceptions of the profile are in `clusters/prod/policies.yaml`.

Apply `prod/` after Kyverno and before the policies. Each exception is bound to a namespace, a service account and image repositories.

Check (downloads charts; needs helm and kyverno): `python3 -B policies/exceptions/tests/prod_render_test.py`.
