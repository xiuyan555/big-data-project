"""管理员后台：手动启动爬虫、查看日志和原始抓取数据。"""
from __future__ import annotations

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)

from ..db import get_db
from ..decorators import admin_required
from ..services.catalog import all_competitions
from ..services.crawler import CrawlBusy, start_crawl
from ..services.data_quality import competition_quality_summary
from ..services.outbox import (
    email_provider_info,
    outbox_summary,
    process_outbox,
)
from ..services.scheduler import auto_crawl_status
from ..services.snapshots import SNAPSHOT_FIELD_LABELS
from ..services.sources import SourceConfigError, load_source_config


bp = Blueprint("admin", __name__)


@bp.route("/admin")
@admin_required
def dashboard():
    db = get_db()
    try:
        source_config = load_source_config(current_app.config)
        sources = source_config["sources"]
        compliance_note = source_config.get("compliance_note", "")
        config_error = ""
    except SourceConfigError as exc:
        sources = []
        compliance_note = ""
        config_error = str(exc)
    runs = [
        dict(row) for row in db.execute(
            "SELECT * FROM crawl_run ORDER BY id DESC LIMIT 8"
        ).fetchall()
    ]
    latest_run = runs[0] if runs else None
    latest_auto_run = db.execute(
        "SELECT * FROM crawl_run WHERE trigger = 'auto' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    auto_info = auto_crawl_status(current_app._get_current_object())
    quality = competition_quality_summary(all_competitions(db))
    latest_logs = []
    if latest_run:
        latest_logs = [
            dict(row) for row in db.execute(
                "SELECT * FROM crawl_log WHERE run_id = ? ORDER BY id",
                (latest_run["id"],),
            ).fetchall()
        ]
    raw_items = [
        dict(row) for row in db.execute(
            "SELECT ci.*, cr.started_at AS run_started_at "
            "FROM crawl_item ci JOIN crawl_run cr ON cr.id = ci.run_id "
            "ORDER BY ci.id DESC LIMIT 12"
        ).fetchall()
    ]
    mail_summary = outbox_summary(db)
    mail_provider = email_provider_info(current_app.config)
    snapshots = [
        dict(row) for row in db.execute(
            "SELECT s.*, c.title AS competition_title, "
            "r.trigger AS run_trigger "
            "FROM competition_snapshot s "
            "LEFT JOIN competition c ON c.id = s.competition_id "
            "LEFT JOIN crawl_run r ON r.id = s.run_id "
            "ORDER BY s.id DESC LIMIT 12"
        ).fetchall()
    ]
    return render_template(
        "admin/dashboard.html",
        sources=sources,
        enabled_source_count=sum(1 for source in sources if source.get("enabled", True)),
        compliance_note=compliance_note,
        config_error=config_error,
        runs=runs,
        latest_run=latest_run,
        latest_auto_run=dict(latest_auto_run) if latest_auto_run else None,
        auto_info=auto_info,
        quality=quality,
        latest_logs=latest_logs,
        raw_items=raw_items,
        outbox=mail_summary,
        email_provider=mail_provider,
        snapshots=snapshots,
        snapshot_field_labels=SNAPSHOT_FIELD_LABELS,
    )


@bp.route("/admin/competitions/<int:competition_id>/history")
@admin_required
def competition_history(competition_id: int):
    db = get_db()
    competition = db.execute(
        "SELECT id, title, source_name FROM competition WHERE id = ?",
        (competition_id,),
    ).fetchone()
    if competition is None:
        abort(404)
    snapshots = [
        dict(row) for row in db.execute(
            "SELECT s.*, r.trigger AS run_trigger "
            "FROM competition_snapshot s "
            "LEFT JOIN crawl_run r ON r.id = s.run_id "
            "WHERE s.competition_id = ? "
            "ORDER BY s.id DESC LIMIT 100",
            (competition_id,),
        ).fetchall()
    ]
    return render_template(
        "admin/snapshots.html",
        competition=dict(competition),
        snapshots=snapshots,
        snapshot_field_labels=SNAPSHOT_FIELD_LABELS,
    )


@bp.route("/admin/crawl/start", methods=["POST"])
@admin_required
def start_crawl_api():
    payload = request.get_json(silent=True) or {}
    source_ids = payload.get("source_ids") or []
    if not isinstance(source_ids, list) or not all(isinstance(item, str) for item in source_ids):
        return jsonify({"error": "source_ids 必须是字符串数组"}), 400
    limiter = current_app.extensions.get("rate_limiter")
    if current_app.config.get("RATE_LIMIT_ENABLED", True) and limiter is not None:
        limit = int(current_app.config.get("CRAWL_MAX_ATTEMPTS", 5))
        window = int(current_app.config.get("CRAWL_WINDOW_SECONDS", 600))
        if not limiter.allow(f"crawl:{g.user['id']}", limit, window):
            current_app.logger.warning("爬虫启动触发限流：admin_id=%s", g.user["id"])
            return jsonify({"error": "爬虫启动过于频繁，请稍后再试"}), 429
    try:
        run_id = start_crawl(current_app._get_current_object(), source_ids)
    except CrawlBusy as exc:
        return jsonify({"error": str(exc)}), 409
    except (SourceConfigError, ValueError) as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception:
        current_app.logger.exception("启动爬虫失败")
        return jsonify({"error": "启动爬虫失败，请查看服务端日志"}), 500
    return jsonify({"run_id": run_id, "message": "爬虫任务已启动"}), 202


@bp.route("/admin/crawl/status/<int:run_id>")
@admin_required
def crawl_status_api(run_id: int):
    db = get_db()
    run = db.execute("SELECT * FROM crawl_run WHERE id = ?", (run_id,)).fetchone()
    if run is None:
        return jsonify({"error": "抓取批次不存在"}), 404
    logs = [
        dict(row) for row in db.execute(
            "SELECT id, level, message, created_at FROM crawl_log "
            "WHERE run_id = ? ORDER BY id",
            (run_id,),
        ).fetchall()
    ]
    return jsonify({
        "id": run["id"],
        "status": run["status"],
        "source_count": run["source_count"],
        "new_count": run["new_count"],
        "updated_count": run["updated_count"],
        "duplicate_count": run["duplicate_count"],
        "error_count": run["error_count"],
        "trigger": run["trigger"],
        "started_at": run["started_at"],
        "finished_at": run["finished_at"],
        "message": run["message"],
        "logs": logs,
    })


@bp.route("/admin/outbox/process", methods=["POST"])
@admin_required
def process_outbox_route():
    """管理员手动触发一次 Outbox 投递；失败会写入 outbox.last_error，可再次重试。"""
    db = get_db()
    try:
        result = process_outbox(db, current_app.config)
    except Exception as exc:
        current_app.logger.exception("处理邮件 Outbox 失败")
        flash(f"邮件 Outbox 处理失败：{exc}", "error")
        return redirect(url_for("admin.dashboard"))
    db.commit()
    if result.get("skipped_reason"):
        flash(f"邮件通道未启用：{result['skipped_reason']}", "warning")
    elif result["processed"]:
        flash(
            f"邮件 Outbox 处理完成：成功 {result['sent']} 封，"
            f"待重试 {result['retried']} 封，失败 {result['failed']} 封。",
            "success" if not result["failed"] else "warning",
        )
    else:
        flash("当前没有到期的待发邮件。", "info")
    return redirect(url_for("admin.dashboard"))
