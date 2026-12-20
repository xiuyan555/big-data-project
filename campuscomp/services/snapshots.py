"""赛事字段变更快照：保存旧值、新值、触发批次和抓取证据。"""
from __future__ import annotations

import json
import sqlite3

from ..utils import now_iso


SNAPSHOT_FIELD_LABELS = {
    "title": "标题",
    "organizer": "主办方",
    "category": "分类",
    "tags": "标签",
    "summary": "摘要",
    "registration_start": "报名开始",
    "registration_deadline": "报名截止",
    "registration_url": "报名入口",
    "event_start": "比赛开始",
    "event_end": "比赛结束",
    "detail_url": "详情地址",
    "official_url": "官方链接",
    "detail_content": "详情正文",
    "eligibility_json": "资格条件",
    "source_name": "来源名称",
    "source_url": "来源页面",
    "published_at": "发布时间",
}
SNAPSHOT_FIELDS = set(SNAPSHOT_FIELD_LABELS)
MAX_SNAPSHOT_VALUE_CHARS = 2000
MAX_EVIDENCE_CHARS = 800


def _truncate(value, limit: int) -> str | None:
    if value is None:
        return None
    if isinstance(value, (dict, list)):
        text = json.dumps(value, ensure_ascii=False)
    else:
        text = str(value)
    if len(text) <= limit:
        return text
    return text[:limit] + "…（已截断）"


def evidence_excerpt(value, limit: int = MAX_EVIDENCE_CHARS) -> str:
    return _truncate(value, limit) or ""


def record_competition_snapshots(
    connection: sqlite3.Connection,
    *,
    competition_id: int,
    run_id: int | None,
    crawl_item_id: int | None,
    old_values: dict,
    new_values: dict,
    source_url: str = "",
    evidence_excerpt: str = "",
    evidence_source: str = "",
    change_type: str = "updated",
) -> int:
    """记录字段级变化；值未变化时跳过。"""
    created_at = now_iso()
    count = 0
    for field_name, new_value in new_values.items():
        if field_name not in SNAPSHOT_FIELDS:
            continue
        old_value = old_values.get(field_name)
        if old_value == new_value:
            continue
        connection.execute(
            "INSERT INTO competition_snapshot "
            "(competition_id, run_id, crawl_item_id, change_type, field_name, "
            "old_value, new_value, source_url, evidence_excerpt, evidence_source, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                competition_id,
                run_id,
                crawl_item_id,
                change_type,
                field_name,
                _truncate(old_value, MAX_SNAPSHOT_VALUE_CHARS),
                _truncate(new_value, MAX_SNAPSHOT_VALUE_CHARS),
                source_url or None,
                evidence_excerpt or None,
                evidence_source or None,
                created_at,
            ),
        )
        count += 1
    return count
