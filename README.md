- Код модулей храниться в `services/<модуль или сервис или микросервис>`
- Все контракты сообщений лежат в корне в `proto`
- Контейнерные процессы активного прототипа объявлены в корневом `compose.yaml`: новый поток включается профилями `llm`, `discovery`, `recommendations`, `registry`, `simulation`. Старое демо теперь отдельно в профиле `legacy-demo`; Market Data обновляется явной командой, а не демоном.
- Документация лежит в `docs` - там лежит схема всего проекта
- Alpha-парсер и сервис Qwen перенесены в `services/news-parser/` и `services/news-embeddings/`. Новости и вопросы Polymarket индексируются в одной PostgreSQL/pgvector БД.
- Отдельная БД нужна только сервису, владеющему постоянными данными (например, Module Registry и новости). Engine не обращается в БД; Risk — библиотека внутри Simulation Service.
- Dockerfiles лежат внутри сервисов, а их деплой в корне в `compose.yaml`
- Единственный файл конфигурации для окружения — **`.env` в корне** (шаблон [`.env.example`](.env.example)). Файл игнорируется Git; выставьте `chmod 600 .env`. Compose читает его автоматически и передаёт каждому контейнеру только перечисленные в `environment` переменные. Не публикуйте вывод `docker compose config` с подставленными значениями.
- LLM-вызовы Scenario Discovery идут через OpenAI-совместимый HTTP LLM Gateway; прямой путь к GigaChat удалён. Внутри Compose адрес `http://llm-gateway:8080/v1`, на хосте — `http://127.0.0.1:8088/v1` (только с профилем `llm`).
- Используем uv, а не pip и requirements.txt. Для полного стека Discovery задайте пароль и `NEWS_PARSER_RPC_TOKEN` в корневом `.env` и запускайте `docker compose --profile llm --profile discovery up --build`; без пароля новостная БД не запустится. Токены Engine, Registry и остальных сервисов задаются в том же файле. Risk выполняется внутри Simulation Service, а не в отдельном контейнере.
- [Живые рекомендации](services/api-gateway/README.md#живые-рекомендации-по-grpc): Gateway → Scenario Discovery → News Parser по gRPC. Discovery формулирует гипотезы через HTTP LLM Gateway. По умолчанию карточки доступны для просмотра. Для утверждённой гипотезы [Scenario Agent](services/scenario-agent/README.md) связывает портфель, локальный архив, допущенные модули и отчёт «база против стресса». Simulation Service сохраняет полный отчёт в своей PostgreSQL до ответа; API возвращает `runId`. Для БД отчётов нужен `RUN_RESULTS_DB_PASSWORD` в корневом `.env`. Реальный приёмочный прогон ещё не проверен.
- Market Data обновляет архив отдельной командой. В рабочем контуре Simulation Service компилирует обе ветки, сверяет требования с утверждёнными привязками и запрашивает один общий снимок по внутреннему gRPC. Scenario Agent проверяет доступность архива по API, не монтируя его.
- [Единый каталог модулей](services/module-registry/modules/README.md) описывает локальные версии, не заменяя допуск через Registry. Ормуз — сценарий применения, а не категория модулей.

### Границы [целевой схемы](docs/scheme.drawio)

- [Portfolio](services/portfolio/README.md) выдаёт один снимок по gRPC. Обновление из T-Invest выполняется отдельно, с публикацией нового ID и SHA‑256.
- [Company Profiler](services/company-profiler/README.md) отвечает Discovery по gRPC, хранит версии в собственной PostgreSQL и получает метаданные акций через `ShareBy` при явном обогащении. Факторы из публичных источников проверяет оператор.
- [Simulation Service](services/scenario-agent/README.md) вызывает `BuildScenario` у Scenario Agent. Для недостающей роли Agent автоматически вызывает Builder и независимый Review. После успешной проверки точная версия сразу используется в исходном прогоне; ручное одобрение нужно только для переиспользования в следующих.

Сквозной запуск в Docker с живыми источниками и пользовательским портфелем остаётся приёмочным шагом. Локальные прогоны с фикстурами не подтверждают наличие нужных провайдерских данных.
