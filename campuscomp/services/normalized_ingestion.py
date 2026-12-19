"""C2：Flask 版规范化通知入库、证据保存和版本去重。

该模块不直接访问网络，接收已经通过字段校验的通知字典。它沿用原 C02/C04
的语义：同一内容幂等、内容变化生成新通知版本、真实通知进入待审、
主办方截止写入主表、全部时间节点写入 competition_deadline。
"""
from __future__ import annotations

import copy
import hashlib
import json
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from ..utils import clean_text, dump_json, now_iso


DEADLINE_KINDS = ("school_selection", "organizer_registration", "competition_schedule")
DEADLINE_LABELS = {
    "school_selection": "校内选拔截止",
    "organizer_registration": "主办方报名截止",
    "competition_schedule": "比赛日程",
}
PRECISIONS = {"datetime", "date", "unknown"}
MISSING_FIELDS = {
    "school_scope", "allowed_levels", "allowed_majors",
    "grade_range", "entry_url", "event_date",
}
MISSING_STATUSES = {"explicit_unlimited", "not_published", "extraction_failed"}
SHANGHAI = ZoneInfo("Asia/Shanghai")


class NoticeValidationError(ValueError):
    """Raised when a normalized notice cannot be safely ingested."""


def canonical_url(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise NoticeValidationError("URL 不能为空")
    parts = urlsplit(value.strip())
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise NoticeValidationError("只允许带主机名的 HTTP/HTTPS URL")
    if parts.username or parts.password:
        raise NoticeValidationError("URL 不能包含账号或密码")
    host = parts.hostname.lower().rstrip(".")
    netloc = host if parts.port in (None, 80, 443) else f"{host}:{parts.port}"
    return urlunsplit((parts.scheme.lower(), netloc, parts.path or "/", parts.query, ""))


def _require_text(payload: dict, field: str, *, max_length: int = 5000) -> str:
    value = payload.get(field)
    if not isinstance(value, str) or not clean_text(value):
        raise NoticeValidationError(f"缺少必填字段：{field}")
    if len(value) > max_length:
        raise NoticeValidationError(f"字段过长：{field}")
    return value.strip()


def _validate_evidence(evidence, field: str) -> dict:
    if not isinstance(evidence, dict):
        raise NoticeValidationError(f"{field} 缺少证据对象")
    quote = evidence.get("quote")
    if not isinstance(quote, str) or not quote.strip():
        raise NoticeValidationError(f"{field} 证据缺少 quote")
    source_url = canonical_url(evidence.get("source_url", ""))
    normalized = copy.deepcopy(evidence)
    normalized["quote"] = quote.strip()
    normalized["source_url"] = source_url
    if normalized.get("captured_at"):
        try:
            captured = datetime.fromisoformat(str(normalized["captured_at"]).replace("Z", "+00:00"))
        except ValueError as exc:
            raise NoticeValidationError(f"{field} 证据 captured_at 非法") from exc
        if captured.tzinfo is None:
            raise NoticeValidationError(f"{field} 证据 captured_at 必须带时区")
    return normalized


def validate_normalized_notice(notice: dict) -> dict:
    if not isinstance(notice, dict):
        raise NoticeValidationError("通知必须是 JSON 对象")
    notice = copy.deepcopy(notice)
    sample_type = notice.get("sample_type", "real")
    if sample_type not in {"real", "synthetic"}:
        raise NoticeValidationError("sample_type 只能是 real 或 synthetic")
    for field in ("external_key", "title", "organizer", "category", "summary", "edition", "track", "body", "parser_version"):
        _require_text(notice, field)
    notice["source_url"] = canonical_url(notice.get("source_url", ""))
    if notice.get("entry_url"):
        notice["entry_url"] = canonical_url(notice["entry_url"])

    deadlines = notice.get("deadlines")
    if not isinstance(deadlines, list) or not deadlines:
        raise NoticeValidationError("deadlines 至少需要一项")
    seen_kinds: set[str] = set()
    cleaned_deadlines = []
    for index, deadline in enumerate(deadlines):
        if not isinstance(deadline, dict):
            raise NoticeValidationError(f"deadlines[{index}] 必须是对象")
        kind = deadline.get("kind")
        precision = deadline.get("precision")
        if kind not in DEADLINE_KINDS:
            raise NoticeValidationError(f"不支持的截止类型：{kind}")
        if kind in seen_kinds:
            raise NoticeValidationError("同一赛事同一时间节点类型只能保存一个节点")
        seen_kinds.add(kind)
        if precision not in PRECISIONS:
            raise NoticeValidationError(f"不支持的时间精度：{precision}")
        item = copy.deepcopy(deadline)
        if precision == "datetime":
            if not item.get("at") or item.get("on_date"):
                raise NoticeValidationError("datetime 精度必须且只能提供 at")
            try:
                at = datetime.fromisoformat(str(item["at"]).replace("Z", "+00:00"))
            except ValueError as exc:
                raise NoticeValidationError("at 不是合法的 ISO 时间") from exc
            if at.tzinfo is None:
                raise NoticeValidationError("at 必须包含时区")
        elif precision == "date":
            if not item.get("on_date") or item.get("at"):
                raise NoticeValidationError("date 精度必须且只能提供 on_date")
            try:
                datetime.strptime(str(item["on_date"]), "%Y-%m-%d")
            except ValueError as exc:
                raise NoticeValidationError("on_date 必须是 YYYY-MM-DD") from exc
        else:
            if item.get("at") or item.get("on_date"):
                raise NoticeValidationError("unknown 精度不能附带推测时间")
            reason = item.get("unknown_reason")
            if reason is None:
                item["unknown_reason"] = "not_published"
            elif reason not in {"not_published", "extraction_failed"}:
                raise NoticeValidationError("unknown_reason 非法")
        item["evidence"] = _validate_evidence(item.get("evidence"), f"deadlines[{index}]")
        cleaned_deadlines.append(item)
    notice["deadlines"] = cleaned_deadlines

    field_evidence = notice.get("field_evidence")
    if not isinstance(field_evidence, dict) or not field_evidence:
        raise NoticeValidationError("field_evidence 至少需要一项")
    notice["field_evidence"] = {
        str(key): _validate_evidence(value, f"field_evidence.{key}")
        for key, value in field_evidence.items()
    }

    field_states = notice.get("field_states") or {}
    if not isinstance(field_states, dict):
        raise NoticeValidationError("field_states 必须是对象")
    cleaned_states = {}
    for key, state in field_states.items():
        if key not in MISSING_FIELDS:
            raise NoticeValidationError(f"field_states 包含未知字段：{key}")
        if not isinstance(state, dict) or state.get("status") not in MISSING_STATUSES:
            raise NoticeValidationError(f"field_states.{key}.status 非法")
        status = state["status"]
        if status == "extraction_failed" and state.get("evidence") is not None:
            raise NoticeValidationError("extraction_failed 不应附带原文证据")
        if status != "extraction_failed":
            if not state.get("evidence"):
                raise NoticeValidationError(f"{key} 的缺失状态必须附带原文证据")
            state["evidence"] = _validate_evidence(state["evidence"], f"field_states.{key}")
        cleaned_states[key] = state
    notice["field_states"] = cleaned_states
    return notice


def _strip_volatile_evidence(evidence: dict) -> None:
    evidence.pop("captured_at", None)
    if evidence.get("source_url"):
        evidence["source_url"] = canonical_url(evidence["source_url"])


def notice_content_hash(notice: dict) -> str:
    payload = copy.deepcopy(notice)
    payload.pop("parser_version", None)
    payload.pop("notice_version", None)
    payload["source_url"] = canonical_url(payload["source_url"])
    if payload.get("entry_url"):
        payload["entry_url"] = canonical_url(payload["entry_url"])
    for deadline in payload.get("deadlines", []):
        _strip_volatile_evidence(deadline.get("evidence", {}))
    for evidence in payload.get("field_evidence", {}).values():
        _strip_volatile_evidence(evidence)
    for state in payload.get("field_states", {}).values():
        if state.get("evidence"):
            _strip_volatile_evidence(state["evidence"])
    payload["deadlines"] = sorted(
        payload.get("deadlines", []),
        key=lambda item: json.dumps(item, ensure_ascii=False, sort_keys=True),
    )
    serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _deadline_display_value(deadline: dict) -> str | None:
    if deadline["precision"] == "datetime":
        parsed = datetime.fromisoformat(str(deadline["at"]).replace("Z", "+00:00"))
        return parsed.astimezone(SHANGHAI).strftime("%Y-%m-%d %H:%M")
    if deadline["precision"] == "date":
        return str(deadline["on_date"])
    return None


def _deadline_row_values(deadline: dict) -> dict:
    return {
        "precision": deadline["precision"],
        "deadline_at": str(deadline["at"]) if deadline["precision"] == "datetime" else None,
        "deadline_date": str(deadline["on_date"]) if deadline["precision"] == "date" else None,
    }


def _evidence_snapshot(notice: dict, content_hash: str, notice_version_id: int | None = None) -> dict:
    return {
        "fields": copy.deepcopy(notice.get("field_evidence", {})),
        "deadlines": {
            item["kind"]: {
                **copy.deepcopy(item["evidence"]),
                "precision": item["precision"],
                "at": item.get("at"),
                "on_date": item.get("on_date"),
                "unknown_reason": item.get("unknown_reason"),
            }
            for item in notice.get("deadlines", [])
        },
        "missing_fields": copy.deepcopy(notice.get("field_states", {})),
        "scope": {
            "source_id": notice.get("source_id"),
            "external_key": notice.get("external_key"),
            "edition": notice.get("edition"),
            "track": notice.get("track"),
            "school_scope": notice.get("school_scope"),
        },
        "entry_url": notice.get("entry_url"),
        "event_date": notice.get("event_date"),
        "parser_version": notice.get("parser_version"),
        "notice_version_id": notice_version_id,
        "content_hash": content_hash,
    }


def ensure_notice_version(connection, notice: dict) -> tuple[int, dict, bool]:
    url = canonical_url(notice["source_url"])
    content_hash = notice_content_hash(notice)
    row = connection.execute(
        "SELECT * FROM notice_version WHERE canonical_url = ? AND content_hash = ?",
        (url, content_hash),
    ).fetchone()
    if row is not None:
        return int(row["id"]), dict(row), False
    captured_at = now_iso()
    cursor = connection.execute(
        "INSERT INTO notice_version "
        "(source_id, canonical_url, content_hash, body, parser_version, captured_at, normalized_json, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            str(notice.get("source_id") or notice.get("external_key") or "unknown"),
            url,
            content_hash,
            notice.get("body", ""),
            notice.get("parser_version", ""),
            captured_at,
            dump_json(notice),
            captured_at,
        ),
    )
    row = connection.execute("SELECT * FROM notice_version WHERE id = ?", (cursor.lastrowid,)).fetchone()
    return int(cursor.lastrowid), dict(row), True


