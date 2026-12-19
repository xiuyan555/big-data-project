from __future__ import annotations

import json
import sqlite3
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from campuscomp.services import ai_recommender, crawler, parsers, scheduler
from campuscomp.services.cleaning import (
    clean_competition_item,
    extract_organizer,
    extract_registration_window,
)
from campuscomp.services.data_quality import (
    backfill_from_detail_content,
    competition_quality_summary,
    remove_informational_competitions,
)
from campuscomp.services.parsers import SourceCrawlResult
from campuscomp.services.fetcher import FetchError, RateLimitedError, SourceAccessError
from campuscomp.services.recommendation_eval import evaluate_recommendation_result
from campuscomp.services.scheduler import (
    auto_crawl_sources,
    initial_auto_run_at,
    next_auto_crawl_at,
    parse_auto_crawl_time,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def login(client, username: str, password: str) -> None:
    response = client.post(
        "/login", data={"username": username, "password": password}
    )
    assert response.status_code == 302


def db_connection(app):
    connection = sqlite3.connect(app.config["DATABASE_PATH"])
    connection.row_factory = sqlite3.Row
    return connection


def wait_run(admin_client, run_id: int) -> dict:
    data = None
    for _ in range(250):
        data = admin_client.get(f"/admin/crawl/status/{run_id}").get_json()
        if data["status"] != "running":
            return data
        time.sleep(0.05)
    raise AssertionError("爬虫任务未在预期时间内结束")


def test_auto_crawl_schedule_helpers_and_sources():
    config = {
        "AUTO_CRAWL_ENABLED": True,
        "AUTO_CRAWL_TIME": "08:30",
        "BASE_DIR": PROJECT_ROOT,
        "SOURCES_PATH": str(PROJECT_ROOT / "sources.json"),
    }
    assert parse_auto_crawl_time("7:05") == (7, 5)
    assert parse_auto_crawl_time("bad") == (8, 30)
    assert next_auto_crawl_at(config, datetime(2026, 12, 19, 7, 0)) == datetime(
        2026, 12, 19, 8, 30
    )
    assert next_auto_crawl_at(config, datetime(2026, 12, 19, 9, 0)) == datetime(
        2026, 12, 20, 8, 30
    )
    assert next_auto_crawl_at(
        {**config, "AUTO_CRAWL_ENABLED": False}, datetime(2026, 12, 19, 7, 0)
    ) is None
    source_ids = [source["id"] for source in auto_crawl_sources(config)]
    assert source_ids == [
        "jingsaitongzhi", "daxueshengjingsai", "x172xiaoyuan"
    ]
    assert "campus-demo" not in source_ids
    assert "w52jingsai" not in source_ids


def test_initial_auto_crawl_catches_up_once_per_day(app_factory):
    app = app_factory(
        AUTO_CRAWL_ENABLED=True,
        AUTO_CRAWL_TIME="08:30",
        AUTO_CRAWL_CATCH_UP=True,
        AUTO_CRAWL_STARTUP_DELAY_SECONDS=7,
    )
    now = datetime(2026, 12, 19, 15, 0)
    assert initial_auto_run_at(app, now) == now + timedelta(seconds=7)
    with db_connection(app) as connection:
        connection.execute(
            "INSERT INTO crawl_run (status, source_count, trigger, started_at) "
            "VALUES ('completed', 3, 'auto', ?)",
            ("2026-12-19T09:00:00",),
        )
        connection.commit()
    assert initial_auto_run_at(app, now) == datetime(2026, 12, 20, 8, 30)


def test_admin_shows_auto_crawl_schedule_and_quality(app_factory):
    app = app_factory(AUTO_CRAWL_ENABLED=True, AUTO_CRAWL_TIME="08:30")
    client = app.test_client()
    login(client, "admin", "admin123")
    text = client.get("/admin").get_data(as_text=True)
    assert "每天 08:30 自动抓取" in text
    assert "最近自动抓取" in text
    assert "下次自动抓取" in text
    assert "缺报名/投稿截止" in text
    assert "报名入口" in text
    assert "手动启动爬虫" in text


def test_deadline_extraction_covers_submission_and_participation_windows():
    assert extract_registration_window(
        "投稿时间:2026年1月8日 – 2026年5月31日 23:59:59",
        reference_date=date(2026, 1, 1),
    ) == ("2026-01-08", "2026-05-31 23:59")
    assert extract_registration_window(
        "答题时间：即日起-2026年12月24日", reference_date=date(2026, 12, 11)
    ) == ("2026-12-11", "2026-12-24")
    assert extract_registration_window(
        "请于2026年9月25日前提交报名表", reference_date=date(2026, 9, 1)
    ) == (None, "2026-09-25")
    assert extract_registration_window(
        "申报时间：2026年6月1日至30日", reference_date=date(2026, 6, 1)
    ) == ("2026-06-01", "2026-06-30")
    assert extract_registration_window(
        "报名时间：即日起至12月31日 题目发布时间：12月8日 译文提交截止时间：12月31日",
        reference_date=date(2026, 12, 11),
    ) == ("2026-12-11", "2026-12-31")
    assert extract_registration_window(
        "未明确统一的具体报名截止日。专项赛投稿时间为2026年10月20日至2026年12月31日。",
        reference_date=date(2026, 10, 1),
    ) == (None, None)
    assert extract_registration_window(
        "报名结束后，比赛时间：2026年6月1日-6月5日",
        reference_date=date(2026, 6, 1),
    ) == (None, None)
    assert extract_registration_window(
        "比赛时间：2027年6月1日-6月5日", reference_date=date(2026, 6, 1)
    ) == (None, None)


def test_cleaner_uses_detail_content_for_organizer_and_deadline():
    cleaned = clean_competition_item(
        {
            "title": "2026年测试数学建模大赛",
            "detail_url": "https://example.test/modeling",
            "summary": "面向高校学生的数学建模赛事。",
            "detail_content": "报名截止时间：2026年12月30日；主办单位：测试协会。",
            "published_at": "2026-12-01",
        },
        {
            "name": "测试来源",
            "base_url": "https://example.test",
            "list_url": "https://example.test/list",
        },
    )
    assert cleaned["registration_deadline"] == "2026-12-30"
    assert cleaned["organizer"] == "测试协会"
    assert extract_organizer(
        "主办单位 中国语文报刊协会读写教学分会 （二）组织单位 某组委会"
    ) == "中国语文报刊协会读写教学分会"
    assert extract_organizer(
        "本次大赛由中国声学学会主办，设置两个赛道。"
    ) == "中国声学学会"


def test_backfill_from_stored_detail_content(app_factory):
    app = app_factory(SEED_DEMO=False)
    with db_connection(app) as connection:
        connection.execute(
            "INSERT INTO competition "
            "(title, organizer, detail_url, detail_content, source_name, "
            "fetched_at, created_at, updated_at, published_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "2026年测试补全大赛",
                "来源页面未注明",
                "https://example.test/backfill",
                "报名时间：2026年12月1日至12月31日；主办单位：补全测试协会。",
                "测试来源",
                "2026-12-19T12:00:00",
                "2026-12-19T12:00:00",
                "2026-12-19T12:00:00",
                "2026-11-20",
            ),
        )
        row_id = connection.execute(
            "SELECT id FROM competition WHERE detail_url = ?",
            ("https://example.test/backfill",),
        ).fetchone()["id"]
        filled = backfill_from_detail_content(connection)
        connection.commit()
        assert filled["rows"] == 1
        assert filled["deadline"] == 1
        assert filled["organizer"] == 1
        row = connection.execute(
            "SELECT registration_start, registration_deadline, organizer "
            "FROM competition WHERE id = ?",
            (row_id,),
        ).fetchone()
        assert row["registration_start"] == "2026-12-01"
        assert row["registration_deadline"] == "2026-12-31"
        assert row["organizer"] == "补全测试协会"
