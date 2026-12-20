"""爬虫调度：多来源抓取、字段更新、后台日志和通知。

课堂讲解顺序：
1. sources.py 读取可配置来源；
2. parsers.py 把列表页/详情页解析为候选字段；
3. cleaning.py 清洗、规范化日期、推断分类标签；
4. 本模块按 detail_url 去重，新增不存在的赛事，并更新已有赛事的字段；
5. 日志逐行写入 crawl_log，同时打印到控制台，管理员页面可实时查看。
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import datetime

from ..db import connect_db, database_path
from ..utils import now_iso
from .cleaning import CleaningError, clean_competition_item, title_dedupe_key
from .data_quality import backfill_from_detail_content
from .deadlines import sync_all_deadlines, sync_competition_deadlines
from .fetcher import FetchError, RateLimitedError, SourceAccessError
from .notifications import (
    notify_deadline_changes,
    notify_new_competitions,
    sync_deadline_reminders,
)
from .snapshots import evidence_excerpt, record_competition_snapshots
from .parsers import ParserError, crawl_source
from .sources import SourceConfigError, load_source_config


class CrawlBusy(RuntimeError):
    pass


_crawl_lock = threading.Lock()

_UPDATE_FIELD_LABELS = {
    "title": "标题",
    "organizer": "主办方",
    "category": "分类",
    "tags": "标签",
    "summary": "简介",
    "registration_start": "报名开始",
    "registration_deadline": "报名截止",
    "registration_url": "报名入口",
    "event_start": "比赛开始",
    "event_end": "比赛结束",
    "official_url": "官方链接",
    "detail_content": "详情正文",
    "eligibility_json": "资格条件",
    "source_name": "来源",
    "source_url": "来源页面",
    "published_at": "发布时间",
}


def _insert_log(connection: sqlite3.Connection, run_id: int, level: str, message: str) -> None:
    connection.execute(
        "INSERT INTO crawl_log (run_id, level, message, created_at) VALUES (?, ?, ?, ?)",
        (run_id, level, message[:2000], now_iso()),
    )
    stamp = datetime.now().strftime("%H:%M:%S")
    print(f"[crawl {run_id} {stamp}] [{level}] {message}", flush=True)


def _update_run(
    connection: sqlite3.Connection,
    run_id: int,
    *,
    status: str,
    message: str | None = None,
    new_count: int | None = None,
    updated_count: int | None = None,
    duplicate_count: int | None = None,
    error_count: int | None = None,
) -> None:
    fields = ["status = ?"]
    params: list = [status]
    if message is not None:
        fields.append("message = ?")
        params.append(message[:1000])
    if new_count is not None:
        fields.append("new_count = ?")
        params.append(new_count)
    if updated_count is not None:
        fields.append("updated_count = ?")
        params.append(updated_count)
    if duplicate_count is not None:
        fields.append("duplicate_count = ?")
        params.append(duplicate_count)
    if error_count is not None:
        fields.append("error_count = ?")
        params.append(error_count)
    if status != "running":
        fields.append("finished_at = ?")
        params.append(now_iso())
    params.append(run_id)
    connection.execute(
        f"UPDATE crawl_run SET {', '.join(fields)} WHERE id = ?",
        params,
    )


def _merge_existing_fields(existing: dict, cleaned: dict) -> dict:
    """合并已有赛事的字段更新，避免空值覆盖此前补齐的正文和报名入口。"""
    def keep_or_new(key: str):
        new_value = cleaned.get(key)
        if new_value not in (None, "", "[]", "{}"):
            return new_value
        return existing.get(key)

    merged = {
        "title": cleaned.get("title") or existing.get("title"),
        "organizer": existing.get("organizer"),
        "category": existing.get("category"),
        "tags": existing.get("tags"),
        "summary": keep_or_new("summary"),
        "registration_start": keep_or_new("registration_start"),
        "registration_deadline": keep_or_new("registration_deadline"),
        "registration_url": keep_or_new("registration_url"),
        "event_start": keep_or_new("event_start"),
        "event_end": keep_or_new("event_end"),
        "official_url": keep_or_new("official_url"),
        "detail_content": keep_or_new("detail_content"),
        "eligibility_json": keep_or_new("eligibility_json"),
        "source_name": keep_or_new("source_name"),
        "source_url": keep_or_new("source_url"),
        "published_at": keep_or_new("published_at"),
    }
    tags = cleaned.get("tags_json")
    if tags not in (None, "", "[]"):
        merged["tags"] = tags
    organizer = cleaned.get("organizer")
    if organizer and organizer != "来源页面未注明":
        merged["organizer"] = organizer
    category = cleaned.get("category")
    if category and (category != "其他" or merged["category"] in (None, "", "其他")):
        merged["category"] = category
    return {
        key: value
        for key, value in merged.items()
        if value != existing.get(key)
    }


def _thread_job(app, run_id: int, source_ids: list[str], trigger: str = "manual") -> None:
    connection = None
    try:
        connection = connect_db(database_path(app.config), autocommit=True)
        _update_run(connection, run_id, status="running")
        config = app.config
        source_config = load_source_config(config)
        selected = [
            source for source in source_config["sources"]
            if source.get("id") in source_ids
            and source.get("enabled", True)
            and not source.get("requires_permission")
        ]
        existing_by_url = {
            row["detail_url"]: dict(row)
            for row in connection.execute("SELECT * FROM competition").fetchall()
        }
        known_urls = set(existing_by_url)
        known_titles = {
            title_dedupe_key(row["title"])
            for row in connection.execute(
                "SELECT title FROM competition WHERE is_demo = 0"
            ).fetchall()
        }
        known_titles.discard("")
        total_new = 0
        total_updated = 0
        total_duplicate = 0
        total_errors = 0
        new_ids: list[int] = []
        source_failures = 0

        def emit(level: str, message: str) -> None:
            _insert_log(connection, run_id, level, message)

        trigger_label = "定时自动" if trigger == "auto" else "管理员手动"
        emit("info", f"{trigger_label}启动爬虫，本次共 {len(selected)} 个来源")
        backfilled = backfill_from_detail_content(connection, run_id=run_id)
        total_updated += backfilled["rows"]
        if backfilled["rows"]:
            emit(
                "info",
                f"从已存详情正文补全缺失字段：{backfilled['rows']} 条"
                f"（截止 {backfilled['deadline']}、报名开始 {backfilled['start']}、"
                f"主办方 {backfilled['organizer']}）",
            )
        if backfilled["rows"]:
            # 补全后重新读取，避免随后按旧值把同一字段再计一次更新。
            existing_by_url = {
                row["detail_url"]: dict(row)
                for row in connection.execute("SELECT * FROM competition").fetchall()
            }
            known_urls = set(existing_by_url)
        source_attempts = max(1, int(config.get("CRAWL_SOURCE_RETRIES", 1)) + 1)
        source_retry_delay = max(0, int(config.get("CRAWL_RETRY_DELAY_SECONDS", 5)))
        for source in selected:
            source_name = source.get("name", source.get("id", "未命名来源"))
            emit("info", f"开始抓取来源：{source_name}")
            refresh_existing = bool(
                source.get("refresh_existing", config.get("CRAWL_REFRESH_EXISTING", True))
            )
            parser_known_urls = set() if refresh_existing else known_urls
            result = None
            for attempt in range(1, source_attempts + 1):
                try:
                    result = crawl_source(source, config, parser_known_urls, emit)
                    if attempt > 1:
                        emit("info", f"来源重试成功：{source_name}（第 {attempt} 次尝试）")
                    break
                except SourceConfigError as exc:
                    source_failures += 1
                    total_errors += 1
                    emit("error", f"来源配置错误：{source_name}：{exc}")
                    break
                except SourceAccessError as exc:
                    source_failures += 1
                    total_errors += 1
                    emit("error", f"来源访问受限，已暂停该来源：{source_name}：{exc}")
                    break
                except RateLimitedError as exc:
                    source_failures += 1
                    total_errors += 1
                    emit("error", f"来源限流，已暂停该来源：{source_name}：{exc}")
                    break
                except (FetchError, ParserError) as exc:
                    if attempt < source_attempts:
                        emit(
                            "info",
                            f"来源抓取失败，{source_retry_delay} 秒后重试：{source_name}（{exc}）",
                        )
                        if source_retry_delay:
                            time.sleep(source_retry_delay)
                        continue
                    source_failures += 1
                    total_errors += 1
                    emit("error", f"来源抓取失败：{source_name}：{exc}")
                except Exception as exc:  # 防御性兜底，保证一个来源异常不拖垮整批任务。
                    source_failures += 1
                    total_errors += 1
                    emit("error", f"来源解析异常：{source_name}：{exc}")
                    break
            if result is None:
                continue

            total_duplicate += result.duplicate_count
            total_errors += result.error_count
            if refresh_existing:
                emit(
                    "info",
                    f"来源完成：{source_name}，列表 {result.listed_count} 条，"
                    f"来源内重复 {result.duplicate_count} 条，过滤 {result.excluded_count} 条，"
                    f"错误 {result.error_count} 条，进入新增/更新检查 {len(result.items)} 条",
                )
            else:
                emit(
                    "info",
                    f"来源完成：{source_name}，列表 {result.listed_count} 条，"
                    f"重复 {result.duplicate_count} 条，过滤 {result.excluded_count} 条，"
                    f"错误 {result.error_count} 条，"
                    f"待入库 {len(result.items)} 条",
                )

            for item in result.items:
                title = item.get("title") or item.get("list_title") or "未命名赛事"
                raw_json = json.dumps(item, ensure_ascii=False, indent=2)
                try:
                    cleaned = clean_competition_item(item, source)
                except CleaningError as exc:
                    total_errors += 1
                    connection.execute(
                        "INSERT INTO crawl_item "
                        "(run_id, source_id, source_name, title, detail_url, raw_json, "
                        "status, error_message, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, 'failed', ?, ?)",
                        (
                            run_id, source.get("id", ""), source_name, title,
                            item.get("detail_url"), raw_json, str(exc), now_iso(),
                        ),
                    )
                    emit("error", f"清洗失败：{title}：{exc}")
                    continue

                existing = existing_by_url.get(cleaned["detail_url"])
                if existing is not None:
                    changed = _merge_existing_fields(existing, cleaned)
                    if changed:
                        changed_fields = list(changed)
                        old_values = {
                            field: existing.get(field) for field in changed_fields
                        }
                        new_values = {
                            field: changed[field] for field in changed_fields
                        }
                        changed["fetched_at"] = now_iso()
                        changed["updated_at"] = now_iso()
                        assignments = ", ".join(f"{column} = ?" for column in changed)
                        connection.execute(
                            f"UPDATE competition SET {assignments} WHERE id = ?",
                            [*changed.values(), existing["id"]],
                        )
                        existing.update(changed)
                        total_updated += 1
                        crawl_cursor = connection.execute(
                            "INSERT INTO crawl_item "
                            "(run_id, source_id, source_name, title, detail_url, raw_json, "
                            "status, created_at) "
                            "VALUES (?, ?, ?, ?, ?, ?, 'updated', ?)",
                            (
                                run_id, source.get("id", ""), source_name,
                                cleaned["title"], cleaned["detail_url"], raw_json, now_iso(),
                            ),
                        )
                        evidence_text = evidence_excerpt(
                            cleaned.get("detail_content")
                            or cleaned.get("summary")
                            or raw_json
                        )
                        evidence_source = (
                            "detail_content"
                            if cleaned.get("detail_content")
                            else "summary"
                            if cleaned.get("summary")
                            else "raw_json"
                        )
                        record_competition_snapshots(
                            connection,
                            competition_id=existing["id"],
                            run_id=run_id,
                            crawl_item_id=crawl_cursor.lastrowid,
                            old_values=old_values,
                            new_values=new_values,
                            source_url=(
                                cleaned.get("source_url")
                                or existing.get("source_url")
                                or ""
                            ),
                            evidence_excerpt=evidence_text,
                            evidence_source=evidence_source,
                        )
                        labels = "、".join(
                            _UPDATE_FIELD_LABELS.get(field, field)
                            for field in changed_fields
                        )
                        emit(
                            "success",
                            f"已更新：{cleaned['title']}（{len(changed_fields)} 项：{labels}）",
                        )
                        deadline_changes = sync_competition_deadlines(
                            connection, existing, record_changes=True
                        )
                        if deadline_changes:
                            changed_notifications = notify_deadline_changes(
                                connection,
                                competition_id=existing["id"],
                                changes=deadline_changes,
                            )
                            labels_text = "、".join(
                                f"{change['label']} {change.get('old_due_at') or change.get('old_start_at') or '?'}"
                                f" → {change.get('new_due_at') or change.get('new_start_at') or '?'}"
                                for change in deadline_changes
                            )
                            emit(
                                "info",
                                f"检测到时间调整：{cleaned['title']}（{labels_text}）"
                                + (f"，已通知 {changed_notifications} 位订阅者" if changed_notifications else ""),
                            )
                    else:
                        total_duplicate += 1
                        connection.execute(
                            "INSERT INTO crawl_item "
                            "(run_id, source_id, source_name, title, detail_url, raw_json, "
                            "status, error_message, created_at) "
                            "VALUES (?, ?, ?, ?, ?, ?, 'duplicate', ?, ?)",
                            (
                                run_id, source.get("id", ""), source_name,
                                cleaned["title"], cleaned["detail_url"], raw_json,
                                "已存在且字段无变化", now_iso(),
                            ),
                        )
                        emit("info", f"字段无变化，跳过：{cleaned['title']}")
                    new_title_key = title_dedupe_key(cleaned["title"])
                    if new_title_key:
                        known_titles.add(new_title_key)
                    continue

                title_key = title_dedupe_key(cleaned["title"])
                if title_key and title_key in known_titles:
                    total_duplicate += 1
                    connection.execute(
                        "INSERT INTO crawl_item "
                        "(run_id, source_id, source_name, title, detail_url, raw_json, "
                        "status, error_message, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, 'duplicate', ?, ?)",
                        (
                            run_id, source.get("id", ""), source_name,
                            cleaned["title"], cleaned["detail_url"], raw_json,
                            "跨来源标题指纹重复", now_iso(),
                        ),
                    )
                    emit("info", f"跨来源标题指纹重复，跳过：{cleaned['title']}")
                    continue
                is_demo = 1 if source.get("kind") == "fixture" or source.get("is_demo") else 0
                try:
                    cursor = connection.execute(
                        "INSERT INTO competition "
                        "(title, organizer, category, tags, summary, registration_start, "
                        "registration_deadline, registration_url, event_start, event_end, "
                        "detail_url, official_url, detail_content, eligibility_json, source_name, "
                        "source_url, published_at, fetched_at, is_demo, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            cleaned["title"], cleaned["organizer"], cleaned["category"],
                            cleaned["tags_json"], cleaned["summary"],
                            cleaned["registration_start"], cleaned["registration_deadline"],
                            cleaned["registration_url"], cleaned["event_start"], cleaned["event_end"],
                            cleaned["detail_url"], cleaned["official_url"],
                            cleaned["detail_content"],
                            cleaned.get("eligibility_json") or "{}",
                            cleaned["source_name"], cleaned["source_url"],
                            cleaned["published_at"], cleaned["fetched_at"],
                            is_demo, now_iso(), now_iso(),
                        ),
                    )
                except sqlite3.IntegrityError:
                    total_duplicate += 1
                    connection.execute(
                        "INSERT INTO crawl_item "
                        "(run_id, source_id, source_name, title, detail_url, raw_json, "
                        "status, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, 'duplicate', ?)",
                        (
                            run_id, source.get("id", ""), source_name,
                            cleaned["title"], cleaned["detail_url"], raw_json, now_iso(),
                        ),
                    )
                    emit("info", f"唯一键去重，跳过：{cleaned['title']}")
                    continue
                competition_id = cursor.lastrowid
                new_competition = dict(connection.execute(
                    "SELECT * FROM competition WHERE id = ?", (competition_id,)
                ).fetchone())
                sync_competition_deadlines(
                    connection, new_competition, record_changes=False
                )
                known_urls.add(cleaned["detail_url"])
                if title_key:
                    known_titles.add(title_key)
                new_ids.append(competition_id)
                total_new += 1
                connection.execute(
                    "INSERT INTO crawl_item "
                    "(run_id, source_id, source_name, title, detail_url, raw_json, "
                    "status, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, 'inserted', ?)",
                    (
                        run_id, source.get("id", ""), source_name,
                        cleaned["title"], cleaned["detail_url"], raw_json, now_iso(),
                    ),
                )
                emit(
                    "success",
                    f"入库成功：{cleaned['title']}（分类：{cleaned['category']}）",
                )

        post_backfill = backfill_from_detail_content(connection, run_id=run_id)
        if post_backfill["rows"]:
            total_updated += post_backfill["rows"]
            emit(
                "info",
                f"抓取后从详情正文补全缺失字段：{post_backfill['rows']} 条"
                f"（截止 {post_backfill['deadline']}、报名开始 {post_backfill['start']}、"
                f"主办方 {post_backfill['organizer']}）",
            )

        # 抓取/补全完成后统一刷新多截止项，避免正文回填导致日历与详情不一致。
        deadline_sync = sync_all_deadlines(connection, record_changes=False)
        if deadline_sync["changes"]:
            emit(
                "info",
                f"已更新 {len(deadline_sync['changes'])} 条赛事时间记录",
            )

        created_notifications = notify_new_competitions(
            connection, run_id=run_id, competition_ids=new_ids
        )
        if created_notifications:
            emit(
                "info",
                f"已生成 {created_notifications} 条新赛事站内通知（仅统计未截止的真实赛事）",
            )
        reminders = sync_deadline_reminders(connection)
        if reminders:
            emit("info", f"已生成 {reminders} 条截止提醒")

        if source_failures and not total_new and not total_updated and not total_duplicate:
            status = "failed"
            message = "所有来源均抓取失败，请查看日志"
        elif total_errors:
            status = "completed_with_errors"
            message = "抓取完成，但存在失败记录"
        else:
            status = "completed"
            message = "抓取完成"
        _update_run(
            connection,
            run_id,
            status=status,
            message=message,
            new_count=total_new,
            updated_count=total_updated,
            duplicate_count=total_duplicate,
            error_count=total_errors,
        )
        emit(
            "success" if status == "completed" else "info",
            f"爬虫结束：{message}，新增 {total_new} 条，更新 {total_updated} 条，"
            f"重复 {total_duplicate} 条，错误 {total_errors} 条",
        )
    except Exception as exc:
        if connection is not None:
            try:
                _insert_log(connection, run_id, "error", f"任务异常终止：{exc}")
                _update_run(connection, run_id, status="failed", message=f"任务异常：{exc}")
            except sqlite3.Error:
                pass
        print(f"[crawl {run_id}] [error] 后台任务异常：{exc}", flush=True)
    finally:
        if connection is not None:
            connection.close()
        _crawl_lock.release()


def start_crawl(app, source_ids: list[str], trigger: str = "manual") -> int:
    """创建一个运行批次并在后台线程启动抓取；API 请求立即返回 run_id。"""
    if not source_ids:
        raise ValueError("请至少选择一个来源")
    trigger = "auto" if trigger == "auto" else "manual"
    if not _crawl_lock.acquire(blocking=False):
        raise CrawlBusy("已有爬虫任务正在运行，请等待当前任务结束")
    connection = None
    try:
        source_config = load_source_config(app.config)
        requested = [
            source for source in source_config["sources"]
            if source.get("enabled", True) and source.get("id") in source_ids
        ]
        blocked = [
            source for source in requested
            if source.get("requires_permission")
        ]
        if blocked:
            names = "、".join(
                str(source.get("name") or source.get("id") or "未知来源")
                for source in blocked
            )
            raise ValueError(f"来源需要站点授权，不能启动抓取：{names}")
        enabled = [source for source in requested if not source.get("requires_permission")]
        if not enabled:
            raise ValueError("所选来源不存在或未启用")
        connection = connect_db(database_path(app.config), autocommit=True)
        run = connection.execute(
            "SELECT id FROM crawl_run WHERE status = 'running' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if run is not None:
            raise CrawlBusy("已有爬虫任务正在运行，请等待当前任务结束")
        started_at = now_iso()
        cursor = connection.execute(
            "INSERT INTO crawl_run (status, source_count, trigger, started_at) "
            "VALUES ('running', ?, ?, ?)",
            (len(enabled), trigger, started_at),
        )
        run_id = cursor.lastrowid
        _insert_log(
            connection,
            run_id,
            "info",
            "创建自动爬虫任务" if trigger == "auto" else "创建手动爬虫任务",
        )
        thread = threading.Thread(
            target=_thread_job,
            args=(app, run_id, [source["id"] for source in enabled], trigger),
            name=f"crawl-{run_id}",
            daemon=True,
        )
        thread.start()
        return run_id
    except Exception:
        _crawl_lock.release()
        raise
    finally:
        if connection is not None:
            connection.close()
