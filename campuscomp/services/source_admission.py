"""C1：Flask 版来源准入状态和清晰度报告。

新的 Flask 项目使用 sources.json 作为来源配置。该模块不改变现有抓取逻辑，
而是把每个来源的身份、启用状态、授权要求和可选 policy_status 统一成可查看的
准入报告，供管理员页面和后续 C3 来源门禁使用。
"""
from __future__ import annotations

from collections import Counter

from .sources import load_source_config


VALID_POLICY_STATUSES = {"allowed", "pending", "rejected", "fixture_only"}


def source_admission_status(source: dict) -> str:
    """Return a normalized C-part source status without inventing legal approval."""

    if source.get("kind") == "fixture":
        return "fixture_only"
    explicit = str(source.get("policy_status", "")).strip().lower()
    if explicit in VALID_POLICY_STATUSES:
        return explicit
    if source.get("requires_permission"):
        return "pending"
    if source.get("enabled", True):
        return "configured"
    return "pending"


def source_network_allowed(source: dict) -> bool:
    """Whether this source may be used by the current crawler path."""

    status = source_admission_status(source)
    enabled = bool(source.get("enabled", True))
    if status == "allowed":
        return enabled
    # 兼容现有 Flask 来源：没有显式 policy_status 时保持原来的 enabled 行为；
    # 显式标记为 pending/rejected 的来源必须停止。
    if status == "configured":
        return enabled and not bool(source.get("requires_permission"))
    if status == "fixture_only":
        return True
    return False


def source_readiness_report(config) -> dict:
    source_config = load_source_config(config)
    counts: Counter[str] = Counter()
    blockers: list[dict] = []
    items: list[dict] = []
    for source in source_config.get("sources", []):
        status = source_admission_status(source)
        enabled = bool(source.get("enabled", True))
        allowed = source_network_allowed(source)
        counts[status] += 1
        item = {
            "id": source.get("id", ""),
            "name": source.get("name", ""),
            "kind": source.get("kind", "http"),
            "enabled": enabled,
            "requires_permission": bool(source.get("requires_permission")),
            "policy_status": status,
            "network_allowed": allowed,
        }
        items.append(item)
        if not allowed:
            blockers.append({
                "source_id": item["id"],
                "name": item["name"],
                "reason": (
                    "来源需要站点授权"
                    if item["requires_permission"]
                    else f"来源当前状态为 {status}，不能访问网络"
                ),
            })
    return {
        "total": len(items),
        "counts": dict(counts),
        "items": items,
        "blockers": blockers,
        "network_blocked_count": len(blockers),
    }
