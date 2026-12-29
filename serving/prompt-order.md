# Prompt order

A model server reuses its KV cache only for the unchanged beginning of a prompt: the first differing token ends the reuse. So what never changes goes first and what changes on every request goes last (005 T025, US4).

## Order

1. The system instruction of the assistant (`assistants/<department>/instructions.md`): the same text for every employee of the department.
2. Tool definitions, always in the same order and with the same wording.
3. Conversation history, append only: earlier messages are not rewritten, renumbered or reordered.
4. The new turn: documents found for this question, then the question, then the date and the employee name.

## Rules

- No date, time, name, request ID or other per-request value in parts 1 and 2.
- The date is added with the precision the answer needs: a day, not seconds.
- A document that stays in the conversation keeps its place in the history and is not sent again at the start.
- Compressing a long history rewrites the prefix and loses the cache; do it only when the history no longer fits the window.
- Departments never share cache: the gateway must add a per-department `cache_salt` to the request. The salt is not part of the prompt text and the client must not be able to choose it.

## Target

The share of prompt tokens served from the cache: 80% for the coding agent and 40% for the chat (005 T024). Not measured yet.

## Not built yet

- Nothing enforces this order: the chat (007) and the gateway configuration (005 T011-T014, T023) do not exist.
- Where LibreChat and OpenCode put the date, the name and the tool definitions is not verified.
- There is no alert or metric for the cache share (005 T024).

The demo instructions in `assistants/` contain no per-request values today; no test guards this.
