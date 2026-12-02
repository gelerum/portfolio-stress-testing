# Simulation Service

Внутренний gRPC `Run`: получает подготовленный snapshot и точные ссылки на модули от Scenario Agent, разрешает версии через Module Registry, затем вызывает отдельный Simulation Engine по gRPC (`CompilePlan` → `ExecutePlan`). Портфельный Risk установлен как библиотека **внутри** Simulation Service: если сценарий содержит `initial.portfolio_rub` и дневной `portfolio_rub`, результат включает `worst_loss_from_initial`. Это максимум потери от стартовой стоимости одной траектории, а не VaR или сравнение с базовой веткой. В пользовательском потоке Gateway вызывает `ScenarioRunner.RunScenario` с двумя ID и хешем портфеля; Simulation Service выделяет UUID, получает план через `ScenarioPlanner.BuildScenario` и сам запускает сравнение. Для настройки см. [Scenario Agent](../scenario-agent/README.md).

Внутренний [`ComparisonService.RunComparison`](../../proto/result_delivery/v1/report.proto) принимает базовый запрос, YAML стрессовой ветки, контекст и тикеры. Прямой `RunComparison` разрешает только `DEVELOPER_APPROVED` версии. Пользовательский `RunScenario` также допускает точные версии `AUTO_VERIFIED`, которые Scenario Agent создал и проверил во время этого `BuildScenario`: Registry сверяет исходный UUID. В отчёте сохраняются ссылки на созданные версии и квитанции ревью. Сервис компилирует обе ветки и сверяет псевдонимы, единицы, ряды и лаги с утверждённой конфигурацией. Один вызов `MarketData.PrepareSnapshot` даёт общий снимок и базовые значения. Если значения подставляются в спецификацию, ветки компилируются повторно с проверкой неизменности требований. Обе ветки исполняются на одинаковых байтах снимка и точных версиях модулей. Для офлайн-клиентов можно вместо `market_inputs` передать готовый `base.snapshot_json`. Сервис вычисляет разницу по датам, худший день и вклад позиций; вклад должен сходиться с итогом. До ответа сервис сохраняет полный `RunReport` (обе траектории, версии, хеши и допущения) в своей PostgreSQL. Gateway получает краткий `ScenarioReport` с `runId` для чтения через внутренний `ReportStore.GetReport`. Если БД недоступна, успешный пользовательский отчёт не возвращается. Отдельный расчёт `SimulationService.Run` не пишет отчёт, потому что не содержит сравнения двух веток.

```sh
uv sync --project services/simulation-service --locked
# Для локального запуска нужен PYTHONPATH=proto и переменные окружения по корневому шаблону .env.example.
```

В корневом `.env` задайте `SIMULATION_AGENT_TOKEN`, `REGISTRY_COORDINATOR_TOKEN`, `ENGINE_SERVICE_TOKEN`, `MARKET_DATA_SNAPSHOT_TOKEN`, `MARKET_DATA_PROBE_TOKEN` и `RUN_RESULTS_DB_PASSWORD` по корневому шаблону. В Compose также задайте `SIMULATION_GATEWAY_TOKEN`, `SCENARIO_PLAN_TOKEN`, `SCENARIO_AGENT_GATEWAY_TOKEN` и `PORTFOLIO_RPC_TOKEN`. Если том `run-results-data` уже инициализирован, используйте его действующий пароль: смена значения в `.env` не меняет пароль в PostgreSQL. Из корня репозитория запустите `docker compose --profile simulation up -d --build simulation-service`: Compose поднимет Registry, Engine, Market Data RPC и БД отчётов. Для запуска сервера напрямую без Compose укажите пароль в `POSTGRES_PASSWORD`, а адрес БД и пользователя — в переменных `PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER`.

## Отчёты блока 04

На внутреннем адресе `simulation-service:50052` доступен [ReportStore](../../proto/result_delivery/v1/report.proto). Оба RPC используют `SIMULATION_AGENT_TOKEN`. Ключом служит `context.run_id` всего сценария. Обе ветки хранятся вместе и различаются полями `base` и `stress`.

Для новых отчётов по карточке Discovery внутренний `context.selected_recommendation_json` сохраняет точные байты выбранной гипотезы, включая контекст события и исходы. `RunScenario` проверяет совпадение с входом до вычисления; при сборке отчёта проверяется пин по байтам гипотезы и SHA портфеля. Исходный JSON не включается в публичный `ScenarioReport`. Допущения расчётного плана помечены отдельно от допущений Discovery. При развёртывании обновляйте Scenario Agent и Simulation Service вместе.

- `SaveReport(RunReport)` сохраняет весь собранный отчёт в PostgreSQL, включая траектории, ссылки на версии модулей, допущения и итог для Gateway. Первая запись возвращает `created=true`. Повтор того же отчёта, в том числе при конкурентных запросах, возвращает `created=false`. Другой отчёт с занятым UUID получает `ALREADY_EXISTS`.
- `GetReport(ReportKey)` читает отчёт по UUID. Неизвестный UUID даёт `NOT_FOUND`, некорректный — `INVALID_ARGUMENT`.

PostgreSQL хранит строки в таблице `run_reports` с первичным ключом `run_id` и полным protobuf в `payload`. Именованный том `run-results-data` сохраняет данные при пересоздании контейнеров.

Для [настроенного стенда Ормуза](../../docs/stage-3/block-05.md) первая команда рассчитывает две ветки, сохраняет результат и выводит прочитанный из БД отчёт. Во вторую подставьте `context.runId` из этого JSON.

```sh
docker compose --profile workflow-example run --rm --no-deps base-coffee-demo .venv/bin/python /app/hormuz_report.py
docker compose --profile workflow-example run --rm --no-deps base-coffee-demo .venv/bin/python /app/hormuz_report.py --get <run_id>
```
