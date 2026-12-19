"""C4：Flask 版通知待审、批准发布、驳回和修正复核。"""
from __future__ import annotations

import json

from ..utils import dump_json, now_iso
from .normalized_ingestion import (
    apply_review_payload,
    canonical_url,
    competition_snapshot,
    ensure_notice_version,
    notice_content_hash,
    validate_normalized_notice,
)


class ReviewError(ValueError):
    """Base class for review workflow errors."""


class ReviewNotFoundError(ReviewError):
    pass


class ReviewStateError(ReviewError):
    pass


def _parse_json(value, default):
    try:
        return json.loads(value) if value else default
    except (TypeError, json.JSONDecodeError):
        return default


def list_reviews(connection, *, status: str | None = None) -> list[dict]:
    params: list = []
    where = ""
    if status:
        where = "WHERE r.status = ?"
        params.append(status)
    rows = connection.execute(
        "SELECT r.*, n.canonical_url, n.content_hash, n.parser_version, "
        "COALESCE(c.title, '') AS competition_title "
        "FROM notice_review r "
        "JOIN notice_version n ON n.id = r.notice_version_id "
        "LEFT JOIN competition c ON c.id = r.competition_id "
        f"{where} ORDER BY r.id DESC",
        params,
    ).fetchall()
    return [dict(row) for row in rows]


def get_review_detail(connection, review_id: int) -> dict | None:
    row = connection.execute(
        "SELECT r.*, n.canonical_url, n.content_hash, n.parser_version, "
        "COALESCE(c.title, '') AS competition_title "
        "FROM notice_review r "
        "JOIN notice_version n ON n.id = r.notice_version_id "
        "LEFT JOIN competition c ON c.id = r.competition_id "
        "WHERE r.id = ?",
        (review_id,),
    ).fetchone()
    if row is None:
        return None
    review = dict(row)
    payload = _parse_json(review["payload_json"], {})
    published = _parse_json(review["published_snapshot_json"], None)
    proposed = _proposed_summary(payload)
    comparisons = _field_comparison(published, payload)
    return {
        "review": review,
        "payload": payload,
        "published": published,
        "proposed": proposed,
        "field_comparison": comparisons,
    }


def approve_review(connection, review_id: int, *, reviewer_id: int | None, reviewer_name: str, reason: str) -> dict:
    review = _require_pending_review(connection, review_id)
    payload = _parse_json(review["payload_json"], {})
    competition_id = int(review["competition_id"])
    snapshot = apply_review_payload(
        connection,
        competition_id,
        payload,
        notice_version_id=int(review["notice_version_id"]),
    )
    connection.execute(
        "UPDATE notice_review SET status = 'approved', reviewer_id = ?, reviewer_name = ?, "
        "reviewed_at = ?, reason = ? WHERE id = ?",
        (reviewer_id, reviewer_name, now_iso(), reason.strip(), review_id),
    )
    return {
        "review_id": review_id,
        "status": "approved",
        "competition_id": competition_id,
        "competition_version": snapshot.get("version"),
        "notice_version_id": review["notice_version_id"],
        "reviewed_at": now_iso(),
    }


def reject_review(connection, review_id: int, *, reviewer_id: int | None, reviewer_name: str, reason: str) -> dict:
    review = _require_pending_review(connection, review_id)
    reviewed_at = now_iso()
    connection.execute(
        "UPDATE notice_review SET status = 'rejected', reviewer_id = ?, reviewer_name = ?, "
        "reviewed_at = ?, reason = ? WHERE id = ?",
        (reviewer_id, reviewer_name, reviewed_at, reason.strip(), review_id),
    )
    return {
        "review_id": review_id,
        "status": "rejected",
        "competition_id": review["competition_id"],
        "reviewed_at": reviewed_at,
    }


