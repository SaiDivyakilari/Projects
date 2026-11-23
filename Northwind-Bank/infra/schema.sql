-- Northwind Bank — Internal Operations Assistant
-- PostgreSQL schema. Safe to re-run: every statement uses IF NOT EXISTS.
-- Applied by scripts/init_db.py.

-- ---------------------------------------------------------------------------
-- Roles, lowest to highest access:  teller < ops_officer < compliance
-- A user can see a document when their role rank >= the document's min_role rank.
-- ---------------------------------------------------------------------------


-- ---------------------------------------------------------------------------
-- documents: registry of every source document (one row per document)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS documents (
    doc_id          TEXT PRIMARY KEY,                -- e.g. 'NB-POL-001'
    title           TEXT        NOT NULL,            -- 'Personal Loan Product Policy'
    doc_type        TEXT        NOT NULL
                    CHECK (doc_type IN ('policy', 'circular', 'sop', 'runbook', 'fee_schedule', 'compliance')),
    owner           TEXT,                            -- 'Retail Lending'
    version         TEXT        NOT NULL,            -- '4.2'
    effective_date  DATE        NOT NULL,
    min_role        TEXT        NOT NULL
                    CHECK (min_role IN ('teller', 'ops_officer', 'compliance')),
    classification  TEXT        NOT NULL DEFAULT 'internal'
                    CHECK (classification IN ('internal', 'restricted')),
    s3_key          TEXT        NOT NULL UNIQUE,     -- 'corpus/NB-POL-001_personal_loans.pdf'
    status          TEXT        NOT NULL DEFAULT 'uploaded'
                    CHECK (status IN ('uploaded', 'processing', 'ready', 'failed')),
    chunk_count     INTEGER     NOT NULL DEFAULT 0,
    error           TEXT,                            -- last ingestion error, if status = 'failed'
    uploaded_by     TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_documents_status ON documents (status);


-- ---------------------------------------------------------------------------
-- document_supersessions: which sections of a document a newer one replaces
-- e.g. NB-CIR-2026-04 supersedes NB-POL-001 sections {3.2, 5.1} only.
-- sections = NULL means the whole document is superseded.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS document_supersessions (
    superseding_doc_id  TEXT    NOT NULL REFERENCES documents (doc_id) ON DELETE CASCADE,
    superseded_doc_id   TEXT    NOT NULL REFERENCES documents (doc_id) ON DELETE CASCADE,
    sections            TEXT[],                      -- {'3.2','5.1'}; NULL = entire document
    effective_date      DATE    NOT NULL,
    PRIMARY KEY (superseding_doc_id, superseded_doc_id),
    CHECK (superseding_doc_id <> superseded_doc_id)
);

CREATE INDEX IF NOT EXISTS idx_supersessions_superseded
    ON document_supersessions (superseded_doc_id);


-- ---------------------------------------------------------------------------
-- chat_messages: conversation history, used for memory (last MEMORY_TURNS turns)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS chat_messages (
    id               BIGSERIAL   PRIMARY KEY,
    conversation_id  UUID        NOT NULL,
    user_id          TEXT        NOT NULL,
    user_role        TEXT        NOT NULL
                     CHECK (user_role IN ('teller', 'ops_officer', 'compliance')),
    sender           TEXT        NOT NULL
                     CHECK (sender IN ('user', 'assistant')),
    content          TEXT        NOT NULL,
    citations        JSONB       NOT NULL DEFAULT '[]'::jsonb,  -- [{"doc_id":"NB-POL-001","section":"3.2","page":2}]
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_chat_messages_conversation
    ON chat_messages (conversation_id, created_at);


-- ---------------------------------------------------------------------------
-- approvals: answers held for human review (HITL) before reaching the user
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS approvals (
    id               BIGSERIAL   PRIMARY KEY,
    conversation_id  UUID        NOT NULL,
    message_id       BIGINT      REFERENCES chat_messages (id) ON DELETE SET NULL,  -- the user question
    requested_by     TEXT        NOT NULL,
    requested_role   TEXT        NOT NULL
                     CHECK (requested_role IN ('teller', 'ops_officer', 'compliance')),
    question         TEXT        NOT NULL,
    draft_answer     TEXT        NOT NULL,
    citations        JSONB       NOT NULL DEFAULT '[]'::jsonb,
    reason           TEXT        NOT NULL,           -- why it was held, e.g. 'fee waiver request'
    status           TEXT        NOT NULL DEFAULT 'pending'
                     CHECK (status IN ('pending', 'approved', 'rejected')),
    reviewer         TEXT,
    review_note      TEXT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    decided_at       TIMESTAMPTZ,
    CHECK ((status = 'pending') = (decided_at IS NULL))   -- decided rows must have a timestamp
);

CREATE INDEX IF NOT EXISTS idx_approvals_status ON approvals (status, created_at);


-- ---------------------------------------------------------------------------
-- feedback: thumbs up / down on assistant answers
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS feedback (
    id          BIGSERIAL   PRIMARY KEY,
    message_id  BIGINT      NOT NULL REFERENCES chat_messages (id) ON DELETE CASCADE,
    user_id     TEXT        NOT NULL,
    rating      SMALLINT    NOT NULL CHECK (rating IN (-1, 1)),   -- -1 = down, 1 = up
    comment     TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (message_id, user_id)                                   -- one vote per user per answer
);


-- ---------------------------------------------------------------------------
-- audit_events: append-only log of who did what
-- Never UPDATE or DELETE rows here.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS audit_events (
    id               BIGSERIAL   PRIMARY KEY,
    event_type       TEXT        NOT NULL,   -- 'chat', 'guardrail_block', 'approval_decision', 'upload', 'ingest'
    actor            TEXT        NOT NULL,   -- user id, or 'system' for the worker
    actor_role       TEXT,
    conversation_id  UUID,
    doc_id           TEXT,
    details          JSONB       NOT NULL DEFAULT '{}'::jsonb,  -- retrieved chunk ids, guardrail reason, etc.
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_audit_events_created ON audit_events (created_at);
CREATE INDEX IF NOT EXISTS idx_audit_events_type    ON audit_events (event_type, created_at);
CREATE INDEX IF NOT EXISTS idx_audit_events_actor   ON audit_events (actor, created_at);
