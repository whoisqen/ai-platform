# Implementation Plan: Доступ, секрети й мережа

**Branch**: `003-identity-security` | **Date**: 2026-12-27 | **Spec**: [spec.md](./spec.md)

## Summary

Keycloak для входу, OpenBao з автоматичним розпечатуванням, External Secrets, заборона трафіку за замовчуванням у Cilium, NetBird і вхід адміністратора за сертифікатами.

## Technical Context

**Language/Version**: HCL, YAML, Python для тестів

**Primary Dependencies**: Keycloak, OpenBao, External Secrets, Cilium, Kyverno, NetBird

**Storage**: PostgreSQL для Keycloak, сховище OpenBao

**Testing**: pytest, kyverno test, перевірки мережі

**Target Platform**: Kubernetes на Talos Linux, профілі `local`, `ci`, `stage`, `prod`

**Project Type**: infrastructure

**Performance Goals**: Новий секрет у сервісі до 5 хвилин

**Constraints**: Без секретів у Git, без root

**Scale/Scope**: 230 користувачів, 10 груп

Версії компонентів закріплюються під час реалізації у `mise.toml` і файлах чартів. Оновлення пропонує Renovate.

## Constitution Check

- III. Безпека: доступ і трафік заборонені, доки їх не дозволено.
- IV. Дані: поди моделей не мають виходу в інтернет.
- VI. Відновлення: адміністратор входить без Keycloak і VPN.

Порушень немає.

## Project Structure

### Documentation (this feature)

```text
specs/003-identity-security/
spec.md
plan.md
research.md
quickstart.md
tasks.md
contracts/groups.md
```

### Source Code (repository root)

```text
├── .github/
│   └── workflows/
│       └── checks.yml
├── clusters/
│   └── local/
│       └── users.yaml
├── docs/
│   ├── runbooks/
│   │   └── admin-access.md
│   ├── verification/
│   │   └── nebius-access.md
│   ├── secrets.md
│   └── threat-model.md
├── infra/
│   ├── envs/
│   │   └── local/
│   │       └── services/
│   └── modules/
│       ├── keycloak/
│       ├── kms/
│       ├── netbird/
│       └── network/
├── platform/
│   ├── */
│   │   └── */
│   │       └── network-policy.yaml
│   ├── data/
│   │   └── postgres/
│   ├── delivery/
│   │   └── argocd/
│   └── security/
│       ├── admin-access/
│       ├── external-secrets/
│       ├── keycloak/
│       └── openbao/
├── policies/
│   ├── network/
│   │   └── default-deny.yaml
│   ├── pods/
│   │   └── tests/
│   └── secrets/
├── scripts/
│   └── local/
│       ├── bootstrap-secrets.sh
│       └── keys.sh
└── tests/
    ├── access/
    │   ├── admin_access_test.sh
    │   └── groups_test.py
    ├── network/
    │   └── policies_test.sh
    └── secrets/
        └── unseal_test.sh
```

## Verification

| Рівень | Що перевіряється | Де записано результат |
| --- | --- | --- |
| local | Сценарії зі spec.md командами з [quickstart.md](./quickstart.md) | Звіт CI |
| Код prod | План, схеми, політики й тести без хмари | Звіт CI |
| Nebius | Окрема фаза в [tasks.md](./tasks.md) | `docs/verification/` |
