import json
from pathlib import Path

import pytest

from app.crawlers.review import review_notice


SOURCES = Path(__file__).resolve().parents[2] / "docs" / "sources"
REGISTRY = SOURCES / "registry.csv"
SAMPLE = SOURCES / "examples" / "src-004-2026-international.json"


def test_official_sample_stays_pending_and_keeps_exact_deadline():
    result = review_notice(SAMPLE, REGISTRY)

    assert result["review_status"] == "pending"
    assert result["source_policy_status"] == "pending"
    notice = result["notice"]
    assert notice["track"] == "高教主赛道国际参赛项目"
    assert notice["deadlines"][0]["kind"] == "organizer_registration"
    assert notice["deadlines"][0]["at"] == "2026-09-16T00:00:00+08:00"


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("source_id", "src-unknown", "来源未登记"),
        ("source_url", "https://cy.ncss.cn/login", "候选路径"),
        ("source_url", "https://offsite.example/en/notifications/sample", "候选路径"),
        ("sample_type", "synthetic", "实际公告"),
    ],
)
def test_rejects_unregistered_or_unrelated_inputs(tmp_path, field, value, message):
    payload = json.loads(SAMPLE.read_text(encoding="utf-8"))
    payload[field] = value
    path = tmp_path / "notice.json"
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match=message):
        review_notice(path, REGISTRY)


def test_rejects_evidence_from_a_different_notice(tmp_path):
    payload = json.loads(SAMPLE.read_text(encoding="utf-8"))
    payload["deadlines"][0]["evidence"]["source_url"] = "https://cy.ncss.cn/en/notifications/other"
    path = tmp_path / "notice.json"
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match="同一份官方公告"):
        review_notice(path, REGISTRY)
