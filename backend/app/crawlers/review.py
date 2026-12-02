import csv
from pathlib import Path
from urllib.parse import urlsplit

from app.crawlers.normalized import NormalizedNotice


def review_notice(notice_file: Path, registry_file: Path) -> dict:
    """Check a hand-prepared official notice for review, without network or database access."""
    notice = NormalizedNotice.model_validate_json(notice_file.read_text(encoding="utf-8-sig"))
    if notice.sample_type != "real":
        raise ValueError("请使用实际公告整理出的 real 文件；合成样本继续用现有测试")

    with registry_file.open(encoding="utf-8-sig", newline="") as registry:
        source = next((row for row in csv.DictReader(registry) if row["source_id"] == notice.source_id), None)
    if not source or source["policy_status"] not in {"pending", "allowed"}:
        raise ValueError("来源未登记或已拒绝")

    expected_host = urlsplit(source["base_url"]).hostname
    detail = urlsplit(notice.source_url)
    paths = source["target_paths"].split(";")
    if detail.hostname != expected_host or not any(
        path and (detail.path == path or (path.endswith("/") and detail.path.startswith(path)))
        for path in paths
    ):
        raise ValueError("公告链接不在来源台账登记的域名及候选路径内")

    evidence = [*notice.field_evidence.values(), *(deadline.evidence for deadline in notice.deadlines)]
    if any(item.origin not in {"source_page", "source_api"} or item.source_url != notice.source_url for item in evidence):
        raise ValueError("本次预审的字段和时间证据必须来自同一份官方公告")

    return {
        "review_status": "pending",
        "source_policy_status": source["policy_status"],
        "source_name": source["name"],
        "notice": notice.model_dump(mode="json"),
    }
