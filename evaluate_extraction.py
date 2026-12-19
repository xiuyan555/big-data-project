"""运行 C5 字段提取试评/正式评估并输出 JSON 报告。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from campuscomp.services.extraction_evaluation import evaluate_file


ROOT = Path(__file__).resolve().parent


def main() -> int:
    parser = argparse.ArgumentParser(description="C5 字段提取评估")
    parser.add_argument("--dataset", type=Path, default=ROOT / "fixtures" / "c_part_extraction_trial.json")
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()
    report = evaluate_file(args.dataset)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