def _competition_values(notice: dict, canonical: str, content_hash: str, evidence: dict) -> dict:
    deadlines = {item["kind"]: item for item in notice["deadlines"]}
    organizer = deadlines.get("organizer_registration")
    schedule = deadlines.get("competition_schedule")
    event_date = notice.get("event_date")
    if not event_date and schedule and schedule["precision"] == "date":
        event_date = str(schedule["on_date"])
    published_at = None
    title_evidence = notice.get("field_evidence", {}).get("title", {})
    captured = title_evidence.get("captured_at")
    if captured:
        published_at = str(captured)[:10]
    return {
        "title": notice["title"],
        "organizer": notice["organizer"],
        "category": notice["category"],
        "tags": dump_json(notice.get("tags", [])),
        "summary": notice["summary"],
        "registration_start": None,
        "registration_deadline": _deadline_display_value(organizer) if organizer else None,
        "registration_url": notice.get("entry_url"),
        "event_start": event_date,
        "event_end": None,
        "detail_url": canonical,
        "official_url": notice.get("entry_url") or canonical,
        "detail_content": notice.get("body", ""),
        "source_name": notice.get("source_name") or notice.get("source_id") or notice.get("organizer"),
        "source_url": canonical,
        "published_at": published_at,
        "fetched_at": now_iso(),
        "is_demo": 1 if notice.get("sample_type") == "synthetic" else 0,
        "review_status": "approved" if notice.get("sample_type") == "synthetic" else "pending",
        "evidence_json": dump_json(evidence),
    }


