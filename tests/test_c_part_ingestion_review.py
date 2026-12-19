from __future__ import annotations

import copy
import json
import sqlite3
from pathlib import Path

from campuscomp.db import connect_db
from campuscomp.services.normalized_ingestion import ingest_normalized_notice


PROJECT_ROOT = Path(__file__).resolve().parents[1]
NOTICE_PATH = PROJECT_ROOT / "fixtures" / "c_part_pending_notice.json"


def load_notice() -> dict:
    return json.loads(NOTICE_PATH.read_text(encoding="utf-8"))


def stage(app, notice: dict) -> dict:
    connection = connect_db(app.config["DATABASE_PATH"])
    try:
        result = ingest_normalized_notice(connection, notice)
        connection.commit()
        return result
    finally:
        connection.close()


def fetch_one(app, sql: str, params: tuple = ()):
    connection = sqlite3.connect(app.config["DATABASE_PATH"])
    connection.row_factory = sqlite3.Row
    try:
        return connection.execute(sql, params).fetchone()
    finally:
        connection.close()


def fetch_all(app, sql: str, params: tuple = ()):
    connection = sqlite3.connect(app.config["DATABASE_PATH"])
    connection.row_factory = sqlite3.Row
    try:
        return connection.execute(sql, params).fetchall()
    finally:
        connection.close()


def test_pending_normalized_notice_is_hidden_and_admin_can_view_evidence(app, client, admin_client):
    result = stage(app, load_notice())
    assert result["review_status"] == "pending"
    assert result["review_id"] is not None

    competition = fetch_one(app, "SELECT * FROM competition WHERE id = ?", (result["competition_id"],))
    evidence = json.loads(competition["evidence_json"])
    deadlines = fetch_all(
        app,
        "SELECT * FROM competition_deadline WHERE competition_id = ? ORDER BY id",
        (result["competition_id"],),
    )
    review = fetch_one(app, "SELECT * FROM notice_review WHERE id = ?", (result["review_id"],))

    assert competition["review_status"] == "pending"
    assert competition["version"] == 1
    assert len(deadlines) == 3
    assert evidence["fields"]["title"]["quote"].startswith("本地审核演示通知标题")
    assert evidence["deadlines"]["organizer_registration"]["precision"] == "datetime"
    assert review["status"] == "pending"

    public = client.get("/competitions")
    assert public.status_code == 200
    assert "校园数据分析挑战赛（本地审核演示）" not in public.get_data(as_text=True)
    assert client.get(f"/competitions/{result['competition_id']}").status_code == 404

    review_page = admin_client.get("/admin/reviews", query_string={"review_id": result["review_id"]})
    assert review_page.status_code == 200
    html = review_page.get_data(as_text=True)
    assert "校园数据分析挑战赛（本地审核演示）" in html
    assert "字段与原文证据对照" in html
    assert "本地审核演示通知标题" in html


def test_repeat_import_is_idempotent_and_delay_creates_new_version(app):
    notice = load_notice()
    first = stage(app, notice)
    first_versions = fetch_all(app, "SELECT * FROM notice_version")
    first_reviews = fetch_all(app, "SELECT * FROM notice_review")

    changed_capture = copy.deepcopy(notice)
    for evidence in changed_capture["field_evidence"].values():
        evidence["captured_at"] = "2026-12-20T10:00:00+08:00"
    for deadline in changed_capture["deadlines"]:
        deadline["evidence"]["captured_at"] = "2026-12-20T10:00:00+08:00"
    second = stage(app, changed_capture)

    assert second["changed"] is False
    assert second["review_id"] == first["review_id"]
    assert len(fetch_all(app, "SELECT * FROM notice_version")) == len(first_versions) == 1
    assert len(fetch_all(app, "SELECT * FROM notice_review")) == len(first_reviews) == 1

    delayed = copy.deepcopy(notice)
    delayed["deadlines"][1]["at"] = "2027-04-15T19:00:00+08:00"
    delayed["deadlines"][1]["evidence"]["quote"] = "延期通知：主办方报名截止调整为 2027 年 4 月 15 日 19:00"
    third = stage(app, delayed)

    assert third["changed"] is True
    assert third["review_status"] == "pending"
    assert third["notice_version_id"] != first["notice_version_id"]
    assert third["review_id"] != first["review_id"]
    statuses = [row["status"] for row in fetch_all(app, "SELECT status FROM notice_review ORDER BY id")]
    assert statuses == ["superseded", "pending"]


