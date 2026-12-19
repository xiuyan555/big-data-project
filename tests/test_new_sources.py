from __future__ import annotations

import sqlite3
import time
from datetime import date, datetime
from pathlib import Path

import pytest

from campuscomp.services import crawler
from campuscomp.services.cleaning import (
    category_hint,
    clean_competition_item,
    extract_organizer,
    extract_registration_window,
    title_dedupe_key,
)
from campuscomp.services.parsers import (
    SourceCrawlResult,
    _parse_172_list,
    _parse_daxuesheng_records,
    _parse_w52jingsai_list,
    _title_allowed,
)
from campuscomp.services.fetcher import FetchError, PoliteFetcher
from campuscomp.services.notifications import notify_new_competitions
from campuscomp.services.sources import load_source_config
from campuscomp.utils import (
    deadline_state,
    effective_deadline,
    format_short_datetime,
)


W52_HTML = """
<html><head><base href="https://www.52jingsai.com/"></head><body>
<dl class="bbda list_bbda cl">
  <div class="atc"><a href="article-1-1.html"><img alt="2026年第五届大学生英语翻译能力竞赛（秋季赛）报名通知"></a></div>
  <dt class="xs2_tit"><a href="article-1-1.html">2026年第五届大学生英语翻译能力竞赛（秋季赛）报名通知</a></dt>
  <dd class="xs2">报名时间：即日起至12月31日 || 主办单位：中国外文局亚太传播中心
    <div class="list_info">分类: <label><a href="/bisai/yingyujingsai/">英语竞赛</a></label>
      2026-12-17 12:38 <span class="chakan">19842</span></div>
  </dd>
</dl>
<dl class="bbda list_bbda cl">
  <dt class="xs2_tit"><a href="article-2-1.html">【5000元现金奖金】室内版《男生女生向前冲》选手招募！</a></dt>
  <dd class="xs2">报名时间：即日起至12月31日
    <div class="list_info">分类: <label><a>兴趣爱好</a></label> 2026-12-17 12:00</div>
  </dd>
</dl>
</body></html>
"""


def test_parse_w52_list_uses_base_and_summary_fields():
    candidates = _parse_w52jingsai_list(W52_HTML, "https://www.52jingsai.com/bisai/")
    assert len(candidates) == 2
    first = candidates[0]
    assert first["detail_url"] == "https://www.52jingsai.com/article-1-1.html"
    assert first["category"] == "英语竞赛"
    assert first["published_at"] == "2026-12-17 12:38"
    assert "主办单位" in first["summary"]
    assert "分类:" not in first["summary"]


def test_extract_dates_and_organizer_from_aggregator_summaries():
    start, deadline = extract_registration_window(
        "报名时间：即日起至12月31日 || 主办单位：中国外文局亚太传播中心",
        reference_date=date(2026, 12, 17),
    )
    assert (start, deadline) == ("2026-12-17", "2026-12-31")
    assert extract_registration_window(
        "报名截止时间为12月19日17点", reference_date=date(2026, 12, 17)
    ) == (None, "2026-12-19 17:00")
    assert extract_registration_window(
        "报名时间：12月15日-3月15日", reference_date=date(2026, 12, 17)
    ) == ("2026-12-15", "2027-03-15")
    assert extract_registration_window(
        "报名结束后，比赛时间：2026年6月1日-6月5日",
        reference_date=date(2026, 12, 17),
    ) == (None, None)
    assert extract_registration_window(
        "12月19日报名截止", reference_date=date(2026, 12, 17)
    ) == (None, "2026-12-19")
    assert extract_registration_window(
        "2026年12月20日报名截止", reference_date=date(2026, 12, 17)
    ) == (None, "2026-12-20")
    assert extract_registration_window(
        "截止时间：2026年12月20日", reference_date=date(2026, 12, 17)
    ) == (None, "2026-12-20")
    assert extract_registration_window(
        "报名截止：12月10日", reference_date=date(2026, 12, 17)
    ) == (None, "2026-12-10")
    assert extract_registration_window(
        "报名时间：2026年12月20日9:00-12月20日",
        reference_date=date(2026, 12, 19),
    ) == ("2026-12-20 09:00", "2026-12-20")
    assert extract_organizer("报名时间：即日起至12月31日 || 主办单位：测试主办单位") == "测试主办单位"