def _upsert_deadline_rows(connection, competition_id: int, notice: dict) -> None:
    now = now_iso()
    for deadline in notice["deadlines"]:
        values = _deadline_row_values(deadline)
        evidence_json = dump_json({
            **copy.deepcopy(deadline["evidence"]),
            "precision": deadline["precision"],
            "at": deadline.get("at"),
            "on_date": deadline.get("on_date"),
            "unknown_reason": deadline.get("unknown_reason"),
            "parser_version": notice.get("parser_version"),
        })
        existing = connection.execute(
            "SELECT * FROM competition_deadline WHERE competition_id = ? AND kind = ?",
            (competition_id, deadline["kind"]),
        ).fetchone()
        if existing is None:
            connection.execute(
                "INSERT INTO competition_deadline "
                "(competition_id, kind, label, scope, precision, deadline_at, deadline_date, "
                "source_url, evidence_json, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    competition_id, deadline["kind"], DEADLINE_LABELS[deadline["kind"]],
                    notice.get("school_scope") or "全部范围", values["precision"],
                    values["deadline_at"], values["deadline_date"],
                    canonical_url(deadline["evidence"]["source_url"]), evidence_json, now, now,
                ),
            )
            continue
        changed = (
            existing["precision"] != values["precision"]
            or existing["deadline_at"] != values["deadline_at"]
            or existing["deadline_date"] != values["deadline_date"]
        )
        previous = {
            "previous_precision": existing["precision"] if changed else existing["previous_precision"],
            "previous_deadline_at": existing["deadline_at"] if changed else existing["previous_deadline_at"],
            "previous_deadline_date": existing["deadline_date"] if changed else existing["previous_deadline_date"],
        }
        connection.execute(
            "UPDATE competition_deadline SET label = ?, scope = ?, precision = ?, deadline_at = ?, "
            "deadline_date = ?, source_url = ?, evidence_json = ?, previous_precision = ?, "
            "previous_deadline_at = ?, previous_deadline_date = ?, updated_at = ? WHERE id = ?",
            (
                DEADLINE_LABELS[deadline["kind"]], notice.get("school_scope") or "全部范围",
                values["precision"], values["deadline_at"], values["deadline_date"],
                canonical_url(deadline["evidence"]["source_url"]), evidence_json,
                previous["previous_precision"], previous["previous_deadline_at"],
                previous["previous_deadline_date"], now, existing["id"],
            ),
        )


