from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from campuscomp.db import connect_db
from campuscomp.services.data_quality import backfill_from_detail_content
from campuscomp.services.eligibility import backfill_eligibility
from campuscomp.services.snapshots import record_competition_snapshots
from campuscomp.utils import now_iso


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def insert_competition(connection, *, title="快照测试赛事", detail_url="https://example.test/snapshot"):
    now = now_iso()
    cursor = connection.execute(
        "INSERT INTO competition "
        "(title, organizer, category, tags, summary, registration_deadline, "
        "detail_url, source_name, source_url, fetched_at, is_demo, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)",
        (
            title,
            "测试主办方",
            "其他",
            "[]",
            "快照测试摘要",
            "2028-01-01",
            detail_url,
            "测试来源",
            "https://example.test/source",
            now,
            now,
            now,
        ),
    )
    connection.commit()
    return int(cursor.lastrowid)


def insert_run(connection):
    now = now_iso()
    cursor = connection.execute(
        "INSERT INTO crawl_run (status, source_count, trigger, started_at) "
        "VALUES ('completed', 1, 'manual', ?)",
        (now,),
    )
    connection.commit()
    return int(cursor.lastrowid)


def wait_run(client, run_id: int) -> dict:
    for _ in range(200):
        response = client.get(f"/admin/crawl/status/{run_id}")
        data = response.get_json()
        if data["status"] != "running":
            return data
        time.sleep(0.02)
    raise AssertionError("爬虫运行未结束")


def test_crawl_update_records_snapshot_with_batch_and_evidence(app_factory, tmp_path):
    sources = json.loads((PROJECT_ROOT / "sources.json").read_text(encoding="utf-8"))
    campus = next(source for source in sources["sources"] if source["id"] == "campus-demo")
    campus["refresh_existing"] = True
    source_path = tmp_path / "sources.json"
    source_path.write_text(json.dumps(sources, ensure_ascii=False), encoding="utf-8")

    app = app_factory(SOURCES_PATH=str(source_path))
    connection = connect_db(app.config["DATABASE_PATH"])
    try:
        competition_id = insert_competition(
            connection,
            title="旧的人工智能赛事标题",
            detail_url="/demo/notices/ai-campus-2028",
        )
    finally:
        connection.close()

    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin123"})
    started = client.post("/admin/crawl/start", json={"source_ids": ["campus-demo"]})
    assert started.status_code == 202
    run_id = started.get_json()["run_id"]
    data = wait_run(client, run_id)
    assert data["status"] == "completed"

    connection = connect_db(app.config["DATABASE_PATH"])
    try:
        snapshot = connection.execute(
            "SELECT * FROM competition_snapshot "
            "WHERE competition_id = ? AND run_id = ? "
            "AND field_name = 'registration_deadline'",
            (competition_id, run_id),
        ).fetchone()
        assert snapshot is not None
        assert snapshot["old_value"] == "2028-01-01"
        assert snapshot["new_value"].startswith("2028-03-15")
        assert snapshot["crawl_item_id"] is not None
        assert snapshot["evidence_excerpt"]
        assert snapshot["evidence_source"] in {"detail_content", "summary", "raw_json"}
    finally:
        connection.close()


