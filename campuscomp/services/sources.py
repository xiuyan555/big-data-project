"""读取并校验 sources.json 来源配置。"""
from __future__ import annotations

import json
import math
from pathlib import Path
from urllib.parse import unquote, urlsplit

from ..db import resolve_config_path


class SourceConfigError(ValueError):
    """来源配置缺失、格式错误或引用了未知解析器。"""


def source_config_path(config) -> Path:
    return resolve_config_path(config["SOURCES_PATH"], config["BASE_DIR"])


def _source_label(index: int, source: dict) -> str:
    source_id = source.get("id") if isinstance(source, dict) else None
    return f"sources[{index}]" + (f"（id={source_id}）" if source_id else "")


def _require_text(source: dict, field: str, label: str) -> str:
    value = source.get(field)
    if not isinstance(value, str) or not value.strip():
        raise SourceConfigError(f"{label}.{field} 缺少必填字符串")
    return value.strip()


def _require_bool(source: dict, field: str, label: str) -> bool:
    value = source.get(field)
    if not isinstance(value, bool):
        raise SourceConfigError(f"{label}.{field} 必须是 true 或 false")
    return value


def _require_positive_int(source: dict, field: str, label: str) -> int:
    value = source.get(field)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise SourceConfigError(f"{label}.{field} 必须是正整数")
    return value


def _require_nonnegative_int(source: dict, field: str, label: str) -> int:
    value = source.get(field)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise SourceConfigError(f"{label}.{field} 必须是大于等于 0 的整数")
    return value


def _require_number(source: dict, field: str, label: str, *, minimum: float = 0) -> float:
    value = source.get(field)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SourceConfigError(f"{label}.{field} 必须是大于等于 {minimum} 的数字")
    try:
        number = float(value)
    except (OverflowError, ValueError) as exc:
        raise SourceConfigError(f"{label}.{field} 必须是大于等于 {minimum} 的数字") from exc
    if not math.isfinite(number) or number < minimum:
        raise SourceConfigError(f"{label}.{field} 必须是大于等于 {minimum} 的有限数字")
    return number


