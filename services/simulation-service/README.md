# Simulation Service

Внутренний gRPC `Run`: получает подготовленный snapshot и точные ссылки на модули от Scenario Agent, разрешает версии через Module Registry, затем вызывает отдельный Simulation Engine по gRPC (`CompilePlan` → `ExecutePlan`). Портфельный Risk установлен как библиотека **внутри** Simulation Service: если сценарий содержит `initial.portfolio_rub` и дневной `portfolio_rub`, результат включает `worst_loss_from_initial`. Это максимум потери от стартовой стоимости одной траектории, а не VaR или сравнение с базовой веткой. Реализация Scenario Agent, подготовка данных и сквозной HTTP-запуск ещё не подключены.

```sh
uv sync --project services/simulation-service --locked
# Для локального запуска нужен PYTHONPATH=proto и параметры из .env.example.
```

Образ собирается из корня репозитория: `docker compose --profile simulation build simulation-service`. Скопируйте `.env.example` в `services/simulation-service/.env`, заполните три разных внутренних токена; `REGISTRY_COORDINATOR_TOKEN` должен совпадать со значением Registry, `ENGINE_SERVICE_TOKEN` — со значением `services/simulation-engine/.env`. Вместе с Registry и Engine запускайте `docker compose --profile registry --profile simulation up --build module-registry simulation-engine simulation-service`. Без токенов сервисы отказываются стартовать; порты наружу не публикуются. Run можно проверять на синтетических входах без Scenario Agent, но полный пользовательский сценарий остаётся отдельной интеграцией.
