---
paths:
  - ".github/CODEOWNERS"
  - ".github/pull_request_template.md"
---

# GitHub Actions

- Дії закріплювати за повним SHA коміту.
- `permissions` мінімальні, без `pull_request_target`.
- Pull request із форку не отримує секретів.
- Перед комітом: `actionlint`.
