---
paths:
  - "platform/**"
  - "clusters/**"
  - "policies/**"
  - "observability/**"
  - "serving/**"
  - "talos/**"
---

# Kubernetes

- Склад сервісу за `docs/structure.md`: `values.yaml`, відмінності профілю окремо.
- Кожен сервіс має `network-policy.yaml` і `README.md`.
- Без root, із межами ресурсів, образи за digest.
- Політика має приклад дозволеного й забороненого ресурсу.
- Перед комітом: `helm template` і перевірка схем.
