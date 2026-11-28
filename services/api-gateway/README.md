# API Gateway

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
