# File limits at the gateway

The part of [file-limits.md](../../../specs/007-assistants-knowledge/contracts/file-limits.md) that LibreChat cannot enforce (007, T009). A Lua filter in `values.yaml` reads the JSON of the request before it goes to a model and checks the new user message only.

| Check | Where |
| --- | --- |
| 10 files, 100 MB each, 128 MB together, accepted types | LibreChat (`apps/librechat/config.yaml`) |
| 50 scanned pages or images | Gateway: more than 50 image parts are refused (413) |
| 1 video | Gateway: a second video part is refused (413) |
| Archives and executables | LibreChat by type; gateway by file name and data type (415) |
| 200 000 tokens, history compression | LibreChat |

Not checked anywhere: the duration of a video, pages inside a PDF, the 400 000 characters of all documents together, splitting of audio and packages, the knowledge base limits for owners. The gateway accepts requests up to 200 MiB (`../limits.yaml`), so files near 100 MB reach these checks. The filter reads the body in 1 MiB windows and keeps only what the checks need, so its memory does not grow with the size of a file or text. A file name over 2 MiB is refused (415). With the memory limit and two workers of the gateway, bodies of about 200 MiB, two at a time, passed it behind the repeated key check. Concurrent requests of that size beyond two can still exhaust the limit ([gateway README](../README.md#repeated-json-keys)). Its time is not measured.

The filter is on when `../file-limits/values.yaml` is among the value files of the gateway Application. Lua policies are already enabled in `platform/network/agent-router/values.yaml` (who may create them: its README). The script shares the `models` policy of `../chart/templates/lua.yaml` with the department label.

## Check

`make test-gateway-file-limits` (needs Docker) runs the filter in the Envoy image of the gateway with a fixed reply instead of a model; `make test-gateway-unique-keys` runs both body filters together under the memory limit. Not verified: the policy in Envoy Gateway on a cluster, its order relative to the model routing filter, and whether LibreChat shows the message to the user.
