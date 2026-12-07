# Swiss Job Radar — Auditable Job Monitoring & LLM Evaluation Pipeline

Zero-dependency Python 3.10+ job monitoring, immutable SHA-256 SQLite archiving, host/provider circuit breaking, deterministic canonical extraction, validator-gated multi-tier LLM judging, and read-only run/claim auditing across **81 Swiss career boards**.

[![CI](https://github.com/OdegovAndrei/swiss-job-radar/actions/workflows/ci.yml/badge.svg)](https://github.com/OdegovAndrei/swiss-job-radar/actions/workflows/ci.yml)

---

## Architecture

```mermaid
flowchart LR
    R["boards.json<br/>(81 Boards · 13 ATS Adapters<br/>+ Schema.org JSON-LD)"] --> CB["resilience.py<br/>(SQLite Half-Open Host &<br/>Provider Circuit Breakers)"]
    CB --> C["Concurrent Collector<br/>(job_search.py · 3-Day Detail Cache<br/>+ Zero-Result Regression Check)"]
    C --> A["vacancy_archive.py<br/>(Immutable SHA-256 SQLite Archive<br/>+ Versioned Payloads & Decisions)"]
    A --> E["extractors.py<br/>(Canonical Fields: Locales, Seniority,<br/>Years, PhD, Workload, Tech Stack)"]
    E --> J["llm_judge.py<br/>(Two-Tier LLM Judge +<br/>Validator-Gated Retry Loop)"]
    A --> AU["audit.py (?mode=ro)<br/>(Error Triage, LLM Disagreement<br/>& Digest Claim Verification)"]
    J --> AU
```

### Key Engineering Features

| Module | Capability |
| :--- | :--- |
| **`boards.json` + `adapters/`** | Declarative registry of **81 Swiss employer boards** backed by reusable ATS adapters (`smartrecruiters`, `workday`, `oracle_hcm`, `successfactors`, `radancy`, `phenom`, `eightfold_pcsx`, `greenhouse`, `workable`, `jibe`, `csod`, plus a generic Schema.org `JobPosting` **JSON-LD** adapter). |
| **`resilience.py`** | Typed failure taxonomy (`rate_limited_429`, `waf_challenge`, `upstream_5xx`, `transport_error`, `parser_mismatch`, `zero_result_regression`) + SQLite-persisted **half-open host & provider-quorum circuit breakers**. Parser mismatches never trip shared host circuits; a single half-open probe gates recovery after cooldown. |
| **`vacancy_archive.py`** | Immutable **SHA-256 content-addressed SQLite archive** storing raw inputs, parsed sections, active search profiles, and per-run decision observations — with offline ZIP export (`vacancies.csv`, `decisions.csv`, `source_checks.csv`, `runs.json`). |
| **`extractors.py`** | Pure-stdlib deterministic extraction of canonical fields (`locations[]`, `detected_locales[]` EN/FR/DE, `seniority`, `min_years`, `phd_required`, `workload_pct`, `work_mode`, `technologies[]`, `language_signals`, `citizenship_restriction_signal`) before any LLM call. |
| **`llm_judge.py`** | Two-tier batched LLM judge with a **deterministic QA validator gate** (`validate_evaluation`, `validate_batch`). Enforces schema, score-to-tier ranges, completeness, and hard deterministic guardrails; appends exact validator error feedback for up to 2 retries and **fails closed** into `llm_validation_failures` on persistent violations. |
| **`audit.py` + `.agents/skills/audit-runs/`** | Strictly **read-only** (`?mode=ro`) audit CLI that classifies error windows (`novel`, `regression`, `spike`, `known`, `resolved`), surfaces deterministic-vs-LLM disagreements, and **verifies Markdown digest URLs and board counts directly against immutable SQLite logs** (exit code `2` on unverified claims). |
| **`evals/`** | Offline **18-case multilingual gold benchmark** (EN/FR/DE) measuring Stage-1 eligibility precision/recall/F1, canonical extractor accuracy, and planted-error validator catch rate. |

---

## Quickstart

Requires **Python 3.10+** only (zero `pip install` needed for core execution, tests, evals, or auditing):

```bash
# 1. Run all unit tests
python3 -m unittest discover -p "test_*.py" -v

# 2. Run the offline multilingual gold evaluation benchmark
python3 -m evals.run_eval

# 3. Copy zero-PII example configs and inspect a single public board
cp examples/profiles.example.json profiles.json
cp examples/candidate.example.json cv_profile.json
python3 job_search.py --source swissquote --judge off --no-raw-payloads

# 4. Run the read-only audit & digest claim verifier
python3 audit.py --db data/jobs.sqlite --window-runs 24 --digest data/latest.md
```

---

## Verification & Offline Benchmark Results

Running `python3 -m evals.run_eval` and `python3 -m unittest discover -p "test_*.py"` offline:

- **Unit tests:** Full stdlib test suite covering ATS adapters, HTML/JSON-LD parsing, detail caching, SHA-256 archiving, host & provider circuit breakers, zero-result regression detection, validator-gated LLM retries, and read-only digest claim verification.
- **Gold eval suite (`evals/gold_postings.jsonl`, 18 multilingual EN/FR/DE postings):**
  - Stage-1 eligibility filter: **P = 1.000, R = 1.000, F1 = 1.000**
  - Canonical deterministic extractors: **126/126 (100.0%)**
  - Planted-error validator QA gate: **4/4 (100.0%) caught**

---

## Agentic Workflows

This repository is structured for safe collaboration with coding and auditing agents:
- [`AGENTS.md`](AGENTS.md) — engineering invariants, board-addition conventions, and verification commands.
- [`.agents/skills/audit-runs/SKILL.md`](.agents/skills/audit-runs/SKILL.md) — read-only run auditing and digest claim verification playbook.

---

## Acknowledgments

Several architectural patterns — declarative ATS board registries, shared host & provider-quorum circuit breaking with parser-failure isolation, deterministic canonical field extraction, validator-gated retry loops, and read-only agentic error-review routines — were inspired by the open-source [colophon-group/jobseek](https://github.com/colophon-group/jobseek) project (MIT License) and implemented independently here in zero-dependency Python + SQLite.
