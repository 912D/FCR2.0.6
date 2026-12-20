-- demo pack 的业务表：订单
-- 只描述"用户数据"，系统表（_meta/tables/records/runs/steps）由 A3 的迁移统一建。
CREATE TABLE IF NOT EXISTS orders (
    id       INTEGER PRIMARY KEY,
    amount   REAL    NOT NULL DEFAULT 0,
    vip      INTEGER NOT NULL DEFAULT 0 CHECK (vip IN (0, 1)),
    region   TEXT,
    status   TEXT    NOT NULL DEFAULT 'draft',
    discount REAL    NOT NULL DEFAULT 1.0 CHECK (discount >= 0),
    tier     TEXT
);
