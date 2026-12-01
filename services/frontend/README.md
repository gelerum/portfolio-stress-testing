# Стресс-тест портфеля MOEX

## Запуск через Compose

Из корня репозитория (Linux, Docker Compose v2):

```sh
DEMO_UID="$(id -u)" DEMO_GID="$(id -g)" docker compose --env-file /dev/null up --build
```

Откройте <http://localhost:8080>. `--env-file /dev/null` не загружает корневой `.env`. Порт можно изменить через `FRONTEND_PORT`. Gateway доступен только внутри сети Compose.

По умолчанию Gateway получает `legacy/research_v2/core/snapshots/2026-11-20` как том только на чтение. CSV не входят в Git: на чистом клоне получите согласованный снимок у команды и передайте его каталог (с `manifest.json` и всеми CSV) через `SIM_SNAPSHOT_HOST_DIR`. `/snapshot` — путь внутри контейнера, не на хосте. Пользователь контейнера должен иметь права на чтение каталога и файлов. При отсутствии или повреждении файлов карточка сообщает о недоступности данных.

## Живые гипотезы Scenario Discovery

После настройки [News Parser и LLM Gateway](../api-gateway/README.md#живые-рекомендации-по-grpc) запустите из корня:

```sh
docker compose --env-file services/news-parser/.env \
  --profile llm --profile discovery --profile recommendations up --build frontend-recommendations
```

Откройте <http://localhost:8081> и перейдите в **Стресс-тест портфеля**. Карточки используют портфель из `DISCOVERY_PORTFOLIO_HOST_PATH` (по умолчанию учебный), а не иллюстративный брокерский экран. Порт меняется через `RECOMMENDATIONS_FRONTEND_PORT`. Этот режим только показывает гипотезы, не запускает расчёт и не подменяет данные демо. Для Vite используйте `API_GATEWAY_URL=http://127.0.0.1:8001 npm run dev` с запущенным `recommendations-gateway`.

## Rootless Podman

Из корня репозитория:

```sh
export PODMAN_USERNS=keep-id DEMO_UID="$(id -u)" DEMO_GID="$(id -g)"
export SIM_SNAPSHOT_HOST_DIR="$PWD/legacy/research_v2/core/snapshots/2026-11-20"
test -r "$SIM_SNAPSHOT_HOST_DIR/manifest.json" && podman-compose --env-file /dev/null up --build
```

На хосте с enforcing SELinux при необходимости задайте `SIM_SNAPSHOT_MOUNT_MODE=ro,Z` перед запуском: это добавит флаг `Z` для выделенного каталога снимка (Podman изменит его SELinux-метку).

## Запуск без Docker

Терминал 1, из корня:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=legacy/research_v2/core python3 services/api-gateway/gateway.py
```

Терминал 2, из корня:

```sh
cd services/frontend
npm ci
npm run build
npm run preview
```

Откройте <http://localhost:4173>. Для разработки можно использовать `npm run dev` вместо сборки и предпросмотра. Оба режима проксируют `/api` на локальный Gateway (порт 8000).

## Что работает

Главный экран — макет Android-приложения. Откройте **Портфель → Аналитика → Риск портфеля → Стресс-тест портфеля**. Балансы, бумага и графики обычного портфеля иллюстративные; стресс-тест использует отдельный расчётный демопортфель. Торговые и социальные функции не подключены.

- `GET /api/v1/scenarios` — фиксированная демонстрационная подборка и контекст демопортфеля. Нет персонального ранжирования или подключения брокерского счёта.
- `POST /api/v1/runs` — Gateway при каждом запуске вызывает `tsim2.engine.simulate` на офлайн-снимке. Синхронно возвращает сравнимые траектории, итог к базе, худшее отставание, вклады и покрытие. Без очереди, истории или сохранённых отчётов. Сценарий определяется парой `portfolioSnapshotId` + `scenarioId`.
- Свободный текст пока не поддерживается. UI не отправляет его; прямой запрос с `portfolioSnapshotId` + `description` получает `422 unsupported_scenario`.
- На указанном снимке итог к базе на 10.03.2026 — −12,61 ₽ (−0,085%), худшее отставание — −12,63 ₽ на 02.03.2026. Условный результат модели, не прогноз или торговая рекомендация.