def test_competition_quality_summary():
    competitions = [
        {
            "id": 1, "is_demo": 0, "registration_deadline": "2026-12-31",
            "organizer": "主办方 A", "detail_url": "https://example.test/1",
            "registration_url": "https://example.test/1/reg",
            "official_url": "", "detail_content": "正文",
        },
        {
            "id": 2, "is_demo": 0, "registration_deadline": None,
            "organizer": "来源页面未注明", "detail_url": "https://example.test/2",
            "registration_url": "", "official_url": "https://example.test/2/official",
            "detail_content": "",
        },
        {
            "id": 3, "is_demo": 0, "registration_deadline": "2026-12-01",
            "organizer": "主办方 C", "detail_url": "https://example.test/3",
            "registration_url": "", "official_url": "", "detail_content": "正文",
        },
        {
            "id": 4, "is_demo": 1, "registration_deadline": "2026-12-31",
            "organizer": "", "detail_url": "/demo/notices/x",
            "registration_url": "", "official_url": "", "detail_content": "正文",
        },
    ]
    summary = competition_quality_summary(
        competitions, now=datetime(2026, 12, 19, 12, 0)
    )
    assert summary["real_total"] == 3
    assert summary["demo_total"] == 1
    assert summary["active_real"] == 2
    assert summary["expired_real"] == 1
    assert summary["missing_deadline"] == 1
    assert summary["missing_organizer"] == 1
    assert summary["missing_detail"] == 1
    assert summary["direct_entry"] == 1
    assert summary["official_only"] == 1
    assert summary["notice_only"] == 1
    assert summary["deadline_coverage"] == 0.67


