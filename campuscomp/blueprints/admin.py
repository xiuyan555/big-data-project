"""管理员后台：手动启动爬虫、查看日志和原始抓取数据。"""
from __future__ import annotations

import json

from flask import (
    Blueprint,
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
from ..services.scheduler import auto_crawl_status
from ..services.sources import SourceConfigError, load_source_config
from ..services.source_admission import source_readiness_report
from ..services.review_workflow import (
    ReviewError,
    ReviewNotFoundError,
    ReviewStateError,
    approve_review,
    correct_review,
    get_review_detail,
    list_reviews,
    reject_review,
)
from ..utils import clean_text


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
    try:
        source_readiness = source_readiness_report(current_app.config)
    except SourceConfigError:
        source_readiness = {"total": 0, "counts": {}, "blockers": [], "items": []}
    return render_template(
        "admin/dashboard.html",
        sources=sources,
        source_readiness=source_readiness,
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
    )


@bp.route("/admin/reviews")
@admin_required
def reviews():
    db = get_db()
    status = clean_text(request.args.get("status")) or "pending"
    if status not in {"pending", "approved", "rejected", "superseded", "all"}:
        status = "pending"
    items = list_reviews(db, status=None if status == "all" else status)
    selected_id = request.args.get("review_id", type=int)
    if selected_id is None and items:
        selected_id = int(items[0]["id"])
    detail = get_review_detail(db, selected_id) if selected_id else None
    return render_template(
        "admin/reviews.html",
        items=items,
        selected_id=selected_id,
        detail=detail,
        status=status,
    )


@bp.route("/admin/reviews/<int:review_id>/approve", methods=["POST"])
@admin_required
def approve_review_route(review_id: int):
    reason = clean_text(request.form.get("reason"))
    if len(reason) < 3:
        flash("请填写至少 3 个字符的审核原因。", "error")
        return redirect(url_for("admin.reviews", review_id=review_id))
    db = get_db()
    try:
        approve_review(
            db,
            review_id,
            reviewer_id=g.user["id"],
            reviewer_name=g.user.get("display_name") or g.user["username"],
            reason=reason,
        )
        db.commit()
        flash("已批准并发布。", "success")
    except (ReviewNotFoundError, ReviewStateError, ReviewError, ValueError) as exc:
        db.rollback()
        flash(str(exc), "error")
    return redirect(url_for("admin.reviews", status="approved"))


@bp.route("/admin/reviews/<int:review_id>/reject", methods=["POST"])
@admin_required
def reject_review_route(review_id: int):
    reason = clean_text(request.form.get("reason"))
    if len(reason) < 3:
        flash("请填写至少 3 个字符的驳回原因。", "error")
        return redirect(url_for("admin.reviews", review_id=review_id))
    db = get_db()
    try:
        reject_review(
            db,
            review_id,
            reviewer_id=g.user["id"],
            reviewer_name=g.user.get("display_name") or g.user["username"],
            reason=reason,
        )
        db.commit()
        flash("已驳回，公开赛事保持不变。", "success")
    except (ReviewNotFoundError, ReviewStateError, ReviewError, ValueError) as exc:
        db.rollback()
        flash(str(exc), "error")
    return redirect(url_for("admin.reviews", status="rejected"))


@bp.route("/admin/reviews/<int:review_id>/correct", methods=["POST"])
@admin_required
def correct_review_route(review_id: int):
    reason = clean_text(request.form.get("reason"))
    if len(reason) < 3:
        flash("请填写至少 3 个字符的修正说明。", "error")
        return redirect(url_for("admin.reviews", review_id=review_id))
    raw_payload = request.form.get("payload_json", "")
    try:
        corrected = json.loads(raw_payload)
        if not isinstance(corrected, dict):
            raise ValueError("修正内容必须是 JSON 对象")
    except (json.JSONDecodeError, ValueError) as exc:
        flash(f"修正 JSON 无法解析：{exc}", "error")
        return redirect(url_for("admin.reviews", review_id=review_id))
    db = get_db()
    try:
        result = correct_review(
            db,
            review_id,
            reviewer_id=g.user["id"],
            reviewer_name=g.user.get("display_name") or g.user["username"],
            reason=reason,
            corrected_payload=corrected,
        )
        db.commit()
        flash(f"已生成新的待审记录 #{result['review_id']}。", "success")
        return redirect(url_for("admin.reviews", review_id=result["review_id"]))
    except (ReviewNotFoundError, ReviewStateError, ReviewError, ValueError) as exc:
        db.rollback()
        flash(str(exc), "error")
        return redirect(url_for("admin.reviews", review_id=review_id))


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