def competition_snapshot(connection, competition_id: int) -> dict | None:
    row = connection.execute("SELECT * FROM competition WHERE id = ?", (competition_id,)).fetchone()
    if row is None:
        return None
    competition = dict(row)
    deadlines = [
        dict(item) for item in connection.execute(
            "SELECT * FROM competition_deadline WHERE competition_id = ? ORDER BY id",
            (competition_id,),
        ).fetchall()
    ]
    try:
        evidence = json.loads(competition.get("evidence_json") or "{}")
    except json.JSONDecodeError:
        evidence = {}
    return {
        **competition,
        "evidence": evidence,
        "deadlines": deadlines,
    }


def _supersede_pending_reviews(connection, competition_id: int) -> None:
    connection.execute(
        "UPDATE notice_review SET status = 'superseded', reviewed_at = ? "
        "WHERE competition_id = ? AND status = 'pending'",
        (now_iso(), competition_id),
    )


def _create_review(connection, competition_id: int, notice_version_id: int, payload: dict, published_snapshot: dict | None) -> int:
    _supersede_pending_reviews(connection, competition_id)
    cursor = connection.execute(
        "INSERT INTO notice_review "
        "(notice_version_id, competition_id, status, payload_json, published_snapshot_json, created_at) "
        "VALUES (?, ?, 'pending', ?, ?, ?)",
        (
            notice_version_id, competition_id, dump_json(payload),
            dump_json(published_snapshot) if published_snapshot else None, now_iso(),
        ),
    )
    return int(cursor.lastrowid)


