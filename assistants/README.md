# assistants

Асистенти відділів, один каталог на відділ.
Справжні інструкції відділів лежать у приватному репозиторії конфігурації.

Для local описано лише `support` і `sales`, бо тільки для них є синтетичні документи (`images/demo-data/`).

## Склад каталогу

`instructions.md` містить демонстраційну інструкцію, `assistant.json` решту опису. Це власний формат репозиторію, а не конфігурація LibreChat; перетворення в неї ще не зроблене.

| Поле | Значення |
| --- | --- |
| `title` | назва з колонки «Чат» у [groups.md](../specs/003-identity-security/contracts/groups.md) |
| `groups` | усі групи з цією назвою чату |
| `model` | alias чат-моделі образу [local-model](../images/local-model/README.md) |
| `tools` | інструменти з [mcp-tools.md](../specs/007-assistants-knowledge/contracts/mcp-tools.md), доступні цим групам |
| `examples` | питання з `images/demo-data/questions/`, відповідь на які є в документах відділу |

Поле `groups` прав не дає й не обмежує: права перевіряє MCP-сервер за токеном.

## Припущення

- Шлюз віддаватиме модель під тією самою назвою `local-chat`; записів `serving/catalog/local/` ще немає.
- Початковий набір інструментів `search_docs` і `calculate`; самі інструменти ще не реалізовані.
- Інструкції короткі, бо контекст `local-chat` 8192 токени. Якість відповідей не вимірювалась.

## Перевірка

```sh
python3 -B assistants/tests/assistants_test.py
```