def _validate_url(value, label: str, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SourceConfigError(f"{label}.{field} 缺少 URL")
    raw = value.strip()
    try:
        parts = urlsplit(raw)
        host = parts.hostname
        port = parts.port
    except ValueError as exc:
        raise SourceConfigError(f"{label}.{field} 不是合法 URL: {value}") from exc
    if parts.scheme not in {"http", "https"} or not host:
        raise SourceConfigError(f"{label}.{field} 必须是 http/https URL: {value}")
    if parts.username or parts.password:
        raise SourceConfigError(f"{label}.{field} 不能包含账号或密码")
    if any(char.isspace() for char in host):
        raise SourceConfigError(f"{label}.{field} 域名格式不合法: {value}")
    if port is not None and not 1 <= port <= 65535:
        raise SourceConfigError(f"{label}.{field} 端口不在有效范围: {value}")
    return raw


def _is_valid_allowed_path(value: str) -> bool:
    raw = value.strip()
    decoded = unquote(raw)
    if not raw.startswith("/") or "\\" in raw or "\x00" in decoded:
        return False
    return all(segment not in {".", ".."} for segment in decoded.split("/"))


def _validate_source(source, index: int, base_dir: Path) -> None:
    if not isinstance(source, dict):
        raise SourceConfigError(f"sources[{index}] 必须是对象")
    label = _source_label(index, source)
    source_id = _require_text(source, "id", label)
    source["id"] = source_id
    source["name"] = _require_text(source, "name", label)
    kind = _require_text(source, "kind", label)
    source["kind"] = kind
    if kind not in {"http", "fixture"}:
        raise SourceConfigError(f"{label}.kind 只能是 http 或 fixture，当前为 {kind}")
    source["parser"] = _require_text(source, "parser", label)
    if not isinstance(source.get("enabled", True), bool):
        raise SourceConfigError(f"{label}.enabled 必须是 true 或 false")
    _require_positive_int(source, "max_items", label)
    _require_number(source, "request_interval_seconds", label)
    _require_bool(source, "respect_robots", label)
    if "timeout_seconds" in source and _require_number(source, "timeout_seconds", label) <= 0:
        raise SourceConfigError(f"{label}.timeout_seconds 必须是大于 0 的有限数字")
    if "max_bytes" in source:
        _require_positive_int(source, "max_bytes", label)
    for field in ("max_redirects", "max_429_retries"):
        if field in source:
            _require_nonnegative_int(source, field, label)
    if "max_retry_after_seconds" in source:
        _require_number(source, "max_retry_after_seconds", label)
    for field in ("use_playwright", "block_private_hosts", "enforce_domain_scope"):
        if field in source and not isinstance(source[field], bool):
            raise SourceConfigError(f"{label}.{field} 必须是 true 或 false")
    for field in ("allowed_hosts", "allowed_paths"):
        if field in source:
            value = source[field]
            if not isinstance(value, list) or any(
                not isinstance(item, str) or not item.strip() for item in value
            ):
                raise SourceConfigError(f"{label}.{field} 必须是字符串数组")
            if field == "allowed_paths" and any(
                not _is_valid_allowed_path(item) for item in value
            ):
                raise SourceConfigError(
                    f"{label}.allowed_paths 的每一项必须是以 / 开头且不含点段的站内路径"
                )
    for field in ("user_agent", "robots_user_agent"):
        if field in source and (not isinstance(source[field], str) or not source[field].strip()):
            raise SourceConfigError(f"{label}.{field} 必须是非空字符串")
    if "requires_permission" in source and not isinstance(source["requires_permission"], bool):
        raise SourceConfigError(f"{label}.requires_permission 必须是 true 或 false")
    if "include_title_keywords" in source and (
        not isinstance(source["include_title_keywords"], list)
        or any(not isinstance(item, str) for item in source["include_title_keywords"])
    ):
        raise SourceConfigError(f"{label}.include_title_keywords 必须是字符串数组")
    if "exclude_title_keywords" in source and (
        not isinstance(source["exclude_title_keywords"], list)
        or any(not isinstance(item, str) for item in source["exclude_title_keywords"])
    ):
        raise SourceConfigError(f"{label}.exclude_title_keywords 必须是字符串数组")
    if "notes" in source and not isinstance(source["notes"], str):
        raise SourceConfigError(f"{label}.notes 必须是字符串")

    if kind == "http":
        _validate_url(source.get("base_url"), label, "base_url")
        if source.get("list_urls") is not None:
            if not isinstance(source["list_urls"], list) or not source["list_urls"]:
                raise SourceConfigError(f"{label}.list_urls 必须是非空数组")
            for list_index, url in enumerate(source["list_urls"]):
                _validate_url(url, label, f"list_urls[{list_index}]")
        else:
            _validate_url(source.get("list_url"), label, "list_url")
        if source.get("api_url"):
            _validate_url(source["api_url"], label, "api_url")
    else:
        fixture = _require_text(source, "fixture", label)
        fixture_path = (base_dir / fixture).resolve() if not Path(fixture).is_absolute() else Path(fixture)
        if not fixture_path.is_file():
            raise SourceConfigError(f"{label}.fixture 指向的本地文件不存在: {fixture_path}")
        if not source_id:
            raise SourceConfigError(f"{label}.id 不能为空")


def load_source_config(config) -> dict:
    path = source_config_path(config)
    if not path.exists():
        raise SourceConfigError(f"未找到来源配置文件：{path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SourceConfigError(
            f"来源配置不是合法 JSON：{path} 第 {exc.lineno} 行第 {exc.colno} 列：{exc.msg}"
        ) from exc
    if isinstance(data, list):
        data = {"sources": data}
    if not isinstance(data, dict) or not isinstance(data.get("sources"), list):
        raise SourceConfigError(f"来源配置必须包含 sources 数组：{path}")

    defaults = {
        key: data[key]
        for key in (
            "user_agent", "request_interval_seconds", "respect_robots",
            "timeout_seconds", "max_bytes", "max_redirects",
            "max_429_retries", "max_retry_after_seconds",
        )
        if key in data
    }
    base_dir = Path(config.get("BASE_DIR", ".")).resolve()
    seen_ids: set[str] = set()
    for index, source in enumerate(data["sources"]):
        if isinstance(source, dict):
            for key, value in defaults.items():
                source.setdefault(key, value)
        _validate_source(source, index, base_dir)
        source_id = str(source["id"])
        if source_id in seen_ids:
            raise SourceConfigError(f"来源配置 {path} 中 id 重复：{source_id}")
        seen_ids.add(source_id)
        # 延迟导入，避免与解析器模块之间形成导入环。
        from .parsers import PARSERS
        if source["parser"] not in PARSERS:
            raise SourceConfigError(
                f"来源配置 {path} {_source_label(index, source)}.parser 不存在：{source['parser']}"
            )
    return data


def enabled_sources(config) -> list[dict]:
    return [
        source for source in load_source_config(config)["sources"]
        if source.get("enabled", True)
    ]