def test_remove_informational_competitions(app_factory):
    app = app_factory(SEED_DEMO=False)
    with db_connection(app) as connection:
        for title, url in (
            ("第十七届全国大学生数学竞赛报名入口", "https://example.test/info"),
            ("2027年全国大学生人工智能创新大赛", "https://example.test/event"),
        ):
            connection.execute(
                "INSERT INTO competition "
                "(title, detail_url, source_name, fetched_at, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    title, url, "测试来源",
                    "2026-12-19T12:00:00", "2026-12-19T12:00:00",
                    "2026-12-19T12:00:00",
                ),
            )
        connection.commit()
        assert remove_informational_competitions(connection) == 1
        connection.commit()
        remaining = [
            row["title"] for row in connection.execute(
                "SELECT title FROM competition"
            ).fetchall()
        ]
        assert remaining == ["2027年全国大学生人工智能创新大赛"]


def test_evaluate_recommendation_result_metrics():
    competitions = [
        {"id": 1, "source_name": "A", "category": "人工智能", "is_demo": 0,
         "registration_deadline": "2026-12-31"},
        {"id": 2, "source_name": "B", "category": "计算机", "is_demo": 0,
         "registration_deadline": "2026-12-01"},
        {"id": 3, "source_name": "A", "category": "计算机", "is_demo": 0,
         "registration_deadline": "2026-12-31"},
    ]
    result = {
        "recommendations": [
            {"competition_id": 1, "match_score": 80, "reason": "相关"},
            {"competition_id": 2, "match_score": 60, "reason": "相关"},
            {"competition_id": 999, "match_score": 99, "reason": "无效"},
            {"competition_id": 1, "match_score": 70, "reason": "重复"},
        ]
    }
    metrics = evaluate_recommendation_result(
        result,
        competitions,
        fallback_ids=[1, 3],
        pool_meta={"candidate_count": 10},
        now=datetime(2026, 12, 19, 12, 0),
    )
    assert metrics["recommendation_count"] == 4
    assert metrics["valid_count"] == 2
    assert metrics["invalid_count"] == 1
    assert metrics["invalid_ids"] == [999]
    assert metrics["duplicate_ids"] == [1]
    assert metrics["source_count"] == 2
    assert metrics["average_score"] == 70.0
    assert metrics["expired_count"] == 1
    assert metrics["fallback_overlap_count"] == 1
    assert metrics["fallback_overlap_ratio"] == 0.5
    assert metrics["pool_coverage"] == 0.2


def test_local_fallback_uses_goals_and_experience():
    profile = {
        "major": "",
        "skills": ["Python"],
        "interest_tracks": ["数学建模"],
        "preferred_levels": [],
        "team_preference": "",
        "weekly_hours": "",
        "competition_goals": ["保研加分", "积累作品"],
        "certificates": ["校级数学建模三等奖"],
        "experience": "参与数学建模竞赛，负责数据清洗与 Python 建模",
    }
    competition = {
        "id": 1,
        "title": "全国大学生数学建模竞赛",
        "category": "数学建模",
        "tags": ["数学建模"],
        "summary": "面向全国高校，提交数学建模作品，使用 Python 完成数据分析。",
        "registration_deadline": "2099-12-31",
        "detail_content": "参赛者围绕实际问题完成数学建模与数据分析。",
    }
    score, reason, expired = ai_recommender._fallback_reason(profile, competition)
    assert not expired
    assert "你的兴趣赛道" in reason
    assert "你的经历/证书涉及" in reason
    assert "符合你的参赛目标" in reason
    assert score >= 90


