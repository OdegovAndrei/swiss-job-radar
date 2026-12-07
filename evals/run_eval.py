#!/usr/bin/env python3
"""Run the offline gold benchmark for deterministic extractors, Stage-1 filter, and QA validator."""

from __future__ import annotations

import argparse
from datetime import date
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from criteria import Profiles, assess
from extractors import extract_canonical_fields
from llm_judge import is_judge_eligible, validate_evaluation
from sources import Posting


DEFAULT_GOLD_PATH = Path(__file__).resolve().parent / "gold_postings.jsonl"


def default_benchmark_profiles() -> Profiles:
    """Zero-PII canonical Swiss graduate search profile for reproducible offline benchmarking."""
    return Profiles(
        internship_start=date(2027, 7, 1),
        internship_months=10,
        part_time_start=date(2027, 2, 1),
        part_time_end=date(2027, 7, 1),
        max_hours=15,
        internship_roles=(
            "data science",
            "data analyst",
            "machine learning",
            "applied ai",
            "nlp",
            "business analytics",
            "quantitative",
            "forecasting",
            "mlops",
            "research assistant",
        ),
        part_time_roles=(
            "data science",
            "data analyst",
            "machine learning",
            "applied ai",
            "llm",
            "research assistant",
            "mlops",
            "data engineering",
        ),
        internship_region="Geneva, Lausanne, Neuchatel",
        part_time_region="Geneva, Lausanne, Neuchatel",
        prefer_gem=True,
        prefer_unige=True,
        internship_experience_limit=5,
        part_time_experience_limit=5,
    )


def load_gold_cases(path: Path = DEFAULT_GOLD_PATH) -> list[dict]:
    cases = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            cases.append(json.loads(line))
    return cases