def test_admin_approval_publishes_and_records_reviewer(app, client, admin_client, student_client):
    result = stage(app, load_notice())
    assert student_client.get("/admin/reviews").status_code == 403

    response = admin_client.post(
        f"/admin/reviews/{result['review_id']}/approve",
        data={"reason": "已核对官方公告和三项时间证据"},
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "已批准并发布" in response.get_data(as_text=True)

    competition = fetch_one(app, "SELECT * FROM competition WHERE id = ?", (result["competition_id"],))
    review = fetch_one(app, "SELECT * FROM notice_review WHERE id = ?", (result["review_id"],))
    assert competition["review_status"] == "approved"
    assert competition["version"] == 1
    assert review["status"] == "approved"
    assert review["reviewer_name"] == "系统管理员"
    assert review["reviewed_at"]
    assert review["reason"] == "已核对官方公告和三项时间证据"

    public_detail = client.get(f"/competitions/{result['competition_id']}")
    assert public_detail.status_code == 200
    assert "校园数据分析挑战赛（本地审核演示）" in public_detail.get_data(as_text=True)
    assert "校园数据分析挑战赛（本地审核演示）" in client.get("/competitions").get_data(as_text=True)


def test_staged_delay_keeps_published_deadline_until_reapproval(app, admin_client):
    notice = load_notice()
    initial = stage(app, notice)
    approved = admin_client.post(
        f"/admin/reviews/{initial['review_id']}/approve",
        data={"reason": "首次核验通过"},
    )
    assert approved.status_code == 302

    delayed = copy.deepcopy(notice)
    delayed["deadlines"][1]["at"] = "2027-04-15T19:00:00+08:00"
    delayed["deadlines"][1]["evidence"]["quote"] = "延期通知：主办方报名截止调整为 19:00"
    staged = stage(app, delayed)

    assert staged["staged"] is True
    public_before = fetch_one(app, "SELECT * FROM competition WHERE id = ?", (initial["competition_id"],))
    assert public_before["registration_deadline"] == "2027-04-15 18:00"
    assert public_before["version"] == 1

    approved_update = admin_client.post(
        f"/admin/reviews/{staged['review_id']}/approve",
        data={"reason": "已核对延期公告"},
    )
    assert approved_update.status_code == 302
    public_after = fetch_one(app, "SELECT * FROM competition WHERE id = ?", (initial["competition_id"],))
    assert public_after["registration_deadline"] == "2027-04-15 19:00"
    assert public_after["version"] == 2
    deadline = fetch_one(
        app,
        "SELECT * FROM competition_deadline WHERE competition_id = ? AND kind = ?",
        (initial["competition_id"], "organizer_registration"),
    )
    assert deadline["previous_precision"] == "datetime"
    assert deadline["previous_deadline_at"] == "2027-04-15T18:00:00+08:00"


def test_reject_and_correct_review_flow(app, admin_client):
    notice = load_notice()
    initial = stage(app, notice)
    rejected = admin_client.post(
        f"/admin/reviews/{initial['review_id']}/reject",
        data={"reason": "截止时间证据不清晰，驳回"},
    )
    assert rejected.status_code == 302

    competition = fetch_one(app, "SELECT * FROM competition WHERE id = ?", (initial["competition_id"],))
    review = fetch_one(app, "SELECT * FROM notice_review WHERE id = ?", (initial["review_id"],))
    assert competition["review_status"] == "pending"
    assert review["status"] == "rejected"

    corrected = copy.deepcopy(notice)
    corrected["deadlines"][1]["at"] = "2027-04-15T20:00:00+08:00"
    corrected["deadlines"][1]["evidence"]["quote"] = "复核更正：主办方报名截止为 20:00"
    corrected_response = admin_client.post(
        f"/admin/reviews/{initial['review_id']}/correct",
        data={
            "reason": "根据公告附件修正截止时间",
            "payload_json": json.dumps(corrected, ensure_ascii=False),
        },
    )
    assert corrected_response.status_code == 302
    old_review = fetch_one(app, "SELECT * FROM notice_review WHERE id = ?", (initial["review_id"],))
    assert old_review["status"] == "superseded"
    new_reviews = fetch_all(app, "SELECT * FROM notice_review ORDER BY id")
    assert new_reviews[-1]["status"] == "pending"
    assert new_reviews[-1]["supersedes_review_id"] == initial["review_id"]
    assert new_reviews[-1]["id"] != initial["review_id"]
