# AGENTS.md — Repository Guide for Coding Agents

`swiss-job-radar` is a zero-dependency Python 3.10+ job monitoring, immutable SQLite archiving, deterministic extraction, validator-gated LLM evaluation, and read-only auditing pipeline for Swiss career boards.

## Engineering Invariants

1. **Zero external runtime dependencies:** Keep all core modules (`job_search.py`, `sources.py`, `adapters/`, `resilience.py`, `extractors.py`, `criteria.py`, `vacancy_archive.py`, `llm_judge.py`, `audit.py`, `notifier.py`, `evals/`, and tests) strictly Python 3.10+ standard library only.
2. **Never bypass access controls, WAFs, CAPTCHAs, or login walls.** Record transient upstream blocks as typed error classes (`waf_challenge`, `rate_limited_429`) and let `CircuitBreaker` defer affected hosts/providers cleanly.
3. **Parser isolation invariant:** `parser_mismatch` failures after a reachable HTTP response must never trip a shared host or provider circuit breaker.
4. **Fail-closed LLM QA gate:** Never write LLM evaluations that fail `validate_evaluation` / `validate_batch` into `llm_judgments`. Log persistent validation rejections into `llm_validation_failures`.
5. **Never commit personal PII, credentials, or private candidate profiles.** User configs (`profiles.json`, `cv_profile.json`) are gitignored; ship only synthetic examples under `examples/`.
6. **Read-only auditing:** All run inspection and digest claim verification in `audit.py` must open SQLite strictly with `?mode=ro`.

## Adding a New Board

- For shared ATS platforms (`smartrecruiters`, `workday`, `oracle_hcm`, `successfactors`, `radancy`, `phenom`, `phenom_widget`, `eightfold_pcsx`, `greenhouse`, `workable`, `jibe`, `csod`, `jsonld`), add a declarative entry to `boards.json` — no custom adapter boilerplate required.
- Always specify `host` and `provider` so host and provider-quorum circuit breakers protect shared upstream origins.

## Verification Commands

Run both checks before finishing any change:

```bash
python3 -m unittest discover -p "test_*.py" -v
python3 -m evals.run_eval
```

For read-only run auditing and digest claim verification, follow `.agents/skills/audit-runs/SKILL.md`:

```bash
python3 audit.py --db data/jobs.sqlite --window-runs 24 --digest data/latest.md --format markdown
```
