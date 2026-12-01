# API Gateway

## Подключение Scenario Discovery

Из корня репозитория выполните в PowerShell:

```powershell
services/scenario-discovery/.venv/Scripts/python.exe services/api-gateway/connect_discovery.py
```

Адаптер подбирает события для тестовой книги `oil_portfolio.xlsx`, сохраняет каталог и запускает Gateway. Список доступен по `GET http://127.0.0.1:8000/api/v1/scenarios`. Параметр `--demo` использует учебные события без сетевых запросов. Параметр `--export-only` обновляет каталог для уже работающего процесса; следующий GET читает новую версию. Чтение каталога не вызывает LLM. Карточки содержат `kind=portfolio` или `kind=global` и `available=false`, пока расчёт для них не подключён. Путь к каталогу переопределяется через `SCENARIO_CATALOG_PATH`.

## Живые рекомендации по gRPC

Задайте `NEWS_DB_PASSWORD`, `NEWS_PARSER_RPC_TOKEN` и отдельный `DISCOVERY_RPC_TOKEN` в `services/news-parser/.env`. Настройте [LLM Gateway](../scenario-discovery/README.md#запуск-с-новостями-и-моделью), затем запустите из корня:

```sh
docker compose --env-file services/news-parser/.env --profile llm --profile discovery --profile recommendations up --build recommendations-gateway
curl http://127.0.0.1:8001/api/v1/scenarios
```

Gateway передаёт JSON настроенного портфеля в `ScenarioDiscovery.Recommend` и возвращает карточки гипотез. `DISCOVERY_PORTFOLIO_HOST_PATH` задаёт файл портфеля; по умолчанию используется учебный JSON. Карточки не запускают расчёт (`available=false`), POST в этом режиме возвращает `503`. Обычный фронтенд продолжает использовать демо-Gateway. [Фронтенд гипотез](../frontend/README.md#живые-гипотезы-scenario-discovery) из того же профиля проксирует запросы к `recommendations-gateway`.

## Интерфейс запуска расчёта

Браузер выбирает сценарий. Gateway передаёт выбор в Scenario Agent, но сам не выбирает модули, не готовит снимок и не считает результат.

- `GET /api/v1/scenarios` — список сценариев для текущего снимка портфеля.
- `POST /api/v1/runs` — принимает только `scenarioId` и `portfolioSnapshotId`, возвращает готовый отчёт.

В режиме `agent` POST вызывает [`ScenarioAgent.RunScenario`](../../proto/scenario_agent/v1/scenario.proto) с двумя ID. Agent должен вернуть сравнение базы и стресса; Gateway только переводит ответ в JSON. Сам Agent и его связь с Simulation Service ещё не реализованы. Если Agent недоступен, Gateway возвращает ошибку, а не запускает другой симулятор.

Compose по умолчанию сохраняет старый режим `demo`. Для режима `agent` настройте `services/api-gateway/.env` по `.env.example` (тот же внутренний токен должен быть настроен на Agent) и подключите каталог как файл только для чтения, например через Compose override с томом `./scenarios.json:/config/scenarios.json:ro`. Нужен доступный в сети Compose Scenario Agent. Порт Gateway не публикуется напрямую.

Пока каталог задаётся серверным JSON-файлом, например:

```json
{
  "portfolioSnapshotId": "demo-hormuz-v1",
  "portfolioLabel": "Демонстрационный портфель",
  "positionCount": 13,
  "valuationDate": "2026-02-24",
  "candidates": [{
    "id": "hormuz-closure",
    "title": "Перекрытие Ормузского пролива",
    "reason": "Оцениваем реакцию портфеля на изменение цены нефти",
    "endDate": "2026-03-10",
    "available": false
  }]
}
```

`available` выставляет тот, кто готовит каталог. `false` запрещает запуск. Это не проверка готовности Agent.
