"""生成推荐结果评估报告：对比缓存 AI 结果与本地规则结果。"""
from __future__ import annotations

import json
from pathlib import Path

from campuscomp import create_app
from campuscomp.db import get_db
from campuscomp.services.ai_recommender import (
    _fallback,
    profile_payload,
    recommendation_pool,
)
from campuscomp.services.catalog import all_competitions
from campuscomp.services.feedback import hidden_competition_ids
from campuscomp.services.recommendation_eval import evaluate_recommendation_result
from campuscomp.utils import format_short_datetime, now_local, parse_datetime_value


def evaluate_all_caches(app) -> list[dict]:
    """读取所有用户的推荐缓存和反馈并计算指标（只读，不调用模型）。"""
    with app.app_context():
        db = get_db()
        caches = db.execute(
            "SELECT rc.*, u.username, u.display_name "
            "FROM recommendation_cache rc JOIN \"user\" u ON u.id = rc.user_id "
            "ORDER BY rc.user_id"
        ).fetchall()
        competitions = all_competitions(db)
        reports = []
        for cache in caches:
            user = db.execute(
                'SELECT * FROM "user" WHERE id = ?', (cache["user_id"],)
            ).fetchone()
            result = json.loads(cache["result_json"])
            profile = profile_payload(dict(user))
            feedback_rows = db.execute(
                "SELECT competition_id, feedback FROM recommendation_feedback "
                "WHERE user_id = ? AND feedback IS NOT NULL",
                (cache["user_id"],),
            ).fetchall()
            feedback_by_competition = {
                row["competition_id"]: row["feedback"]
                for row in feedback_rows
            }
            hidden_ids = hidden_competition_ids(db, cache["user_id"])
            pool, meta = recommendation_pool(
                competitions,
                profile,
                config=app.config,
                hidden_ids=hidden_ids,
            )
            fallback = _fallback(profile, pool)
            fallback_ids = [
                item["competition_id"] for item in fallback["recommendations"]
            ]
            metrics = evaluate_recommendation_result(
                result,
                competitions,
                fallback_ids=fallback_ids,
                pool_meta=meta,
                feedback_by_competition=feedback_by_competition,
            )
            created_at = parse_datetime_value(cache["created_at"])
            age_hours = (
                round((now_local() - created_at).total_seconds() / 3600, 1)
                if created_at else None
            )
            reports.append({
                "user_id": cache["user_id"],
                "username": cache["username"],
                "display_name": cache["display_name"] or cache["username"],
                "provider": cache["provider"],
                "model": cache["model"],
                "created_at": cache["created_at"],
                "age_hours": age_hours,
                "metrics": metrics,
                "pool_meta": meta,
            })
        return reports


def render_report(reports: list[dict]) -> str:
    lines = [
        "# AI 推荐评估报告",
        "",
        f"> 生成时间：{now_local().strftime('%Y-%m-%d %H:%M')}（本地时间）  ",
        "> 指标来自当前 `recommendation_cache` 和 `recommendation_feedback`，"
        "只读计算，不调用模型；本地规则对照使用当前画像和推荐池。",
        "",
        "## 指标说明",
        "",
        "- **来源多样性**：推荐结果覆盖的不同来源站数量；",
        "- **本地规则重合度**：AI 推荐与本地规则 Top 5 的赛事重合比例；",
        "- **池覆盖率**：推荐条目占当前可推荐池的比例；",
        "- **有效/无效/重复**：校验 AI 返回的赛事 id 是否在库内、是否重复；",
        "- **已截止/演示**：推荐中已过报名截止或教学演示数据的数量；",
        "- **反馈覆盖/分布**：有效推荐中被标记为 like、dislike、applied、hidden 的比例与数量。",
        "",
    ]
    if not reports:
        lines.extend([
            "当前没有推荐缓存。请先登录学生账号并点击“生成我的推荐”，再运行本脚本。",
            "",
        ])
        return "\n".join(lines)

    lines.extend([
        "## 总览",
        "",
        "| 用户 | 提供方 | 模型 | 生成时间 | 推荐数 | 有效 | 来源数 | 本地重合 | 平均分 | 反馈覆盖 | 反馈分布 |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ])
    for report in reports:
        m = report["metrics"]
        coverage = (
            "—"
            if m["feedback_coverage"] is None
            else str(int(m["feedback_coverage"] * 100)) + "%"
        )
        lines.append(
            f"| {report['display_name']} (`{report['username']}`) | "
            f"{report['provider']} | {report['model'] or '—'} | "
            f"{format_short_datetime(report['created_at'])} | "
            f"{m['recommendation_count']} | {m['valid_count']} | "
            f"{m['source_count']} | "
            f"{'—' if m['fallback_overlap_ratio'] is None else str(int(m['fallback_overlap_ratio'] * 100)) + '%'} | "
            f"{m['average_score'] if m['average_score'] is not None else '—'} | "
            f"{coverage} | {json.dumps(m['feedback_distribution'], ensure_ascii=False)} |"
        )
    lines.extend(["", "## 明细", ""])
    for report in reports:
        m = report["metrics"]
        coverage = (
            "—"
            if m["feedback_coverage"] is None
            else str(int(m["feedback_coverage"] * 100)) + "%"
        )
        lines.extend([
            f"### {report['display_name']}（`{report['username']}`）",
            "",
            f"- 缓存生成：{format_short_datetime(report['created_at'])}"
            f"（约 {report['age_hours']} 小时前）",
            f"- 推荐池：{report['pool_meta'].get('candidate_count')} 条 / "
            f"全部 {report['pool_meta'].get('all_count')} 条；"
            f"模式 `{report['pool_meta'].get('mode')}`；"
            f"已截止 {report['pool_meta'].get('expired_count')} 条",
            f"- 来源分布：{json.dumps(m['source_distribution'], ensure_ascii=False)}",
            f"- 分类分布：{json.dumps(m['category_distribution'], ensure_ascii=False)}",
            f"- 分数区间：{m['min_score']} – {m['max_score']}，平均 {m['average_score']}",
            f"- 本地规则 Top 5 重合：{m['fallback_overlap_count']} 条"
            f"（{m['fallback_overlap_ids']}）",
            f"- 互动反馈：有效推荐中 {m['feedback_count']} 条已标记，覆盖 {coverage}；"
            f"分布 {json.dumps(m['feedback_distribution'], ensure_ascii=False)}",
            f"- 校验：无效 {m['invalid_count']} 条，重复 {m['duplicate_ids'] or '无'}，"
            f"已截止 {m['expired_count']} 条，演示数据 {m['demo_count']} 条",
            "",
        ])
    lines.extend([
        "## 使用方式",
        "",
        "```powershell",
        "python evaluate_recommendations.py",
        "```",
        "",
        "报告会写入 `docs/RECOMMENDATION_EVAL.md`。修改画像、反馈、重新生成推荐或刷新赛事库后重新运行即可。",
        "",
    ])
    return "\n".join(lines)


def main() -> None:
    app = create_app()
    reports = evaluate_all_caches(app)
    report = render_report(reports)
    output = Path(__file__).resolve().parent / "docs" / "RECOMMENDATION_EVAL.md"
    output.write_text(report, encoding="utf-8")
    print(report)
    print(f"\n已写入：{output}")


if __name__ == "__main__":
    main()