def test_informational_titles_are_excluded_from_ai_pool():
    profile = {"skills": [], "interest_tracks": []}
    competitions = [
        {
            "id": 1, "title": "2025年第十七届全国大学生数学竞赛报名入口",
            "registration_deadline": None, "is_demo": 0,
        },
        {
            "id": 2, "title": "2027年全国大学生人工智能创新大赛",
            "registration_deadline": "2027-06-30", "is_demo": 0,
        },
        {
            "id": 3, "title": "2026年旧赛事（无截止）",
            "registration_deadline": None, "published_at": "2026-06-05",
            "is_demo": 0,
        },
    ]
    pool, meta = ai_recommender.recommendation_pool(
        competitions,
        profile,
        config={"AI_CANDIDATE_LIMIT": 40, "AI_MIN_REAL_ACTIVE": 1},
        now=datetime(2026, 12, 19, 12, 0),
    )
    assert [item["id"] for item in pool] == [2]
    assert meta["informational_excluded"] == 1
    assert meta["stale_unknown_excluded"] == 1


def test_parser_pagination_for_daxuesheng_api(monkeypatch):
    records = []
    for index in range(1, 6):
        records.append({
            "id": index,
            "title": f"2026年测试人工智能应用大赛第{index}场",
            "organizer": "测试主办方",
            "category_name": "人工智能",
            "registration_start_time": "",
            "registration_deadline": "2026-12-31",
            "start_time": "",
            "end_time": "",
            "details": "<p>人工智能与数据分析赛项。</p>",
        })
    instances = []

    class FakeFetcher:
        def __init__(self, source, config):
            self.calls = []
            instances.append(self)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get_html(self, url):
            self.calls.append(url)
            page = int(parse_qs(urlsplit(url).query).get("page", ["1"])[0])
            return json.dumps({
                "code": 200,
                "data": {
                    "total": 5,
                    "pages": 3,
                    "current": page,
                    "records": records[(page - 1) * 2:page * 2],
                },
            }, ensure_ascii=False)

    monkeypatch.setattr(parsers, "PoliteFetcher", FakeFetcher)
    source = {
        "id": "test-daxue",
        "name": "测试大学生竞赛信息网",
        "parser": "daxueshengjingsai",
        "api_url": "https://example.test/api",
        "base_url": "https://example.test",
        "list_url": "https://example.test/events",
        "max_items": 5,
        "page_size": 2,
        "max_pages": 3,
    }
    result = parsers.crawl_daxueshengjingsai(
        source, {}, set(), lambda *args: None
    )
    assert result.listed_count == 5
    assert len(result.items) == 5
    assert len(instances) == 1
    pages = [
        parse_qs(urlsplit(url).query)["page"][0] for url in instances[0].calls
    ]
    assert pages == ["1", "2", "3"]


def test_parser_pagination_for_172_lists(monkeypatch):
    def item_html(title: str, slug: str) -> str:
        return f"""
        <div class="xnlist">
          <div class="zwlist"><ul>
            <li><a href="/xueke/{slug}.html"><b>{title}</b></a></li>
            <li class="tit_time">2026-12-11 13:58:49
              <span>来自栏目：<a href="/xueke/">数学建模</a></span></li>
            <p>报名截止时间2026年12月18日，面向全国高校。</p>
          </ul></div>
        </div>
        """

    pages = {
        "http://bisai.172xiaoyuan.com/xueke/": (
            item_html("2026年测试数学建模大赛A", "a")
            + '<a href="list_9_2.html">下一页</a>'
        ),
        "http://bisai.172xiaoyuan.com/xueke/list_9_2.html": (
            item_html("2026年测试数学建模大赛B", "b")
        ),
    }
    instances = []

    class FakeFetcher:
        def __init__(self, source, config):
            self.calls = []
            instances.append(self)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get_html(self, url):
            self.calls.append(url)
            if url not in pages:
                raise AssertionError(f"未预期的列表请求：{url}")
            return pages[url]

    monkeypatch.setattr(parsers, "PoliteFetcher", FakeFetcher)
    source = {
        "id": "test-172",
        "name": "测试 172",
        "parser": "x172xiaoyuan",
        "base_url": "http://bisai.172xiaoyuan.com",
        "list_urls": ["http://bisai.172xiaoyuan.com/xueke/"],
        "max_items": 10,
        "max_pages": 2,
        "fetch_detail": False,
        "include_title_keywords": ["赛"],
    }
    result = parsers.crawl_172xiaoyuan(source, {}, set(), lambda *args: None)
    assert result.listed_count == 2
    assert [item["title"] for item in result.items] == [
        "2026年测试数学建模大赛A",
        "2026年测试数学建模大赛B",
    ]
    assert instances[0].calls == [
        "http://bisai.172xiaoyuan.com/xueke/",
        "http://bisai.172xiaoyuan.com/xueke/list_9_2.html",
    ]


