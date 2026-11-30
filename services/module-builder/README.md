# Module Builder

Scenario Agent вызывает `module_builder.v1.ModuleBuilder/Build`, когда для сценария требуется новый расчёт. Builder возвращает точную ссылку Registry на черновик. [Контракт gRPC](../../proto/module_builder/v1/builder.proto)

## Пример задания

```json
{
  "origin_run_id": "29c62e46-a343-4a38-899a-e8cfea94fa31",
  "module_id": "hormuz_transit",
  "version": 1,
  "requirements": "Драйвер closed имеет тип bool. При закрытом проливе transit_flow равен нулю. При открытом возьми flow за день до старта из eia.hormuz_oil_flow. Тип flow и transit_flow — number, единица — million_bbl/day.",
  "outputs": ["transit_flow"],
  "contributions": []
}
```

Идентификатор и версию назначает вызывающий workflow. В `outputs` он перечисляет вычисляемые поля, в `contributions` — поля сценария, в которые модуль вносит вклад. Хотя бы один из списков должен содержать имя. Поля, которые читает модуль, доступные наборы данных, единицы и правило расчёта описываются в `requirements`.

1. Builder передаёт задание, схему DSL движка и пример `oil_supply.v1.yaml` в LLM Gateway через `POST /v1/chat/completions`. Модель возвращает JSON-объект с текстом YAML в `module_yaml`.
2. Builder разбирает YAML с помощью `read_module` и сверяет идентификатор, версию и имена выходов и вкладов с заданием. Если проверка выявила ошибку, он один раз повторяет генерацию с её описанием.
3. Builder передаёт проверенные байты и UUID прогона в `ModuleRegistry.Register`, сверяет SHA-256 и возвращает `ModuleRef`. При конфликте версии вызывающий получает `ALREADY_EXISTS`. Registry сохраняет первую запись. При повторном вызове Build модель может сгенерировать другие байты.

Новая версия получает статус `UNVERIFIED`. Соответствие формулы смыслу задания, совместимость со сценарием и результаты тестовых прогонов проверяются на этапе review.

## Запуск

Создайте сервисные `.env` по примерам в `services/module-builder`, `services/module-registry` и `services/llm-gateway`. Для Builder нужны три значения.

- `BUILDER_WORKFLOW_TOKEN` — секрет для вызова Build со стороны Scenario Agent.
- `REGISTRY_BUILDER_TOKEN` — тот же секрет роли builder, который задан у Registry. Оба токена Builder должны быть разными и содержать минимум 32 латинские буквы или цифры.
- `BUILDER_MODEL` — идентификатор модели провайдера. В режиме Codex он должен совпадать с `LLM_CODEX_MODEL` шлюза. Порядок входа в подписку описан в [README LLM Gateway](../llm-gateway/README.md).

Из корня репозитория:

```sh
docker compose --profile builder up --build module-builder
```

Адрес во внутренней сети Compose — `module-builder:50051`. Передайте gRPC metadata `authorization: Bearer <BUILDER_WORKFLOW_TOKEN>`. Учитывайте время на генерацию и возможную повторную попытку при выборе дедлайна клиента.

## Проверка

Из каталога `services/module-builder` выполните `uv run --locked pytest -q`. Тесты обращаются к Builder по локальному gRPC. Ответ модели и приём регистрации воспроизводятся тестовыми заменами. Настоящий движок исполняет зарегистрированные в тесте байты для двух дней с открытым и закрытым проливом и отдельно проверяет случай с отсутствующим рядом.
