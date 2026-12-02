# API Gateway

## Подключение Scenario Discovery

Из корня репозитория выполните в PowerShell:

```powershell
services/scenario-discovery/.venv/Scripts/python.exe services/api-gateway/connect_discovery.py
```

Адаптер подбирает события для тестовой книги `oil_portfolio.xlsx`, сохраняет каталог и запускает Gateway. Список доступен по `GET http://127.0.0.1:8000/api/v1/scenarios`. Параметр `--demo` использует учебные события без сетевых запросов. Параметр `--export-only` обновляет каталог для уже работающего процесса; следующий GET читает новую версию. Чтение каталога не вызывает LLM. Карточки содержат `kind=portfolio` или `kind=global` и `available=false`, пока расчёт для них не подключён. Путь к каталогу переопределяется через `SCENARIO_CATALOG_PATH`.

## Живые рекомендации по gRPC

Задайте `NEWS_DB_PASSWORD`, `NEWS_PARSER_RPC_TOKEN` и отдельный `DISCOVERY_RPC_TOKEN` в корневом `.env`. Настройте [LLM Gateway](../scenario-discovery/README.md#запуск-с-новостями-и-моделью), затем запустите из корня:

```sh
docker compose --profile llm --profile discovery --profile recommendations up --build recommendations-gateway
curl http://127.0.0.1:8001/api/v1/scenarios
```

Gateway передаёт JSON настроенного портфеля в `ScenarioDiscovery.Recommend` и возвращает карточки гипотез. Снимок отдаёт [Portfolio RPC](../portfolio/README.md); по умолчанию используется учебный JSON. Без настройки Scenario Agent карточки доступны только для просмотра (`available=false`). Если Agent включён, карточку можно передать на подготовку плана (`available=true`, `planningRequired=true`); это не обещание расчёта. Выдача не подмешивает планы из манифеста или учебные заглушки. При сбое Discovery возвращает пустую подборку с `recommendationsUnavailable=true`. [Фронтенд гипотез](../frontend/README.md#живые-гипотезы-scenario-discovery) из того же профиля проксирует запросы к `recommendations-gateway`.

## Интерфейс запуска расчёта

Gateway передаёт ввод и SHA‑256 точных байтов снимка портфеля, но сам не выбирает модули, не готовит рыночный снимок и не считает результат. В штатном Compose снимок приходит через Portfolio RPC.

- `GET /api/v1/scenarios` — до четырёх рекомендаций в порядке Discovery. Discovery получает только портфель. `customScenarioSupported` означает, что свободное описание можно отправить в Planner, а не что для любой гипотезы доступен расчёт. `eventContext` и `outcomes` остаются качественными гипотезами.
- Для выбранной рекомендации Gateway передаёт серверную копию гипотезы в Runner → Scenario Agent. `rec-<hash>` пинит SHA‑256 портфеля и точный канонический JSON гипотезы. Выданная карточка хранится в процессе Gateway до часа (в пределах 1024 карточек); после рестарта или истечения срока нужно обновить подборку. Agent ищет план только с этим ключом; без пина возвращает `recommendation_plan_unavailable`, не подставляя другое событие и не запуская Builder без контракта.
- Повторный `GET /api/v1/scenarios?forPortfolio=<snapshot>&exclude=<key>&exclude=<key>` исключает ранее выданные `historyKeys` по ID, нормализованному заголовку и каждому ID источника. Это отсеивает перефразированную карточку даже после добавления к ней новой публикации, но сознательно исключает и другие гипотезы на уже использованном источнике. Совпадение смысла при полностью новых источниках не гарантируется. При исчерпании пул может вернуть меньше четырёх карточек или пустой список; новый снимок использует независимую историю.
- `GET /api/v1/portfolio` — только явно учебный снимок: тикеры, типы, суммы и дата оценки без UID и количества. Не вызывает Discovery.
- `POST /api/v1/runs` — принимает `portfolioSnapshotId` и **ровно одно** из `scenarioId` (выбор карточки) или `description` (ручной ввод в режиме `discovery`). Не вызывает `Recommend`.
- `GET /api/v1/reports/<run_id>` с `X-Report-Receipt` — чтение того же результата без пересчёта. Receipt выдаётся с паспортом, привязан к UUID и байтам текущего портфеля и не входит в экспорт. Для отчётов без паспорта и при несовпадении receipt отчёт не выдаётся.

В режиме `agent` без отдельного runner POST вызывает [`ScenarioAgent.RunScenario`](../../proto/scenario_agent/v1/scenario.proto). В штатном Compose `ScenarioRunner.RunScenario` передаёт заявку в Planner; правила ручного ввода, допуск и проверка снимка описаны в [Scenario Agent](../scenario-agent/README.md). Если расчёт недоступен, Gateway возвращает ошибку, а не запускает другую модель.

В Compose старый режим `demo` доступен только с профилем `legacy-demo`. Для отдельного локального запуска режима `agent` передайте переменные из корневого `.env` в окружение процесса (тот же внутренний токен должен быть настроен на Agent), задайте `DISCOVERY_PORTFOLIO_PATH` для чтения идентичного файла портфеля и подключите каталог как файл только для чтения, например через Compose override с томом `./scenarios.json:/config/scenarios.json:ro`. Нужен доступный в сети Compose Scenario Agent. Порт Gateway не публикуется напрямую.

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
