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
    school          TEXT,
    degree_level    TEXT,
    graduation_year TEXT,
    email           TEXT,
    email_enabled   INTEGER NOT NULL DEFAULT 1,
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
    eligibility_json      TEXT NOT NULL DEFAULT '{}',
    fetched_at            TEXT NOT NULL,
    is_demo               INTEGER NOT NULL DEFAULT 0,
    created_at            TEXT NOT NULL,
    updated_at            TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_competition_category
    ON competition (category);
CREATE INDEX IF NOT EXISTS idx_competition_deadline
    ON competition (registration_deadline);

-- 多截止项：一个赛事可以同时有报名、校内选拔、作品提交、比赛开始/结束等多个时间点。
-- precision: exact（精确到时刻）/ day（仅日期）/ month（仅月份）/ unknown（待确认）。
CREATE TABLE IF NOT EXISTS competition_deadline (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    competition_id INTEGER NOT NULL,
    kind           TEXT NOT NULL,
    label          TEXT NOT NULL,
    start_at       TEXT,
    due_at         TEXT,
    precision      TEXT NOT NULL DEFAULT 'day' CHECK (precision IN ('exact', 'day', 'month', 'unknown')),
    is_primary     INTEGER NOT NULL DEFAULT 0,
    evidence_text  TEXT,
    source_url     TEXT,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    UNIQUE (competition_id, kind, label),
    FOREIGN KEY (competition_id) REFERENCES competition (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_competition_deadline_due
    ON competition_deadline (due_at);
CREATE INDEX IF NOT EXISTS idx_competition_deadline_competition
    ON competition_deadline (competition_id);

-- 改期/时间调整记录：用于详情页“时间变更”和订阅者通知。
CREATE TABLE IF NOT EXISTS deadline_change (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    competition_id INTEGER NOT NULL,
    deadline_id    INTEGER,
    kind           TEXT NOT NULL DEFAULT 'registration',
    label          TEXT NOT NULL DEFAULT '',
    change_type    TEXT NOT NULL DEFAULT 'updated',
    old_start_at   TEXT,
    new_start_at   TEXT,
    old_due_at     TEXT,
    new_due_at     TEXT,
    reason         TEXT,
    detected_at    TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    FOREIGN KEY (competition_id) REFERENCES competition (id) ON DELETE CASCADE,
    FOREIGN KEY (deadline_id) REFERENCES competition_deadline (id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_deadline_change_competition
    ON deadline_change (competition_id, id DESC);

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
-- 推荐反馈与收藏：每个用户对每个赛事保留一行。
CREATE TABLE IF NOT EXISTS recommendation_feedback (
    user_id        INTEGER NOT NULL,
    competition_id INTEGER NOT NULL,
    feedback       TEXT CHECK (feedback IN ('like', 'dislike', 'applied', 'hidden')),
    is_favorite    INTEGER NOT NULL DEFAULT 0 CHECK (is_favorite IN (0, 1)),
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    PRIMARY KEY (user_id, competition_id),
    FOREIGN KEY (user_id) REFERENCES "user" (id) ON DELETE CASCADE,
    FOREIGN KEY (competition_id) REFERENCES competition (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_recommendation_feedback_user
    ON recommendation_feedback (user_id, feedback, is_favorite);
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

-- 邮件 Outbox：与站内通知同事务入队，由管理员/CLI worker 异步投递，失败可重试。
CREATE TABLE IF NOT EXISTS outbox (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id             INTEGER NOT NULL,
    notification_id     INTEGER,
    channel             TEXT NOT NULL DEFAULT 'email',
    to_email            TEXT NOT NULL,
    subject             TEXT NOT NULL,
    body                TEXT NOT NULL,
    link                TEXT,
    dedupe_key          TEXT NOT NULL UNIQUE,
    status              TEXT NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending', 'sending', 'sent', 'failed')),
    attempts            INTEGER NOT NULL DEFAULT 0,
    max_attempts        INTEGER NOT NULL DEFAULT 3,
    next_attempt_at     TEXT,
    last_error          TEXT,
    provider            TEXT,
    provider_message_id TEXT,
    created_at          TEXT NOT NULL,
    sent_at             TEXT,
    FOREIGN KEY (user_id) REFERENCES "user" (id) ON DELETE CASCADE,
    FOREIGN KEY (notification_id) REFERENCES notification (id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_outbox_status
    ON outbox (status, next_attempt_at, id);
CREATE INDEX IF NOT EXISTS idx_outbox_user
    ON outbox (user_id, id DESC);
-- 赛事字段变更快照：记录字段旧值/新值、触发批次和抓取证据。
CREATE TABLE IF NOT EXISTS competition_snapshot (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    competition_id   INTEGER NOT NULL,
    run_id           INTEGER,
    crawl_item_id    INTEGER,
    change_type      TEXT NOT NULL DEFAULT 'updated'
                     CHECK (change_type IN ('created', 'updated')),
    field_name       TEXT NOT NULL,
    old_value        TEXT,
    new_value        TEXT,
    source_url       TEXT,
    evidence_excerpt TEXT,
    evidence_source  TEXT,
    created_at       TEXT NOT NULL,
    FOREIGN KEY (competition_id) REFERENCES competition (id) ON DELETE CASCADE,
    FOREIGN KEY (run_id) REFERENCES crawl_run (id) ON DELETE SET NULL,
    FOREIGN KEY (crawl_item_id) REFERENCES crawl_item (id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_competition_snapshot_competition
    ON competition_snapshot (competition_id, id);
CREATE INDEX IF NOT EXISTS idx_competition_snapshot_run
    ON competition_snapshot (run_id, id);