def test_deadline_day_is_open_until_end_of_day():
    assert effective_deadline("2026-12-02") == datetime(2026, 12, 2, 23, 59)
    assert effective_deadline("2026-12-02 00:00") == datetime(2026, 12, 2, 23, 59)
    assert effective_deadline("2026-12-02 18:00") == datetime(2026, 12, 2, 18, 0)
    assert format_short_datetime("2026-12-02 00:00") == "2026-12-02"
    competition = {"registration_start": None, "registration_deadline": "2026-12-02"}
    assert deadline_state(competition, now=datetime(2026, 12, 2, 12, 0))["tone"] == "closing"
    assert deadline_state(competition, now=datetime(2026, 12, 3, 0, 30))["tone"] == "closed"


def test_cleaner_uses_title_deadline_when_summary_is_truncated():
    cleaned = clean_competition_item(
        {
            "title": "【12月18日截止】2026年第五届“外文奖”大学生英语翻译大赛",
            "summary": "大赛名称：2026年第五届“外文奖”大学生英语翻译大赛；主办单位：中国外文局亚太传播中心...",
            "organizer": "",
            "category": "",
            "tags": ["英语竞赛"],
            "published_at": "2026-12-11 13:58",
            "detail_url": "http://bisai.172xiaoyuan.com/waiyuyudasai/11814.html",
            "source_url": "http://bisai.172xiaoyuan.com/xueke/",
        },
        {"name": "测试来源", "base_url": "http://bisai.172xiaoyuan.com"},
    )
    assert cleaned["registration_deadline"] == "2026-12-18"
    assert cleaned["organizer"] == "中国外文局亚太传播中心"


def test_title_dedupe_key_matches_cross_source_variants():
    assert title_dedupe_key("2026年第五届大学生英语翻译能力竞赛（秋季赛）报名通知") == title_dedupe_key(
        "2026年第五届大学生英语翻译能力竞赛（秋季赛）章程"
    )
    assert title_dedupe_key("【12月19日报名截止】2026年全国大学生英语阅读竞赛（NERCCS）报名通知！") == title_dedupe_key(
        "2026年全国大学生英语阅读竞赛（NERCCS）"
    )
    assert title_dedupe_key("教育部关于举办第四届全国大学生职业规划大赛的通知") == title_dedupe_key(
        "【教育部主办】第四届全国大学生职业规划大赛"
    )
    assert title_dedupe_key("2026年第五届大学生英语翻译能力竞赛（秋季赛）报名通知") != title_dedupe_key(
        "2027年第六届大学生英语翻译能力竞赛（秋季赛）报名通知"
    )
    assert title_dedupe_key("2026年第五届大学生英语翻译能力竞赛（秋季赛）报名通知") != title_dedupe_key(
        "2026年第六届大学生英语翻译能力竞赛（秋季赛）报名通知"
    )
    assert title_dedupe_key("【校赛】2026年大学生数学建模竞赛") != title_dedupe_key(
        "【国赛】2026年大学生数学建模竞赛"
    )


def test_source_title_filters_remove_marketing_noise():
    source = {
        "include_title_keywords": ["赛", "大展", "征集"],
        "exclude_title_keywords": ["招募", "教师", "汇总"],
    }
    assert _title_allowed(source, "第十届中国高校智能机器人创意大赛")
    assert _title_allowed(source, "第七届全国青年摄影大展")
    assert not _title_allowed(source, "室内版《男生女生向前冲》选手招募！")
    assert not _title_allowed(source, "2027东方创意之星教师教学创新大赛")
    assert not _title_allowed(source, "【知识竞赛汇总】2026年下半年竞赛")


def test_category_hint_from_source_categories():
    assert category_hint("英语竞赛") == "英语"
    assert category_hint("工业&创意设计") == "艺术设计"
    assert category_hint("工程机械") == "智能制造"
    assert category_hint("科技创新") == ""


