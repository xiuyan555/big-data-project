from __future__ import annotations

import json

import pytest

from campuscomp.services.crawler import start_crawl
from campuscomp.services.fetcher import (
    FetchError,
    PoliteFetcher,
    RateLimitedError,
    SourceAccessError,
)


class FakeResponse:
    def __init__(self, status_code=200, *, text="", content=None, headers=None):
        self.status_code = status_code
        self.text = text
        self.content = text.encode("utf-8") if content is None else content
        self.headers = headers or {}
        self.encoding = "utf-8"
        self.apparent_encoding = "utf-8"


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.headers = {}
        self.closed = False

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if not self.responses:
            raise AssertionError("fake session has no response left")
        return self.responses.pop(0)

    def close(self):
        self.closed = True


def make_fetcher(*, session=None, resolver=None, sleeper=None, source=None, defaults=None):
    fetcher = PoliteFetcher(
        source or {
            "base_url": "https://notices.example",
            "allowed_paths": ["/notices/"],
            "respect_robots": False,
            "block_private_hosts": False,
            "request_interval_seconds": 0,
        },
        defaults or {},
        resolver=resolver,
        sleeper=sleeper,
    )
    if session is not None:
        fetcher.session = session
    return fetcher


def test_domain_and_path_scope_are_checked_before_network():
    session = FakeSession([])
    fetcher = make_fetcher(session=session)

    with pytest.raises(FetchError, match="域名不在来源允许范围"):
        fetcher.get_html("https://evil.example/notices/1")
    with pytest.raises(FetchError, match="路径不在来源允许范围"):
        fetcher.get_html("https://notices.example/other/1")
    assert session.calls == []
    fetcher.close()


def test_redirect_to_other_host_is_rejected():
    session = FakeSession([
        FakeResponse(302, headers={"location": "https://evil.example/notices/2"}),
    ])
    fetcher = make_fetcher(session=session)

    with pytest.raises(FetchError, match="域名不在来源允许范围"):
        fetcher.get_html("https://notices.example/notices/1")
    assert len(session.calls) == 1
    fetcher.close()


def test_private_ip_is_rejected_after_resolution():
    fetcher = make_fetcher(
        session=FakeSession([]),
        resolver=lambda host, port: ("127.0.0.1",),
        source={
            "base_url": "https://notices.example",
            "respect_robots": False,
            "request_interval_seconds": 0,
        },
    )
    with pytest.raises(FetchError, match="非公网"):
        fetcher.get_html("https://notices.example/notices/1")
    fetcher.close()


@pytest.mark.parametrize("response", [FakeResponse(401), FakeResponse(403), FakeResponse(200, text="请输入验证码")])
def test_access_restrictions_stop(response):
    session = FakeSession([response])
    fetcher = make_fetcher(session=session)
    with pytest.raises(SourceAccessError):
        fetcher.get_html("https://notices.example/notices/1")
    fetcher.close()


def test_429_respects_retry_after_and_retries():
    session = FakeSession([
        FakeResponse(429, headers={"retry-after": "1"}),
        FakeResponse(200, text="<html>ok</html>"),
    ])
    sleeps = []
    fetcher = make_fetcher(session=session, sleeper=sleeps.append)
    html = fetcher.get_html("https://notices.example/notices/1")

    assert html == "<html>ok</html>"
    assert sleeps == [1.0]
    assert len(session.calls) == 2
    fetcher.close()


def test_429_with_long_retry_after_pauses():
    session = FakeSession([FakeResponse(429, headers={"retry-after": "60"})])
    fetcher = make_fetcher(session=session)
    with pytest.raises(RateLimitedError):
        fetcher.get_html("https://notices.example/notices/1")
    fetcher.close()


def test_crawler_rejects_explicit_pending_source(app_factory, tmp_path):
    source_file = tmp_path / "sources.json"
    source_file.write_text(json.dumps({
        "sources": [{
            "id": "pending-source",
            "name": "待审来源",
            "kind": "http",
            "enabled": True,
            "policy_status": "pending",
            "base_url": "https://notices.example",
            "list_url": "https://notices.example/notices/",
        }],
    }, ensure_ascii=False), encoding="utf-8")
    app = app_factory(SOURCES_PATH=str(source_file))
    with pytest.raises(ValueError, match="不存在或未启用"):
        start_crawl(app, ["pending-source"])
