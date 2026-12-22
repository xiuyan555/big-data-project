"""推荐反馈与收藏的数据库读写。"""
from __future__ import annotations

from ..utils import now_iso


VALID_FEEDBACK = {"like", "dislike", "applied", "hidden"}


def load_feedback_map(db, user_id: int) -> dict[int, dict]:
    rows = db.execute(
        "SELECT competition_id, feedback, is_favorite "
        "FROM recommendation_feedback WHERE user_id = ?",
        (user_id,),
    ).fetchall()
    return {
        row["competition_id"]: {
            "feedback": row["feedback"],
            "is_favorite": bool(row["is_favorite"]),
        }
        for row in rows
    }


def hidden_competition_ids(db, user_id: int) -> set[int]:
    rows = db.execute(
        "SELECT competition_id FROM recommendation_feedback "
        "WHERE user_id = ? AND feedback = 'hidden'",
        (user_id,),
    ).fetchall()
    return {row["competition_id"] for row in rows}


def set_feedback(
    db,
    user_id: int,
    competition_id: int,
    value: str | None,
) -> None:
    if value is not None and value not in VALID_FEEDBACK:
        raise ValueError(f"无效的推荐反馈: {value}")

    now = now_iso()

    if value is None:
        row = db.execute(
            "SELECT is_favorite FROM recommendation_feedback "
            "WHERE user_id = ? AND competition_id = ?",
            (user_id, competition_id),
        ).fetchone()
        if row is None:
            return
        if row["is_favorite"]:
            db.execute(
                "UPDATE recommendation_feedback "
                "SET feedback = NULL, updated_at = ? "
                "WHERE user_id = ? AND competition_id = ?",
                (now, user_id, competition_id),
            )
        else:
            db.execute(
                "DELETE FROM recommendation_feedback "
                "WHERE user_id = ? AND competition_id = ?",
                (user_id, competition_id),
            )
        return

    db.execute(
        "INSERT INTO recommendation_feedback "
        "(user_id, competition_id, feedback, is_favorite, created_at, updated_at) "
        "VALUES (?, ?, ?, 0, ?, ?) "
        "ON CONFLICT(user_id, competition_id) DO UPDATE SET "
        "feedback = excluded.feedback, updated_at = excluded.updated_at",
        (user_id, competition_id, value, now, now),
    )


def toggle_favorite(db, user_id: int, competition_id: int) -> bool:
    row = db.execute(
        "SELECT is_favorite, feedback FROM recommendation_feedback "
        "WHERE user_id = ? AND competition_id = ?",
        (user_id, competition_id),
    ).fetchone()
    now = now_iso()

    if row is None:
        db.execute(
            "INSERT INTO recommendation_feedback "
            "(user_id, competition_id, feedback, is_favorite, created_at, updated_at) "
            "VALUES (?, ?, NULL, 1, ?, ?)",
            (user_id, competition_id, now, now),
        )
        return True

    new_value = 0 if row["is_favorite"] else 1

    if not new_value and row["feedback"] is None:
        db.execute(
            "DELETE FROM recommendation_feedback "
            "WHERE user_id = ? AND competition_id = ?",
            (user_id, competition_id),
        )
        return False

    db.execute(
        "UPDATE recommendation_feedback SET is_favorite = ?, updated_at = ? "
        "WHERE user_id = ? AND competition_id = ?",
        (new_value, now, user_id, competition_id),
    )
    return bool(new_value)


def favorite_competitions(db, user_id: int) -> list[dict]:
    rows = db.execute(
        "SELECT c.* FROM recommendation_feedback f "
        "JOIN competition c ON c.id = f.competition_id "
        "WHERE f.user_id = ? AND f.is_favorite = 1 "
        "ORDER BY f.updated_at DESC",
        (user_id,),
    ).fetchall()
    return [dict(row) for row in rows]