BEGIN;

-- Версия источника относится к одному ряду из каталога Market Data.
-- Используем код выпуска, если поставщик его отдаёт. Для исправленной
-- версии с тем же кодом источник получает отдельный ключ версии.
CREATE TABLE IF NOT EXISTS source_versions (
    series_id text NOT NULL CHECK (btrim(series_id) <> ''),
    version_key text NOT NULL CHECK (btrim(version_key) <> ''),
    provider text NOT NULL,
    source_url text NOT NULL,
    unit text NOT NULL,
    frequency text NOT NULL,
    published_at date,
    fetched_at timestamptz NOT NULL DEFAULT now(),
    params jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(params) = 'object'),
    PRIMARY KEY (series_id, version_key)
);

CREATE INDEX IF NOT EXISTS source_versions_series_publication_idx
    ON source_versions (series_id, published_at DESC NULLS LAST);

-- Дата наблюдения и дата, с которой именно эта версия значения известна.
-- Для выпуска STEO выбираем одну версию целиком до отбора наблюдений.
-- При чтении на as_of учитываем дату выпуска и дату доступности строки.
CREATE TABLE IF NOT EXISTS observations (
    series_id text NOT NULL,
    version_key text NOT NULL,
    observed_on date NOT NULL,
    available_at date NOT NULL,
    value double precision NOT NULL
        CHECK (value > '-Infinity'::double precision AND value < 'Infinity'::double precision),
    PRIMARY KEY (series_id, version_key, observed_on),
    FOREIGN KEY (series_id, version_key)
        REFERENCES source_versions (series_id, version_key),
    CHECK (observed_on <= available_at)
);

-- Сохраняем точный ответ Market Data. Каждый запуск ссылается на снимок
-- по snapshot_id и может повторно использовать те же входные значения.
CREATE TABLE IF NOT EXISTS market_snapshots (
    snapshot_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    start_date date NOT NULL,
    through_date date NOT NULL,
    as_of date NOT NULL,
    payload jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (start_date <= through_date AND through_date <= as_of),
    CHECK ((
        jsonb_typeof(payload) = 'object'
        AND jsonb_typeof(payload -> 'series') = 'object'
        AND payload ->> 'start' = to_char(start_date, 'YYYY-MM-DD')
        AND payload ->> 'through' = to_char(through_date, 'YYYY-MM-DD')
        AND payload ->> 'as_of' = to_char(as_of, 'YYYY-MM-DD')
    ) IS TRUE)
);

COMMIT;
