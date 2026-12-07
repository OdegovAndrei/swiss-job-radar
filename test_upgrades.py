"""Comprehensive unit tests for resilience, ATS registry, extractors, validator-gated retries, and audit CLI."""

from __future__ import annotations

from contextlib import closing, redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from urllib.error import HTTPError, URLError

from adapters import BoardSpec, jsonld_adapter, load_board_registry, load_board_specs
from audit import build_audit_bundle, format_markdown, main as audit_main, verify_digest_claims
from evals.run_eval import default_benchmark_profiles, evaluate_gold_suite
from extractors import extract_canonical_fields
from job_search import run
from llm_judge import (
    JUDGE_SCHEMA,
    GeminiJudge,
    judge_postings,
    profile_digest,
    save_judgment,
    validate_batch,
    validate_evaluation,
)
from resilience import (
    RESILIENCE_SCHEMA,
    CircuitBreaker,
    classify_error,
    detect_zero_result_regression,
    list_open_circuits,
)
from sources import BOARDS, Posting


class StubClient:
    def __init__(self, payloads: dict[str, str]):
        self.payloads = payloads

    def get(self, url, **_kwargs):
        if url not in self.payloads:
            raise KeyError(f"Unmapped URL {url}")
        value = self.payloads[url]
        if isinstance(value, Exception):
            raise value
        return value


