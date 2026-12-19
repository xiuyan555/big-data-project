"""来源解析器：通用 CSS 选择器和竞赛通知网专用解析器。

课堂要点：解析器只负责“网页 -> 原始字段”，不直接写数据库；
清洗、去重、入库和日志统一由 crawler.py 处理。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlsplit

from bs4 import BeautifulSoup

from .cleaning import (
    category_hint,
    infer_category,
    is_informational_title,
    normalize_date,
    normalize_url,
)
from .fetcher import FetchError, PoliteFetcher, RateLimitedError, SourceAccessError
from ..utils import clean_text


class ParserError(RuntimeError):
    pass


@dataclass
class SourceCrawlResult:
    items: list[dict] = field(default_factory=list)
    listed_count: int = 0
    duplicate_count: int = 0
    error_count: int = 0
    excluded_count: int = 0


JINGSai_DETAIL_PATH = re.compile(r"^/notices/[A-Za-z0-9_-]+$")


def _select_text(container, selector: str | None) -> str:
    if not selector:
        return ""
    node = container.select_one(selector)
    return clean_text(node.get_text(" ", strip=True)) if node else ""


def _select_link(container, selector: str | None, attr: str = "href") -> str:
    if not selector:
        return ""
    node = container.select_one(selector)
    return str(node.get(attr, "")).strip() if node else ""


def _select_tags(container, selector: str | None) -> list[str]:
    if not selector:
        return []
    return [
        clean_text(node.get_text(" ", strip=True))
        for node in container.select(selector)
        if clean_text(node.get_text(" ", strip=True))
    ]


def _clean_html_text(soup: BeautifulSoup) -> str:
    # 不把 script/style 中的代码文本当成公告正文，避免脚本里的日期和
    # 调试字符串污染抽取结果。
    clone = BeautifulSoup(str(soup), "html.parser")
    for node in clone(["script", "style", "noscript", "template"]):
        node.decompose()
    return clean_text(clone.get_text(" ", strip=True))


def _truncate(text: str, limit: int = 5000) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


_BLOCK_END_RE = re.compile(
    r"</(?:p|div|h[1-6]|li|tr|section|article|blockquote|table|ul|ol|dl|dt|dd)>",
    re.I,
)
_BR_RE = re.compile(r"<br\s*/?>", re.I)
_DETAIL_NOISE_SNIPPETS = (
    "本文信息搜集整理自互联网",
    "信息版权及活动解释权归主办单位所有",
    "全国大学生比赛信息网仅作媒体支持",
    "点击加群",
    "扫码关注公众号",
)
_DETAIL_NOISE_LINE_RE = re.compile(
    r"(?i)(?:^[\w./-]+\.(?:png|jpe?g|gif|webp|svg|bmp)$|^公众号[：:]|^微信公众号|^关注.*公众号)"
)


def _html_block_text(node) -> str:
    """把详情正文转换为保留段落换行的纯文本，供详情页阅读。"""
    if node is None:
        return ""
    clone = BeautifulSoup(str(node), "html.parser")
    for bad in clone(["script", "style", "noscript", "template", "svg"]):
        bad.decompose()
    html = _BR_RE.sub("\n", str(clone))
    html = _BLOCK_END_RE.sub("\n", html)
    text = BeautifulSoup(html, "html.parser").get_text(" ")
    lines: list[str] = []
    for raw_line in text.splitlines():
        line = clean_text(raw_line)
        if not line or line in {"…", "..."}:
            continue
        if any(snippet in line for snippet in _DETAIL_NOISE_SNIPPETS):
            continue
        if _DETAIL_NOISE_LINE_RE.match(line):
            continue
        if lines and lines[-1] == line:
            continue
        lines.append(line)
    merged: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if line.endswith(("：", ":")) and index + 1 < len(lines):
            merged.append(line + lines[index + 1])
            index += 2
            continue
        merged.append(line)
        index += 1
    return "\n".join(merged)


def _strip_leading_title(text: str, title: str) -> str:
    if not text or not title:
        return text
    first, separator, rest = text.partition("\n")
    if separator and clean_text(first) == clean_text(title):
        return rest
    return text


_REG_LINK_PATTERN = re.compile(
    r"(?:[?&]reg=|/invite_|/registration(?:/|$)|/signup|/register|/apply|/w/\d+|/s/\d+"
    r"|zreg-\d+|[/?&_-]reg[-_]?\d+)",
    re.I,
)
_REG_TEXT_HINTS = (
    "立即报名", "报名入口", "在线报名", "我要报名", "参赛报名",
    "报名系统", "报名平台", "报名网址", "参赛系统", "投稿系统", "提交系统",
)
_OFFICIAL_TEXT_HINTS = ("大赛官网", "大赛官方网站", "官方网站", "官网", "大赛链接", "官方通知", "查看原文")
_LINK_NOISE_TEXT = ("点击加群", "加群", "客服", "公众号", "二维码", "下载", "附件", "提取码")
_LINK_NOISE_CONTEXT = ("点击加群", "加群", "客服", "二维码")
_LINK_NOISE_URL_PARTS = (
    "mod=attachment", "/data/attachment/", "/qrcode/",
    "pan.baidu.com", "lanzou", "aliyundrive", "weiyun.com",
)
_ATTACHMENT_SUFFIX_RE = re.compile(
    r"\.(?:png|jpe?g|gif|webp|svg|pdf|docx?|xlsx?|pptx?|zip|rar|7z)(?:$|[?#])",
    re.I,
)
_TEXT_URL_RE = re.compile(r"https?://[^\s<>\"'，。；、）】]+")


def _pick_article_link(content, base_url: str) -> tuple[str, str]:
    """从正文链接中选出报名入口和官方页面。

    返回 ``(registration_url, official_url)``。只有 URL 带报名参数/路径，
    或链接文字明确写着“报名入口/立即报名”时，才认定为直接报名页；
    普通官网首页归为官方页面，避免把赛事介绍页误标成报名表单。
    """
    if content is None:
        return "", ""
    scored: list[tuple[int, int, str, bool, bool]] = []
    seen: set[str] = set()
    for order, anchor in enumerate(content.find_all("a", href=True)):
        href = normalize_url(anchor.get("href"), base_url)
        if not href.startswith(("http://", "https://")):
            continue
        parts = urlsplit(href)
        host = (parts.hostname or "").lower()
        if host.endswith("172xiaoyuan.com"):
            continue
        lowered = href.lower()
        if any(part in lowered for part in _LINK_NOISE_URL_PARTS):
            continue
        if _ATTACHMENT_SUFFIX_RE.search(parts.path or ""):
            continue
        if href in seen:
            continue
        text = clean_text(anchor.get_text(" ", strip=True))
        if any(hint in text for hint in _LINK_NOISE_TEXT):
            continue
        parent = anchor.find_parent(["p", "li", "td", "dd", "section", "div"])
        context = clean_text(parent.get_text(" ", strip=True))[:240] if parent else ""
        if any(hint in context for hint in _LINK_NOISE_CONTEXT):
            continue
        seen.add(href)
        is_registration = bool(_REG_LINK_PATTERN.search(href)) or any(
            hint in text or hint in context for hint in _REG_TEXT_HINTS
        )
        has_official_hint = any(
            hint in text or hint in context for hint in _OFFICIAL_TEXT_HINTS
        )
        score = (
            (8 if _REG_LINK_PATTERN.search(href) else 0)
            + (5 if any(hint in text or hint in context for hint in _REG_TEXT_HINTS) else 0)
            + (3 if has_official_hint else 0)
            + (1 if any(hint in context for hint in ("报名", "参赛", "注册")) else 0)
        )
        if score <= 0:
            continue
        scored.append((score, -order, href, is_registration, has_official_hint))
    if not scored:
        return "", ""
    scored.sort(reverse=True)
    _score, _order, href, is_registration, has_official_hint = scored[0]
    official_url = href if has_official_hint or is_registration else ""
    return (href if is_registration else "", official_url)


def _pick_text_url(content, base_url: str = "") -> str:
    """有些公告把官网写成纯文本，没有超链接；作为最后兜底提取。"""
    if content is None:
        return ""
    text = clean_text(content.get_text(" ", strip=True))
    best_url = ""
    best_score = -1
    for match in _TEXT_URL_RE.finditer(text):
        raw_url = match.group(0).rstrip(".,;:)]}>")
        href = normalize_url(raw_url, base_url)
        if not href.startswith(("http://", "https://")):
            continue
        parts = urlsplit(href)
        host = (parts.hostname or "").lower()
        if host.endswith("172xiaoyuan.com"):
            continue
        lowered = href.lower()
        if any(part in lowered for part in _LINK_NOISE_URL_PARTS):
            continue
        if _ATTACHMENT_SUFFIX_RE.search(parts.path or ""):
            continue
        context = text[max(0, match.start() - 80): match.end() + 80]
        score = (
            (3 if "报名" in context else 0)
            + (2 if "注册" in context else 0)
            + (2 if "官网" in context else 0)
            + (2 if "提交" in context else 0)
            + (1 if "大赛" in context else 0)
        )
        if score > best_score:
            best_score = score
            best_url = href
    return best_url


def _title_allowed(source: dict, title: str) -> bool:
    """按来源配置过滤非竞赛内容（聚合站常混有志愿者、演出、汇总文章）。"""
    lowered = clean_text(title).lower()
    if is_informational_title(title):
        return False
    include = [str(word).lower() for word in source.get("include_title_keywords", [])]
    exclude = [str(word).lower() for word in source.get("exclude_title_keywords", [])]
    if include and not any(word in lowered for word in include):
        return False
    if exclude and any(word in lowered for word in exclude):
        return False
    return True


def _page_base(soup: BeautifulSoup, page_url: str, fallback: str = "") -> str:
    base_tag = soup.find("base", href=True)
    if base_tag:
        return urljoin(page_url, str(base_tag["href"]))
    return fallback


def _best_text(values) -> str:
    cleaned = [clean_text(value) for value in values if clean_text(value)]
    return max(cleaned, key=len) if cleaned else ""


def _card_fields(card, selectors: dict) -> dict:
    title = _select_text(card, selectors.get("title"))
    href = _select_link(card, selectors.get("link", selectors.get("title")), selectors.get("link_attr", "href"))
    return {
        "title": title,
        "href": href,
        "organizer": _select_text(card, selectors.get("organizer")),
        "category": _select_text(card, selectors.get("category")),
        "summary": _select_text(card, selectors.get("summary")),
        "tags": _select_tags(card, selectors.get("tags")),
        "registration_start": _select_text(card, selectors.get("registration_start")),
        "registration_deadline": _select_text(card, selectors.get("registration_deadline")),
        "published_at": _select_text(card, selectors.get("published_at")),
        "official_url": _select_link(card, selectors.get("official_url"), "href"),
    }


def _detail_fields(soup: BeautifulSoup, selectors: dict) -> dict:
    return {
        "title": _select_text(soup, selectors.get("title")),
        "organizer": _select_text(soup, selectors.get("organizer")),
        "category": _select_text(soup, selectors.get("category")),
        "summary": _select_text(soup, selectors.get("summary")),
        "tags": _select_tags(soup, selectors.get("tags")),
        "registration_start": _select_text(soup, selectors.get("registration_start")),
        "registration_deadline": _select_text(soup, selectors.get("registration_deadline")),
        "published_at": _select_text(soup, selectors.get("published_at")),
        "official_url": _select_link(soup, selectors.get("official_url"), "href"),
        "page_text": _clean_html_text(soup),
    }


def _merge_detail(fields: dict, detail: dict) -> dict:
    merged = dict(fields)
    for key, value in detail.items():
        if isinstance(value, list):
            if value:
                merged[key] = value
        elif value:
            merged[key] = value
    return merged


def crawl_generic(source: dict, config: dict, known_urls: set[str], emit) -> SourceCrawlResult:
    """通用列表页解析：通过 sources.json 的 CSS 选择器适配高校通知页。"""
    result = SourceCrawlResult()
    kind = source.get("kind", "http")
    base_url = source.get("base_url") or ""
    list_urls = source.get("list_urls") or [source.get("list_url") or source.get("url", "")]
    selectors = source.get("selectors") or {}
    detail_selectors = source.get("detail_selectors") or {}
    fetch_detail = bool(source.get("fetch_detail", False))
    max_items = int(source.get("max_items", 50))
    seen = set(known_urls)
    fetcher = None

    if kind != "fixture":
        fetcher = PoliteFetcher(source, config)

    try:
        for list_url in list_urls:
            if kind == "fixture":
                fixture_path = Path(config["BASE_DIR"]) / source["fixture"]
                if not fixture_path.exists():
                    raise ParserError(f"本地样例文件不存在：{fixture_path}")
                html = fixture_path.read_text(encoding="utf-8")
                current_list_url = list_url
                emit("info", f"读取本地教学样例：{source['fixture']}")
            else:
                if not list_url:
                    raise ParserError("来源缺少列表页地址")
                html = fetcher.get_html(list_url)
                current_list_url = list_url
                emit("info", f"抓取列表页成功：{list_url}")

            soup = BeautifulSoup(html, "html.parser")
            link_base = _page_base(
                soup,
                current_list_url,
                base_url or (current_list_url if kind != "fixture" else ""),
            )
            cards = soup.select(selectors.get("item", ""))[:max_items]
            result.listed_count += len(cards)
            emit("info", f"列表页发现 {len(cards)} 个候选条目")
            if not cards:
                emit("warning", "未命中列表条目，请检查 sources.json 中的 item 选择器")
                continue

            for card in cards:
                fields = _card_fields(card, selectors)
                if not fields["title"] or not fields["href"]:
                    result.error_count += 1
                    emit("error", "跳过条目：缺少标题或详情链接")
                    continue
                if not _title_allowed(source, fields["title"]):
                    result.excluded_count += 1
                    emit("info", f"标题不符合竞赛筛选条件，跳过：{fields['title']}")
                    continue
                detail_url = normalize_url(fields["href"], link_base)
                if detail_url in seen:
                    result.duplicate_count += 1
                    emit("info", f"重复赛事，跳过：{fields['title']}")
                    continue
                seen.add(detail_url)

                raw = {
                    "title": fields["title"],
                    "summary": fields["summary"],
                    "organizer": fields["organizer"],
                    "category": fields["category"],
                    "tags": fields["tags"],
                    "registration_start": fields["registration_start"],
                    "registration_deadline": fields["registration_deadline"],
                    "published_at": fields["published_at"],
                    "detail_url": detail_url,
                    "official_url": fields["official_url"],
                    "source_url": current_list_url,
                    "parser": "generic",
                    "list_title": fields["title"],
                }

                if fetch_detail and detail_url.startswith(("http://", "https://")) and fetcher:
                    list_host = urlsplit(current_list_url).hostname
                    detail_host = urlsplit(detail_url).hostname
                    if list_host and detail_host and list_host != detail_host:
                        result.error_count += 1
                        emit("warning", f"详情页跨域名，跳过详情抓取：{fields['title']}")
                        result.items.append(raw)
                        continue
                    try:
                        detail_html = fetcher.get_html(detail_url)
                        detail_soup = BeautifulSoup(detail_html, "html.parser")
                        detail = _detail_fields(detail_soup, detail_selectors)
                        raw.update({key: value for key, value in detail.items() if value})
                        emit("info", f"详情页解析成功：{fields['title']}")
                    except (SourceAccessError, RateLimitedError):
                        raise
                    except FetchError as exc:
                        result.error_count += 1
                        raw["detail_error"] = str(exc)
                        emit("warning", f"详情页抓取失败，保留列表字段：{fields['title']}（{exc}）")
                result.items.append(raw)
    finally:
        if fetcher:
            fetcher.close()
    return result


def _jingsaitongzhi_list(soup: BeautifulSoup, list_url: str) -> list[dict]:
    """从聚合站列表页的锚点中提取标题、详情页和发布时间。"""
    title_by_url: dict[str, str] = {}
    for anchor in soup.find_all("a", href=True):
        href = str(anchor.get("href", "")).strip()
        if not href:
            continue
        url = urljoin(list_url, href)
        parts = urlsplit(url)
        if not JINGSai_DETAIL_PATH.fullmatch(parts.path) or parts.query:
            continue
        title = clean_text(anchor.get_text(" ", strip=True))
        if not title:
            continue
        if url not in title_by_url or len(title) > len(title_by_url[url]):
            title_by_url[url] = title
    return [{"url": url, "title": title} for url, title in title_by_url.items()]


def _is_award_notice(title: str) -> bool:
    return "获奖" in title and ("名单" in title or "公示" in title or "结果" in title)


def crawl_jingsaitongzhi(
    source: dict, config: dict, known_urls: set[str], emit
) -> SourceCrawlResult:
    """竞赛通知网专用解析：只取标题、摘要、日期和官方原文链接。"""
    result = SourceCrawlResult()
    list_url = source.get("list_url") or ""
    max_items = int(source.get("max_items", 30))
    if not list_url:
        raise ParserError("来源缺少 list_url")

    with PoliteFetcher(source, config) as fetcher:
        html = fetcher.get_html(list_url)
        emit("info", f"抓取列表页成功：{list_url}")
        soup = BeautifulSoup(html, "html.parser")
        candidates = _jingsaitongzhi_list(soup, list_url)
        result.listed_count = len(candidates)
        emit("info", f"列表页发现 {len(candidates)} 个候选条目")
        seen = set(known_urls)
        for candidate in candidates[:max_items]:
            title = candidate["title"]
            url = candidate["url"]
            if url in seen:
                result.duplicate_count += 1
                emit("info", f"重复赛事，跳过：{title}")
                continue
            if not _title_allowed(source, title):
                result.excluded_count += 1
                emit("info", f"标题不符合竞赛筛选条件，跳过：{title}")
                continue
            if _is_award_notice(title):
                emit("info", f"跳过非报名通知：{title}")
                continue
            seen.add(url)
            try:
                detail_html = fetcher.get_html(url)
                detail_soup = BeautifulSoup(detail_html, "html.parser")
                detail_title = clean_text(
                    detail_soup.find("h1").get_text(" ", strip=True)
                    if detail_soup.find("h1") else ""
                )
                page_text = _clean_html_text(detail_soup)
                meta = detail_soup.find("meta", attrs={"name": "description"}) or detail_soup.find(
                    "meta", attrs={"property": "og:description"}
                )
                description = clean_text(meta.get("content") if meta else "")
                official_url = ""
                for anchor in detail_soup.find_all("a", href=True):
                    if "查看原文" in anchor.get_text(" ", strip=True):
                        official_url = normalize_url(anchor["href"], url)
                        break
                content_node = detail_soup.select_one("article.notice-article .rich-content")
                if content_node is None:
                    content_node = detail_soup.select_one("article.notice-article")
                detail_content = _html_block_text(content_node)
                content_registration_url, content_official_url = _pick_article_link(
                    content_node, url
                )
                if not official_url and content_official_url:
                    official_url = content_official_url
                source_match = re.search(r"来源[：:]\s*([^\s]{2,80})", page_text)
                organizer = source_match.group(1) if source_match else ""
                if not organizer:
                    info_match = re.search(r"信息来自([^。]+)", description)
                    organizer = info_match.group(1) if info_match else ""
                published_match = re.search(
                    r"发布时间[：:]\s*(\d{4}[/-]\d{1,2}[/-]\d{1,2})", page_text
                )
                published_at = normalize_date(published_match.group(1)) if published_match else None
                summary = description or page_text[:240]
                raw = {
                    "title": detail_title or title,
                    "list_title": title,
                    "summary": summary,
                    "detail_content": detail_content,
                    "organizer": organizer,
                    "category": infer_category(detail_title or title, description),
                    "tags": [],
                    "registration_start": "",
                    "registration_deadline": "",
                    "published_at": published_at,
                    "detail_url": url,
                    "official_url": official_url,
                    "registration_url": content_registration_url,
                    "source_url": list_url,
                    "parser": "jingsaitongzhi",
                    "page_text": _truncate(page_text),
                    "meta_description": description,
                }
                result.items.append(raw)
                emit("info", f"详情解析成功：{detail_title or title}")
            except (SourceAccessError, RateLimitedError):
                raise
            except FetchError as exc:
                result.error_count += 1
                emit("error", f"详情抓取失败：{title}（{exc}）")
    return result


def _parse_w52jingsai_list(html: str, page_url: str) -> list[dict]:
    """解析我爱竞赛网 /bisai/ 列表页的 dl.bbda 卡片。"""
    soup = BeautifulSoup(html, "html.parser")
    base = _page_base(soup, page_url, page_url)
    candidates: dict[str, dict] = {}
    for card in soup.select("dl.bbda"):
        title = _best_text(
            [anchor.get_text(" ", strip=True) for anchor in card.select(".xs2_tit a")]
            + [image.get("alt", "") for image in card.select("img[alt]")]
        )
        link_node = (
            card.select_one(".xs2_tit a[href]")
            or card.select_one(".atc a[href]")
        )
        if not title or link_node is None:
            continue
        detail_url = normalize_url(link_node.get("href"), base)
        if not detail_url:
            continue
        dd = card.select_one("dd.xs2")
        summary = ""
        category = ""
        published_at = None
        if dd is not None:
            info = dd.select_one(".list_info")
            if info is not None:
                category_link = info.select_one("label a") or info.select_one("a")
                category = clean_text(
                    category_link.get_text(" ", strip=True)
                ) if category_link is not None else ""
                date_match = re.search(
                    r"\d{4}-\d{1,2}-\d{1,2}(?:\s+\d{1,2}:\d{2})?",
                    info.get_text(" ", strip=True),
                )
                published_at = normalize_date(date_match.group(0)) if date_match else None
            summary_dom = BeautifulSoup(str(dd), "html.parser")
            list_info = summary_dom.select_one(".list_info")
            if list_info is not None:
                list_info.decompose()
            summary = clean_text(summary_dom.get_text(" ", strip=True))
        new_candidate = {
            "title": title,
            "detail_url": detail_url,
            "summary": summary,
            "category": category,
            "published_at": published_at,
            "source_url": page_url,
        }
        old = candidates.get(detail_url)
        if old is None or (len(title) + len(summary)) > (
            len(old["title"]) + len(old["summary"])
        ):
            candidates[detail_url] = new_candidate
    return list(candidates.values())


def crawl_w52jingsai(
    source: dict, config: dict, known_urls: set[str], emit
) -> SourceCrawlResult:
    """我爱竞赛网：读取 /bisai/ 列表卡片，不请求会员、搜索和后台路径。"""
    result = SourceCrawlResult()
    list_url = source.get("list_url") or ""
    max_items = int(source.get("max_items", 25))
    if not list_url:
        raise ParserError("我爱竞赛网来源缺少 list_url")
    with PoliteFetcher(source, config) as fetcher:
        html = fetcher.get_html(list_url)
        emit("info", f"抓取列表页成功：{list_url}")
        candidates = sorted(
            _parse_w52jingsai_list(html, list_url),
            key=lambda candidate: candidate.get("published_at") or "",
            reverse=True,
        )
        result.listed_count = len(candidates)
        emit("info", f"列表页发现 {len(candidates)} 个唯一候选条目")
        seen = set(known_urls)
        for candidate in candidates:
            title = candidate["title"]
            detail_url = candidate["detail_url"]
            if not _title_allowed(source, title):
                result.excluded_count += 1
                emit("info", f"标题不符合竞赛筛选条件，跳过：{title}")
                continue
            if detail_url in seen:
                result.duplicate_count += 1
                emit("info", f"重复赛事，跳过：{title}")
                continue
            if len(result.items) >= max_items:
                break
            seen.add(detail_url)
            result.items.append({
                "title": title,
                "summary": candidate["summary"],
                "organizer": "",
                "category": category_hint(candidate["category"]),
                "tags": [candidate["category"]] if candidate["category"] else [],
                "registration_start": "",
                "registration_deadline": "",
                "published_at": candidate["published_at"],
                "detail_url": detail_url,
                "official_url": "",
                "source_url": candidate["source_url"],
                "parser": "w52jingsai",
                "list_title": title,
            })
    return result


def _parse_172_list(html: str, page_url: str) -> list[dict]:
    """解析 172 校园活动网分类页的 div.xnlist 条目。"""
    soup = BeautifulSoup(html, "html.parser")
    base = _page_base(soup, page_url, page_url)
    candidates: dict[str, dict] = {}
    for item in soup.select(".xnlist"):
        title = _best_text(
            [image.get("alt", "") for image in item.select("img[alt]")]
            + [anchor.get_text(" ", strip=True) for anchor in item.select(".zwlist li a")]
        )
        link_node = (
            item.select_one(".zwlist li a[href]")
            or item.select_one(".picxn a[href]")
        )
        if not title or link_node is None:
            continue
        detail_url = normalize_url(link_node.get("href"), base)
        if not detail_url:
            continue
        summary_nodes = item.select(".zwlist p")
        summary = clean_text(" ".join(
            node.get_text(" ", strip=True) for node in summary_nodes
        ))
        time_node = item.select_one(".tit_time")
        category = ""
        published_at = None
        if time_node is not None:
            category_node = time_node.select_one("a")
            category = clean_text(
                category_node.get_text(" ", strip=True)
            ) if category_node is not None else ""
            date_match = re.search(
                r"\d{4}-\d{1,2}-\d{1,2}(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?",
                time_node.get_text(" ", strip=True),
            )
            published_at = normalize_date(date_match.group(0)) if date_match else None
        new_candidate = {
            "title": title,
            "detail_url": detail_url,
            "summary": summary,
            "category": category,
            "published_at": published_at,
            "source_url": page_url,
        }
        old = candidates.get(detail_url)
        if old is None or (len(title) + len(summary)) > (
            len(old["title"]) + len(old["summary"])
        ):
            candidates[detail_url] = new_candidate
    return list(candidates.values())


def _parse_172_detail(html: str, detail_url: str) -> dict:
    """解析 172 赛事详情页，提取正文和可点击的报名/官方入口。"""
    soup = BeautifulSoup(html, "html.parser")
    content = soup.select_one(".arznn")
    if content is None:
        content = soup.select_one("article") or soup
    title_node = soup.select_one(".arzbt h2")
    title = clean_text(title_node.get_text(" ", strip=True)) if title_node else ""
    registration_url, official_url = _pick_article_link(content, detail_url)
    if not official_url:
        official_url = _pick_text_url(content, detail_url)
    if not registration_url and official_url and _REG_LINK_PATTERN.search(official_url):
        registration_url = official_url
    return {
        "title": title,
        "detail_content": _html_block_text(content),
        "registration_url": registration_url,
        "official_url": official_url,
    }


def _next_172_page_url(html: str, page_url: str) -> str:
    """查找 172 分类列表的“下一页”链接。"""
    soup = BeautifulSoup(html, "html.parser")
    for anchor in soup.select("a[href]"):
        label = clean_text(anchor.get_text(" ", strip=True)).lower()
        if label in {"下一页", "下页", "next", ">", "»"}:
            next_url = normalize_url(anchor.get("href"), page_url)
            if next_url and next_url != page_url:
                return next_url
    return ""


def crawl_172xiaoyuan(
    source: dict, config: dict, known_urls: set[str], emit
) -> SourceCrawlResult:
    """172 校园活动网：读取公开分类列表，不访问 /plus/ 搜索或后台。"""
    result = SourceCrawlResult()
    list_urls = source.get("list_urls") or [source.get("list_url") or ""]
    max_items = int(source.get("max_items", 30))
    max_pages = max(1, int(source.get("max_pages", 1)))
    candidates: dict[str, dict] = {}
    with PoliteFetcher(source, config) as fetcher:
        for list_url in list_urls:
            page_url = list_url
            visited_pages: set[str] = set()
            for page_number in range(1, max_pages + 1):
                if not page_url or page_url in visited_pages:
                    break
                visited_pages.add(page_url)
                try:
                    html = fetcher.get_html(page_url)
                except (SourceAccessError, RateLimitedError):
                    raise
                except FetchError as exc:
                    result.error_count += 1
                    if page_number == 1:
                        emit("error", f"分类列表抓取失败：{list_url}（{exc}）")
                    else:
                        emit(
                            "error",
                            f"分类列表第 {page_number} 页抓取失败，停止翻页：{page_url}（{exc}）",
                        )
                    break
                emit("info", f"抓取列表页成功（第 {page_number} 页）：{page_url}")
                page_candidates = _parse_172_list(html, page_url)
                for candidate in page_candidates:
                    old = candidates.get(candidate["detail_url"])
                    if old is None or (
                        len(candidate["title"]) + len(candidate["summary"])
                    ) > (
                        len(old["title"]) + len(old["summary"])
                    ):
                        candidates[candidate["detail_url"]] = candidate
                if page_number >= max_pages:
                    break
                next_url = _next_172_page_url(html, page_url)
                if not next_url:
                    break
                page_url = next_url
    result.listed_count = len(candidates)
    emit("info", f"分类页共发现 {len(candidates)} 个唯一候选条目")
    seen = set(known_urls)
    for candidate in sorted(
        candidates.values(),
        key=lambda candidate: candidate.get("published_at") or "",
        reverse=True,
    ):
        title = candidate["title"]
        detail_url = candidate["detail_url"]
        if not _title_allowed(source, title):
            result.excluded_count += 1
            emit("info", f"标题不符合竞赛筛选条件，跳过：{title}")
            continue
        if detail_url in seen:
            result.duplicate_count += 1
            emit("info", f"重复赛事，跳过：{title}")
            continue
        if len(result.items) >= max_items:
            break
        seen.add(detail_url)
        detail_data = {"detail_content": "", "registration_url": "", "official_url": ""}
        if source.get("fetch_detail", True):
            try:
                detail_html = fetcher.get_html(detail_url)
                detail_data = _parse_172_detail(detail_html, detail_url)
            except (SourceAccessError, RateLimitedError):
                raise
            except FetchError as exc:
                result.error_count += 1
                emit("error", f"详情页抓取失败，仅保留列表信息：{title}（{exc}）")
        result.items.append({
            "title": title,
            "summary": candidate["summary"],
            "detail_content": detail_data["detail_content"],
            "organizer": "",
            "category": category_hint(candidate["category"]),
            "tags": [candidate["category"]] if candidate["category"] else [],
            "registration_start": "",
            "registration_deadline": "",
            "published_at": candidate["published_at"],
            "detail_url": detail_url,
            "official_url": detail_data["official_url"],
            "registration_url": detail_data["registration_url"],
            "source_url": candidate["source_url"],
            "parser": "x172xiaoyuan",
            "list_title": title,
        })
    return result


def _parse_daxuesheng_records(records: list[dict], base_url: str) -> list[dict]:
    """把大学生竞赛信息网 /api/tournaments/list 的记录转换成统一候选字段。"""
    items = []
    for record in records:
        title = clean_text(record.get("title"))
        detail_url = f"{base_url.rstrip('/')}/events/{record.get('id')}"
        details_html = record.get("details") or ""
        if details_html:
            detail_soup = BeautifulSoup(details_html, "html.parser")
            summary = _clean_html_text(detail_soup)
            detail_content = _strip_leading_title(_html_block_text(detail_soup), title)
        else:
            summary = ""
            detail_content = ""
        raw_record = dict(record)
        raw_record["details_excerpt"] = _truncate(summary, 1200)
        raw_record.pop("details", None)
        tags = []
        category_name = clean_text(record.get("category_name"))
        if category_name:
            tags.append(category_name)
        items.append({
            "title": title,
            "summary": summary,
            "detail_content": detail_content,
            "organizer": clean_text(record.get("organizer")),
            "category": category_hint(category_name),
            "tags": tags,
            "registration_start": record.get("registration_start_time"),
            "registration_deadline": record.get("registration_deadline"),
            "registration_url": f"{base_url.rstrip('/')}/events/{record.get('id')}/registration",
            "event_start": record.get("start_time"),
            "event_end": record.get("end_time"),
            "published_at": None,
            "detail_url": detail_url,
            "official_url": "",
            "source_url": f"{base_url.rstrip('/')}/events",
            "parser": "daxueshengjingsai",
            "raw_api": raw_record,
        })
    return items


def crawl_daxueshengjingsai(
    source: dict, config: dict, known_urls: set[str], emit
) -> SourceCrawlResult:
    """大学生竞赛信息网：使用页面同源公开 API，获取结构化赛事列表。"""
    result = SourceCrawlResult()
    api_url = source.get("api_url") or ""
    base_url = source.get("base_url") or ""
    list_url = source.get("list_url") or f"{base_url.rstrip('/')}/events"
    max_items = int(source.get("max_items", 30))
    max_pages = max(1, int(source.get("max_pages", 1)))
    if not api_url:
        raise ParserError("大学生竞赛信息网来源缺少 api_url")
    page_size = min(max(1, int(source.get("page_size", 30))), 50)
    with PoliteFetcher(source, config) as fetcher:
        records: list[dict] = []
        total = None
        pages = None
        for page in range(1, max_pages + 1):
            query = urlencode({"page": page, "size": page_size})
            payload_text = fetcher.get_html(f"{api_url}?{query}")
            emit("info", f"抓取公开 API 成功（第 {page} 页）：{api_url}")
            try:
                payload = json.loads(payload_text)
            except json.JSONDecodeError as exc:
                raise ParserError(f"大学生竞赛信息网 API 返回非 JSON：{exc}") from exc
            if payload.get("code") not in (None, 200):
                raise ParserError(
                    f"大学生竞赛信息网 API 返回错误：{payload.get('message')}"
                )
            data = payload.get("data") or {}
            page_records = data.get("records") or []
            total = data.get("total", total)
            pages = data.get("pages", pages)
            records.extend(page_records)
            emit(
                "info",
                f"API 第 {page} 页返回 {len(page_records)} 条，"
                f"累计 {len(records)} 条（总 {total if total is not None else '未知'} 条）",
            )
            if len(records) >= max_items or not page_records:
                break
            if pages is not None and page >= int(pages):
                break
            if len(page_records) < page_size:
                break
        items = _parse_daxuesheng_records(records[:max_items], base_url)
        result.listed_count = len(items)
        emit("info", f"API 共获取 {len(items)} 个赛事（总计 {total if total is not None else len(items)} 个）")
        seen = set(known_urls)
        for item in items:
            title = item["title"]
            if not title:
                result.error_count += 1
                continue
            if not _title_allowed(source, title):
                result.excluded_count += 1
                emit("info", f"标题不符合竞赛筛选条件，跳过：{title}")
                continue
            if item["detail_url"] in seen:
                result.duplicate_count += 1
                emit("info", f"重复赛事，跳过：{title}")
                continue
            if len(result.items) >= max_items:
                break
            seen.add(item["detail_url"])
            result.items.append({
                "title": title,
                "summary": item["summary"],
                "organizer": item["organizer"],
                "category": item["category"],
                "tags": item["tags"],
                "registration_start": item["registration_start"],
                "registration_deadline": item["registration_deadline"],
                "registration_url": item["registration_url"],
                "event_start": item["event_start"],
                "event_end": item["event_end"],
                "published_at": item["published_at"],
                "detail_url": item["detail_url"],
                "official_url": item["official_url"],
                "detail_content": item.get("detail_content", ""),
                "source_url": list_url,
                "parser": "daxueshengjingsai",
                "raw_api": item.get("raw_api"),
            })
    return result


PARSERS = {
    "generic": crawl_generic,
    "jingsaitongzhi": crawl_jingsaitongzhi,
    "w52jingsai": crawl_w52jingsai,
    "x172xiaoyuan": crawl_172xiaoyuan,
    "daxueshengjingsai": crawl_daxueshengjingsai,
}


def crawl_source(source: dict, config: dict, known_urls: set[str], emit) -> SourceCrawlResult:
    parser_name = source.get("parser", "generic")
    parser = PARSERS.get(parser_name)
    if parser is None:
        raise ParserError(f"未知解析器：{parser_name}")
    return parser(source, config, known_urls, emit)
