# File limits at the gateway

The part of [file-limits.md](../../../specs/007-assistants-knowledge/contracts/file-limits.md) that LibreChat cannot enforce (007, T009). A Lua filter in `values.yaml` reads the JSON of the request before it goes to a model and checks the new user message only.

| Check | Where |
| --- | --- |
| 10 files, 100 MB each, 128 MB together, accepted types | LibreChat (`apps/librechat/config.yaml`) |
| 50 scanned pages or images | Gateway: more than 50 image parts are refused (413) |
| 1 video | Gateway: a second video part is refused (413) |
| Archives and executables | LibreChat by type; gateway by file name and data type (415) |
| 200 000 tokens, history compression | LibreChat |

Not checked anywhere: the duration of a video, pages inside a PDF, the 400 000 characters of all documents together, splitting of audio and packages, the knowledge base limits for owners. The gateway accepts requests up to 200 MiB (`../limits.yaml`), so files near 100 MB reach these checks. The memory and time the filter needs for such a request are not measured.

The filter is off until `../file-limits/values.yaml` is added to the value files of the gateway Application; no profile does that yet. Envoy Gateway v1.10.1 disables Lua policies by default, so `platform/network/agent-router/values.yaml` also needs `extensionApis.enableLua: true`. That lets anyone who may create an `EnvoyExtensionPolicy` run Lua in the gateway, so it is left to the platform role.

## Check

`make test-gateway-file-limits` (needs Docker) runs the filter in the Envoy image of the gateway with a fixed reply instead of a model. Not verified: the policy in Envoy Gateway on a cluster, its order relative to the model routing filter, and whether LibreChat shows the message to the user.
