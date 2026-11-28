CREATE TABLE IF NOT EXISTS module_versions (
    module_id text NOT NULL CHECK (module_id ~ '^[A-Za-z_][A-Za-z0-9_.-]{0,63}$'),
    version integer NOT NULL CHECK (version > 0),
    yaml bytea NOT NULL CHECK (octet_length(yaml) BETWEEN 1 AND 262144),
    sha256 bytea GENERATED ALWAYS AS (sha256(yaml)) STORED,
    origin_run_id uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (module_id, version)
);

CREATE TABLE IF NOT EXISTS module_reviews (
    review_id uuid PRIMARY KEY,
    module_id text NOT NULL,
    version integer NOT NULL,
    reviewer text NOT NULL,
    passed boolean NOT NULL,
    evidence jsonb NOT NULL CHECK (jsonb_typeof(evidence) = 'object'),
    reviewed_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (module_id, version) REFERENCES module_versions,
    UNIQUE (module_id, version, review_id, passed)
);

CREATE TABLE IF NOT EXISTS module_approvals (
    module_id text NOT NULL,
    version integer NOT NULL,
    review_id uuid NOT NULL,
    passed boolean NOT NULL DEFAULT true CHECK (passed),
    approver text NOT NULL,
    approved_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (module_id, version),
    FOREIGN KEY (module_id, version, review_id, passed)
        REFERENCES module_reviews (module_id, version, review_id, passed)
);
