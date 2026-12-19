from __future__ import annotations

from pathlib import Path

from campuscomp.services.extraction_evaluation import evaluate_dataset, evaluate_file


PROJECT_ROOT = Path(__file__).resolve().parents[1]
TRIAL = PROJECT_ROOT / "fixtures" / "c_part_extraction_trial.json"


def facts(eligibility=(), deadlines=(), entry_url=()):
    return {"eligibility": list(eligibility), "deadlines": list(deadlines), "entry_url": list(entry_url)}


def complete_sample(sample_id: str, gold: dict, predicted: dict | None = None):
    return {
        "sample_id": sample_id,
        "case": "evaluation",
        "sample_type": "real",
        "retention_confirmed": True,
        "parser_version": "parser-v1",
        "predicted": predicted if predicted is not None else gold,
        "annotation_a": gold,
        "annotation_b": gold,
        "adjudicated": gold,
        "annotator_a": "标注员A",
        "annotator_b": "标注员B",
        "reviewer": "复核员",
        "reviewed_at": "2026-12-19T10:00:00+08:00",
    }


def dataset(samples):
    return {"dataset_name": "unit", "dataset_version": "v1", "parser_version": "parser-v1", "samples": samples}


def test_existing_12_samples_are_trial_only():
    report = evaluate_file(TRIAL)
    assert report["mode"] == "trial"
    assert report["status"] == "trial"
    assert report["formal_threshold_met"] is False
    assert report["sample_count"] == 12
    assert report["missing_formal_sample_count"] == 88
    assert len(report["samples_missing_annotations"]) == 12
    assert report["gold_sources"] == {"synthetic_reference": 12}
    assert report["metrics"]["overall"]["accuracy"] == 1.0
    assert report["metrics"]["overall"]["recall"] == 1.0


def test_metrics_category_denominators_and_errors():
    gold_one = facts(
        eligibility=("level:本科", "major:计算机科学与技术"),
        deadlines=("deadline:organizer_registration:datetime:2027-03-15T10:00:00+00:00",),
        entry_url=("entry_url:https://example.org/apply",),
    )
    predicted_one = facts(
        eligibility=("level:本科", "major:计算机科学与技术", "level:硕士"),
        deadlines=(),
        entry_url=("entry_url:https://example.org/apply",),
    )
    gold_two = facts(
        deadlines=("deadline:school_selection:date:2027-02-10",),
        entry_url=("entry_url_state:not_published",),
    )
    report = evaluate_dataset(dataset([
        complete_sample("s-001", gold_one, predicted_one),
        complete_sample("s-002", gold_two),
    ]))

    assert report["metrics"]["by_category"]["eligibility"] == {
        "correct_extracted": 2,
        "actual_extracted": 3,
        "annotated_should_extract": 2,
        "accuracy": 2 / 3,
        "recall": 1.0,
    }
    deadlines = report["metrics"]["by_category"]["deadlines"]
    assert deadlines["correct_extracted"] == 1
    assert deadlines["actual_extracted"] == 1
    assert deadlines["annotated_should_extract"] == 2
    assert deadlines["accuracy"] == 1.0
    assert deadlines["recall"] == 0.5
    overall = report["metrics"]["overall"]
    assert overall["correct_extracted"] == 5
    assert overall["actual_extracted"] == 6
    assert overall["annotated_should_extract"] == 6
    assert overall["accuracy"] == 5 / 6
    assert overall["recall"] == 5 / 6
    assert report["mode"] == "trial"
    assert len(report["errors"]) == 2


def test_formal_100_sample_pass_and_below_threshold():
    gold = facts(
        eligibility=("level:本科",),
        deadlines=("deadline:organizer_registration:datetime:2027-03-15T10:00:00+00:00",),
    )
    passed = evaluate_dataset(dataset([complete_sample(f"real-{i:03d}", gold) for i in range(100)]))
    assert passed["mode"] == "formal"
    assert passed["status"] == "passed"
    assert passed["formal_threshold_met"] is True
    assert passed["metrics"]["overall"]["accuracy"] == 1.0

    empty = facts()
    failed = evaluate_dataset(dataset([
        complete_sample(f"real-{i:03d}", gold, empty) for i in range(100)
    ]))
    assert failed["mode"] == "formal"
    assert failed["status"] == "below_threshold"
    assert failed["formal_threshold_met"] is False
    assert failed["metrics"]["overall"]["accuracy"] == 0.0
    assert failed["metrics"]["overall"]["recall"] == 0.0


def test_missing_annotation_keeps_formal_mode_blocked():
    gold = facts(eligibility=("level:本科",))
    samples = [complete_sample(f"real-{i:03d}", gold) for i in range(100)]
    samples[0]["adjudicated"] = None
    samples[1]["reviewer"] = ""
    report = evaluate_dataset(dataset(samples))
    assert report["mode"] == "trial"
    assert report["status"] == "trial"
    assert report["samples_missing_annotations"] == ["real-000", "real-001"]
    assert any("缺少双人标注" in reason for reason in report["blocking_reasons"])


def test_manifest_hash_is_reproducible():
    gold = facts(eligibility=("level:本科",))
    first = evaluate_dataset(dataset([complete_sample("s-001", gold)]))
    second = evaluate_dataset(dataset([complete_sample("s-001", gold)]))
    assert first["manifest_sha256"] == second["manifest_sha256"]
