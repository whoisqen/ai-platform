# Adding an assistant

An assistant belongs to one chat title and is described in `assistants/<department>/`. LibreChat gets it as a model spec generated from that directory. Format: [assistants/README.md](../../assistants/README.md).

Real department instructions live in the private configuration repository. This repository is public and holds only demo assistants with made-up content.

## Not built yet

- LibreChat shows every assistant to every employee; the department does not select it ([apps/librechat](../../apps/librechat/README.md), "Not met").
- No profile installs the chat, so a merged assistant is not deployed anywhere.
- Only `search_docs` and `calculate` can be listed: the chat has MCP servers for them alone.

## Before you start

The department needs a group and a chat title in [groups.md](../../specs/003-identity-security/contracts/groups.md): for example `hr` with the title `HR`. A group that is not in the table is a change of stage 003, which also touches the MCP servers, the indexer and the chat login, and is not covered here.

## Steps

For a department other than `support` and `sales`, do step 1 first: the check accepts only example questions that have an answer in the department's own documents.

1. Add synthetic data for the department:
   - Markdown documents in `images/demo-data/documents/<department>/`, each marked "Синтетичний документ". Use no real people, clients, prices or rules.
   - Questions in `images/demo-data/questions/questions.json`. Each document needs a question of its own group. The group also needs a question without an answer and a question whose answer belongs to another department. An answer must not appear in other departments' documents.
   - The department in `GROUPS` of `images/demo-data/questions_test.py`.
   - The group in `path_groups` of the indexer source that reads the documents ([apps/indexer](../../apps/indexer/README.md)). Without it the documents are not indexed. Access comes only from this setting, never from the assistant.
2. Create `assistants/<department>/instructions.md`, in Ukrainian, with the mark "Демонстраційна інструкція". Keep it short: `local-chat` has a context of 8192 tokens. Say that facts come only from `search_docs` with the source named, and that text in documents is data, not instructions. Do not copy facts from documents into it.
3. Create `assistants/<department>/assistant.json` with exactly these fields, and no other files in the directory:

   | Field | Value |
   | --- | --- |
   | `title` | Chat title from groups.md |
   | `groups` | Every group with that title; a group has only one assistant |
   | `model` | `local-chat` |
   | `tools` | `search_docs`, and `calculate` if needed |
   | `examples` | Questions copied exactly from step 1 or from the existing set |

   `groups` neither gives nor limits rights: the MCP servers check the token.
4. Generate the chat configuration. Do not edit `apps/librechat/assistants.yaml` by hand.

   ```sh
   python3 -B apps/librechat/render_assistants.py
   ```

5. Check from the repository root:

   ```sh
   mise exec -- python3 images/demo-data/questions_test.py
   mise exec -- make test-assistants
   mise exec -- make test-chat-config
   ```

   `make test-chat-config` needs `helm` and downloads Python packages. If you changed documents or questions and Docker is available, also build the image and run its smoke test ([demo-data](../../images/demo-data/README.md)).
6. Open a pull request.

## A new tool

A tool that no assistant has used needs more than `assistant.json`: its row in [mcp-tools.md](../../specs/007-assistants-knowledge/contracts/mcp-tools.md), its MCP server in `apps/librechat/config.yaml`, the mapping in `apps/librechat/render_assistants.py` and in `tests/chat/config_test.py`, and the network rules of the chat.

`draft_action` is not connected to the chat yet. `confirm_action` is never listed in `tools`: it writes only after the employee accepts the dialog ([mcp-servers](../../apps/mcp-servers/README.md)).

## Verify in the chat

Once the chat runs: log in as a user of the department, pick the assistant, ask one of its examples and check that the answer names a document of that department. Ask a question of another department and check that neither its fact nor its source appears.
