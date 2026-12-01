# Simulation Service

Внутренний gRPC `Run`: получает подготовленный snapshot и точные ссылки на модули от Scenario Agent, разрешает версии через Module Registry, затем вызывает отдельный Simulation Engine по gRPC (`CompilePlan` → `ExecutePlan`). Портфельный Risk установлен как библиотека **внутри** Simulation Service: если сценарий содержит `initial.portfolio_rub` и дневной `portfolio_rub`, результат включает `worst_loss_from_initial`. Это максимум потери от стартовой стоимости одной траектории, а не VaR или сравнение с базовой веткой. Реализация Scenario Agent, подготовка данных и сквозной HTTP-запуск ещё не подключены.

```sh
uv sync --project services/simulation-service --locked
# Для локального запуска нужен PYTHONPATH=proto и параметры из .env.example.
```

Образ собирается из корня репозитория командой `docker compose --profile simulation build simulation-service`. Скопируйте `.env.example` в `services/simulation-service/.env` и заполните три разных внутренних токена. Значение `REGISTRY_COORDINATOR_TOKEN` должно совпадать с настройкой Registry, а `ENGINE_SERVICE_TOKEN` — со значением в `services/simulation-engine/.env`. Скопируйте `services/simulation-service/postgres/.env.example` в `services/simulation-service/postgres/.env` и задайте пароль для новой БД. Compose передаёт этот пароль PostgreSQL и Simulation Service. Запустите сервисы командой `docker compose --profile registry --profile simulation up -d --build module-registry simulation-engine simulation-service`.

## Отчёты блока 04

На внутреннем адресе `simulation-service:50052` доступен [ReportStore](../../proto/result_delivery/v1/report.proto). Оба RPC используют `SIMULATION_AGENT_TOKEN`. Ключом служит `context.run_id` всего сценария. У базовой и стрессовой веток есть собственные идентификаторы.

- `SaveReport(RunReport)` сохраняет весь собранный отчёт в PostgreSQL, включая траектории, ссылки на версии модулей, допущения и итог для Gateway. Первая запись возвращает `created=true`. Повтор того же отчёта, в том числе при конкурентных запросах, возвращает `created=false`. Другой отчёт с занятым UUID получает `ALREADY_EXISTS`.
- `GetReport(ReportKey)` читает отчёт по UUID. Неизвестный UUID даёт `NOT_FOUND`, некорректный — `INVALID_ARGUMENT`.

PostgreSQL хранит строки в таблице `run_reports` с первичным ключом `run_id` и полным protobuf в `payload`. Именованный том `run-results-data` сохраняет данные при пересоздании контейнеров.

Для [настроенного стенда Ормуза](../../docs/stage-3/block-05.md) первая команда рассчитывает две ветки, сохраняет результат и выводит прочитанный из БД отчёт. Во вторую подставьте `context.runId` из этого JSON.

```sh
docker compose --profile workflow-example run --rm --no-deps base-coffee-demo .venv/bin/python /app/hormuz_report.py
docker compose --profile workflow-example run --rm --no-deps base-coffee-demo .venv/bin/python /app/hormuz_report.py --get <run_id>
```
