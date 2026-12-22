"""AI 推荐结果评估：把缓存结果转成可比较的质量指标。"""
from __future__ import annotations

from collections import Counter
from datetime import datetime

from ..utils import effective_deadline, now_local


def _round(value: float | None, digits: int = 1):
    return round(value, digits) if value is not None else None


def evaluate_recommendation_result(
    result: dict,
    competitions: list[dict],
    *,
    fallback_ids: list[int] | None = None,
    pool_meta: dict | None = None,
    now: datetime | None = None,
    feedback_by_competition: dict[int, str] | None = None,
) -> dict:
    """评估一次推荐结果，不访问网络，也不依赖缓存表结构。"""
    now = now or now_local()
    competitions_by_id = {
        competition["id"]: competition
        for competition in competitions
        if competition.get("id") is not None
    }
    recommendations = result.get("recommendations") or []
    ids = [item.get("competition_id") for item in recommendations]
    numeric_ids = [item_id for item_id in ids if isinstance(item_id, int)]
    duplicate_ids = sorted({
        item_id for item_id, count in Counter(numeric_ids).items() if count > 1
    })
    seen_ids: set[int] = set()
    valid_entries: list[tuple[int, dict]] = []
    invalid_ids: list = []
    for item, item_id in zip(recommendations, ids):
        if item_id in seen_ids:
            continue
        seen_ids.add(item_id)
        if isinstance(item_id, int) and item_id in competitions_by_id:
            valid_entries.append((item_id, item))
        else:
            invalid_ids.append(item_id)
    valid_ids = [item_id for item_id, _ in valid_entries]
    rows = [competitions_by_id[item_id] for item_id in valid_ids]
    scores = [
        float(item.get("match_score"))
        for _, item in valid_entries
        if isinstance(item.get("match_score"), (int, float))
        and not isinstance(item.get("match_score"), bool)
    ]
    source_counts = Counter(
        str(row.get("source_name") or "未注明来源") for row in rows
    )
    category_counts = Counter(
        str(row.get("category") or "其他") for row in rows
    )
    expired_count = 0
    demo_count = 0
    for row in rows:
        if row.get("is_demo"):
            demo_count += 1
        deadline = effective_deadline(row.get("registration_deadline"))
        if deadline is not None and deadline < now:
            expired_count += 1

    fallback_ids = fallback_ids or []
    fallback_set = set(fallback_ids)
    valid_set = set(valid_ids)
    overlap = sorted(valid_set & fallback_set)
    feedback_map = feedback_by_competition or {}
    known_feedback = {"like", "dislike", "applied", "hidden"}
    feedback_counts = Counter(
        feedback_map.get(item_id)
        if feedback_map.get(item_id) in known_feedback
        else "unrated"
        for item_id in valid_ids
    )
    feedback_count = len(valid_ids) - feedback_counts.get("unrated", 0)
    candidate_count = (pool_meta or {}).get("candidate_count")
    return {
        "recommendation_count": len(recommendations),
        "valid_count": len(valid_ids),
        "invalid_count": len(invalid_ids),
        "invalid_ids": invalid_ids,
        "duplicate_ids": duplicate_ids,
        "source_count": len(source_counts),
        "source_distribution": dict(source_counts.most_common()),
        "top_source": source_counts.most_common(1)[0] if source_counts else None,
        "category_distribution": dict(category_counts.most_common()),
        "average_score": _round(sum(scores) / len(scores) if scores else None),
        "min_score": _round(min(scores) if scores else None),
        "max_score": _round(max(scores) if scores else None),
        "demo_count": demo_count,
        "expired_count": expired_count,
        "fallback_overlap_count": len(overlap),
        "fallback_overlap_ratio": _round(
            len(overlap) / len(valid_set) if valid_set else None, 2
        ),
        "fallback_overlap_ids": overlap,
        "candidate_count": candidate_count,
        "pool_coverage": _round(
            len(valid_set) / candidate_count if candidate_count else None, 2
        ),
        "feedback_count": feedback_count,
        "feedback_coverage": _round(
            feedback_count / len(valid_ids) if valid_ids else None, 2
        ),
        "feedback_distribution": {
            key: feedback_counts.get(key, 0)
            for key in ("like", "dislike", "applied", "hidden", "unrated")
        },
    }
