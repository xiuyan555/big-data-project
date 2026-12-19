from __future__ import annotations

import json
from pathlib import Path

import pytest
import requests

from campuscomp.services.crawler import start_crawl
from campuscomp.services.fetcher import (
    FetchError,
    PoliteFetcher,
    RateLimitedError,
    SourceAccessError,
)
from campuscomp.services.parsers import crawl_source
from campuscomp.services.sources import SourceConfigError, enabled_sources, load_source_config


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def source_entry(source_id: str = "demo-source", **overrides):
    source = {
        "id": source_id,
        "name": "测试来源",
        "kind": "http",
        "parser": "generic",
        "enabled": True,
        "list_url": "https://notices.example/notices/",
        "base_url": "https://notices.example",
        "request_interval_seconds": 0,
        "respect_robots": False,
        "max_items": 10,
        "notes": "测试来源",
    }
    source.update(overrides)
    return source


def write_sources(tmp_path: Path, sources: list[dict], extra: dict | None = None) -> Path:
    path = tmp_path / "sources.json"
    data = {"sources": sources, **(extra or {})}
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def config_for(path: Path) -> dict:
    return {"BASE_DIR": str(path.parent), "SOURCES_PATH": str(path)}


class FakeResponse:
    def __init__(self, status_code=200, text="", headers=None, content=None):
        self.status_code = status_code
        self.text = text
        self.headers = headers or {}
        self.content = text.encode("utf-8") if content is None else content
        self.encoding = "utf-8"
        self.apparent_encoding = "utf-8"


class StreamingFakeResponse(FakeResponse):
    def __init__(self, chunks, **kwargs):
        super().__init__(**kwargs)
        self.chunks = chunks
        self.yielded = 0
        self.closed = False

    def iter_content(self, chunk_size=65536):
        for chunk in self.chunks:
            self.yielded += 1
            yield chunk

    def close(self):
        self.closed = True


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.kwargs = []
        self.headers = {}

    def get(self, url, **kwargs):
        self.calls.append(url)
        self.kwargs.append(kwargs)
        if not self.responses:
            raise AssertionError("fake session has no response")
        return self.responses.pop(0)

    def close(self):
        pass


def test_current_sources_config_is_valid_and_defaults_are_propagated():
    config = config_for(PROJECT_ROOT / "sources.json")
    data = load_source_config(config)
    jingsai = next(item for item in data["sources"] if item["id"] == "jingsaitongzhi")

    assert jingsai["user_agent"]
    assert jingsai["request_interval_seconds"] == 1.0
    assert jingsai["respect_robots"] is True
    assert "CampusCompCourseBot" in jingsai["user_agent"]
    assert all(source["parser"] for source in data["sources"])


def test_missing_required_field_and_unknown_parser_have_clear_location(tmp_path):
    missing = source_entry()
    missing.pop("max_items")
    path = write_sources(tmp_path, [missing])
    with pytest.raises(SourceConfigError, match=r"sources\[0\].*max_items"):
        load_source_config(config_for(path))

    unknown = source_entry(parser="not-registered")
    path = write_sources(tmp_path, [unknown])
    with pytest.raises(SourceConfigError, match=r"sources\[0\].*parser.*不存在"):
        load_source_config(config_for(path))


def test_disabled_source_is_not_selected_for_request(tmp_path):
    enabled = source_entry("enabled-source")
    disabled = source_entry("disabled-source", enabled=False)
    path = write_sources(tmp_path, [enabled, disabled])
    selected = enabled_sources(config_for(path))
    assert [item["id"] for item in selected] == ["enabled-source"]


def test_disabled_source_cannot_start_crawl(app_factory, tmp_path):
    path = write_sources(tmp_path, [source_entry("disabled-source", enabled=False)])
    app = app_factory(SOURCES_PATH=str(path))
    with pytest.raises(ValueError, match="不存在或未启用"):
        start_crawl(app, ["disabled-source"])


def test_local_fixture_source_runs_without_network():
    base_config = config_for(PROJECT_ROOT / "sources.json")
    data = load_source_config(base_config)
    source = next(item for item in data["sources"] if item["id"] == "campus-demo")
    messages = []
    result = crawl_source(source, {**base_config, **data}, set(), lambda level, message: messages.append((level, message)))
    assert len(result.items) == 3
    assert all(item["title"] for item in result.items)
    assert any("本地" in message or "读取" in message for _level, message in messages)


