# Новостной парсер и Polymarket

Рабочий парсер Alpha перенесён в `services/news-parser/`; сервис модели — в `services/news-embeddings/`. Парсер повторно просматривает источники за последние 7 дней, сохраняет публикации по источникам, создаёт ревизии при изменении текста и исключает точные дубли из векторизации. После сбора он отправляет отсутствующие векторы актуальных ревизий в Qwen3-Embedding-0.6B пакетами до 8 текстов и пишет нормализованные 1024-мерные векторы в `news_embeddings`. Как в Alpha, бюджет фазы векторизации по умолчанию — 20 минут, пауза **после** прохода — 30 минут. Обработка оставшихся ревизий продолжится в следующем проходе. `run_parser.py --once` выполняет один цикл.

## Общая БД

`news-db` — PostgreSQL с pgvector. При инициализации нового тома применяется `schema.sql`. Разовый сервис `news-schema` применяет идемпотентную миграцию `polymarket_schema.sql` и к новому, и к существующему тому; удалять том не нужно.

`polymarket-parser` каждые 30 минут проверяет до 50 открытых геополитических событий Gamma API по объёму. Последние полные ответы по событиям и их рынкам, состояние ленты и ротация хранятся **в той же PostgreSQL**. Выпавшие из ленты события остаются в архиве. При временной ошибке Gamma API используется предыдущая успешная лента. SQLite больше не используется для Polymarket; данные старого `polymarket-history.sqlite3` автоматически не импортируются.

Вопросы активных, ещё не истёкших рынков сохраняются в `news` и `news_revisions` с явной пометкой **гипотеза рынка, не свершившееся событие**. Они проходят через тот же Alpha-эмбеддер и поиск, что и публикации. Идентификатор записи привязан к рынку; исправление текста создаёт ревизию, повторный сбор того же текста — нет. Сырые ответы API остаются в `polymarket_events`; цены и вероятности не включаются в текст для эмбеддинга.

## Запуск

```sh
# Сначала создать services/news-parser/.env по .env.example и задать пароль.
docker compose --env-file services/news-parser/.env --profile discovery up -d --build news-parser polymarket-parser news-ranker
```

Для запуска на хосте: `uv sync --project services/news-parser --locked`. Задайте `DATABASE_URL` к PostgreSQL с применёнными SQL-файлами и `EMBEDDING_BASE_URL` к сервису модели. `polymarket.py --watch` использует `POLYMARKET_DATABASE_URL`, `DISCOVERY_NEWS_DSN` или `DATABASE_URL`. Процесс `news_rpc.py` использует `DATABASE_URL`, `EMBEDDING_BASE_URL` и `NEWS_PARSER_RPC_TOKEN`; он предоставляет поиск по общему индексу и подбор открытых рынков. В Compose это `news-rpc:50055`, на хосте — `127.0.0.1:50055`. Для ручного запуска из корня добавьте `proto/` в `PYTHONPATH`. Для автономного **новостного** сбора без PostgreSQL запустите `python services/news-parser/collect_news.py --local --watch`: этот режим обновляет `data/latest.json` и не сохраняет Polymarket локально.

Интеграционный тест (создаёт временную схему; используйте тестовую БД): `NEWS_PARSER_TEST_DSN=… uv run --project services/news-parser --locked pytest services/news-parser/tests`.
