"""赛事与订阅的数据库查询，供多个页面复用。"""
from __future__ import annotations

import math
import sqlite3

from ..utils import clean_text


def _dicts(rows) -> list[dict]:
    return [dict(row) for row in rows]


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def all_competitions(connection: sqlite3.Connection) -> list[dict]:
    return _dicts(connection.execute(
        "SELECT * FROM competition WHERE review_status = 'approved' ORDER BY id DESC"
    ).fetchall())


def get_competition(connection: sqlite3.Connection, competition_id: int) -> dict | None:
    row = connection.execute(
        "SELECT * FROM competition WHERE id = ? AND review_status = 'approved'", (competition_id,)
    ).fetchone()
    return dict(row) if row else None


def registration_action(competition: dict) -> dict:
    """返回详情页“报名入口”按钮的链接、文案和说明。

    优先级：直接报名页 > 官方页面 > 原始报名通知 > 演示数据无入口。
    只接受外部 http(s) 地址，避免把本地演示路径当成报名链接。
    """
    def external(value) -> str:
        url = clean_text(value)
        return url if url.startswith(("http://", "https://")) else ""

    registration_url = external(competition.get("registration_url"))
    official_url = external(competition.get("official_url"))
    detail_url = external(competition.get("detail_url"))

    if registration_url:
        return {
            "url": registration_url,
            "label": "立即报名",
            "kind": "registration",
            "hint": "将跳转到报名页面；请核对姓名、学校、组别等信息后提交。",
        }
    if official_url:
        return {
            "url": official_url,
            "label": "前往官方页面",
            "kind": "official",
            "hint": "前往官方页面查看报名方式、赛程和最新通知。",
        }
    if detail_url:
        return {
            "url": detail_url,
            "label": "查看报名通知",
            "kind": "notice",
            "hint": "查看报名通知原文，按通知说明完成报名。",
        }
    return {
        "url": "",
        "label": "示例赛事",
        "kind": "demo",
        "hint": "这是示例数据，暂无外部报名入口；可以先订阅提醒。",
    }


def list_competitions(
    connection: sqlite3.Connection,
    *,
    query: str = "",
    category: str = "",
    page: int = 1,
    per_page: int = 9,
) -> tuple[list[dict], int]:
    conditions: list[str] = ["review_status = 'approved'"]
    params: list = []
    if query:
        like = f"%{_escape_like(query)}%"
        conditions.append(
            "(title LIKE ? ESCAPE '\\' OR organizer LIKE ? ESCAPE '\\' "
            "OR summary LIKE ? ESCAPE '\\' OR category LIKE ? ESCAPE '\\' "
            "OR tags LIKE ? ESCAPE '\\')"
        )
        params.extend([like] * 5)
    if category:
        conditions.append("category = ?")
        params.append(category)
    where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    total = int(connection.execute(
        f"SELECT COUNT(*) FROM competition {where}", params
    ).fetchone()[0])
    order = (
        "ORDER BY CASE "
        "WHEN registration_deadline IS NULL OR registration_deadline = '' THEN 2 "
        "WHEN substr(registration_deadline, 1, 10) >= date('now', 'localtime') THEN 0 "
        "ELSE 1 END, registration_deadline ASC, id DESC"
    )
    rows = connection.execute(
        f"SELECT * FROM competition {where} {order} LIMIT ? OFFSET ?",
        [*params, per_page, max(0, (page - 1) * per_page)],
    ).fetchall()
    return _dicts(rows), total


def total_pages(total: int, per_page: int) -> int:
    return max(1, math.ceil(total / per_page)) if total else 1


def categories(connection: sqlite3.Connection) -> list[str]:
    rows = connection.execute(
        "SELECT category, COUNT(*) AS amount FROM competition "
        "WHERE review_status = 'approved' "
        "GROUP BY category ORDER BY amount DESC, category ASC"
    ).fetchall()
    return [row["category"] for row in rows if row["category"]]


def upcoming_competitions(
    connection: sqlite3.Connection, limit: int = 6
) -> list[dict]:
    rows = connection.execute(
        "SELECT * FROM competition "
        "WHERE review_status = 'approved' AND ("
        "registration_deadline IS NULL OR registration_deadline = '' "
        "OR substr(registration_deadline, 1, 10) >= date('now', 'localtime')) "
        "ORDER BY CASE WHEN registration_deadline IS NULL "
        "OR registration_deadline = '' THEN 1 ELSE 0 END, "
        "registration_deadline ASC, id DESC LIMIT ?",
        (limit,),
    ).fetchall()
    return _dicts(rows)


def related_competitions(
    connection: sqlite3.Connection, category: str, exclude_id: int, limit: int = 3
) -> list[dict]:
    rows = connection.execute(
        "SELECT * FROM competition WHERE review_status = 'approved' AND category = ? AND id != ? "
        "ORDER BY CASE WHEN registration_deadline IS NULL "
        "OR registration_deadline = '' THEN 1 ELSE 0 END, "
        "registration_deadline ASC LIMIT ?",
        (category, exclude_id, limit),
    ).fetchall()
    return _dicts(rows)


def subscription_ids(connection: sqlite3.Connection, user_id: int) -> set[int]:
    rows = connection.execute(
        "SELECT competition_id FROM subscribe WHERE user_id = ?", (user_id,)
    ).fetchall()
    return {int(row["competition_id"]) for row in rows}


def is_subscribed(connection: sqlite3.Connection, user_id: int, competition_id: int) -> bool:
    return connection.execute(
        "SELECT 1 FROM subscribe WHERE user_id = ? AND competition_id = ?",
        (user_id, competition_id),
    ).fetchone() is not None


def subscribed_competitions(connection: sqlite3.Connection, user_id: int) -> list[dict]:
    rows = connection.execute(
        "SELECT c.*, s.created_at AS subscribed_at "
        "FROM subscribe s JOIN competition c ON c.id = s.competition_id "
        "WHERE s.user_id = ? AND c.review_status = 'approved' "
        "ORDER BY CASE WHEN c.registration_deadline IS NULL "
        "OR c.registration_deadline = '' THEN 1 ELSE 0 END, "
        "c.registration_deadline ASC",
        (user_id,),
    ).fetchall()
    return _dicts(rows)


def stats(connection: sqlite3.Connection) -> dict:
    total = int(connection.execute(
        "SELECT COUNT(*) FROM competition WHERE review_status = 'approved'"
    ).fetchone()[0])
    categories_count = int(connection.execute(
        "SELECT COUNT(DISTINCT category) FROM competition WHERE review_status = 'approved'"
    ).fetchone()[0])
    upcoming = int(connection.execute(
        "SELECT COUNT(*) FROM competition WHERE review_status = 'approved' "
        "AND registration_deadline IS NOT NULL AND registration_deadline != '' "
        "AND substr(registration_deadline, 1, 10) >= date('now', 'localtime')"
    ).fetchone()[0])
    return {
        "total_competitions": total,
        "categories": categories_count,
        "upcoming": upcoming,
    }
