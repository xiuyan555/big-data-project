from __future__ import annotations

import json
from pathlib import Path

from campuscomp.services.source_admission import (
    source_admission_status,
    source_network_allowed,
    source_readiness_report,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_current_sources_have_clear_admission_report(app_factory):
    app = app_factory()
    report = source_readiness_report(app.config)

    assert report["total"] >= 5
    assert report["counts"]["fixture_only"] >= 1
    assert report["counts"]["pending"] >= 1
    assert any(item["source_id"] == "w52jingsai" for item in report["blockers"])
    assert any(item["id"] == "campus-demo" and item["network_allowed"] for item in report["items"])


def test_explicit_policy_status_overrides_source_defaults(tmp_path, app_factory):
    source_file = tmp_path / "sources.json"
    source_file.write_text(json.dumps({
        "sources": [
            {"id": "allowed-source", "name": "允许来源", "policy_status": "allowed", "enabled": True},
            {"id": "pending-source", "name": "待审来源", "policy_status": "pending", "enabled": True},
            {"id": "rejected-source", "name": "拒绝来源", "policy_status": "rejected", "enabled": True},
            {"id": "fixture-source", "name": "演示来源", "kind": "fixture"},
        ],
    }, ensure_ascii=False), encoding="utf-8")
    app = app_factory(SOURCES_PATH=str(source_file))
    report = source_readiness_report(app.config)

    assert report["counts"]["allowed"] == 1
    assert report["counts"]["pending"] == 1
    assert report["counts"]["rejected"] == 1
    assert report["counts"]["fixture_only"] == 1
    assert source_network_allowed({"id": "pending-source", "policy_status": "pending", "enabled": True}) is False
    assert source_network_allowed({"id": "allowed-source", "policy_status": "allowed", "enabled": True}) is True
    assert source_admission_status({"id": "x", "requires_permission": True, "enabled": True}) == "pending"
