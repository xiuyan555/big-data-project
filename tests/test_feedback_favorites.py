from __future__ import annotations

import html
import sqlite3
from contextlib import closing

from campuscomp.services.ai_recommender import (
    profile_payload,
    recommendation_pool,
)
from campuscomp.services.catalog import all_competitions
from campuscomp.services.recommendation_eval import evaluate_recommendation_result


def _connect(app):
    connection = sqlite3.connect(app.config["DATABASE_PATH"])
    connection.row_factory = sqlite3.Row
    return connection


def _student_user(app):
    with closing(_connect(app)) as db:
        row = db.execute(
            'SELECT * FROM "user" WHERE username = ?', ("student",)
        ).fetchone()
        return dict(row)


def _first_competition(app):
    with closing(_connect(app)) as db:
        row = db.execute(
            "SELECT id, title FROM competition ORDER BY id LIMIT 1"
        ).fetchone()
        return dict(row)


def _feedback_row(app, competition_id):
    with closing(_connect(app)) as db:
        row = db.execute(
            "SELECT f.* FROM recommendation_feedback f "
            'JOIN "user" u ON u.id = f.user_id '
            "WHERE u.username = ? AND f.competition_id = ?",
            ("student", competition_id),
        ).fetchone()
        return dict(row) if row is not None else None


def test_feedback_upsert_favorite_and_clear(app, student_client):
    competition_id = _first_competition(app)["id"]

    response = student_client.post(
        f"/recommendations/{competition_id}/feedback",
        data={"feedback": "like"},
    )
    assert response.status_code == 302
    row = _feedback_row(app, competition_id)
    assert row["feedback"] == "like"
    assert row["is_favorite"] == 0

    response = student_client.post(
        f"/recommendations/{competition_id}/feedback",
        data={"feedback": "dislike"},
    )
    assert response.status_code == 302
    row = _feedback_row(app, competition_id)
    assert row["feedback"] == "dislike"
    assert row["is_favorite"] == 0

    # 再点一次相同反馈，应取消反馈
    student_client.post(
        f"/recommendations/{competition_id}/feedback",
        data={"feedback": "dislike"},
    )
    assert _feedback_row(app, competition_id) is None

    # 先收藏，再添加反馈，收藏状态不能被覆盖
    student_client.post(f"/recommendations/{competition_id}/favorite")
    row = _feedback_row(app, competition_id)
    assert row["feedback"] is None
    assert row["is_favorite"] == 1

    student_client.post(
        f"/recommendations/{competition_id}/feedback",
        data={"feedback": "applied"},
    )
    row = _feedback_row(app, competition_id)
    assert row["feedback"] == "applied"
    assert row["is_favorite"] == 1

    # 取消收藏，反馈仍然保留
    student_client.post(f"/recommendations/{competition_id}/favorite")
    row = _feedback_row(app, competition_id)
    assert row["feedback"] == "applied"
    assert row["is_favorite"] == 0


def test_favorites_page_shows_favorited_competition(app, student_client):
    competition = _first_competition(app)
    competition_id = competition["id"]
    title = competition["title"]

    page = student_client.get("/favorites")
    assert page.status_code == 200
    assert "还没有收藏赛事" in page.get_data(as_text=True)

    student_client.post(f"/recommendations/{competition_id}/favorite")
    page = student_client.get("/favorites")
    assert page.status_code == 200
    assert html.escape(title) in page.get_data(as_text=True)


def test_hidden_competition_is_excluded_from_pool(app, student_client):
    competition_id = _first_competition(app)["id"]
    student_client.post(
        f"/recommendations/{competition_id}/feedback",
        data={"feedback": "hidden"},
    )

    user = _student_user(app)
    with closing(_connect(app)) as db:
        competitions = all_competitions(db)

    profile = profile_payload(user)
    base_pool, _ = recommendation_pool(
        competitions, profile, config=app.config
    )
    if not base_pool:
        return

    hidden_id = base_pool[0]["id"]
    pool_with_hidden, meta = recommendation_pool(
        competitions,
        profile,
        config=app.config,
        hidden_ids={hidden_id},
    )
    assert hidden_id not in [item["id"] for item in pool_with_hidden]
    assert meta["hidden_excluded"] >= 1


def test_invalid_feedback_value_is_rejected(app, student_client):
    competition_id = _first_competition(app)["id"]
    response = student_client.post(
        f"/recommendations/{competition_id}/feedback",
        data={"feedback": "invalid-value"},
    )
    assert response.status_code == 400
    assert _feedback_row(app, competition_id) is None


def test_evaluation_includes_feedback_metrics():
    competitions = [
        {"id": 1, "source_name": "A", "category": "人工智能", "is_demo": 0,
         "registration_deadline": "2099-12-31"},
        {"id": 2, "source_name": "B", "category": "计算机", "is_demo": 0,
         "registration_deadline": "2099-12-31"},
    ]
    result = {
        "recommendations": [
            {"competition_id": 1, "match_score": 80, "reason": "相关"},
            {"competition_id": 2, "match_score": 70, "reason": "相关"},
        ]
    }
    metrics = evaluate_recommendation_result(
        result,
        competitions,
        feedback_by_competition={1: "like", 2: "hidden"},
    )
    assert metrics["feedback_count"] == 2
    assert metrics["feedback_coverage"] == 1.0
    assert metrics["feedback_distribution"] == {
        "like": 1,
        "dislike": 0,
        "applied": 0,
        "hidden": 1,
        "unrated": 0,
    }