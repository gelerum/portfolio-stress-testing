# Simulation Service

Здесь находится текущий MVP: пакет `src/t_simulation/`, пример запуска `main.py` и локальные отчёты в `runs/`.

Из корня репозитория:

```sh
uv run --directory services/simulation main.py
```

Токен берётся из переменной окружения `T_INVEST_TOKEN` или из `.env` в репозитории. Прогон сохраняет `run.json`, `daily.csv`, `positions.csv` и графики в `services/simulation/runs/`. Каталог результатов не входит в Git.

Для запуска с `--snapshot` исходный ряд Brent должен быть собран из ALFRED на дату оценки. Снимки, где доступность Brent определялась по правилу «дата плюс день», нужно пересобрать.

Целевая архитектура: [scheme.drawio](../../docs/scheme.drawio).