class ResilienceTests(unittest.TestCase):
    def test_error_classification_separates_transient_from_parser(self):
        self.assertEqual(classify_error(HTTPError("https://x", 429, "Too Many Requests", {}, None)), ("rate_limited_429", 429))
        self.assertEqual(classify_error(HTTPError("https://x", 403, "Cloudflare Just a moment", {}, None)), ("waf_challenge", 403))
        self.assertEqual(classify_error(HTTPError("https://x", 303, "See Other", {}, None)), ("upstream_5xx", 303))
        self.assertEqual(classify_error(HTTPError("https://x", 502, "Bad Gateway", {}, None)), ("upstream_5xx", 502))
        self.assertEqual(classify_error(URLError("timed out")), ("transport_error", 0))
        self.assertEqual(classify_error(ValueError("Unexpected HTML structure")), ("parser_mismatch", 0))

    def test_host_circuit_breaker_half_open_lifecycle_and_parser_isolation(self):
        breaker = CircuitBreaker(host_threshold=3, provider_tenant_quorum=3, cooldown_minutes=30)
        t0 = datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc)
        ckeys = [("host:api.example.test", "host")]
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.execute("CREATE TABLE runs (id INTEGER PRIMARY KEY, started_at TEXT NOT NULL)")
            breaker.ensure_schema(conn)

            # Parser mismatches must NEVER trip the circuit.
            for _ in range(5):
                breaker.record_failure(conn, ckeys, tenant="board_a", error_class="parser_mismatch", detail="bad html", now=t0)
            skip, _, _ = breaker.evaluate_gate(conn, ckeys, t0)
            self.assertFalse(skip)

            # 3 transient 429s open the circuit.
            for i in range(3):
                breaker.record_failure(
                    conn, ckeys, tenant="board_a", error_class="rate_limited_429", detail="429", now=t0 + timedelta(seconds=i)
                )
            skip, reason, probes = breaker.evaluate_gate(conn, ckeys, t0 + timedelta(minutes=5))
            self.assertTrue(skip)
            self.assertIn("circuit_open", reason)
            self.assertEqual(probes, [])
            self.assertEqual(len(list_open_circuits(conn, t0 + timedelta(minutes=5))), 1)

            # Late non-probe success cannot close an open circuit.
            breaker.record_success(conn, ckeys, t0 + timedelta(minutes=6), probe_keys=[])
            skip_still, _, _ = breaker.evaluate_gate(conn, ckeys, t0 + timedelta(minutes=6))
            self.assertTrue(skip_still)

            # After cooldown expires: first caller gets half-open probe, second is deferred.
            t_after = t0 + timedelta(minutes=35)
            skip1, _, probes1 = breaker.evaluate_gate(conn, ckeys, t_after)
            self.assertFalse(skip1)
            self.assertEqual(probes1, ["host:api.example.test"])

            skip2, reason2, probes2 = breaker.evaluate_gate(conn, ckeys, t_after)
            self.assertTrue(skip2)
            self.assertIn("half_open", reason2)
            self.assertEqual(probes2, [])

            # Successful probe closes the circuit cleanly.
            breaker.record_success(conn, ckeys, t_after + timedelta(seconds=5), probe_keys=probes1)
            skip3, _, _ = breaker.evaluate_gate(conn, ckeys, t_after + timedelta(seconds=10))
            self.assertFalse(skip3)
            self.assertEqual(list_open_circuits(conn), [])

    def test_provider_quorum_requires_distinct_tenants(self):
        breaker = CircuitBreaker(host_threshold=10, provider_tenant_quorum=3, cooldown_minutes=30)
        t0 = datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc)
        pkeys = [("provider:workday", "provider")]
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.execute("CREATE TABLE runs (id INTEGER PRIMARY KEY, started_at TEXT NOT NULL)")
            breaker.ensure_schema(conn)

            # Repeated failures from 1 tenant must not open provider-wide circuit.
            for _ in range(4):
                breaker.record_failure(conn, pkeys, tenant="tenant1", error_class="upstream_5xx", detail="303", now=t0)
            self.assertFalse(breaker.evaluate_gate(conn, pkeys, t0)[0])

            # 3 distinct tenants failing opens the shared provider circuit.
            breaker.record_failure(conn, pkeys, tenant="tenant2", error_class="upstream_5xx", detail="303", now=t0)
            self.assertFalse(breaker.evaluate_gate(conn, pkeys, t0)[0])
            breaker.record_failure(conn, pkeys, tenant="tenant3", error_class="upstream_5xx", detail="303", now=t0)
            self.assertTrue(breaker.evaluate_gate(conn, pkeys, t0 + timedelta(minutes=1))[0])

    def test_zero_result_regression_and_run_integration(self):
        profiles = default_benchmark_profiles()
        sample_postings = [
            Posting(
                source="b_demo",
                posting_id=f"id_{i}",
                title="Data Science Intern",
                employer="DemoCo",
                location="Geneva, CH",
                url=f"https://example.invalid/{i}",
                detail_url=f"https://example.invalid/{i}",
                kind="Internship",
                work_type="Hybrid",
                body="Python ML internship in Geneva.",
            )
            for i in range(6)
        ]
        state = {"return_empty": False}

        def demo_fetch(_client):
            if state["return_empty"]:
                return []
            return list(sample_postings)

        specs = {"b_demo": BoardSpec("b_demo", "DemoCo", "custom", "custom", "example.invalid")}
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "jobs.sqlite"
            # Two healthy runs establish a baseline median of 6.
            run(db, profiles, StubClient({}), sources=[], extra_boards={"b_demo": ("DemoCo", demo_fetch)}, board_specs=specs)
            run(db, profiles, StubClient({}), sources=[], extra_boards={"b_demo": ("DemoCo", demo_fetch)}, board_specs=specs)
            # Third run suddenly returns 0 postings -> regression detected!
            state["return_empty"] = True
            _, res = run(db, profiles, StubClient({}), sources=[], extra_boards={"b_demo": ("DemoCo", demo_fetch)}, board_specs=specs)
            self.assertIn("Zero-result regression", res["DemoCo"][3])

            with closing(sqlite3.connect(db)) as conn:
                ev = conn.execute(
                    "SELECT error_class FROM source_error_events WHERE source = 'b_demo'"
                ).fetchall()
                self.assertEqual([r[0] for r in ev], ["zero_result_regression"])