def test_parse_172_list_extracts_long_title_category_and_date():
    html = """
    <html><body>
    <div class="xnlist">
      <div class="picxn"><a href="/waiyuyudasai/11814.html">
        <img alt="【12月18日截止】2026年第五届“外文奖”大学生英语翻译大赛"></a></div>
      <div class="zwlist"><ul>
        <li><a href="/waiyuyudasai/11814.html"><b>【12月18日截止】2026年第五届“外文奖”大学生英语翻译大</b></a></li>
        <li class="tit_time">2026-12-11 13:58:49
          <span>来自栏目：<a href="/waiyuyudasai/">英语竞赛</a> 的推荐</span></li>
        <p>大赛名称：2026年第五届“外文奖”大学生英语翻译大赛；主办单位：中国外文局亚太传播中心；报名截止时间2026年12月18日...</p>
      </ul></div>
    </div>
    </body></html>
    """
    candidates = _parse_172_list(html, "http://bisai.172xiaoyuan.com/xueke/")
    assert len(candidates) == 1
    item = candidates[0]
    assert item["title"] == "【12月18日截止】2026年第五届“外文奖”大学生英语翻译大赛"
    assert item["detail_url"] == "http://bisai.172xiaoyuan.com/waiyuyudasai/11814.html"
    assert item["category"] == "英语竞赛"
    assert item["published_at"] == "2026-12-11 13:58"
    assert "主办单位" in item["summary"]


def test_parse_daxuesheng_api_records_to_candidates():
    records = [
        {
            "id": 50,
            "title": "“锐造杯”大学生机械创新设计大赛",
            "organizer": "“锐造杯”大学生机械创新设计大赛组委会",
            "details": "<p>“锐造杯”大学生机械创新设计大赛</p><p>报名时间：2026年11月20日-12月2日</p>",
            "registration_start_time": "2026-11-20 00:00:00",
            "registration_deadline": "2026-12-02 00:00:00",
            "start_time": "2026-11-20 00:00:00",
            "end_time": "2026-12-20 00:00:00",
            "category_name": "工程机械",
        }
    ]
    items = _parse_daxuesheng_records(records, "https://daxueshengjingsai.com.cn")
    assert len(items) == 1
    item = items[0]
    assert item["detail_url"] == "https://daxueshengjingsai.com.cn/events/50"
    assert item["tags"] == ["工程机械"]
    assert "机械创新设计大赛" in item["summary"]
    assert item["registration_deadline"] == "2026-12-02 00:00:00"
    assert item["registration_url"] == "https://daxueshengjingsai.com.cn/events/50/registration"
    assert item["event_start"] == "2026-11-20 00:00:00"
    assert item["event_end"] == "2026-12-20 00:00:00"
    assert "竞赛时间" in item["detail_content"] or "报名时间" in item["detail_content"]
    assert "details" not in item["raw_api"]
    assert "details_excerpt" in item["raw_api"]


def test_crawler_skips_cross_source_title_variant(app, admin_client, monkeypatch):
    first = {
        "title": "2026年第五届大学生英语翻译能力竞赛（秋季赛）报名通知",
        "summary": "报名时间：即日起至12月31日",
        "organizer": "测试主办单位",
        "category": "英语",
        "tags": ["英语竞赛"],
        "registration_start": "",
        "registration_deadline": "",
        "published_at": "2026-12-17",
        "detail_url": "https://example.test/translation-a",
        "official_url": "",
        "source_url": "https://example.test/list",
        "parser": "test",
    }
    second = {
        **first,
        "title": "2026年第五届大学生英语翻译能力竞赛（秋季赛）章程",
        "detail_url": "https://example.test/translation-b",
    }

    def fake_crawl(source, config, known_urls, emit):
        return SourceCrawlResult(
            items=[first, second],
            listed_count=2,
        )

    monkeypatch.setattr(crawler, "crawl_source", fake_crawl)
    start = admin_client.post(
        "/admin/crawl/start", json={"source_ids": ["campus-demo"]}
    )
    assert start.status_code == 202
    run_id = start.get_json()["run_id"]
    data = None
    for _ in range(150):
        data = admin_client.get(f"/admin/crawl/status/{run_id}").get_json()
        if data["status"] != "running":
            break
        time.sleep(0.05)
    assert data is not None and data["status"] == "completed"
    assert data["new_count"] == 1
    assert data["duplicate_count"] == 1

    connection = sqlite3.connect(app.config["DATABASE_PATH"])
    connection.row_factory = sqlite3.Row
    try:
        titles = [
            row["title"]
            for row in connection.execute(
                "SELECT title FROM competition WHERE detail_url LIKE 'https://example.test/%'"
            )
        ]
        assert titles == ["2026年第五届大学生英语翻译能力竞赛（秋季赛）报名通知"]
        duplicate = connection.execute(
            "SELECT error_message FROM crawl_item WHERE run_id = ? AND status = 'duplicate'",
            (run_id,),
        ).fetchone()
        assert duplicate["error_message"] == "跨来源标题指纹重复"
    finally:
        connection.close()


