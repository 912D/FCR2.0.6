-- MixAI 2.0 · SQLite schema（契约规范 v1.0 第 4 节）
-- 由 mixai.db.migrate.ensure_schema(conn) 执行；语句必须保持幂等。

CREATE TABLE IF NOT EXISTS _meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS tables (
    id          TEXT PRIMARY KEY,
    name        TEXT,
    schema_json TEXT
);

CREATE TABLE IF NOT EXISTS records (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    table_id   TEXT NOT NULL REFERENCES tables(id) ON DELETE CASCADE,
    data_json  TEXT NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    id         TEXT PRIMARY KEY,
    started_at REAL,
    pack       TEXT,
    status     TEXT
);

CREATE TABLE IF NOT EXISTS steps (
    run_id      TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    seq         INTEGER NOT NULL,
    rule_id     TEXT,
    action      TEXT NOT NULL,
    detail_json TEXT,
    state_json  TEXT
);

-- 按表取记录 / 按 run 回放
CREATE INDEX IF NOT EXISTS idx_records_table_id ON records(table_id);
CREATE INDEX IF NOT EXISTS idx_steps_run_id ON steps(run_id);

-- steps 以 (run_id, seq) 唯一，保证 add_steps 可幂等重放
CREATE UNIQUE INDEX IF NOT EXISTS idx_steps_run_seq ON steps(run_id, seq);