def correct_review(
    connection,
    review_id: int,
    *,
    reviewer_id: int | None,
    reviewer_name: str,
    reason: str,
    corrected_payload: dict,
) -> dict:
    review = connection.execute("SELECT * FROM notice_review WHERE id = ?", (review_id,)).fetchone()
    if review is None:
        raise ReviewNotFoundError("审核记录不存在")
    if review["status"] not in {"pending", "rejected"}:
        raise ReviewStateError("只有待审或已驳回记录可以提交修正")
    old_payload = _parse_json(review["payload_json"], {})
    corrected = validate_normalized_notice(corrected_payload)
    if notice_content_hash(corrected) == notice_content_hash(old_payload):
        raise ValueError("修正内容与原版本相同")
    version_id, _version, _created = ensure_notice_version(connection, corrected)
    connection.execute(
        "UPDATE notice_review SET status = 'superseded', reviewer_id = ?, reviewer_name = ?, "
        "reviewed_at = ?, reason = ? WHERE id = ?",
        (reviewer_id, reviewer_name, now_iso(), reason.strip(), review_id),
    )
    cursor = connection.execute(
        "INSERT INTO notice_review "
        "(notice_version_id, competition_id, status, payload_json, published_snapshot_json, "
        "supersedes_review_id, created_at) VALUES (?, ?, 'pending', ?, ?, ?, ?)",
        (
            version_id,
            review["competition_id"],
            dump_json(corrected),
            review["published_snapshot_json"],
            review_id,
            now_iso(),
        ),
    )
    return {
        "old_review_id": review_id,
        "review_id": int(cursor.lastrowid),
        "status": "pending",
        "competition_id": review["competition_id"],
        "notice_version_id": version_id,
    }


def _require_pending_review(connection, review_id: int) -> dict:
    row = connection.execute("SELECT * FROM notice_review WHERE id = ?", (review_id,)).fetchone()
    if row is None:
        raise ReviewNotFoundError("审核记录不存在")
    review = dict(row)
    if review["status"] != "pending":
        raise ReviewStateError(f"当前审核状态为 {review['status']}，不能执行该操作")
    return review


def _proposed_summary(payload: dict) -> dict:
    deadlines = payload.get("deadlines") or []
    organizer = next((item for item in deadlines if item.get("kind") == "organizer_registration"), None)
    return {
        "title": payload.get("title", ""),
        "organizer": payload.get("organizer", ""),
        "edition": payload.get("edition", ""),
        "track": payload.get("track", ""),
        "school_scope": payload.get("school_scope"),
        "entry_url": payload.get("entry_url"),
        "deadlines": deadlines,
        "field_evidence": payload.get("field_evidence") or {},
        "field_states": payload.get("field_states") or {},
        "parser_version": payload.get("parser_version", ""),
        "body": payload.get("body", ""),
        "organizer_deadline": organizer,
    }


def _field_comparison(published: dict | None, payload: dict) -> list[dict]:
    published = published or {}
    rows: list[dict] = []
    field_map = {
        "title": "title",
        "organizer": "organizer",
        "category": "category",
        "summary": "summary",
        "edition": "edition",
        "school_scope": "allowed_school",
        "entry_url": "registration_url",
    }
    for proposed_key, published_key in field_map.items():
        proposed = payload.get(proposed_key)
        current = published.get(published_key)
        evidence = payload.get("field_evidence", {}).get(proposed_key)
        if evidence is None and proposed_key in {"school_scope", "allowed_levels", "allowed_majors"}:
            evidence = payload.get("field_evidence", {}).get("eligibility")
        rows.append({
            "field": proposed_key,
            "published": current,
            "proposed": proposed,
            "changed": published is None or current != proposed,
            "evidence": evidence,
        })
    published_deadlines = {item.get("kind"): item for item in (published.get("deadlines") or [])}
    for item in payload.get("deadlines") or []:
        kind = item.get("kind")
        current = published_deadlines.get(kind)
        proposed_value = {
            "precision": item.get("precision"),
            "at": item.get("at"),
            "on_date": item.get("on_date"),
            "unknown_reason": item.get("unknown_reason"),
        }
        current_value = None
        if current:
            current_value = {
                "precision": current.get("precision"),
                "at": current.get("deadline_at"),
                "on_date": current.get("deadline_date"),
                "unknown_reason": _parse_json(current.get("evidence_json"), {}).get("unknown_reason"),
            }
        rows.append({
            "field": f"deadline.{kind}",
            "published": current_value,
            "proposed": proposed_value,
            "changed": published is None or current_value != proposed_value,
            "evidence": item.get("evidence"),
        })
    return rows