def test_top_level_source_defaults_reach_fetcher():
    project_root = Path(__file__).resolve().parents[1]
    config = load_source_config({
        "BASE_DIR": project_root,
        "SOURCES_PATH": str(project_root / "sources.json"),
    })
    source = next(item for item in config["sources"] if item["id"] == "jingsaitongzhi")
    assert "CampusCompCourseBot" in source["user_agent"]
    assert source["request_interval_seconds"] == 1.0
    assert source["respect_robots"] is True


def test_robots_check_uses_bot_identity_not_browser_prefix():
    from urllib.robotparser import RobotFileParser

    fetcher = PoliteFetcher(
        {
            "user_agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 CampusCompCourseBot/1.0"
            ),
            "respect_robots": True,
        },
        {},
    )
    try:
        parser = RobotFileParser()
        parser.parse([
            "User-agent: CampusCompCourseBot",
            "Disallow: /notices",
            "",
            "User-agent: *",
            "Allow: /",
        ])
        fetcher._robots[fetcher._origin_key("https://example.test/notices")] = parser
        with pytest.raises(FetchError):
            fetcher._ensure_robots("https://example.test/notices")
    finally:
        fetcher.close()


def test_new_competition_digest_skips_expired_events(app):
    connection = sqlite3.connect(app.config["DATABASE_PATH"])
    connection.row_factory = sqlite3.Row
    try:
        stamp = "2026-12-19T12:00:00"
        cursor = connection.execute(
            "INSERT INTO competition "
            "(title, organizer, category, tags, summary, registration_deadline, "
            "detail_url, source_name, fetched_at, created_at, updated_at) "
            "VALUES (?, ?, '其他', '[]', '', ?, ?, '测试来源', ?, ?, ?)",
            ("已截止测试赛事", "测试", "2000-01-01", "https://example.test/old", stamp, stamp, stamp),
        )
        expired_id = cursor.lastrowid
        cursor = connection.execute(
            "INSERT INTO competition "
            "(title, organizer, category, tags, summary, registration_deadline, "
            "detail_url, source_name, fetched_at, created_at, updated_at) "
            "VALUES (?, ?, '其他', '[]', '', ?, ?, '测试来源', ?, ?, ?)",
            ("未截止测试赛事", "测试", "2099-01-01", "https://example.test/future", stamp, stamp, stamp),
        )
        future_id = cursor.lastrowid
        cursor = connection.execute(
            "INSERT INTO competition "
            "(title, organizer, category, tags, summary, registration_deadline, "
            "detail_url, source_name, fetched_at, is_demo, created_at, updated_at) "
            "VALUES (?, ?, '其他', '[]', '', ?, ?, '测试来源', ?, 1, ?, ?)",
            ("演示测试赛事", "测试", "2099-01-01", "https://example.test/demo", stamp, stamp, stamp),
        )
        demo_id = cursor.lastrowid
        connection.commit()
        created = notify_new_competitions(
            connection, run_id=999, competition_ids=[expired_id, future_id, demo_id]
        )
        connection.commit()
        assert created == 2  # 两名种子学生，每人一条摘要
        rows = connection.execute(
            "SELECT title, content FROM notification WHERE dedupe_key = 'crawl-run:999'"
        ).fetchall()
        assert len(rows) == 2
        assert all("未截止测试赛事" in row["content"] for row in rows)
        assert all("已截止测试赛事" not in row["content"] for row in rows)
        assert all("演示测试赛事" not in row["content"] for row in rows)
        assert all(row["title"] == "发现新赛事：未截止测试赛事" for row in rows)
    finally:
        connection.close()
