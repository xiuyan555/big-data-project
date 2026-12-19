"""SQLite 连接、建表和请求级连接管理。"""
from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from flask import current_app, g

from .utils import now_iso


SCHEMA_PATH = Path(__file__).with_name("schema.sql")

# 旧数据库没有这些后加字段；init_db 会按需 ALTER TABLE，避免重置数据库。
COMPETITION_EXTRA_COLUMNS = (
    ("registration_url", "TEXT"),
    ("event_start", "TEXT"),
    ("event_end", "TEXT"),
    ("detail_content", "TEXT"),
    ("review_status", "TEXT NOT NULL DEFAULT 'approved'"),
    ("version", "INTEGER NOT NULL DEFAULT 1"),
    ("evidence_json", "TEXT NOT NULL DEFAULT '{}'"),
)
USER_EXTRA_COLUMNS = (
    ("experience", "TEXT"),
    ("certificates", "TEXT NOT NULL DEFAULT '[]'"),
    ("competition_goals", "TEXT NOT NULL DEFAULT '[]'"),
    ("weekly_hours", "TEXT"),
    ("team_preference", "TEXT"),
    ("preferred_levels", "TEXT NOT NULL DEFAULT '[]'"),
)
CRAWL_RUN_EXTRA_COLUMNS = (
    ("updated_count", "INTEGER NOT NULL DEFAULT 0"),
    ("trigger", "TEXT NOT NULL DEFAULT 'manual'"),
)


def resolve_config_path(value: str | Path, base_dir: str | Path) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = Path(base_dir) / path
    return path


def database_path(config) -> Path:
    return resolve_config_path(config["DATABASE_PATH"], config["BASE_DIR"])


def connect_db(path: str | Path, *, autocommit: bool = False) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(
        str(path),
        timeout=30.0,
        isolation_level=None if autocommit else "",
    )
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 5000")
    return connection


def init_db(app) -> None:
    path = database_path(app.config)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect_db(path, autocommit=True)) as connection:
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA synchronous = NORMAL")
        connection.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        for table_name, extra_columns in (
            ("competition", COMPETITION_EXTRA_COLUMNS),
            ("user", USER_EXTRA_COLUMNS),
            ("crawl_run", CRAWL_RUN_EXTRA_COLUMNS),
        ):
            existing_columns = {
                row[1]
                for row in connection.execute(f'PRAGMA table_info("{table_name}")')
            }
            for column_name, column_type in extra_columns:
                if column_name not in existing_columns:
                    connection.execute(
                        f'ALTER TABLE "{table_name}" ADD COLUMN {column_name} {column_type}'
                    )
        # 如果应用上次在爬虫运行期间退出，旧批次不可能继续运行。
        connection.execute(
            "UPDATE crawl_run SET status = 'failed', finished_at = ?, "
            "message = COALESCE(message, '') || '（应用重启，任务中断）' "
            "WHERE status = 'running'",
            (now_iso(),),
        )


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        g.db = connect_db(database_path(current_app.config))
    return g.db


def close_db(_error=None) -> None:
    connection = g.pop("db", None)
    if connection is not None:
        connection.close()


def init_app(app) -> None:
    app.teardown_appcontext(close_db)


def row_to_dict(row: sqlite3.Row | None) -> dict | None:
    return dict(row) if row is not None else None
