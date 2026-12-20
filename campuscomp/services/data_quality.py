"""赛事数据质量快照：缺失字段、截止状态与报名入口类型。"""
from __future__ import annotations

from collections import Counter
from datetime import datetime

from ..utils import clean_text, effective_deadline, now_iso, now_local
from .catalog import registration_action
from .cleaning import (
    extract_organizer,
    extract_registration_window,
    is_informational_title,
    normalize_date,
)
from .snapshots import evidence_excerpt, record_competition_snapshots


def competition_quality_summary(
    competitions: list[dict],
    *,
    now: datetime | None = None,
) -> dict:
    now = now or now_local()
    real = [item for item in competitions if not item.get("is_demo")]
    active_real = []
    expired_real = 0
    missing_deadline = 0
    missing_organizer = 0
    missing_detail = 0
    for item in real:
        if not clean_text(item.get("registration_deadline")):
            missing_deadline += 1
        organizer = clean_text(item.get("organizer"))
        if not organizer or organizer == "来源页面未注明":
            missing_organizer += 1
        if not clean_text(item.get("detail_content")):
            missing_detail += 1
        deadline = effective_deadline(item.get("registration_deadline"))
        if deadline is not None and deadline < now:
            expired_real += 1
        else:
            active_real.append(item)
    kinds = Counter(registration_action(item)["kind"] for item in real)
    return {
        "total": len(competitions),
        "real_total": len(real),
        "demo_total": len(competitions) - len(real),
        "active_real": len(active_real),
        "expired_real": expired_real,
        "missing_deadline": missing_deadline,
        "missing_organizer": missing_organizer,
        "missing_detail": missing_detail,
        "deadline_coverage": round(
            (len(real) - missing_deadline) / len(real), 2
        ) if real else None,
        "direct_entry": kinds.get("registration", 0),
        "official_only": kinds.get("official", 0),
        "notice_only": kinds.get("notice", 0),
        "no_entry": kinds.get("none", 0),
    }


def backfill_from_detail_content(connection, *, run_id: int | None = None) -> dict:
    """从已入库的详情正文补齐缺失的报名时间、截止时间和主办方。"""
    rows = connection.execute(
        "SELECT id, organizer, registration_start, registration_deadline, "
        "detail_content, published_at, source_url FROM competition "
        "WHERE detail_content IS NOT NULL AND detail_content != '' "
        "AND (registration_start IS NULL OR registration_start = '' "
        "OR registration_deadline IS NULL OR registration_deadline = '' "
        "OR organizer IS NULL OR organizer = '' OR organizer = '来源页面未注明')"
    ).fetchall()
    filled = {
        "rows": 0,
        "deadline": 0,
        "organizer": 0,
        "start": 0,
    }
    for row in rows:
        detail_content = row["detail_content"] or ""
        found_start, found_deadline = extract_registration_window(
            detail_content, reference_date=normalize_date(row["published_at"])
        )
        found_organizer = extract_organizer(detail_content)
        updates: dict = {}
        if not row["registration_start"] and found_start:
            updates["registration_start"] = found_start
            filled["start"] += 1
        if not row["registration_deadline"] and found_deadline:
            updates["registration_deadline"] = found_deadline
            filled["deadline"] += 1
        organizer = clean_text(row["organizer"])
        if (not organizer or organizer == "来源页面未注明") and found_organizer:
            updates["organizer"] = found_organizer
            filled["organizer"] += 1
        if not updates:
            continue
        old_values = {key: row[key] for key in updates}
        new_values = dict(updates)
        updates["updated_at"] = now_iso()
        assignments = ", ".join(f"{key} = ?" for key in updates)
        connection.execute(
            f"UPDATE competition SET {assignments} WHERE id = ?",
            [*updates.values(), row["id"]],
        )
        if run_id is not None:
            record_competition_snapshots(
                connection,
                competition_id=int(row["id"]),
                run_id=run_id,
                crawl_item_id=None,
                old_values=old_values,
                new_values=new_values,
                source_url=row["source_url"] or "",
                evidence_excerpt=evidence_excerpt(detail_content),
                evidence_source="detail_content",
            )
        filled["rows"] += 1
    return filled


def remove_informational_competitions(connection) -> int:
    """删除明显是报名指南/考试内容/征集通知的信息页，保留原始抓取记录。"""
    rows = connection.execute(
        "SELECT id, title FROM competition"
    ).fetchall()
    ids = [row["id"] for row in rows if is_informational_title(row["title"])]
    for competition_id in ids:
        connection.execute("DELETE FROM competition WHERE id = ?", (competition_id,))
    return len(ids)