def ingest_normalized_notice(
    connection,
    raw_notice: dict,
    *,
    source_name: str | None = None,
    source_url: str | None = None,
) -> dict:
    """Persist a validated notice and create a pending review when required."""

    notice = validate_normalized_notice(raw_notice)
    if source_name:
        notice["source_name"] = source_name
    if source_url and not notice.get("source_url"):
        notice["source_url"] = source_url
    canonical = canonical_url(notice["source_url"])
    notice["source_url"] = canonical
    content_hash = notice_content_hash(notice)
    version_id, version_row, version_created = ensure_notice_version(connection, notice)

    existing = connection.execute(
        "SELECT * FROM competition WHERE detail_url = ?", (canonical,)
    ).fetchone()
    if existing is not None:
        try:
            existing_evidence = json.loads(existing["evidence_json"] or "{}")
        except json.JSONDecodeError:
            existing_evidence = {}
        if existing_evidence.get("content_hash") == content_hash:
            review_row = connection.execute(
                "SELECT id FROM notice_review WHERE competition_id = ? ORDER BY id DESC LIMIT 1",
                (existing["id"],),
            ).fetchone()
            return {
                "competition_id": int(existing["id"]),
                "notice_version_id": version_id,
                "review_id": int(review_row["id"]) if review_row is not None else None,
                "changed": False,
                "staged": False,
                "review_status": existing["review_status"],
                "version_created": version_created,
                "content_hash": content_hash,
            }
        if existing["review_status"] == "approved" and notice["sample_type"] == "real":
            snapshot = competition_snapshot(connection, int(existing["id"]))
            evidence = _evidence_snapshot(notice, content_hash, version_id)
            review_id = _create_review(connection, int(existing["id"]), version_id, notice, snapshot)
            return {
                "competition_id": int(existing["id"]),
                "notice_version_id": version_id,
                "review_id": review_id,
                "changed": False,
                "staged": True,
                "review_status": "pending",
                "version_created": version_created,
                "content_hash": content_hash,
            }
        competition_id = int(existing["id"])
        evidence = _evidence_snapshot(notice, content_hash, version_id)
        values = _competition_values(notice, canonical, content_hash, evidence)
        assignments = ", ".join(f"{key} = ?" for key in values)
        connection.execute(
            f"UPDATE competition SET {assignments}, version = version + 1, updated_at = ? WHERE id = ?",
            [*values.values(), now_iso(), competition_id],
        )
        _upsert_deadline_rows(connection, competition_id, notice)
        review_id = None
        if notice["sample_type"] == "real":
            review_id = _create_review(connection, competition_id, version_id, notice, None)
        return {
            "competition_id": competition_id,
            "notice_version_id": version_id,
            "review_id": review_id,
            "changed": True,
            "staged": False,
            "review_status": values["review_status"],
            "version_created": version_created,
            "content_hash": content_hash,
        }

    evidence = _evidence_snapshot(notice, content_hash, version_id)
    values = _competition_values(notice, canonical, content_hash, evidence)
    values["created_at"] = now_iso()
    values["updated_at"] = now_iso()
    columns = ", ".join(values)
    placeholders = ", ".join("?" for _ in values)
    cursor = connection.execute(
        f"INSERT INTO competition ({columns}) VALUES ({placeholders})",
        list(values.values()),
    )
    competition_id = int(cursor.lastrowid)
    _upsert_deadline_rows(connection, competition_id, notice)
    review_id = None
    if notice["sample_type"] == "real":
        review_id = _create_review(connection, competition_id, version_id, notice, None)
    return {
        "competition_id": competition_id,
        "notice_version_id": version_id,
        "review_id": review_id,
        "changed": True,
        "staged": False,
        "review_status": values["review_status"],
        "version_created": version_created,
        "content_hash": content_hash,
    }


def apply_review_payload(connection, competition_id: int, notice: dict, *, notice_version_id: int | None = None) -> dict:
    """Apply an approved normalized notice to a competition and its deadlines."""

    notice = validate_normalized_notice(notice)
    canonical = canonical_url(notice["source_url"])
    notice["source_url"] = canonical
    content_hash = notice_content_hash(notice)
    existing = connection.execute("SELECT * FROM competition WHERE id = ?", (competition_id,)).fetchone()
    if existing is None:
        raise NoticeValidationError("审核关联的赛事不存在")
    was_approved = existing["review_status"] == "approved"
    evidence = _evidence_snapshot(notice, content_hash, notice_version_id)
    values = _competition_values(notice, canonical, content_hash, evidence)
    values["review_status"] = "approved"
    values["is_demo"] = 1 if notice.get("sample_type") == "synthetic" else 0
    assignments = ", ".join(f"{key} = ?" for key in values)
    next_version = int(existing["version"] or 1) + (1 if was_approved else 0)
    connection.execute(
        f"UPDATE competition SET {assignments}, version = ?, updated_at = ? WHERE id = ?",
        [*values.values(), next_version, now_iso(), competition_id],
    )
    _upsert_deadline_rows(connection, competition_id, notice)
    return competition_snapshot(connection, competition_id) or {}


def load_notice_file(path: str | Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))