def test_fetcher_robots_disallow_stops_before_content_request():
    source = source_entry("robots-source", respect_robots=True, block_private_hosts=True)
    fetcher = PoliteFetcher(
        source,
        {},
        resolver=lambda host, port: ("93.184.216.34",),
        sleeper=lambda seconds: None,
    )
    session = FakeSession([FakeResponse(200, text="User-agent: *\nDisallow: /notices/\n")])
    fetcher.session = session
    try:
        with pytest.raises(FetchError, match="robots.txt 不允许"):
            fetcher.get_html("https://notices.example/notices/1")
        assert session.calls == ["https://notices.example/robots.txt"]
    finally:
        fetcher.close()


@pytest.mark.parametrize("response", [FakeResponse(401), FakeResponse(403), FakeResponse(200, text="请输入验证码")])
def test_fetcher_stops_on_access_restriction(response):
    fetcher = PoliteFetcher(
        source_entry("access-source", respect_robots=False, block_private_hosts=False),
        {},
    )
    fetcher.session = FakeSession([response])
    try:
        with pytest.raises(SourceAccessError):
            fetcher.get_html("https://notices.example/notices/1")
    finally:
        fetcher.close()


def test_fetcher_429_retry_after_and_response_size():
    source = source_entry("retry-source", respect_robots=False, block_private_hosts=False)
    sleeps = []
    fetcher = PoliteFetcher(source, {}, sleeper=sleeps.append)
    fetcher.session = FakeSession([
        FakeResponse(429, headers={"retry-after": "1"}),
        FakeResponse(200, text="ok"),
    ])
    try:
        assert fetcher.get_html("https://notices.example/notices/1") == "ok"
        assert sleeps == [1.0]
    finally:
        fetcher.close()

    limited = PoliteFetcher(
        source_entry("size-source", respect_robots=False, block_private_hosts=False, max_bytes=2),
        {},
    )
    limited.session = FakeSession([FakeResponse(200, text="too large")])
    try:
        with pytest.raises(FetchError, match="超过大小限制"):
            limited.get_html("https://notices.example/notices/1")
    finally:
        limited.close()


def test_fetcher_allowed_paths_enforces_segment_boundaries():
    fetcher = PoliteFetcher(
        source_entry("path-source", allowed_paths=["/notices"], block_private_hosts=False),
        {},
    )
    fetcher.session = FakeSession([FakeResponse(200, text="ok")])
    try:
        assert fetcher.get_html("https://notices.example/notices/1") == "ok"
        for blocked_path in (
            "/notices-private",
            "/notices/../admin",
            "/notices/%2e%2e/admin",
        ):
            with pytest.raises(FetchError, match="路径不在来源允许范围"):
                fetcher.get_html("https://notices.example" + blocked_path)
    finally:
        fetcher.close()


def test_robots_redirect_follows_only_allowed_hosts_and_checks_ip():
    allowed_source = source_entry(
        "robots-redirect-allowed",
        respect_robots=True,
        block_private_hosts=False,
        allowed_hosts=["notices.example", "mirror.example"],
    )
    fetcher = PoliteFetcher(allowed_source, {})
    session = FakeSession([
        FakeResponse(302, headers={"location": "https://mirror.example/robots.txt"}),
        FakeResponse(200, text="User-agent: *\nDisallow: /notices/\n"),
    ])
    fetcher.session = session
    try:
        with pytest.raises(FetchError, match="robots.txt 不允许"):
            fetcher.get_html("https://notices.example/notices/1")
        assert session.calls == [
            "https://notices.example/robots.txt",
            "https://mirror.example/robots.txt",
        ]
        assert all(request.get("allow_redirects") is False for request in session.kwargs)
    finally:
        fetcher.close()

    disallowed_source = source_entry(
        "robots-redirect-disallowed",
        respect_robots=True,
        block_private_hosts=False,
    )
    fetcher = PoliteFetcher(disallowed_source, {})
    fetcher.session = FakeSession([
        FakeResponse(302, headers={"location": "https://evil.example/robots.txt"}),
    ])
    try:
        with pytest.raises(FetchError, match="域名不在来源允许范围"):
            fetcher.get_html("https://notices.example/notices/1")
        assert fetcher.session.calls == ["https://notices.example/robots.txt"]
    finally:
        fetcher.close()

    private_source = source_entry(
        "robots-redirect-private",
        respect_robots=True,
        block_private_hosts=True,
        allowed_hosts=["notices.example", "localhost"],
    )
    fetcher = PoliteFetcher(
        private_source,
        {},
        resolver=lambda host, port: (
            ("127.0.0.1",) if host == "localhost" else ("93.184.216.34",)
        ),
        sleeper=lambda seconds: None,
    )
    fetcher.session = FakeSession([
        FakeResponse(302, headers={"location": "http://localhost/robots.txt"}),
    ])
    try:
        with pytest.raises(FetchError, match="拒绝访问非公网地址"):
            fetcher.get_html("https://notices.example/notices/1")
        assert fetcher.session.calls == ["https://notices.example/robots.txt"]
    finally:
        fetcher.close()


