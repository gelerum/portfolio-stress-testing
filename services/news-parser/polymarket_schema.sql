-- Shared news PostgreSQL: full Polymarket archive plus selection state.
-- Synthetic market questions are also inserted into news/news_revisions by polymarket.py;
-- the unchanged Alpha embedder populates news_embeddings for those revisions.
BEGIN;

CREATE TABLE IF NOT EXISTS polymarket_events (
  event_id text PRIMARY KEY,
  payload jsonb NOT NULL,
  in_feed boolean NOT NULL,
  last_seen timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS polymarket_events_feed_idx ON polymarket_events(in_feed) WHERE in_feed;

CREATE TABLE IF NOT EXISTS polymarket_sync_state (
  id integer PRIMARY KEY CHECK (id = 1),
  finished timestamptz NOT NULL
);

CREATE TABLE IF NOT EXISTS polymarket_rotation (
  key text PRIMARY KEY,
  last_round bigint NOT NULL CHECK (last_round > 0)
);

COMMIT;
