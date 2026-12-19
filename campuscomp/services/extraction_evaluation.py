"""C5：关键字段提取准确性、召回率与正式门槛评估。"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path


REQUIRED_SAMPLE_COUNT = 100
REQUIRED_ACCURACY = 0.95
REQUIRED_RECALL = 0.90
CATEGORIES = ("eligibility", "deadlines", "entry_url")
ANNOTATION_FIELDS = (
    "annotation_a", "annotation_b", "adjudicated",
    "annotator_a", "annotator_b", "reviewer", "reviewed_at",
)


class EvaluationDataError(ValueError):
    pass


def _clean_fact_set(value) -> dict:
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise EvaluationDataError("事实集合必须是对象")
    cleaned = {}
    for category in CATEGORIES:
        items = value.get(category, [])
        if not isinstance(items, list) or any(not isinstance(item, str) for item in items):
            raise EvaluationDataError(f"{category} 必须是字符串数组")
        cleaned[category] = sorted({item.strip() for item in items if item.strip()})
    return cleaned


def _validate_annotation(sample: dict) -> list[str]:
    gaps = []
    for field in ("annotation_a", "annotation_b", "adjudicated"):
        if sample.get(field) is None:
            gaps.append(field)
    for field in ("annotator_a", "annotator_b", "reviewer"):
        if not str(sample.get(field) or "").strip():
            gaps.append(field)
    if (
        str(sample.get("annotator_a") or "").strip()
        and str(sample.get("annotator_a") or "").strip()
        == str(sample.get("annotator_b") or "").strip()
    ):
        gaps.append("distinct_annotators")
    reviewed_at = sample.get("reviewed_at")
    if not reviewed_at:
        gaps.append("reviewed_at")
    else:
        try:
            parsed = datetime.fromisoformat(str(reviewed_at).replace("Z", "+00:00"))
            if parsed.tzinfo is None or parsed.utcoffset() is None:
                gaps.append("reviewed_at_timezone")
        except ValueError:
            gaps.append("reviewed_at")
    return gaps


def _metric(correct: int, predicted: int, gold: int) -> dict:
    if predicted:
        accuracy = correct / predicted
    else:
        accuracy = None if gold == 0 else 0.0
    recall = correct / gold if gold else None
    return {
        "correct_extracted": correct,
        "actual_extracted": predicted,
        "annotated_should_extract": gold,
        "accuracy": accuracy,
        "recall": recall,
    }


def _select_gold(sample: dict):
    if sample.get("adjudicated") is not None:
        return _clean_fact_set(sample["adjudicated"]), "adjudicated"
    a = sample.get("annotation_a")
    b = sample.get("annotation_b")
    if a is not None and b is not None and _clean_fact_set(a) == _clean_fact_set(b):
        return _clean_fact_set(a), "agreed_annotations"
    if sample.get("reference") is not None:
        return _clean_fact_set(sample["reference"]), "synthetic_reference"
    return None, None


def evaluate_dataset(dataset: dict) -> dict:
    if not isinstance(dataset, dict) or not isinstance(dataset.get("samples"), list):
        raise EvaluationDataError("数据集必须包含 samples 数组")
    samples = dataset["samples"]
    ids = [str(sample.get("sample_id") or "") for sample in samples]
    if any(not sample_id for sample_id in ids):
        raise EvaluationDataError("每个样本都需要 sample_id")
    if len(ids) != len(set(ids)):
        raise EvaluationDataError("sample_id 不能重复")

    manifest = json.dumps(dataset, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    manifest_sha256 = hashlib.sha256(manifest.encode("utf-8")).hexdigest()
    annotation_gaps = []
    missing_annotations = []
    for sample in samples:
        gaps = _validate_annotation(sample)
        if gaps:
            missing_annotations.append(sample["sample_id"])
            annotation_gaps.append({"sample_id": sample["sample_id"], "missing": gaps})

    blocking_reasons = []
    if len(samples) < REQUIRED_SAMPLE_COUNT:
        blocking_reasons.append(f"样本数不足：当前 {len(samples)} 条，正式评估需要 {REQUIRED_SAMPLE_COUNT} 条")
    if any(sample.get("sample_type") != "real" for sample in samples):
        blocking_reasons.append("包含合成样本，不能进入正式评估")
    if any(not sample.get("retention_confirmed") for sample in samples):
        blocking_reasons.append("存在未确认可留存的通知样本")
    if missing_annotations:
        blocking_reasons.append(f"{len(missing_annotations)} 条样本缺少双人标注、复核记录或复核人信息")
    mode = "formal" if not blocking_reasons else "trial"

    totals = {category: {"correct": 0, "predicted": 0, "gold": 0} for category in CATEGORIES}
    errors = []
    sample_manifest = []
    unscored = []
    gold_sources = {}
    for sample in samples:
        gold, gold_source = _select_gold(sample)
        predicted_sets = _clean_fact_set(sample.get("predicted"))
        if gold is None:
            unscored.append(sample["sample_id"])
            gold_sets = {category: set() for category in CATEGORIES}
        else:
            gold_sets = {category: set(gold[category]) for category in CATEGORIES}
            gold_sources[gold_source] = gold_sources.get(gold_source, 0) + 1
            for category in CATEGORIES:
                predicted = set(predicted_sets[category])
                expected = gold_sets[category]
                correct = predicted & expected
                totals[category]["correct"] += len(correct)
                totals[category]["predicted"] += len(predicted)
                totals[category]["gold"] += len(expected)
                false_positive = sorted(predicted - expected)
                false_negative = sorted(expected - predicted)
                if false_positive or false_negative:
                    errors.append({
                        "sample_id": sample["sample_id"],
                        "category": category,
                        "false_positives": false_positive,
                        "false_negatives": false_negative,
                    })
        sample_manifest.append({
            "sample_id": sample["sample_id"],
            "case": sample.get("case", ""),
            "sample_type": sample.get("sample_type", "real"),
            "retention_confirmed": bool(sample.get("retention_confirmed")),
            "parser_version": sample.get("parser_version") or dataset.get("parser_version", ""),
            "annotation_complete": not _validate_annotation(sample),
            "gold_source": gold_source,
            "predicted_counts": {category: len(predicted_sets[category]) for category in CATEGORIES},
            "gold_counts": {category: len(gold_sets[category]) for category in CATEGORIES},
        })

    by_category = {
        category: _metric(**totals[category])
        for category in CATEGORIES
    }
    overall_totals = {
        key: sum(totals[category][key] for category in CATEGORIES)
        for key in ("correct", "predicted", "gold")
    }
    overall = _metric(**overall_totals)
    formal = mode == "formal"
    passed = (
        formal
        and overall["accuracy"] is not None
        and overall["recall"] is not None
        and overall["accuracy"] >= REQUIRED_ACCURACY
        and overall["recall"] >= REQUIRED_RECALL
    )
    status = "passed" if passed else ("below_threshold" if formal else "trial")
    parser_versions = sorted({item["parser_version"] for item in sample_manifest} | {dataset.get("parser_version", "")})
    return {
        "evaluation_schema_version": "c05-flask-v1",
        "dataset_name": dataset.get("dataset_name", ""),
        "dataset_version": dataset.get("dataset_version", ""),
        "mode": mode,
        "status": status,
        "formal_threshold_met": passed,
        "sample_count": len(samples),
        "required_sample_count": REQUIRED_SAMPLE_COUNT,
        "missing_formal_sample_count": max(0, REQUIRED_SAMPLE_COUNT - len(samples)),
        "parser_versions": parser_versions,
        "manifest_sha256": manifest_sha256,
        "thresholds": {
            "accuracy": REQUIRED_ACCURACY,
            "recall": REQUIRED_RECALL,
            "minimum_samples": REQUIRED_SAMPLE_COUNT,
        },
        "blocking_reasons": blocking_reasons,
        "annotation_gaps": annotation_gaps,
        "samples_missing_annotations": missing_annotations,
        "unscored_samples": unscored,
        "gold_sources": gold_sources,
        "metrics": {"overall": overall, "by_category": by_category},
        "errors": errors,
        "sample_manifest": sample_manifest,
        "annotation_records": [
            {
                "sample_id": sample["sample_id"],
                "annotation_a": sample.get("annotation_a"),
                "annotation_b": sample.get("annotation_b"),
                "adjudicated": sample.get("adjudicated"),
                "annotator_a": sample.get("annotator_a"),
                "annotator_b": sample.get("annotator_b"),
                "reviewer": sample.get("reviewer"),
                "reviewed_at": sample.get("reviewed_at"),
            }
            for sample in samples
        ],
    }


def evaluate_file(path: str | Path) -> dict:
    return evaluate_dataset(json.loads(Path(path).read_text(encoding="utf-8-sig")))
