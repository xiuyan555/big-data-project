"""参赛资格抽取与硬约束判定。

原则：只有原文给出明确、可验证的条件时，才把赛事判为“不符合”；
信息缺失或表述模糊时返回 unknown，绝不用“没写=不限”误伤学生。
"""
from __future__ import annotations

import json
import re
import sqlite3

from ..utils import clean_text, now_iso
from .snapshots import evidence_excerpt, record_competition_snapshots


DEGREE_ORDER = ("专科", "本科", "硕士", "博士")
GRADE_ORDER = ("大一", "大二", "大三", "大四", "研究生")
KNOWN_MAJOR_KEYWORDS = (
    "计算机", "软件工程", "人工智能", "数据科学", "大数据", "数学", "统计",
    "电子信息", "通信", "自动化", "机械", "电气", "土木", "材料", "化学",
    "生物", "医学", "经济", "管理", "金融", "会计", "新闻传播", "广告",
    "视觉传达", "设计", "英语", "外语", "法学", "教育",
)
_CHINESE_NUMBERS = {
    "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}
_ELIGIBILITY_CUE = re.compile(
    r"参赛对象|大赛对象|参赛范围|报名对象|报名范围|参赛人员范围|参赛资格|报名条件|报名资格|参赛要求|面向|仅限|限[^。；\n]{0,12}"
    r"(?:本科|硕士|博士|专科|研究生|年级|专业)"
)


def _ordered(values, order) -> list[str]:
    clean = [value for value in values if value]
    result = [value for value in order if value in clean]
    for value in clean:
        if value not in result:
            result.append(value)
    return result


def _eligibility_clauses(text: str) -> list[str]:
    clauses: list[str] = []
    for chunk in re.split(r"[\n。；;]+", clean_text(text)):
        clause = clean_text(chunk)
        if clause and len(clause) <= 800 and _ELIGIBILITY_CUE.search(clause):
            clauses.append(clause)
    return clauses


def _extract_degree_levels(clauses: list[str]) -> list[str] | None:
    for clause in clauses:
        if re.search(
            r"(?:不限学历|学历不限|不限学位|学位不限|各类在校生|全体在校生|"
            r"全体(?:在校)?学生|在校生均可|在校大学生均可|高校在校生均可)",
            clause,
        ):
            return ["不限"]
    degrees: set[str] = set()
    for clause in clauses:
        if re.search(r"专科(?:生)?\s*(?:及以上|以上)", clause):
            degrees.update(DEGREE_ORDER)
        elif re.search(r"本科(?:生)?\s*(?:及以上|以上)", clause):
            degrees.update(("本科", "硕士", "博士"))
        elif re.search(r"硕士(?:研究生)?\s*(?:及以上|以上)", clause):
            degrees.update(("硕士", "博士"))
        else:
            if re.search(r"本[、和及与/]?专科|本专科", clause):
                degrees.update(("本科", "专科"))
            if re.search(r"本(?:科)?[、和及与/]?(?:硕|博)", clause):
                degrees.add("本科")
            if "本科" in clause or "学士" in clause:
                degrees.add("本科")
            if "硕士" in clause:
                degrees.add("硕士")
            if "博士" in clause:
                degrees.add("博士")
            # “硕士研究生/博士研究生”只对应单一学历；裸写“研究生”才按硕士+博士处理。
            if re.search(r"(?<!硕士)(?<!博士)研究生", clause):
                degrees.update(("硕士", "博士"))
            if "专科" in clause or "高职高专" in clause or "高职组" in clause:
                degrees.add("专科")
    return _ordered(degrees, DEGREE_ORDER) or None


def _extract_grades(clauses: list[str]) -> list[str] | None:
    for clause in clauses:
        if re.search(r"(?:不限年级|年级不限|各年级|全体(?:在校)?学生)", clause):
            return ["不限"]
    grades: set[str] = set()
    for clause in clauses:
        range_match = re.search(r"大([一二三四])\s*(?:及以上|以上)", clause)
        if range_match:
            raw = range_match.group(1)
            start_index = {"一": 0, "二": 1, "三": 2, "四": 3}[raw]
            grades.update(GRADE_ORDER[start_index:])
            continue
        for grade in ("大一", "大二", "大三", "大四"):
            if grade in clause:
                grades.add(grade)
    return _ordered(grades, GRADE_ORDER) or None


def _extract_majors(clauses: list[str]) -> tuple[list[str] | None, list[str] | None]:
    for clause in clauses:
        if re.search(
            r"(?:不限|不作限制|无限制)[^。；\n]{0,8}专业|专业[^。；\n]{0,8}(?:不限|无限制)",
            clause,
        ):
            return ["不限"], None
    include: set[str] = set()
    exclude: set[str] = set()
    for clause in clauses:
        if not re.search(r"专业", clause):
            continue
        if re.search(r"不限|鼓励|支持|欢迎|优先", clause):
            continue
        explicit = re.search(
            r"(?:仅限|限报|只限|只面向|仅面向)[^。；\n]{0,40}专业", clause
        )
        if not explicit:
            continue
        keywords = [word for word in KNOWN_MAJOR_KEYWORDS if word in clause]
        if not keywords:
            continue
        if re.search(r"(?:不接受|不包含|不包括|不含|排除)[^。；\n]{0,20}专业", clause):
            exclude.update(keywords)
        else:
            include.update(keywords)
    return (
        _ordered(include, KNOWN_MAJOR_KEYWORDS) or None,
        _ordered(exclude, KNOWN_MAJOR_KEYWORDS) or None,
    )


def _numeric(value: str) -> int:
    if value.isdigit():
        return int(value)
    return _CHINESE_NUMBERS.get(value, 0)


def _extract_team_size(clauses: list[str]) -> tuple[int | None, int | None]:
    team_min: int | None = None
    team_max: int | None = None
    for clause in clauses:
        if not re.search(r"每队|团队|队伍|每组|参赛队|组队", clause):
            continue
        range_match = re.search(
            r"(\d+|[一二两三四五六七八九十])\s*[-–—~至到]\s*"
            r"(\d+|[一二两三四五六七八九十])\s*(?:人|名)",
            clause,
        )
        if range_match:
            low, high = _numeric(range_match.group(1)), _numeric(range_match.group(2))
            if low and high and low <= high:
                team_min, team_max = low, high
                continue
        max_match = re.search(
            r"(?:每队|团队|队伍|每组|参赛队|组队)[^。；\n]{0,16}?"
            r"(?:人数\s*)?(?:不超过|最多|至多|不多于|不得多于|不能超过|"
            r"上限(?:为)?|≤|<=|限)\s*(\d+|[一二两三四五六七八九十])\s*(?:人|名)",
            clause,
        )
        if max_match:
            value = _numeric(max_match.group(1))
            if value:
                team_max = value
                continue
        min_match = re.search(
            r"(?:每队|团队|队伍|每组|参赛队|组队)[^。；\n]{0,16}?"
            r"(?:人数\s*)?(?:至少|不少于|不得少于|最少|≥|>=)\s*"
            r"(\d+|[一二两三四五六七八九十])\s*(?:人|名)",
            clause,
        )
        if min_match:
            value = _numeric(min_match.group(1))
            if value:
                team_min = value
                continue
        exact_match = None
        if not re.search(
            r"不超过|最多|至多|不多于|不得多于|不能超过|上限|≤|<=|"
            r"至少|不少于|不得少于|最少|≥|>=|[-–—~～至到]",
            clause,
        ):
            exact_match = re.search(
                r"(?:每队|团队|队伍|每组|参赛队)[^。；\n]{0,12}?"
                r"(\d+|[一二两三四五六七八九十])\s*(?:人|名)",
                clause,
            )
            if not exact_match:
                exact_match = re.search(
                    r"(\d+|[一二两三四五六七八九十])\s*人\s*(?:团队|队伍|小组)",
                    clause,
                )
        if exact_match and team_min is None and team_max is None:
            value = _numeric(exact_match.group(1))
            if value:
                team_min = team_max = value
    return team_min, team_max


def extract_eligibility_rules(text: str | None) -> dict:
    """从标题/摘要/正文中抽取保守的资格条件。"""
    clauses = _eligibility_clauses(text or "")
    if not clauses:
        return {}
    rules: dict = {}
    degrees = _extract_degree_levels(clauses)
    if degrees:
        rules["degree_levels"] = degrees
    grades = _extract_grades(clauses)
    # “大二及以上”在本科限定语境里不应把“研究生”也算作可用年级。
    if (
        grades
        and "研究生" in grades
        and degrees
        and not any(level in degrees for level in ("硕士", "博士", "不限"))
    ):
        grades = [grade for grade in grades if grade != "研究生"]
    if grades:
        rules["grades"] = grades
    majors_include, majors_exclude = _extract_majors(clauses)
    if majors_include:
        rules["majors_include"] = majors_include
    if majors_exclude:
        rules["majors_exclude"] = majors_exclude
    team_min, team_max = _extract_team_size(clauses)
    if team_min is not None:
        rules["team_min"] = team_min
    if team_max is not None:
        rules["team_max"] = team_max
    if rules:
        rules["evidence"] = "；".join(clauses[:3])[:500]
    return rules


def parse_eligibility_json(value) -> dict:
    if isinstance(value, dict):
        return value
    text = clean_text(value)
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except (TypeError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def summarize_eligibility_rules(rules: dict) -> list[str]:
    summary: list[str] = []
    degrees = rules.get("degree_levels")
    if degrees:
        summary.append("学历：" + ("不限" if "不限" in degrees else "/".join(degrees)))
    grades = rules.get("grades")
    if grades:
        summary.append("年级：" + ("不限" if "不限" in grades else "/".join(grades)))
    majors_include = rules.get("majors_include")
    if majors_include:
        summary.append("专业：" + ("不限" if "不限" in majors_include else "、".join(majors_include) + "相关"))
    majors_exclude = rules.get("majors_exclude")
    if majors_exclude:
        summary.append("排除专业：" + "、".join(majors_exclude))
    team_min, team_max = rules.get("team_min"), rules.get("team_max")
    if team_min is not None or team_max is not None:
        if team_min is not None and team_max is not None and team_min == team_max:
            summary.append(f"团队规模：{team_min} 人")
        elif team_min is not None and team_max is not None:
            summary.append(f"团队规模：{team_min}–{team_max} 人")
        elif team_max is not None:
            summary.append(f"团队规模：不超过 {team_max} 人")
        else:
            summary.append(f"团队规模：至少 {team_min} 人")
    return summary


def _normalize_degree(value: str | None) -> str:
    text = clean_text(value)
    if text == "研究生":
        return "硕士"
    return text


def _check(
    status: str,
    dimension: str,
    message: str,
) -> dict:
    return {"status": status, "dimension": dimension, "message": message}


def evaluate_eligibility(competition: dict, profile: dict) -> dict:
    """按画像评估赛事资格，返回 eligible / ineligible / unknown。

    profile 需要 degree_level、grade、major、team_preference 等字段；
    缺字段时只把对应维度记为 unknown，不影响其它已经可以判断的维度。
    """
    rules = parse_eligibility_json(competition.get("eligibility_json"))
    checks: list[dict] = []
    if not rules:
        return {
            "status": "unknown",
            "label": "资格待确认",
            "tone": "neutral",
            "reasons": ["赛事资格条件未公布，请以官方通知为准。"],
            "checks": [],
            "rules": {},
            "summary": [],
        }

    degrees = rules.get("degree_levels")
    if degrees:
        if "不限" in degrees:
            checks.append(_check("pass", "degree", "学历不限"))
        else:
            user_degree = _normalize_degree(profile.get("degree_level"))
            if not user_degree:
                checks.append(_check("unknown", "degree", "画像未填写学历层次，无法判断学历要求"))
            elif user_degree not in degrees:
                checks.append(_check(
                    "fail", "degree",
                    f"赛事要求学历：{'/'.join(degrees)}，你的学历为：{user_degree}",
                ))
            else:
                checks.append(_check("pass", "degree", f"学历符合（{user_degree}）"))

    grades = rules.get("grades")
    if grades:
        if "不限" in grades:
            checks.append(_check("pass", "grade", "年级不限"))
        else:
            user_grade = clean_text(profile.get("grade"))
            if not user_grade:
                checks.append(_check("unknown", "grade", "画像未填写年级，无法判断年级要求"))
            elif user_grade not in grades:
                checks.append(_check(
                    "fail", "grade",
                    f"赛事要求年级：{'/'.join(grades)}，你的年级为：{user_grade}",
                ))
            else:
                checks.append(_check("pass", "grade", f"年级符合（{user_grade}）"))

    majors_include = rules.get("majors_include")
    majors_exclude = rules.get("majors_exclude")
    user_major = clean_text(profile.get("major"))
    if majors_include and "不限" not in majors_include:
        if not user_major:
            checks.append(_check("unknown", "major", "画像未填写专业，无法判断专业要求"))
        elif any(keyword in user_major for keyword in majors_include):
            checks.append(_check("pass", "major", f"专业符合（{user_major}）"))
        else:
            checks.append(_check(
                "fail", "major",
                f"赛事面向专业：{'、'.join(majors_include)}相关，你的专业为：{user_major}",
            ))
    if majors_exclude and user_major and any(keyword in user_major for keyword in majors_exclude):
        checks.append(_check(
            "fail", "major",
            f"你的专业（{user_major}）在赛事排除范围内：{'、'.join(majors_exclude)}",
        ))

    team_min, team_max = rules.get("team_min"), rules.get("team_max")
    if team_min is not None or team_max is not None:
        preference = clean_text(profile.get("team_preference"))
        if not preference:
            checks.append(_check("unknown", "team", "画像未填写组队偏好，无法判断团队规模要求"))
        elif preference == "个人参赛":
            if team_min is not None and team_min > 1:
                checks.append(_check("fail", "team", f"赛事要求至少 {team_min} 人组队，与个人参赛偏好冲突"))
            elif team_max is not None and team_max < 1:
                checks.append(_check("fail", "team", "赛事不接收个人参赛"))
            else:
                checks.append(_check("pass", "team", "接受个人参赛"))
        elif preference == "组队参赛":
            if team_max is not None and team_max <= 1:
                checks.append(_check("fail", "team", "赛事仅接受个人参赛，与组队偏好冲突"))
            elif team_max is not None and team_max >= 2:
                checks.append(_check("pass", "team", f"接受组队（每队最多 {team_max} 人）"))
            elif team_min is not None and team_min >= 2:
                checks.append(_check("pass", "team", f"要求组队（至少 {team_min} 人）"))
            else:
                checks.append(_check("unknown", "team", "团队规模信息不足，无法判断组队偏好是否满足"))
        else:
            checks.append(_check("unknown", "team", "组队偏好信息不足，无法判断团队规模"))

    failed = [check for check in checks if check["status"] == "fail"]
    unknown = [check for check in checks if check["status"] == "unknown"]
    if failed:
        status, label, tone = "ineligible", "暂不符合", "red"
        reasons = [check["message"] for check in failed] + [
            check["message"] for check in unknown
        ]
    elif unknown or not checks:
        status, label, tone = "unknown", "资格待确认", "neutral"
        reasons = [check["message"] for check in unknown] or ["赛事资格条件未公布，请以官方通知为准。"]
    else:
        status, label, tone = "eligible", "资格符合", "moss"
        reasons = [check["message"] for check in checks]
    return {
        "status": status,
        "label": label,
        "tone": tone,
        "reasons": reasons,
        "checks": checks,
        "rules": rules,
        "summary": summarize_eligibility_rules(rules),
    }


def eligibility_json_for(text: str | None) -> str:
    return json.dumps(extract_eligibility_rules(text), ensure_ascii=False)


def backfill_eligibility(connection: sqlite3.Connection) -> int:
    """为旧赛事回填资格条件；已有非空条件不覆盖。"""
    rows = connection.execute(
        "SELECT id, title, summary, detail_content, eligibility_json, source_url "
        "FROM competition"
    ).fetchall()
    updated = 0
    for row in rows:
        if parse_eligibility_json(row["eligibility_json"]):
            continue
        text = "\n".join(filter(None, (
            clean_text(row["title"]),
            clean_text(row["summary"]),
            clean_text(row["detail_content"])[:6000],
        )))
        rules = extract_eligibility_rules(text)
        if not rules:
            continue
        old_value = row["eligibility_json"]
        new_value = json.dumps(rules, ensure_ascii=False)
        connection.execute(
            "UPDATE competition SET eligibility_json = ?, updated_at = ? WHERE id = ?",
            (new_value, now_iso(), row["id"]),
        )
        evidence_text = (
            row["detail_content"] or row["summary"] or text
        )
        evidence_source = (
            "detail_content"
            if row["detail_content"]
            else "summary"
            if row["summary"]
            else "text"
        )
        record_competition_snapshots(
            connection,
            competition_id=int(row["id"]),
            run_id=None,
            crawl_item_id=None,
            old_values={"eligibility_json": old_value},
            new_values={"eligibility_json": new_value},
            source_url=row["source_url"] or "",
            evidence_excerpt=evidence_excerpt(evidence_text),
            evidence_source=evidence_source,
        )
        updated += 1
    return updated