def evaluate_gold_suite(path: Path = DEFAULT_GOLD_PATH) -> dict:
    cases = load_gold_cases(path)
    profiles = default_benchmark_profiles()

    tp = fp = tn = fn = 0
    field_checks = 0
    field_passed = 0
    failures: list[dict] = []

    for case in cases:
        posting = Posting(
            source=case["source"],
            posting_id=case["id"],
            title=case["title"],
            employer=case["employer"],
            location=case["location"],
            url=f"https://example.invalid/jobs/{case['id']}",
            detail_url=f"https://example.invalid/jobs/{case['id']}",
            kind=case.get("kind", ""),
            work_type=case.get("work_type", ""),
            body=case["body"],
        )
        exp = case["expected"]
        decisions = assess(posting, profiles)
        got_eligible = is_judge_eligible(posting, decisions, profiles)
        exp_eligible = bool(exp["eligible"])

        if got_eligible and exp_eligible:
            tp += 1
        elif got_eligible and not exp_eligible:
            fp += 1
            failures.append({"id": case["id"], "check": "eligible", "expected": exp_eligible, "got": got_eligible})
        elif not got_eligible and exp_eligible:
            fn += 1
            failures.append({"id": case["id"], "check": "eligible", "expected": exp_eligible, "got": got_eligible})
        else:
            tn += 1

        got = extract_canonical_fields(posting)
        for field_name in ("seniority", "min_years", "phd_required", "work_mode"):
            field_checks += 1
            if got[field_name] == exp[field_name]:
                field_passed += 1
            else:
                failures.append(
                    {"id": case["id"], "check": field_name, "expected": exp[field_name], "got": got[field_name]}
                )

        field_checks += 1
        if got["citizenship_restriction_signal"] == exp["citizenship_signal"]:
            field_passed += 1
        else:
            failures.append(
                {
                    "id": case["id"],
                    "check": "citizenship_signal",
                    "expected": exp["citizenship_signal"],
                    "got": got["citizenship_restriction_signal"],
                }
            )

        field_checks += 1
        if all(loc in got["detected_locales"] for loc in exp["locales"]):
            field_passed += 1
        else:
            failures.append(
                {"id": case["id"], "check": "locales", "expected": exp["locales"], "got": got["detected_locales"]}
            )

        field_checks += 1
        missing_tech = [t for t in exp["technologies_subset"] if t not in got["technologies"]]
        if not missing_tech:
            field_passed += 1
        else:
            failures.append(
                {"id": case["id"], "check": "technologies", "missing": missing_tech, "got": got["technologies"]}
            )

    # Verify validator QA gate catches planted corrupt/contradictory LLM outputs.
    planted_bad_cases = [
        (
            "score_tier_inversion",
            {
                "posting_key": "fixture:bad1",
                "internship": {"tier": "strong", "score": 32, "language_ok": "yes", "reason": "Mismatch", "hr_question": ""},
                "part_time": {"tier": "reject", "score": 10, "language_ok": "yes", "reason": "No", "hr_question": ""},
                "extracted": {},
            },
            None,
        ),
        (
            "phd_contradiction",
            {
                "posting_key": "fixture:bad2",
                "internship": {"tier": "strong", "score": 88, "language_ok": "yes", "reason": "Good", "hr_question": ""},
                "part_time": {"tier": "reject", "score": 15, "language_ok": "yes", "reason": "No", "hr_question": ""},
                "extracted": {},
            },
            {"phd_required": True, "seniority": "unspecified", "min_years": 0},
        ),
        (
            "senior_experience_contradiction",
            {
                "posting_key": "fixture:bad3",
                "internship": {"tier": "strong", "score": 85, "language_ok": "yes", "reason": "Good", "hr_question": ""},
                "part_time": {"tier": "reject", "score": 15, "language_ok": "yes", "reason": "No", "hr_question": ""},
                "extracted": {},
            },
            {"phd_required": False, "seniority": "unspecified", "min_years": 6},
        ),
        (
            "missing_reason",
            {
                "posting_key": "fixture:bad4",
                "internship": {"tier": "stretch", "score": 45, "language_ok": "yes", "reason": "   ", "hr_question": ""},
                "part_time": {"tier": "reject", "score": 15, "language_ok": "yes", "reason": "No", "hr_question": ""},
                "extracted": {},
            },
            None,
        ),
    ]
    validator_caught = 0
    for name, bad_item, det in planted_bad_cases:
        ok, _ = validate_evaluation(bad_item, det_fields=det)
        if not ok:
            validator_caught += 1
        else:
            failures.append({"id": name, "check": "validator_gate", "expected": "rejected", "got": "accepted"})

    precision = tp / (tp + fp) if (tp + fp) else 1.0
    recall = tp / (tp + fn) if (tp + fn) else 1.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
    field_accuracy = field_passed / field_checks if field_checks else 1.0
    validator_catch_rate = validator_caught / len(planted_bad_cases)

    return {
        "cases": len(cases),
        "stage1_filter": {
            "tp": tp,
            "fp": fp,
            "tn": tn,
            "fn": fn,
            "precision": round(precision, 4),
            "recall": round(recall, 4),
            "f1": round(f1, 4),
        },
        "canonical_extractors": {
            "passed": field_passed,
            "total": field_checks,
            "accuracy": round(field_accuracy, 4),
        },
        "validator_qa_gate": {
            "caught": validator_caught,
            "planted": len(planted_bad_cases),
            "catch_rate": round(validator_catch_rate, 4),
        },
        "failures": failures,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run offline gold evaluation benchmark.")
    parser.add_argument("--gold", type=Path, default=DEFAULT_GOLD_PATH)
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)

    summary = evaluate_gold_suite(args.gold)
    if args.as_json:
        print(json.dumps(summary, indent=2, ensure_ascii=False))
    else:
        s1 = summary["stage1_filter"]
        ex = summary["canonical_extractors"]
        vg = summary["validator_qa_gate"]
        print(f"Gold Eval Suite ({summary['cases']} multilingual postings)")
        print(f"  Stage-1 Eligibility : P={s1['precision']:.3f} R={s1['recall']:.3f} F1={s1['f1']:.3f} (TP={s1['tp']} FP={s1['fp']} TN={s1['tn']} FN={s1['fn']})")
        print(f"  Canonical Extractors: {ex['passed']}/{ex['total']} ({ex['accuracy']*100:.1f}%)")
        print(f"  Validator QA Gate   : {vg['caught']}/{vg['planted']} planted errors caught ({vg['catch_rate']*100:.1f}%)")
        if summary["failures"]:
            print("  Failures:")
            for f in summary["failures"]:
                print(f"    - {f}")
    return 1 if summary["failures"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