def test_crawler_updates_existing_fields_and_auto_trigger(
    app, admin_client, monkeypatch
):
    items = []

    def fake_crawl(source, config, known_urls, emit):
        return SourceCrawlResult(items=list(items), listed_count=len(items))

    monkeypatch.setattr(crawler, "crawl_source", fake_crawl)
    items.extend([{
        "title": "2026年测试数学建模大赛",
        "summary": "第一版简介",
        "organizer": "来源页面未注明",
        "category": "数学建模",
        "tags": ["数学建模"],
        "registration_deadline": "2026-12-20",
        "registration_url": "https://example.test/modeling/signup",
        "detail_content": "第一版正文",
        "detail_url": "https://example.test/modeling",
        "official_url": "",
        "source_url": "https://example.test/list",
        "published_at": "2026-12-01",
        "parser": "test",
    }])
    first = admin_client.post(
        "/admin/crawl/start", json={"source_ids": ["campus-demo"]}
    )
    assert first.status_code == 202
    first_data = wait_run(admin_client, first.get_json()["run_id"])
    assert first_data["new_count"] == 1

    items[:] = [{
        "title": "2026年测试数学建模大赛",
        "summary": "更新后的简介",
        "organizer": "测试主办方",
        "category": "数学建模",
        "tags": ["数学建模"],
        "registration_deadline": "2026-12-30",
        "registration_url": "",
        "detail_content": "",
        "detail_url": "https://example.test/modeling",
        "official_url": "",
        "source_url": "https://example.test/list",
        "published_at": "2026-12-01",
        "parser": "test",
    }]
    second = admin_client.post(
        "/admin/crawl/start", json={"source_ids": ["campus-demo"]}
    )
    assert second.status_code == 202
    second_data = wait_run(admin_client, second.get_json()["run_id"])
    assert second_data["new_count"] == 0
    assert second_data["updated_count"] == 1
    with db_connection(app) as connection:
        row = connection.execute(
            "SELECT * FROM competition WHERE detail_url = ?",
            ("https://example.test/modeling",),
        ).fetchone()
        assert row["summary"] == "更新后的简介"
        assert row["registration_deadline"] == "2026-12-30"
        assert row["organizer"] == "测试主办方"
        assert row["registration_url"] == "https://example.test/modeling/signup"
        assert row["detail_content"] == "第一版正文"
        updated_item = connection.execute(
            "SELECT status FROM crawl_item WHERE run_id = ?",
            (second_data["id"],),
        ).fetchone()
        assert updated_item["status"] == "updated"

    items[:] = [{
        "title": "2026年自动抓取测试大赛",
        "summary": "自动批次",
        "organizer": "测试主办方",
        "category": "计算机",
        "tags": ["计算机"],
        "registration_deadline": "2026-12-31",
        "registration_url": "",
        "detail_content": "自动批次正文",
        "detail_url": "https://example.test/auto-run",
        "official_url": "",
        "source_url": "https://example.test/list",
        "published_at": "2026-12-02",
        "parser": "test",
    }]
    auto_run_id = crawler.start_crawl(app, ["campus-demo"], trigger="auto")
    auto_data = wait_run(admin_client, auto_run_id)
    assert auto_data["trigger"] == "auto"
    with db_connection(app) as connection:
        run_row = connection.execute(
            "SELECT trigger FROM crawl_run WHERE id = ?", (auto_run_id,)
        ).fetchone()
        assert run_row["trigger"] == "auto"
        logs = [
            row["message"] for row in connection.execute(
                "SELECT message FROM crawl_log WHERE run_id = ?", (auto_run_id,)
            ).fetchall()
        ]
        assert any("创建自动爬虫任务" in message for message in logs)
        assert any("定时自动启动爬虫" in message for message in logs)


