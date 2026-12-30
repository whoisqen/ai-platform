# Implementation Plan: Чат, агент для коду й база знань

**Branch**: `007-assistants-knowledge` | **Date**: 2026-12-27 | **Spec**: [spec.md](./spec.md)

## Summary

LibreChat і OpenCode через спільний шлюз, індексатор із версіями індексу, MCP-сервери з перевіркою токена, агент із доступом лише на читання.

## Technical Context

**Language/Version**: Go для індексатора й MCP, TypeScript для плагіна

**Primary Dependencies**: LibreChat, OpenCode, opencode-worktrees, Qdrant, Neo4j, Kubernetes MCP, Argo CD MCP

**Storage**: MongoDB, Qdrant, Neo4j

**Testing**: go test, pytest, набір перевірок витоків

**Target Platform**: Kubernetes на Talos Linux, профілі `local`, `ci`, `prod`

**Project Type**: infrastructure

**Performance Goals**: Новий документ до 5 хвилин

**Constraints**: Без доступу до секретів

**Scale/Scope**: 230 користувачів, 8 асистентів

Версії компонентів закріплюються під час реалізації у `mise.toml` і файлах чартів. Оновлення пропонує Renovate.

## Constitution Check

- III. Безпека: права перевіряє сервер, агент працює лише на читання.
- IV. Дані: набір перевірок витоків є умовою приймання.
- VII. Власний код: індексатор, MCP-сервери й невеликий плагін; для кожного написані тести.

Порушень немає.

## Project Structure

### Documentation (this feature)

```text
specs/007-assistants-knowledge/
spec.md
plan.md
research.md
quickstart.md
tasks.md
contracts/mcp-tools.md
contracts/file-limits.md
```

### Source Code (repository root)

```text
├── apps/
│   ├── agent/
│   │   ├── config/
│   │   │   └── AGENTS.md
│   │   ├── plugins/
│   │   │   └── loop-guard/
│   │   └── token/
│   ├── gateway/
│   │   └── file-limits/
│   ├── indexer/
│   │   ├── cmd/
│   │   │   └── main.go
│   │   └── internal/
│   │       ├── connectors/
│   │       ├── gaps/
│   │       ├── graph/
│   │       ├── reconcile/
│   │       ├── summaries/
│   │       ├── uploads/
│   │       └── versions/
│   ├── librechat/
│   │   ├── audio.yaml
│   │   └── config.yaml
│   └── mcp-servers/
│       ├── cmd/
│       │   ├── actions/
│       │   │   └── main.go
│       │   ├── calc/
│       │   │   └── main.go
│       │   ├── graph/
│       │   │   └── main.go
│       │   ├── infra/
│       │   │   └── main.go
│       │   └── search/
│       │       └── main.go
│       └── internal/
│           ├── actions/
│           ├── auth/
│           ├── calc/
│           ├── graph/
│           ├── infra/
│           ├── oauth/
│           ├── redact/
│           └── search/
├── assistants/
├── docs/
│   ├── runbooks/
│   │   └── add-assistant.md
│   ├── verification/
│   │   └── knowledge-quality.md
│   └── local-resources.md
├── images/
│   └── demo-data/
├── observability/
│   └── alerts/
│       └── index.yaml
├── platform/
│   ├── data/
│   │   ├── neo4j/
│   │   └── qdrant/
│   └── security/
│       └── agent-access/
│           └── role.yaml
├── scripts/
│   └── local/
│       └── demo.sh
└── tests/
    ├── agent/
    │   ├── loop_test.ts
    │   └── safety_test.py
    ├── backup/
    │   └── restore_mongo_test.sh
    ├── chat/
    │   ├── actions_test.py
    │   └── chat_test.py
    ├── knowledge/
    │   ├── graph_test.py
    │   ├── index_test.py
    │   └── leak_test.py
    ├── network/
    │   └── assistants_test.sh
    └── observability/
        └── no_prompts_chat_test.py
```

## Verification

| Рівень | Що перевіряється | Де записано результат |
| --- | --- | --- |
| local | Сценарії зі spec.md командами з [quickstart.md](./quickstart.md) | Звіт CI |
| Код prod | План, схеми, політики й тести без хмари | Звіт CI |
| Nebius | Окрема фаза в [tasks.md](./tasks.md) | `docs/verification/` |

## Coding agent action log

FR-012 to FR-016. An OpenCode plugin in the agent container only reports events. A collector outside the container masks them with the T035 redaction package and writes them to PostgreSQL. A scheduled job moves records older than 30 days to S3 as zstd files.

```text
apps/agent/plugins/action-log/            event hook, no storage credentials
apps/mcp-servers/cmd/audit/main.go        collector
apps/mcp-servers/internal/audit/          validation, masking, storage, archive
tests/agent/audit_test.py                 acceptance tests
```

- The collector is in `apps/mcp-servers/` because Go `internal/` packages, including `redact`, cannot be imported from outside that tree.
- The collector offers append only. Its database role can insert and nothing else. The archive job has a separate role. The agent holds neither.
- The starter comes from the verified token; other fields are reported by the plugin.
- Collector unavailable: reads continue. Changes and commands proceed only if their record enters a bounded local queue, delivered when the collector returns; a full or unwritable queue blocks them. The queue is held outside the agent's write access and stores only masked records, so masking also has to run before queuing, with the same T035 rules.
- Retention: a record is removed from PostgreSQL only after its archive upload is verified. The S3 lifecycle rule counts from upload, so its age is set to keep the total within 12 months of the action. Rules live next to those of 004 T022.
