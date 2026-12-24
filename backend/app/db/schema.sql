CREATE TABLE IF NOT EXISTS shipments (
    awb TEXT PRIMARY KEY,
    ndr_id TEXT NOT NULL,
    brand TEXT NOT NULL,
    reason_code TEXT NOT NULL,
    attempt_no INT NOT NULL DEFAULT 1,
    state TEXT NOT NULL DEFAULT 'OPEN',          -- OPEN | IN_PROGRESS | RESOLVED | RTO | ESCALATED | OPTED_OUT
    version INT NOT NULL DEFAULT 1,             -- monotonic lock guard against stale reverts
    opted_out BOOLEAN NOT NULL DEFAULT FALSE,
    human_takeover BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS conversations (
    conversation_id TEXT PRIMARY KEY,
    awb TEXT NOT NULL REFERENCES shipments(awb) ON DELETE CASCADE,
    language TEXT NOT NULL DEFAULT 'en',
    status TEXT NOT NULL DEFAULT 'ACTIVE',
    reminder_sent BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS messages (
    msg_id BIGSERIAL PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(conversation_id) ON DELETE CASCADE,
    role TEXT NOT NULL,                         -- AGENT | CUSTOMER | OPS
    redacted_text TEXT NOT NULL,                -- never store raw PII here
    intent TEXT,
    confidence NUMERIC(4,3),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS tms_idempotency (
    idempotency_key TEXT PRIMARY KEY,
    awb TEXT NOT NULL REFERENCES shipments(awb) ON DELETE CASCADE,
    action TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    state TEXT NOT NULL,                        -- IN_FLIGHT | COMMITTED | RECONCILED
    response_snapshot JSONB,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS timeline_events (
    event_id BIGSERIAL PRIMARY KEY,
    awb TEXT NOT NULL REFERENCES shipments(awb) ON DELETE CASCADE,
    event_type TEXT NOT NULL,
    idempotency_key TEXT,
    tms_status TEXT,
    payload_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_timeline_awb_ts ON timeline_events(awb, created_at DESC);