def test_source_retry_logs_then_succeeds(app_factory, monkeypatch):
    app = app_factory(CRAWL_SOURCE_RETRIES=1, CRAWL_RETRY_DELAY_SECONDS=0)
    client = app.test_client()
    login(client, "admin", "admin123")
    calls = {"count": 0}

    def flaky_crawl(source, config, known_urls, emit):
        calls["count"] += 1
        if calls["count"] == 1:
            raise FetchError("模拟网络错误")
        return SourceCrawlResult(
            items=[{
                "title": "2026年重试成功测试大赛",
                "summary": "重试后获取的赛事",
                "organizer": "测试主办方",
                "category": "计算机",
                "tags": ["计算机"],
                "registration_deadline": "2026-12-31",
                "detail_url": "https://example.test/retry-success",
                "source_url": "https://example.test/list",
                "published_at": "2026-12-02",
                "parser": "test",
            }],
            listed_count=1,
        )

    monkeypatch.setattr(crawler, "crawl_source", flaky_crawl)
    response = client.post(
        "/admin/crawl/start", json={"source_ids": ["campus-demo"]}
    )
    assert response.status_code == 202
    data = wait_run(client, response.get_json()["run_id"])
    assert calls["count"] == 2
    assert data["new_count"] == 1
    messages = [item["message"] for item in data["logs"]]
    assert any("秒后重试" in message for message in messages)
    assert any("来源重试成功" in message for message in messages)


def test_scheduler_retries_start_and_clears_error(app_factory, monkeypatch):
    app = app_factory(
        AUTO_CRAWL_RETRY_ATTEMPTS=2,
        AUTO_CRAWL_RETRY_DELAY_SECONDS=0,
    )
    calls = []

    def fake_start(app, source_ids, trigger):
        calls.append(trigger)
        if len(calls) == 1:
            raise crawler.CrawlBusy("模拟已有任务")
        return 99

    monkeypatch.setattr(scheduler, "start_crawl", fake_start)
    auto_crawler = scheduler.AutoCrawler(app)
    auto_crawler._trigger()
    assert calls == ["auto", "auto"]
    assert auto_crawler.last_error == ""
    assert auto_crawler.last_run_id == 99


@pytest.mark.parametrize(
    "error_factory",
    [
        lambda: SourceAccessError("模拟访问受限"),
        lambda: RateLimitedError(30.0),
    ],
)
def test_access_and_rate_limit_errors_are_not_retried(app_factory, monkeypatch, error_factory):
    app = app_factory(CRAWL_SOURCE_RETRIES=2, CRAWL_RETRY_DELAY_SECONDS=0)
    client = app.test_client()
    login(client, "admin", "admin123")
    calls = []

    def blocked_crawl(source, config, known_urls, emit):
        calls.append(1)
        raise error_factory()

    monkeypatch.setattr(crawler, "crawl_source", blocked_crawl)
    response = client.post(
        "/admin/crawl/start", json={"source_ids": ["campus-demo"]}
    )
    assert response.status_code == 202
    data = wait_run(client, response.get_json()["run_id"])
    assert calls == [1]
    assert data["status"] == "failed"
    assert any("已暂停该来源" in item["message"] for item in data["logs"])


@pytest.mark.parametrize(
    "error_factory",
    [
        lambda: SourceAccessError("模拟访问受限"),
        lambda: RateLimitedError(30.0),
    ],
)
def test_access_errors_abort_parser_category_loop(monkeypatch, error_factory):
    calls = []

    class BlockedFetcher:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def close(self):
            pass

        def get_html(self, url):
            calls.append(url)
            raise error_factory()

    monkeypatch.setattr(parsers, "PoliteFetcher", BlockedFetcher)
    source = {
        "id": "blocked-source",
        "parser": "x172xiaoyuan",
        "list_urls": [
            "https://notices.example/category-1/",
            "https://notices.example/category-2/",
        ],
        "max_items": 10,
        "max_pages": 1,
        "fetch_detail": False,
    }
    with pytest.raises((SourceAccessError, RateLimitedError)):
        parsers.crawl_source(source, {}, set(), lambda level, message: None)
    assert calls == ["https://notices.example/category-1/"]
