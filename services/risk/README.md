# Risk

`calculate_risk.py` — чистая Python-библиотека для максимальной потери от стартовой стоимости и квантили потерь по нескольким прогонам. Установлена как зависимость Simulation Service, а не запускается в собственном контейнере; квантили по множеству прогонов и сравнения с базой в `Run` пока нет.

```sh
uv sync --project services/risk --locked
uv run --project services/risk python -c 'from calculate_risk import calculate_risk; print(calculate_risk(100, [95, 97]))'
```

В `compose.yaml` отдельного сервиса Risk нет: он выполняется внутри контейнера Simulation Service, если в сценарии и результатах есть нужные поля. Для расчёта VaR требуются результаты нескольких отдельных прогонов.
