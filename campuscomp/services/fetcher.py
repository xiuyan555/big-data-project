"""礼貌抓取器：请求头、频率、robots、域名边界、重定向和访问限制处理。"""
from __future__ import annotations

import ipaddress
import socket
import time
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import requests


class FetchError(RuntimeError):
    """网络请求、来源策略或页面访问限制失败。"""


class SourceAccessError(FetchError):
    """页面要求登录、验证码或返回 401/403。"""


class RateLimitedError(FetchError):
    """来源返回 429 且当前策略不能继续自动重试。"""

    def __init__(self, retry_after: float | None = None):
        self.retry_after_seconds = retry_after
        suffix = f"（Retry-After={retry_after:.1f}s）" if retry_after is not None else ""
        super().__init__(f"来源返回 429，需要暂停并退避{suffix}")


REDIRECT_STATUSES = {301, 302, 303, 307, 308}
ACCESS_MARKERS = ("请输入验证码", "请先登录", "登录后查看", "captcha", "sign in to continue", "log in to continue")


class PoliteFetcher:
    """带来源访问边界的低频抓取封装。

    对所有初始地址和每次跳转重新检查协议、域名、路径、解析后的 IP，
    再检查 robots.txt、超时、响应大小、401/403、登录/验证码和 429。
    """

    def __init__(self, source: dict, defaults: dict, *, resolver=None, sleeper=None):
        self.source = source
        self.user_agent = (
            source.get("user_agent")
            or defaults.get("user_agent")
            or "CampusCompCourseBot/1.0"
        )
        if source.get("robots_user_agent") or defaults.get("robots_user_agent"):
            self.robots_user_agent = (
                source.get("robots_user_agent")
                or defaults.get("robots_user_agent")
            )
        elif "CampusCompCourseBot" in self.user_agent:
            self.robots_user_agent = "CampusCompCourseBot"
        else:
            self.robots_user_agent = self.user_agent
        self.min_interval = float(
            source.get("request_interval_seconds", defaults.get("request_interval_seconds", 1.0))
        )
        self.respect_robots = bool(source.get("respect_robots", defaults.get("respect_robots", True)))
        self.timeout = float(source.get("timeout_seconds", defaults.get("timeout_seconds", 15)))
        self.max_bytes = int(source.get("max_bytes", defaults.get("max_bytes", 2_000_000)))
        self.max_redirects = int(source.get("max_redirects", defaults.get("max_redirects", 3)))
        self.max_429_retries = int(source.get("max_429_retries", defaults.get("max_429_retries", 1)))
        self.max_retry_after = float(source.get("max_retry_after_seconds", defaults.get("max_retry_after_seconds", 30)))
        self.use_playwright = bool(source.get("use_playwright", False))
        self.block_private_hosts = bool(source.get("block_private_hosts", True))
        self._resolver = resolver or self._resolve_host
        self._sleep = sleeper or time.sleep
        self.allowed_hosts = {
            str(host).lower().rstrip(".")
            for host in source.get("allowed_hosts", [])
            if str(host).strip()
        }
        base_url = source.get("base_url") or ""
        if base_url and source.get("enforce_domain_scope", True):
            host = urlsplit(base_url).hostname
            if host:
                self.allowed_hosts.add(host.lower().rstrip("."))
        self.allowed_paths = tuple(
            str(path).strip()
            for path in source.get("allowed_paths", [])
            if str(path).strip()
        )
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": self.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.5",
        })
        self._last_request_at = 0.0
        self._robots: RobotFileParser | None = None

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()

    def close(self) -> None:
        self.session.close()

    @staticmethod
    def _resolve_host(host: str, port: int) -> tuple[str, ...]:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        return tuple(dict.fromkeys(info[4][0] for info in infos))

    def _validate_url(self, url: str) -> None:
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise FetchError(f"只允许 HTTP/HTTPS 页面: {url}")
        if parts.username or parts.password:
            raise FetchError("URL 不能包含账号或密码")
        host = parts.hostname.lower().rstrip(".")
        if self.allowed_hosts and host not in self.allowed_hosts:
            raise FetchError(f"域名不在来源允许范围: {host}")
        path = parts.path or "/"
        if self.allowed_paths and not any(path.startswith(prefix) for prefix in self.allowed_paths):
            raise FetchError(f"路径不在来源允许范围: {path}")
        if not self.block_private_hosts:
            return
        try:
            addresses = tuple(self._resolver(host, parts.port or (443 if parts.scheme == "https" else 80)))
        except OSError as exc:
            raise FetchError(f"域名无法解析: {host}") from exc
        if not addresses:
            raise FetchError(f"域名无法解析: {host}")
        for address in addresses:
            try:
                ip = ipaddress.ip_address(str(address).split("%", 1)[0])
            except ValueError as exc:
                raise FetchError(f"解析结果不是 IP 地址: {address}") from exc
            if not ip.is_global:
                raise FetchError(f"拒绝访问非公网地址: {ip}")

    def _wait(self) -> None:
        if self.min_interval <= 0:
            return
        elapsed = time.monotonic() - self._last_request_at
        if self._last_request_at and elapsed < self.min_interval:
            self._sleep(self.min_interval - elapsed)

    @staticmethod
    def _decode(response, content: bytes) -> str:
        encoding = response.encoding
        if not encoding or encoding.lower() == "iso-8859-1":
            encoding = response.apparent_encoding or "utf-8"
        try:
            return content.decode(encoding, errors="replace")
        except LookupError:
            return content.decode("utf-8", errors="replace")

    @staticmethod
    def _retry_after(headers) -> float | None:
        raw = headers.get("retry-after") if headers else None
        if not raw:
            return None
        try:
            return max(0.0, float(str(raw).strip()))
        except ValueError:
            try:
                parsed = parsedate_to_datetime(str(raw))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                return max(0.0, (parsed - datetime.now(timezone.utc)).total_seconds())
            except (TypeError, ValueError, OverflowError):
                return None

    def _single_request(self, url: str):
        self._wait()
        try:
            response = self.session.get(url, timeout=self.timeout, allow_redirects=False)
        except requests.RequestException as exc:
            raise FetchError(f"网络请求失败：{url}: {exc}") from exc
        finally:
            self._last_request_at = time.monotonic()
        return response

    def _request(self, url: str):
        current = url
        redirects = 0
        attempts_429 = 0
        while True:
            self._validate_url(current)
            if self.respect_robots:
                self._ensure_robots(current)
            response = self._single_request(current)
            status = int(response.status_code)
            if status in REDIRECT_STATUSES:
                redirects += 1
                if redirects > self.max_redirects:
                    raise FetchError("重定向次数超过来源限制")
                location = response.headers.get("location")
                if not location:
                    raise FetchError("重定向响应缺少 Location")
                current = urljoin(current, location)
                continue
            if status in {401, 403}:
                raise SourceAccessError(f"来源访问受限：HTTP {status}: {current}")
            if status == 429:
                retry_after = self._retry_after(response.headers)
                if attempts_429 >= self.max_429_retries:
                    raise RateLimitedError(retry_after)
                wait_seconds = retry_after if retry_after is not None else min(5.0, self.max_retry_after)
                if wait_seconds > self.max_retry_after:
                    raise RateLimitedError(retry_after)
                self._sleep(wait_seconds)
                attempts_429 += 1
                continue
            if status >= 400:
                raise FetchError(f"HTTP {status}: {current}")
            content = response.content
            if len(content) > self.max_bytes:
                raise FetchError(f"响应超过大小限制 {self.max_bytes} 字节: {current}")
            return response, content

    def _ensure_robots(self, url: str) -> None:
        if not self.respect_robots:
            return
        if self._robots is None:
            parts = urlsplit(url)
            robots_url = f"{parts.scheme}://{parts.netloc}/robots.txt"
            self._wait()
            try:
                response = self.session.get(robots_url, timeout=self.timeout, allow_redirects=True)
            except requests.RequestException as exc:
                raise FetchError(f"无法读取 robots.txt：{exc}") from exc
            finally:
                self._last_request_at = time.monotonic()
            parser = RobotFileParser()
            if response.status_code == 200:
                parser.parse(response.text.splitlines())
            elif response.status_code in {401, 403}:
                raise FetchError(f"robots.txt 拒绝访问: {robots_url}")
            elif response.status_code in {404, 410}:
                parser.parse([])
            else:
                raise FetchError(f"robots.txt 返回 {response.status_code}: {robots_url}")
            self._robots = parser
        if not self._robots.can_fetch(self.robots_user_agent, url):
            raise FetchError(f"robots.txt 不允许抓取: {url}")

    @staticmethod
    def _reject_access_markers(text: str) -> None:
        lowered = text.lower()
        if any(marker in lowered for marker in ACCESS_MARKERS):
            raise SourceAccessError("页面要求登录或验证码，来源必须暂停")

    def _playwright_get(self, url: str) -> str:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise FetchError(
                "该来源启用了 use_playwright，但未安装 playwright。"
                "请先运行：pip install -r requirements-playwright.txt && playwright install chromium"
            ) from exc
        self._wait()
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                context = browser.new_context(user_agent=self.user_agent, locale="zh-CN")
                page = context.new_page()
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(800)
                html = page.content()
                context.close()
                browser.close()
                return html
        except Exception as exc:
            raise FetchError(f"Playwright 抓取失败: {url}: {exc}") from exc
        finally:
            self._last_request_at = time.monotonic()

    def get_html(self, url: str) -> str:
        self._validate_url(url)
        if self.respect_robots:
            self._ensure_robots(url)
        if self.use_playwright:
            html = self._playwright_get(url)
            self._reject_access_markers(html)
            return html
        response, content = self._request(url)
        text = self._decode(response, content)
        self._reject_access_markers(text)
        return text
