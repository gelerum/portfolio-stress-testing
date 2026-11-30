# Шаблон подключения источника

Если нужный ряд доступен через существующий загрузчик, добавьте запись в `CATALOG` и проверьте её через `get_market_data()`. Для нового формата ответа или способа загрузки добавьте функцию в `loaders.py`.

## Запись в каталоге

Скопируйте запись в `CATALOG` в [catalog.py](catalog.py). Ниже условный пример одного выпуска с месячными данными.

```python
"example.monthly_supply": {
    "provider": "example",
    "source_url": "https://example.org/monthly-supply.csv",
    "description": "Месячный объём предложения нефти",
    "unit": "mb/d",
    "frequency": "monthly",
    "published_at": date(2026, 2, 10),
    "params": {"column": "supply"},
},
```

Укажите ссылку первоисточника, единицу измерения и код показателя или столбца. В описании уточните, что именно измеряет ряд. Загрузчик приводит значения к указанной единице. Для месячных и квартальных наблюдений датой служит первый день периода. Если источник требует ключ, загрузчик читает его из окружения или из локального `.env` сервиса.

## Загрузка и даты доступности

Для обычного CSV с колонками `date` и `supply` добавьте эту функцию в `loaders.py` и импортируйте `csv`.

```python
def _load_example(series):
    """Читает даты и значения из CSV поставщика."""
    column = series["params"]["column"]
    with urlopen(series["source_url"], timeout=20) as response:
        content = response.read().decode("utf-8-sig")

    reader = csv.DictReader(io.StringIO(content))
    if not {"date", column}.issubset(reader.fieldnames or []):
        raise ValueError("В CSV отсутствует столбец даты или значения.")

    points = []
    for row in reader:
        if row[column] in {"", "."}:
            continue
        day = date.fromisoformat(row["date"])
        points.append((day, float(row[column])))
    return points
```

Зарегистрируйте функцию в `_load_points()` перед обработкой неизвестного поставщика.

```python
if provider == "example":
    return _load_example(series)
```

Выберите правило доступности, подтверждённое источником.

- Если у всего файла одна дата выпуска, укажите `published_at` в каталоге. Для данных, доступных в день наблюдения, достаточно пары `(date, value)`.
- Если поставщик публикует версии файла, выбирайте в `get_series()` выпуск, доступный к `as_of`, и передавайте в снимок ссылку и дату публикации. Пример есть в [steo_releases.py](steo_releases.py).
- Если у значений свои даты публикации или пересмотры, выбирайте версию на `as_of` и передавайте из загрузчика тройки `(date, value, available_at)` в `load_observations()`. Пример есть в [alfred_data.py](alfred_data.py).

## Проверка перед добавлением

- Сверьте несколько значений, единицы и даты с первоисточником.
- Проверьте `list_series()` и `get_market_data()` с новым идентификатором. В снимке должны быть правильные значения, даты доступности и ссылка на источник.
- Вызовите `check_coverage()` до и после публикации. Для примера выше на 9 февраля ожидается `not_yet_published`, а на 10 февраля при наличии наблюдений — `available`.
- Проверьте пустой диапазон и сбой источника. `check_coverage()` должен возвращать `no_data_as_of` для пустого результата и `source_error` для сбоя. Проверьте, что дубликаты дат, `NaN` и бесконечные значения приводят к ошибке загрузки.
