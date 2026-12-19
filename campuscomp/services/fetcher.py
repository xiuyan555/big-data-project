"""礼貌抓取器：请求头、频率、robots、域名边界、重定向和访问限制处理。"""
from __future__ import annotations

import ipaddress
import posixpath
import re
import socket
import time
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone
from urllib.parse import unquote, urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import requests

try:
    from charset_normalizer import from_bytes as detect_charset
except ImportError:  # pragma: no cover - requests normally installs it
    detect_charset = None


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
SCRIPT_STYLE_RE = re.compile(r"<(script|style)\b[^>]*>.*?</\1\s*>", re.IGNORECASE | re.DOTALL)
CAPTCHA_RE = re.compile(r"(?<![a-z])captcha(?![a-z])")


def _normalized_url_path(path: str) -> str | None:
    """Decode and normalize a URL path; reject ambiguous separators."""
    decoded = unquote(path or "/")
    if "\x00" in decoded or "\\" in decoded:
        return None
    if re.search(r"%(?:2e|2f|5c)", decoded, re.IGNORECASE):
        return None
    decoded = "/" + decoded.lstrip("/")
    return posixpath.normpath(decoded)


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
            str(host).strip().lower().rstrip(".")
            for host in (source.get("allowed_hosts") or [])
            if str(host).strip()
        }
        base_url = source.get("base_url") or ""
        if base_url and source.get("enforce_domain_scope", True):
            host = urlsplit(base_url).hostname
            if host:
                self.allowed_hosts.add(host.lower().rstrip("."))
        self.allowed_paths = tuple(
            str(path).strip()
            for path in (source.get("allowed_paths") or [])
            if str(path).strip()
        )
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": self.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.5",
        })
        self._last_request_at = 0.0
        self._robots: dict[tuple[str, str, int], RobotFileParser] = {}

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

    @staticmethod
    def _origin_key(url: str) -> tuple[str, str, int]:
        parts = urlsplit(url)
        port = parts.port or (443 if parts.scheme == "https" else 80)
        return (
            parts.scheme.lower(),
            (parts.hostname or "").lower().rstrip("."),
            int(port),
        )

    def _path_is_allowed(self, path: str) -> bool:
        normalized = _normalized_url_path(path)
        if normalized is None or not normalized.startswith("/"):
            return False
        for raw_prefix in self.allowed_paths:
            prefix = _normalized_url_path(raw_prefix)
            if not prefix or not prefix.startswith("/"):
                continue
            prefix = prefix.rstrip("/")
            if prefix == "":
                return True
            if normalized == prefix or normalized.startswith(prefix + "/"):
                return True
        return False

    def _validate_url(self, url: str, *, check_host: bool = True, check_path: bool = True) -> None:
        try:
            parts = urlsplit(url)
            explicit_port = parts.port
        except ValueError as exc:
            raise FetchError(f"URL 不合法: {url}") from exc
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise FetchError(f"只允许 HTTP/HTTPS 页面: {url}")
        if parts.username or parts.password:
            raise FetchError("URL 不能包含账号或密码")
        host = parts.hostname.lower().rstrip(".")
        if not host or any(char.isspace() for char in host):
            raise FetchError(f"域名格式不合法: {host!r}")
        if check_host and self.allowed_hosts and host not in self.allowed_hosts:
            raise FetchError(f"域名不在来源允许范围: {host}")
        path = parts.path or "/"
        if check_path and self.allowed_paths and not self._path_is_allowed(path):
            raise FetchError(f"路径不在来源允许范围: {path}")
        port = explicit_port or (443 if parts.scheme == "https" else 80)
        if not 1 <= int(port) <= 65535:
            raise FetchError(f"端口不在有效范围: {port}")
        if not self.block_private_hosts:
            return
        try:
            addresses = tuple(self._resolver(host, int(port)))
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
            encoding = None
            if detect_charset is not None:
                try:
                    best = detect_charset(content).best()
                except Exception:
                    best = None
                if best is not None:
                    encoding = best.encoding
            if not encoding:
                encoding = "utf-8"
        try:
            return content.decode(encoding, errors="replace")
        except LookupError:
            return content.decode("utf-8", errors="replace")

    @staticmethod
    def _retry_after(headers) -> float | None:
        raw = headers.get("retry-after") if headers else None
        if raw is None and headers:
            for name, value in getattr(headers, "items", lambda: [])():
                if str(name).lower() == "retry-after":
                    raw = value
                    break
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

    @staticmethod
    def _close_response(response) -> None:
        close = getattr(response, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass

    def _single_request(self, url: str):
        self._wait()
        try:
            response = self.session.get(
                url,
                timeout=self.timeout,
                allow_redirects=False,
                stream=True,
            )
        except requests.RequestException as exc:
            raise FetchError(f"网络请求失败：{url}: {exc}") from exc
        finally:
            self._last_request_at = time.monotonic()
        return response

    def _read_limited(self, response, url: str) -> bytes:
        try:
            headers = getattr(response, "headers", {}) or {}
            raw_length = headers.get("content-length") if hasattr(headers, "get") else None
            if raw_length:
                try:
                    declared = int(str(raw_length).strip())
                except (TypeError, ValueError):
                    declared = None
                if declared is not None and declared > self.max_bytes:
                    raise FetchError(f"响应超过大小限制 {self.max_bytes} 字节: {url}")

            chunks: list[bytes] = []
            total = 0
            iter_content = getattr(response, "iter_content", None)
            if callable(iter_content):
                for chunk in iter_content(chunk_size=65536):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > self.max_bytes:
                        raise FetchError(f"响应超过大小限制 {self.max_bytes} 字节: {url}")
                    chunks.append(chunk)
                return b"".join(chunks)

            content = response.content
            if len(content) > self.max_bytes:
                raise FetchError(f"响应超过大小限制 {self.max_bytes} 字节: {url}")
            return content
        except requests.RequestException as exc:
            raise FetchError(f"读取响应失败：{url}: {exc}") from exc
        finally:
            self._close_response(response)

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
                location = response.headers.get("location")
                self._close_response(response)
                redirects += 1
                if redirects > self.max_redirects:
                    raise FetchError("重定向次数超过来源限制")
                if not location:
                    raise FetchError("重定向响应缺少 Location")
                current = urljoin(current, location)
                continue
            if status in {401, 403}:
                self._close_response(response)
                raise SourceAccessError(f"来源访问受限：HTTP {status}: {current}")
            if status == 429:
                retry_after = self._retry_after(response.headers)
                self._close_response(response)
                if attempts_429 >= self.max_429_retries:
                    raise RateLimitedError(retry_after)
                wait_seconds = retry_after if retry_after is not None else min(5.0, self.max_retry_after)
                if wait_seconds > self.max_retry_after:
                    raise RateLimitedError(retry_after)
                self._sleep(wait_seconds)
                attempts_429 += 1
                continue
            if status >= 400:
                self._close_response(response)
                raise FetchError(f"HTTP {status}: {current}")
            content = self._read_limited(response, current)
            return response, content

    def _fetch_robots_parser(self, robots_url: str) -> RobotFileParser:
        current = robots_url
        redirects = 0
        while True:
            # robots.txt is a per-origin control resource; check its host and
            # resolved IP but do not apply page-level allowed_paths to it.
            self._validate_url(current, check_path=False)
            self._wait()
            try:
                response = self.session.get(
                    current,
                    timeout=self.timeout,
                    allow_redirects=False,
                    stream=True,
                )
            except requests.RequestException as exc:
                raise FetchError(f"无法读取 robots.txt：{exc}") from exc
            finally:
                self._last_request_at = time.monotonic()
            status = int(response.status_code)
            if status in REDIRECT_STATUSES:
                location = response.headers.get("location")
                self._close_response(response)
                redirects += 1
                if redirects > self.max_redirects:
                    raise FetchError("robots.txt 重定向次数超过来源限制")
                if not location:
                    raise FetchError("robots.txt 重定向响应缺少 Location")
                current = urljoin(current, location)
                continue
            if status == 200:
                content = self._read_limited(response, current)
                parser = RobotFileParser()
                parser.parse(self._decode(response, content).splitlines())
                return parser
            if status == 429:
                retry_after = self._retry_after(response.headers)
                self._close_response(response)
                raise RateLimitedError(retry_after)
            if status in {401, 403}:
                self._close_response(response)
                raise SourceAccessError(f"robots.txt 拒绝访问: {current}")
            if status in {404, 410}:
                self._close_response(response)
                parser = RobotFileParser()
                parser.parse([])
                return parser
            self._close_response(response)
            raise FetchError(f"robots.txt 返回 {status}: {current}")

    def _ensure_robots(self, url: str) -> None:
        if not self.respect_robots:
            return
        origin = self._origin_key(url)
        parser = self._robots.get(origin)
        if parser is None:
            parts = urlsplit(url)
            robots_url = f"{parts.scheme}://{parts.netloc}/robots.txt"
            parser = self._fetch_robots_parser(robots_url)
            self._robots[origin] = parser
        if not parser.can_fetch(self.robots_user_agent, url):
            raise FetchError(f"robots.txt 不允许抓取: {url}")

    @staticmethod
    def _reject_access_markers(text: str) -> None:
        visible = SCRIPT_STYLE_RE.sub(" ", text)
        visible = re.sub(r"<[^>]+>", " ", visible)
        lowered = visible.lower()
        for marker in ACCESS_MARKERS:
            if marker == "captcha":
                if CAPTCHA_RE.search(lowered):
                    raise SourceAccessError("页面要求登录或验证码，来源必须暂停")
            elif marker in lowered:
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
        blocked_errors: list[FetchError] = []

        def guard_route(route) -> None:
            request = route.request
            try:
                if request.url.startswith(("data:", "blob:", "about:")):
                    route.continue_()
                    return
                depth = 0
                previous = request.redirected_from
                while previous is not None:
                    depth += 1
                    previous = previous.redirected_from
                if depth > self.max_redirects:
                    raise FetchError("重定向次数超过来源限制")
                is_navigation = bool(request.is_navigation_request())
                self._validate_url(
                    request.url,
                    check_host=is_navigation,
                    check_path=is_navigation and request.resource_type == "document",
                )
            except FetchError as exc:
                blocked_errors.append(exc)
                route.abort()
                return
            route.continue_()

        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                context = None
                try:
                    context = browser.new_context(user_agent=self.user_agent, locale="zh-CN")
                    page = context.new_page()
                    page.route("**/*", guard_route)
                    attempts_429 = 0
                    while True:
                        response = page.goto(url, wait_until="domcontentloaded", timeout=30000)
                        if blocked_errors:
                            raise blocked_errors[0]
                        if response is None:
                            raise FetchError(f"Playwright 未返回页面响应: {url}")
                        status = int(response.status)
                        if status == 429:
                            retry_after = self._retry_after(response.headers)
                            if attempts_429 >= self.max_429_retries:
                                raise RateLimitedError(retry_after)
                            wait_seconds = (
                                retry_after
                                if retry_after is not None
                                else min(5.0, self.max_retry_after)
                            )
                            if wait_seconds > self.max_retry_after:
                                raise RateLimitedError(retry_after)
                            self._sleep(wait_seconds)
                            attempts_429 += 1
                            continue
                        break
                    if status in {401, 403}:
                        raise SourceAccessError(f"来源访问受限：HTTP {status}: {response.url}")
                    if status >= 400:
                        raise FetchError(f"HTTP {status}: {response.url}")
                    self._validate_url(response.url)
                    page.wait_for_timeout(800)
                    html = page.content()
                    if len(html.encode("utf-8")) > self.max_bytes:
                        raise FetchError(f"响应超过大小限制 {self.max_bytes} 字节: {url}")
                    return html
                finally:
                    if context is not None:
                        context.close()
                    browser.close()
        except FetchError:
            raise
        except Exception as exc:
            if blocked_errors:
                raise blocked_errors[0] from exc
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
