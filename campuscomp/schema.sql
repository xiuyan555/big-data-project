-- 赛知 CampusComp AI 数据库结构
-- 课程演示使用 SQLite；数据库文件默认位于 data/app.db。
-- 说明：user 表按课程要求命名；SQLite 支持该名称。

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS "user" (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    username        TEXT NOT NULL UNIQUE,
    password_hash   TEXT NOT NULL,
    role            TEXT NOT NULL DEFAULT 'student' CHECK (role IN ('student', 'admin')),
    display_name    TEXT NOT NULL DEFAULT '',
    grade           TEXT,
    major           TEXT,
    skills          TEXT NOT NULL DEFAULT '[]',
    interest_tracks TEXT NOT NULL DEFAULT '[]',
    experience       TEXT,
    certificates     TEXT NOT NULL DEFAULT '[]',
    competition_goals TEXT NOT NULL DEFAULT '[]',
    weekly_hours     TEXT,
    team_preference  TEXT,
    preferred_levels TEXT NOT NULL DEFAULT '[]',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS competition (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    title                 TEXT NOT NULL,
    organizer             TEXT,
    category              TEXT NOT NULL DEFAULT '其他',
    tags                  TEXT NOT NULL DEFAULT '[]',
    summary               TEXT,
    registration_start    TEXT,
    registration_deadline TEXT,
    registration_url      TEXT,
    event_start           TEXT,
    event_end             TEXT,
    detail_url            TEXT NOT NULL UNIQUE,
    official_url          TEXT,
    detail_content        TEXT,
    source_name           TEXT NOT NULL,
    source_url            TEXT,
    published_at          TEXT,
    fetched_at            TEXT NOT NULL,
    is_demo               INTEGER NOT NULL DEFAULT 0,
    review_status         TEXT NOT NULL DEFAULT 'approved' CHECK (review_status IN ('pending', 'approved', 'rejected')),
    version               INTEGER NOT NULL DEFAULT 1,
    evidence_json         TEXT NOT NULL DEFAULT '{}',
    created_at            TEXT NOT NULL,
    updated_at            TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_competition_category
    ON competition (category);
CREATE INDEX IF NOT EXISTS idx_competition_deadline
    ON competition (registration_deadline);

-- 学生-赛事订阅关系；同一个用户对同一赛事只保留一条关系。
CREATE TABLE IF NOT EXISTS subscribe (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id        INTEGER NOT NULL,
    competition_id INTEGER NOT NULL,
    created_at     TEXT NOT NULL,
    UNIQUE (user_id, competition_id),
    FOREIGN KEY (user_id) REFERENCES "user" (id) ON DELETE CASCADE,
    FOREIGN KEY (competition_id) REFERENCES competition (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_subscribe_user
    ON subscribe (user_id);
CREATE INDEX IF NOT EXISTS idx_subscribe_competition
    ON subscribe (competition_id);

-- 站内通知：新赛事、截止提醒、系统消息。
CREATE TABLE IF NOT EXISTS notification (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id        INTEGER NOT NULL,
    competition_id INTEGER,
    type           TEXT NOT NULL DEFAULT 'system',
    title          TEXT NOT NULL,
    content        TEXT NOT NULL,
    link           TEXT,
    is_read        INTEGER NOT NULL DEFAULT 0,
    read_at        TEXT,
    dedupe_key     TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    UNIQUE (user_id, dedupe_key),
    FOREIGN KEY (user_id) REFERENCES "user" (id) ON DELETE CASCADE,
    FOREIGN KEY (competition_id) REFERENCES competition (id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_notification_user
    ON notification (user_id, is_read, created_at);

-- AI 推荐结果缓存：一个用户保存最近一次推荐；画像或赛事目录变化时自动失效。
CREATE TABLE IF NOT EXISTS recommendation_cache (
    user_id       INTEGER PRIMARY KEY,
    profile_hash  TEXT NOT NULL,
    catalog_hash  TEXT NOT NULL,
    provider      TEXT NOT NULL,
    model         TEXT,
    result_json   TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES "user" (id) ON DELETE CASCADE
);

-- 爬虫批次、逐行日志和原始解析记录，供管理员页面查看。
CREATE TABLE IF NOT EXISTS crawl_run (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    status          TEXT NOT NULL DEFAULT 'running',
    source_count    INTEGER NOT NULL DEFAULT 0,
    new_count       INTEGER NOT NULL DEFAULT 0,
    updated_count   INTEGER NOT NULL DEFAULT 0,
    duplicate_count INTEGER NOT NULL DEFAULT 0,
    error_count     INTEGER NOT NULL DEFAULT 0,
    trigger         TEXT NOT NULL DEFAULT 'manual',
    started_at      TEXT NOT NULL,
    finished_at     TEXT,
    message         TEXT
);

CREATE TABLE IF NOT EXISTS crawl_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id     INTEGER NOT NULL,
    level      TEXT NOT NULL DEFAULT 'info',
    message    TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES crawl_run (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_crawl_log_run
    ON crawl_log (run_id, id);

CREATE TABLE IF NOT EXISTS crawl_item (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id        INTEGER NOT NULL,
    source_id     TEXT NOT NULL,
    source_name   TEXT NOT NULL,
    title         TEXT,
    detail_url    TEXT,
    raw_json      TEXT NOT NULL,
    status        TEXT NOT NULL,
    error_message TEXT,
    created_at    TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES crawl_run (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_crawl_item_run
    ON crawl_item (run_id, id);

-- C2/C4：通知不可变版本、审核记录和多时间节点。
CREATE TABLE IF NOT EXISTS notice_version (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id       TEXT NOT NULL,
    canonical_url   TEXT NOT NULL,
    content_hash    TEXT NOT NULL,
    body            TEXT NOT NULL DEFAULT '',
    parser_version  TEXT NOT NULL DEFAULT '',
    captured_at     TEXT,
    normalized_json TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    UNIQUE (canonical_url, content_hash)
);

CREATE INDEX IF NOT EXISTS idx_notice_version_url
    ON notice_version (canonical_url, id);

CREATE TABLE IF NOT EXISTS notice_review (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    notice_version_id       INTEGER NOT NULL,
    competition_id          INTEGER,
    status                  TEXT NOT NULL DEFAULT 'pending'
                            CHECK (status IN ('pending', 'approved', 'rejected', 'superseded')),
    payload_json            TEXT NOT NULL,
    published_snapshot_json TEXT,
    reason                  TEXT,
    reviewer_id             INTEGER,
    reviewer_name           TEXT,
    reviewed_at             TEXT,
    supersedes_review_id    INTEGER,
    created_at              TEXT NOT NULL,
    FOREIGN KEY (notice_version_id) REFERENCES notice_version (id) ON DELETE CASCADE,
    FOREIGN KEY (competition_id) REFERENCES competition (id) ON DELETE SET NULL,
    FOREIGN KEY (reviewer_id) REFERENCES "user" (id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_notice_review_status
    ON notice_review (status, id);

CREATE TABLE IF NOT EXISTS competition_deadline (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    competition_id        INTEGER NOT NULL,
    kind                  TEXT NOT NULL,
    label                 TEXT NOT NULL DEFAULT '',
    scope                 TEXT NOT NULL DEFAULT '全部范围',
    precision             TEXT NOT NULL CHECK (precision IN ('datetime', 'date', 'unknown')),
    deadline_at           TEXT,
    deadline_date         TEXT,
    source_url            TEXT,
    evidence_json         TEXT NOT NULL DEFAULT '{}',
    previous_precision    TEXT,
    previous_deadline_at  TEXT,
    previous_deadline_date TEXT,
    created_at            TEXT NOT NULL,
    updated_at            TEXT NOT NULL,
    UNIQUE (competition_id, kind),
    FOREIGN KEY (competition_id) REFERENCES competition (id) ON DELETE CASCADE
);