class AdapterRegistryTests(unittest.TestCase):
    def test_boards_json_covers_all_boards_with_hosts(self):
        specs = load_board_specs()
        self.assertEqual(set(specs.keys()), set(BOARDS.keys()))
        self.assertEqual([k for k, s in specs.items() if not s.host], [])
        registry = load_board_registry()
        self.assertEqual(set(registry.keys()), set(BOARDS.keys()))
        for key, (name, fn) in registry.items():
            self.assertTrue(name)
            self.assertTrue(callable(fn))

    def test_jsonld_adapter_extracts_postings_and_filters_swiss(self):
        html = """
        <html><head>
        <script type="application/ld+json">
        [
          {
            "@type": "JobPosting",
            "identifier": {"value": "CH-1"},
            "title": "Applied AI Intern",
            "url": "/jobs/ch-1",
            "employmentType": "INTERN",
            "jobLocation": {"address": {"addressLocality": "Geneva", "addressCountry": "CH"}},
            "description": "<p>Build Python and PyTorch NLP systems.</p>"
          },
          {
            "@type": "JobPosting",
            "identifier": {"value": "US-1"},
            "title": "US Only Intern",
            "url": "/jobs/us-1",
            "jobLocation": {"address": {"addressLocality": "Austin", "addressCountry": "US"}},
            "description": "<p>Austin role.</p>"
          }
        ]
        </script></head><body></body></html>
        """
        client = StubClient({"https://careers.example.ch/jobs": html})
        postings = list(jsonld_adapter(client, "ex", "Example AG", "https://careers.example.ch/jobs", swiss_only=True))
        self.assertEqual(len(postings), 1)
        self.assertEqual(postings[0].posting_id, "CH-1")
        self.assertEqual(postings[0].url, "https://careers.example.ch/jobs/ch-1")
        self.assertIn("Geneva", postings[0].location)


class ExtractorAndValidatorTests(unittest.TestCase):
    def test_validator_gated_retry_recovers_and_fails_closed(self):
        profiles = default_benchmark_profiles()
        posting = Posting(
            source="demo",
            posting_id="p1",
            title="Data Science Intern",
            employer="SwissAI",
            location="Geneva, CH",
            url="https://example.invalid/p1",
            detail_url="https://example.invalid/p1",
            kind="Internship",
            work_type="Hybrid",
            body="10-month Python and PyTorch NLP internship in Geneva. English working language.",
        )
        prompts_seen = []
        responses = [
            # Attempt 1: invalid score/tier inversion (strong with score 30)
            [
                {
                    "posting_key": "demo:p1",
                    "internship": {"tier": "strong", "score": 30, "language_ok": "yes", "reason": "Good", "hr_question": ""},
                    "part_time": {"tier": "reject", "score": 10, "language_ok": "yes", "reason": "Full time", "hr_question": ""},
                    "extracted": {"seniority": "intern"},
                }
            ],
            # Attempt 2: fixed valid output
            [
                {
                    "posting_key": "demo:p1",
                    "internship": {"tier": "strong", "score": 90, "language_ok": "yes", "reason": "Direct NLP intern match", "hr_question": "Confirm July 2027 start?"},
                    "part_time": {"tier": "reject", "score": 15, "language_ok": "yes", "reason": "Full-time internship", "hr_question": ""},
                    "extracted": {"seniority": "intern"},
                }
            ],
        ]

        judge = GeminiJudge("fake-key", models="mock-model", pause_seconds=0)

        def fake_call(model, prompt, **_kwargs):
            prompts_seen.append(prompt)
            return responses.pop(0)

        judge._call_model = fake_call
        model, valid = judge.evaluate_batch({"summary": "test"}, profiles, [posting])
        self.assertEqual(model, "mock-model")
        self.assertEqual(len(prompts_seen), 2)
        self.assertIn("PREVIOUS ATTEMPT FAILED VALIDATION", prompts_seen[1])
        self.assertIn("demo:p1", valid)

        # Fail-closed test: persistently invalid output is rejected and logged in llm_validation_failures.
        bad_judge = GeminiJudge("fake-key", models="mock-model", pause_seconds=0)
        bad_judge._call_model = lambda *_a, **_kw: [
            {
                "posting_key": "demo:p1",
                "internship": {"tier": "strong", "score": 25, "language_ok": "yes", "reason": "Broken", "hr_question": ""},
                "part_time": {"tier": "reject", "score": 10, "language_ok": "yes", "reason": "No", "hr_question": ""},
                "extracted": {},
            }
        ]
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.executescript(JUDGE_SCHEMA)
            cached, stats = judge_postings(
                conn,
                [(posting, {}, "v_abc123")],
                profiles,
                {"summary": "test"},
                "cvhash1",
                judge=bad_judge,
            )
            self.assertEqual(stats["judged_now"], 0)
            self.assertEqual(stats["validation_rejected"], 1)
            self.assertEqual(cached, {})
            fail_count = conn.execute("SELECT COUNT(*) FROM llm_validation_failures").fetchone()[0]
            self.assertEqual(fail_count, 1)

    def test_gold_eval_suite_passes_completely(self):
        summary = evaluate_gold_suite()
        self.assertEqual(summary["failures"], [])
        self.assertEqual(summary["stage1_filter"]["f1"], 1.0)
        self.assertEqual(summary["canonical_extractors"]["accuracy"], 1.0)
        self.assertEqual(summary["validator_qa_gate"]["catch_rate"], 1.0)


