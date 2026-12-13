-- Applied at startup by the API and the jobs (idempotent).

CREATE TABLE IF NOT EXISTS versions (
    id            TEXT PRIMARY KEY,               -- vYYYYMMDD_HHMMSS
    name          TEXT NOT NULL,                  -- baseline | rag-v1 | rag-v2
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    config        JSONB NOT NULL,
    metrics       JSONB NOT NULL DEFAULT '{}'::jsonb,
    decision      JSONB NOT NULL DEFAULT '{}'::jsonb,
    artifact_uri  TEXT NOT NULL,
    is_active     BOOLEAN NOT NULL DEFAULT false,
    activated_at  TIMESTAMPTZ
);
-- At most one active version.
CREATE UNIQUE INDEX IF NOT EXISTS versions_one_active ON versions (is_active) WHERE is_active;

CREATE TABLE IF NOT EXISTS requests (
    id                 BIGSERIAL PRIMARY KEY,
    ts                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    version_id         TEXT,
    question           TEXT NOT NULL,
    answer             TEXT,
    abstained          BOOLEAN,
    abstain_reason     TEXT,
    top_score          REAL,
    latency_ms         INTEGER,
    prompt_tokens      INTEGER,
    completion_tokens  INTEGER,
    status             TEXT NOT NULL,             -- ok | busy | error
    ollama_replica     TEXT,
    api_pod            TEXT
);
CREATE INDEX IF NOT EXISTS requests_ts ON requests (ts);

CREATE TABLE IF NOT EXISTS retrievals (
    request_id  BIGINT NOT NULL REFERENCES requests (id) ON DELETE CASCADE,
    rank        SMALLINT NOT NULL,
    chunk_id    INTEGER NOT NULL,
    rel         TEXT NOT NULL,
    anchor      TEXT,
    score       REAL NOT NULL,
    PRIMARY KEY (request_id, rank)
);

CREATE TABLE IF NOT EXISTS evaluations (
    version_id     TEXT NOT NULL REFERENCES versions (id) ON DELETE CASCADE,
    run            SMALLINT NOT NULL,
    question_id    TEXT NOT NULL,
    question_type  TEXT NOT NULL,
    answer         TEXT,
    answer_sha256  TEXT NOT NULL,
    abstained      BOOLEAN,
    abstain_reason TEXT,
    top_score      REAL,
    latency_ms     INTEGER,
    score          SMALLINT,                      -- rubric 0/1/2, filled after grading
    PRIMARY KEY (version_id, run, question_id)
);

-- Grading cache: one human grade per distinct answer text.
CREATE TABLE IF NOT EXISTS grades (
    question_id    TEXT NOT NULL,
    answer_sha256  TEXT NOT NULL,
    score          SMALLINT NOT NULL CHECK (score BETWEEN 0 AND 2),
    citation_ok    BOOLEAN,
    grader         TEXT NOT NULL,
    ts             TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (question_id, answer_sha256)
);
