-- telegram-observation schema
CREATE TABLE groups (
    group_peer TEXT PRIMARY KEY,
    handle TEXT,
    group_name TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    last_success_at TEXT,
    last_message_id TEXT,
    last_message_time TEXT,
    last_message_count INTEGER NOT NULL DEFAULT 0,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    last_status TEXT,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE messages (
    group_peer TEXT NOT NULL,
    message_id TEXT NOT NULL,
    sender_peer TEXT,
    sender TEXT,
    message_time TEXT,
    text TEXT NOT NULL,
    mentions_json TEXT NOT NULL DEFAULT '[]',
    context_json TEXT NOT NULL DEFAULT '[]',
    source_file TEXT,
    collected_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, processed INTEGER NOT NULL DEFAULT 0, retry_count INTEGER NOT NULL DEFAULT 0, next_attempt_at TEXT NOT NULL DEFAULT '1970-01-01 00:00:00', last_error TEXT NOT NULL DEFAULT '', dead_letter INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (group_peer, message_id, sender_peer)
);

CREATE TABLE scan_runs (
    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    collector TEXT NOT NULL,
    status TEXT NOT NULL,
    groups_seen INTEGER NOT NULL DEFAULT 0,
    messages_seen INTEGER NOT NULL DEFAULT 0,
    fresh_messages INTEGER NOT NULL DEFAULT 0,
    details_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE contacts (
    sender_peer TEXT PRIMARY KEY,
    display_name TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'contacted',
    last_contacted_at TEXT,
    notes TEXT NOT NULL DEFAULT ''
, identity_key TEXT);

CREATE TABLE jev_results (
    group_peer TEXT NOT NULL,
    message_id TEXT NOT NULL,
    sender_peer TEXT,
    model TEXT,
    answers_json TEXT NOT NULL,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    estimated_usd REAL NOT NULL DEFAULT 0,
    classified_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (group_peer, message_id, sender_peer)
);

CREATE TABLE observer_outbox (
    group_peer TEXT NOT NULL,
    message_id TEXT NOT NULL,
    sender_peer TEXT NOT NULL,
    result_json TEXT NOT NULL,
    recommended INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (group_peer, message_id, sender_peer)
);

CREATE TABLE sender_posts (
    group_peer TEXT NOT NULL,
    message_id TEXT NOT NULL,
    sender_peer TEXT NOT NULL,
    sender TEXT NOT NULL DEFAULT '',
    group_name TEXT,
    message_time TEXT,
    text TEXT NOT NULL,
    product TEXT,
    tier TEXT,
    relevance REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (group_peer, message_id, sender_peer)
);

CREATE TABLE sender_profiles (
    sender_peer TEXT PRIMARY KEY,
    display_names_json TEXT NOT NULL DEFAULT '[]',
    groups_json TEXT NOT NULL DEFAULT '[]',
    products_json TEXT NOT NULL DEFAULT '[]',
    first_seen_at TEXT,
    last_seen_at TEXT,
    procurement_posts INTEGER NOT NULL DEFAULT 0,
    priority_posts INTEGER NOT NULL DEFAULT 0,
    verification_posts INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE jev_cache (
    cache_key TEXT PRIMARY KEY,
    model TEXT NOT NULL,
    answers_json TEXT NOT NULL,
    usage_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE jev_usage (
    usage_id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_peer TEXT NOT NULL,
    message_id TEXT NOT NULL,
    sender_peer TEXT NOT NULL,
    model TEXT NOT NULL,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    estimated_usd REAL NOT NULL,
    recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE jev_usage_requests (
    cache_key TEXT PRIMARY KEY,
    model TEXT NOT NULL,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    estimated_usd REAL NOT NULL,
    recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE llm_reviews (
    group_peer TEXT NOT NULL, message_id TEXT NOT NULL, sender_peer TEXT NOT NULL,
    purchase_intent_score REAL NOT NULL, decision TEXT NOT NULL CHECK(decision IN ('lead','not_lead','uncertain')),
    reason TEXT NOT NULL, evidence TEXT NOT NULL, reviewer TEXT NOT NULL,
    reviewed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, ccmax_fit TEXT,
    PRIMARY KEY(group_peer, message_id, sender_peer));

CREATE TABLE review_queue (
    group_peer TEXT NOT NULL,
    message_id TEXT NOT NULL,
    sender_peer TEXT NOT NULL,
    purchase_intent_score REAL NOT NULL CHECK(purchase_intent_score > 0.5 AND purchase_intent_score <= 1),
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','running','completed')) DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(group_peer, message_id, sender_peer)
);
CREATE INDEX idx_review_queue_pending
    ON review_queue(status, purchase_intent_score DESC, created_at);