def test_robots_cache_is_per_origin():
    source = source_entry(
        "robots-multi-origin",
        base_url="https://a.example",
        allowed_hosts=["a.example", "b.example"],
        respect_robots=True,
        block_private_hosts=False,
    )
    fetcher = PoliteFetcher(source, {})
    fetcher.session = FakeSession([
        FakeResponse(200, text="User-agent: *\nAllow: /\n"),
        FakeResponse(200, text="A"),
        FakeResponse(200, text="User-agent: *\nDisallow: /\n"),
    ])
    try:
        assert fetcher.get_html("https://a.example/page") == "A"
        with pytest.raises(FetchError, match="robots.txt 不允许"):
            fetcher.get_html("https://b.example/page")
        assert fetcher.session.calls == [
            "https://a.example/robots.txt",
            "https://a.example/page",
            "https://b.example/robots.txt",
        ]
    finally:
        fetcher.close()


def test_recaptcha_assets_do_not_trigger_access_restriction():
    PoliteFetcher._reject_access_markers(
        '<html><head>'
        '<script src="https://www.google.com/recaptcha/api.js"></script>'
        '<style>.g-recaptcha { color: red; }</style>'
        '</head><body><div class="g-recaptcha"></div><h1>公开通知</h1></body></html>'
    )
    with pytest.raises(SourceAccessError):
        PoliteFetcher._reject_access_markers("<p>请输入验证码</p>")
    with pytest.raises(SourceAccessError):
        PoliteFetcher._reject_access_markers("<p>Please complete the captcha</p>")


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"request_interval_seconds": float("nan")}, "request_interval_seconds"),
        ({"timeout_seconds": 0}, "timeout_seconds"),
        ({"max_bytes": -1}, "max_bytes"),
        ({"max_redirects": -1}, "max_redirects"),
        ({"max_429_retries": -1}, "max_429_retries"),
        ({"max_retry_after_seconds": float("inf")}, "max_retry_after_seconds"),
        ({"use_playwright": "false"}, "use_playwright"),
        ({"block_private_hosts": "false"}, "block_private_hosts"),
        ({"allowed_hosts": "notices.example"}, "allowed_hosts"),
    ],
)
def test_invalid_fetcher_config_fields_are_rejected(tmp_path, overrides, field):
    path = write_sources(tmp_path, [source_entry("bad-config", **overrides)])
    with pytest.raises(SourceConfigError, match=field):
        load_source_config(config_for(path))


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://notices.example:bad/list",
        "http://[::1/list",
    ],
)
def test_invalid_source_url_raises_source_config_error(tmp_path, bad_url):
    source = source_entry("bad-url", base_url=bad_url, list_url=bad_url)
    path = write_sources(tmp_path, [source])
    with pytest.raises(SourceConfigError, match="不是合法 URL"):
        load_source_config(config_for(path))


@pytest.mark.parametrize(
    "bad_path",
    [
        "notices",
        "/notices/..",
        "/notices/%2e%2e",
    ],
)
def test_allowed_paths_must_be_safe_absolute_prefixes(tmp_path, bad_path):
    path = write_sources(
        tmp_path,
        [source_entry("bad-paths", allowed_paths=[bad_path])],
    )
    with pytest.raises(SourceConfigError, match="allowed_paths"):
        load_source_config(config_for(path))


def test_response_size_limit_stops_streaming_and_closes_response():
    fetcher = PoliteFetcher(
        source_entry("stream-size", respect_robots=False, block_private_hosts=False, max_bytes=2),
        {},
    )
    response = StreamingFakeResponse([b"ab", b"c", b"def"], status_code=200)
    fetcher.session = FakeSession([response])
    try:
        with pytest.raises(FetchError, match="超过大小限制"):
            fetcher.get_html("https://notices.example/notices/1")
        assert response.yielded == 2
        assert response.closed is True
    finally:
        fetcher.close()


def test_decode_after_streaming_does_not_require_consumed_response_content():
    response = requests.Response()
    response.status_code = 200
    response.encoding = "ISO-8859-1"
    response._content = False
    response._content_consumed = True
    content = "中文竞赛通知".encode("utf-8")
    assert PoliteFetcher._decode(response, content) == "中文竞赛通知"


def test_rate_limited_error_retains_retry_after():
    error = RateLimitedError(17.5)
    assert error.retry_after_seconds == 17.5
    assert "17.5s" in str(error)