class AuditCliTests(unittest.TestCase):
    def test_readonly_audit_verifies_truthful_and_catches_planted_digest_errors(self):
        profiles = default_benchmark_profiles()
        posting = Posting(
            source="demo",
            posting_id="p1",
            title="Senior Principal ML Engineer",
            employer="SwissAI",
            location="Geneva, CH",
            url="https://example.invalid/jobs/p1",
            detail_url="https://example.invalid/jobs/p1",
            kind="Full-time",
            work_type="Hybrid",
            body="Requires a PhD in Computer Science and 7 years of experience in Python and PyTorch.",
        )

        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "jobs.sqlite"
            specs = {"demo": BoardSpec("demo", "SwissAI", "custom", "custom", "example.invalid")}
            run(db, profiles, StubClient({}), sources=[], extra_boards={"demo": ("SwissAI", lambda _c: [posting])}, board_specs=specs)

            # Plant a deterministic-vs-LLM disagreement in SQLite to verify audit detection.
            with closing(sqlite3.connect(db)) as conn:
                version = conn.execute("SELECT version FROM archive_observations LIMIT 1").fetchone()[0]
                save_judgment(
                    conn,
                    version,
                    profile_digest(profiles),
                    "cvhash",
                    "gemini",
                    "mock",
                    {
                        "posting_key": "demo:p1",
                        "internship": {"tier": "strong", "score": 88, "language_ok": "yes", "reason": "Inflated", "hr_question": ""},
                        "part_time": {"tier": "reject", "score": 10, "language_ok": "yes", "reason": "No", "hr_question": ""},
                        "extracted": {},
                    },
                )
                conn.commit()

            good_digest = Path(tmp) / "good.md"
            good_digest.write_text(
                "# Digest\n- [Role](https://example.invalid/jobs/p1)\n| demo | checked | 1 |\n",
                encoding="utf-8",
            )
            bundle = build_audit_bundle(db, window_runs=5, digest_path=good_digest)
            self.assertTrue(bundle["digest_verification"]["audit_passed"])
            self.assertEqual(bundle["llm_audit"]["disagreement_count"], 1)
            md = format_markdown(bundle)
            self.assertIn("Digest Claim Verification: **PASS**", md)

            # Planted hallucinated URL + wrong board count -> audit must fail with exit code 2!
            bad_digest = Path(tmp) / "bad.md"
            bad_digest.write_text(
                "# Digest\n- [Fake](https://example.invalid/jobs/hallucinated)\n| demo | checked | 99 |\n",
                encoding="utf-8",
            )
            with redirect_stdout(StringIO()):
                rc = audit_main(["--db", str(db), "--digest", str(bad_digest), "--format", "json"])
            self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main()