def test_backfill_records_snapshot_with_run_and_detail_evidence(app_factory):
    app = app_factory(SEED_DEMO=False)
    connection = connect_db(app.config["DATABASE_PATH"])
    try:
        run_id = insert_run(connection)
        now = now_iso()
        cursor = connection.execute(
            "INSERT INTO competition "
            "(title, organizer, detail_url, detail_content, source_name, source_url, "
            "fetched_at, is_demo, created_at, updated_at, published_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)",
            (
                "正文补全测试赛事",
                "来源页面未注明",
                "https://example.test/backfill-snapshot",
                "报名时间：2026年12月1日至12月31日；主办单位：补全测试协会。",
                "测试来源",
                "https://example.test/source",
                now,
                now,
                now,
                "2026-11-20",
            ),
        )
        competition_id = int(cursor.lastrowid)
        connection.commit()

        filled = backfill_from_detail_content(connection, run_id=run_id)
        connection.commit()
        assert filled["rows"] == 1

        snapshots = [
            dict(row) for row in connection.execute(
                "SELECT * FROM competition_snapshot "
                "WHERE competition_id = ? ORDER BY id",
                (competition_id,),
            ).fetchall()
        ]
        fields = {item["field_name"]: item for item in snapshots}
        assert {"registration_start", "registration_deadline", "organizer"} <= set(fields)
        assert fields["registration_deadline"]["run_id"] == run_id
        assert fields["registration_deadline"]["crawl_item_id"] is None
        assert fields["registration_deadline"]["old_value"] is None
        assert fields["registration_deadline"]["new_value"] == "2026-12-31"
        assert fields["registration_deadline"]["evidence_source"] == "detail_content"
        assert "报名时间" in fields["registration_deadline"]["evidence_excerpt"]
    finally:
        connection.close()


def test_snapshot_history_page_shows_field_diff_and_evidence(app_factory):
    app = app_factory()
    connection = connect_db(app.config["DATABASE_PATH"])
    try:
        competition_id = insert_competition(connection)
        run_id = insert_run(connection)
        record_competition_snapshots(
            connection,
            competition_id=competition_id,
            run_id=run_id,
            crawl_item_id=None,
            old_values={"title": "旧赛事名称", "registration_deadline": "2028-01-01"},
            new_values={"title": "新赛事名称", "registration_deadline": "2028-01-01"},
            source_url="https://example.test/source",
            evidence_excerpt="报名截止以官网通知为准。",
            evidence_source="summary",
        )
        connection.commit()
    finally:
        connection.close()

    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "admin123"})
    dashboard = client.get("/admin")
    assert dashboard.status_code == 200
    dashboard_text = dashboard.get_data(as_text=True)
    assert "最近字段快照" in dashboard_text
    assert "旧赛事名称" in dashboard_text
    assert "新赛事名称" in dashboard_text

    history = client.get(f"/admin/competitions/{competition_id}/history")
    assert history.status_code == 200
    history_text = history.get_data(as_text=True)
    assert "字段变更历史" in history_text
    assert "标题" in history_text
    assert "旧赛事名称" in history_text
    assert "新赛事名称" in history_text
    assert "报名截止以官网通知为准" in history_text
    assert "summary" in history_text



def test_backfill_eligibility_records_snapshot_without_batch(app_factory):
    app = app_factory(SEED_DEMO=False)
    connection = connect_db(app.config["DATABASE_PATH"])
    try:
        now = now_iso()
        cursor = connection.execute(
            "INSERT INTO competition "
            "(title, organizer, detail_url, detail_content, eligibility_json, "
            "source_name, source_url, fetched_at, is_demo, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)",
            (
                "资格快照测试赛事",
                "测试主办方",
                "https://example.test/eligibility-snapshot",
                "参赛资格：本科生，专业不限，3-5人团队。",
                "{}",
                "测试来源",
                "https://example.test/source",
                now,
                now,
                now,
            ),
        )
        competition_id = int(cursor.lastrowid)
        connection.commit()

        updated = backfill_eligibility(connection)
        connection.commit()
        assert updated == 1

        snapshot = connection.execute(
            "SELECT * FROM competition_snapshot "
            "WHERE competition_id = ? AND field_name = 'eligibility_json'",
            (competition_id,),
        ).fetchone()
        assert snapshot is not None
        assert snapshot["run_id"] is None
        assert snapshot["crawl_item_id"] is None
        assert snapshot["old_value"] == "{}"
        assert snapshot["new_value"] != "{}"
        assert snapshot["evidence_source"] == "detail_content"
        assert "参赛资格" in snapshot["evidence_excerpt"]
    finally:
        connection.close()
