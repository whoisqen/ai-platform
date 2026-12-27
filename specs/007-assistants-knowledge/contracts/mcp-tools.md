# Інструменти MCP

Кожен виклик містить токен працівника в заголовку `Authorization`. Групи беруться лише з нього.

| Інструмент | Аргументи | Відповідь | Доступ |
| --- | --- | --- | --- |
| `search_docs` | `query`, `limit` до 20 | Фрагменти, джерело, дата, посилання | Усі, фільтр за групами |
| `query_graph` | `entity`, `relation`, `depth` до 3 | Вузли, зв'язки, власники | Усі, фільтр за групами |
| `draft_action` | `system`, `action`, `fields` | Чернетка й код підтвердження | За правами працівника в системі |
| `confirm_action` | `code` | Результат запису | Лише після натискання працівником |
| `infra_state` | `environment`, `kind`, `name` | Стан без секретних полів | `developers`, `platform-admins` |
| `infra_logs` | `environment`, `service`, `since` | Замасковані журнали | `developers`, `platform-admins` |
| `calculate` | `expression` | Результат і вхідні числа | Усі |
| `read_table` | `file`, `query` | Структура й підсумки | Власник файлу |
| `infra_metrics` | `environment`, `service`, `since` | Метрики й алерти | `developers`, `platform-admins` |

## Помилки

| Код | Коли |
| --- | --- |
| `unauthenticated` | Токен відсутній, прострочений або виданий іншому отримувачу |
| `forbidden` | Група не має права на інструмент |
| `not_found` | Об'єкта немає або він закритий; відповідь однакова, щоб не розкривати існування |
