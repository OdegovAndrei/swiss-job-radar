#!/usr/bin/env python3
"""Run the personal search once. Supports concurrent scraping, LLM judging, and Telegram digests."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile
from urllib.error import URLError

from adapters import DEFAULT_REGISTRY_PATH, load_board_specs
from criteria import assess, deduplicate_results, read_profiles
from email_ingest import fetch_email_alerts
from resilience import (
    RESILIENCE_SCHEMA,
    CircuitBreaker,
    classify_error,
    detect_zero_result_regression,
    record_error_event,
)
from llm_judge import (
    JUDGE_SCHEMA,
    TIER2_PROVIDERS,
    GeminiJudge,
    deep_judge_postings,
    effective_judgment,
    export_claude_queue,
    import_claude_judgments,
    judge_postings,
    load_cv_profile,
    trigger_claude_routine,
)
from notifier import (
    LANG_BADGE,
    TIER_BADGE,
    TelegramError,
    format_digest,
    resolve_telegram_credentials,
    send_telegram_messages,
)
from profile_sheet import ProfileSheetError, read_live_profiles
try:
    from prep_kit import generate_cloud_prep_briefs
except ImportError:
    generate_cloud_prep_briefs = None
from sources import BOARDS, Posting, PublicClient, enrich
from tracker_sheet import (
    GoogleSheetsClient,
    TrackerSheetError,
    load_posting_dates,
    read_tracker_state,
    sync_tracker_sheet,
)
from vacancy_archive import (
    SCHEMA as ARCHIVE_SCHEMA,
    RecordedClient,
    changes_for_run,
    compact,
    export_archive,
    parsed_fields,
    prepare_version,
    prune_database,
    save_version,
)


ROOT = Path(__file__).resolve().parent
FETCH_ERRORS = (URLError, TimeoutError, OSError, ValueError, KeyError, TypeError, AttributeError)
DETAIL_CACHE_TTL = timedelta(days=3)
SCHEMA = """
CREATE TABLE IF NOT EXISTS postings (
    source TEXT NOT NULL,
    posting_id TEXT NOT NULL,
    title TEXT NOT NULL,
    url TEXT NOT NULL,
    location TEXT NOT NULL,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    last_description TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (source, posting_id)
);
CREATE TABLE IF NOT EXISTS posting_details (
    source TEXT NOT NULL,
    posting_id TEXT NOT NULL,
    listing_signature TEXT NOT NULL,
    checked_at TEXT NOT NULL,
    snapshot TEXT NOT NULL,
    PRIMARY KEY (source, posting_id)
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY,
    started_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS source_checks (
    run_id INTEGER NOT NULL REFERENCES runs(id),
    source TEXT NOT NULL,
    status TEXT NOT NULL,
    seen INTEGER NOT NULL,
    new INTEGER NOT NULL,
    details_failed INTEGER NOT NULL,
    notes TEXT NOT NULL,
    PRIMARY KEY (run_id, source)
);
"""


def note(error):
    return " ".join(str(error).split())[:160]


def capture(client, fetch, profiles, saved_details):
    reader = RecordedClient(client)
    listings = {}
    for posting in fetch(reader):
        listings[posting.posting_id] = (posting, tuple(reader.responses[-1:]))
    rows = []
    errors = []
    refreshed = []
    versions = []
    reused = 0
    for posting, listing_input in listings.values():
        decisions = assess(posting, profiles)
        version = None
        fresh = False
        reader.responses.clear()
        if any(d.level == "unchecked" for d in decisions.values()):
            signature = json.dumps(asdict(posting), ensure_ascii=False, sort_keys=True)
            saved = saved_details.get(posting.posting_id)
            if saved is not None and saved[0] == signature:
                snapshot = json.loads(saved[1])
                posting = Posting(**snapshot.get("posting", snapshot))
                version = snapshot.get("archive_version")
                reused += 1
            else:
                try:
                    enriched = enrich(reader, posting)
                    if not enriched.body.strip():
                        raise ValueError("Empty posting description.")
                    posting = enriched
                    fresh = True
                except FETCH_ERRORS as error:
                    errors.append(note(error))
            decisions = assess(posting, profiles)
        prepared = None
        if not version:
            detail_input = tuple(reader.responses)
            prepared = prepare_version(
                posting,
                detail_input if posting.body else (),
                detail_input or listing_input,
                client=client,
            )
            version = prepared[0]
        if fresh:
            snapshot = {"posting": asdict(posting), "archive_version": version}
            refreshed.append((posting.source, posting.posting_id, signature, json.dumps(snapshot, ensure_ascii=False)))
        rows.append((posting, decisions))
        versions.append((version, prepared))
    return rows, errors, refreshed, reused, versions


def markdown(value):
    return "".join("\\" + c if c in "\\[]*_<>|" else c for c in " ".join(str(value).split()))


def run(
    database,
    profiles,
    client,
    *,
    sources=None,
    changes=None,
    workers=1,
    store_payloads=True,
    extra_boards=None,
    version_by_key=None,
    changed_keys=None,
    use_circuit_breaker=True,
    circuit_breaker=None,
    board_specs=None,
):
    selected_boards = {key: BOARDS[key] for key in (BOARDS if sources is None else sources)}
    if extra_boards:
        selected_boards.update(extra_boards)
    if board_specs is None:
        board_specs = load_board_specs() if DEFAULT_REGISTRY_PATH.is_file() else {}
    breaker = circuit_breaker or CircuitBreaker()
    started = datetime.now(timezone.utc)
    stamp = started.isoformat(timespec="seconds")
    checked_at = started.isoformat(timespec="microseconds")
    oldest_fresh = (started - DETAIL_CACHE_TTL).isoformat(timespec="microseconds")
    results = {}
    database.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(database, timeout=30)) as connection:
        connection.executescript(SCHEMA + ARCHIVE_SCHEMA + JUDGE_SCHEMA + RESILIENCE_SCHEMA)
        with connection:
            run_id = connection.execute("INSERT INTO runs(started_at) VALUES (?)", (stamp,)).lastrowid
            connection.execute("INSERT INTO archive_profiles VALUES (?, ?)", (run_id, compact(asdict(profiles))))

        saved_by_board = {}
        for key in selected_boards:
            saved_by_board[key] = {
                posting_id: (signature, snapshot)
                for posting_id, signature, snapshot in connection.execute(
                    "SELECT posting_id, listing_signature, snapshot FROM posting_details WHERE source = ? AND checked_at > ?",
                    (key, oldest_fresh),
                )
            }

        circuit_skipped = {}
        probe_keys_by_board = {}
        runnable_boards = {}
        for key, (name, fetch) in selected_boards.items():
            spec = board_specs.get(key)
            ckeys = spec.circuit_keys() if spec else []
            if use_circuit_breaker and ckeys:
                skip, reason, probe_keys = breaker.evaluate_gate(connection, ckeys, started)
                if skip:
                    circuit_skipped[key] = (name, reason, ckeys[0][0])
                    continue
                probe_keys_by_board[key] = probe_keys
            runnable_boards[key] = (name, fetch)

        def fetch_board(key, name, fetch):
            try:
                return key, name, capture(client, fetch, profiles, saved_by_board[key]), None
            except FETCH_ERRORS as error:
                return key, name, None, error

        captured_items = {}
        use_pool = workers > 1 and len(runnable_boards) > 1 and isinstance(client, PublicClient)
        if use_pool:
            with ThreadPoolExecutor(max_workers=min(workers, len(runnable_boards))) as pool:
                futures = [
                    pool.submit(fetch_board, key, name, fetch)
                    for key, (name, fetch) in runnable_boards.items()
                ]
                for future in as_completed(futures):
                    key, name, payload, error = future.result()
                    captured_items[key] = (name, payload, error)
        else:
            for key, (name, fetch) in runnable_boards.items():
                _, _, payload, error = fetch_board(key, name, fetch)
                captured_items[key] = (name, payload, error)

        # Persist in deterministic board order on the main thread.
        for key in selected_boards:
            spec = board_specs.get(key)
            ckeys = spec.circuit_keys() if spec else []
            primary_ckey = ckeys[0][0] if ckeys else ""
            if key in circuit_skipped:
                name, reason, ckey = circuit_skipped[key]
                with connection:
                    connection.execute(
                        "INSERT INTO source_checks VALUES (?, ?, ?, 0, 0, 0, ?)",
                        (run_id, key, "circuit open", reason),
                    )
                    record_error_event(
                        connection,
                        run_id=run_id,
                        source=key,
                        circuit_key=ckey,
                        error_class="circuit_open",
                        http_status=0,
                        detail=reason,
                        created_at=stamp,
                    )
                results[name] = ("circuit open", [], 0, reason)
                continue

            name, payload, error = captured_items[key]
            if error is not None:
                err_class, http_status = classify_error(error)
                err_note = note(error)
                if use_circuit_breaker and ckeys:
                    breaker.record_failure(
                        connection,
                        ckeys,
                        tenant=key,
                        error_class=err_class,
                        detail=err_note,
                        now=started,
                        probe_keys=probe_keys_by_board.get(key),
                    )
                with connection:
                    connection.execute(
                        "INSERT INTO source_checks VALUES (?, ?, ?, 0, 0, 0, ?)",
                        (run_id, key, "list error", f"[{err_class}] {err_note}"),
                    )
                    record_error_event(
                        connection,
                        run_id=run_id,
                        source=key,
                        circuit_key=primary_ckey,
                        error_class=err_class,
                        http_status=http_status,
                        detail=err_note,
                        created_at=stamp,
                    )
                results[name] = ("list error", [], 0, f"[{err_class}] {err_note}")
                continue
            rows, errors, refreshed, reused, versions = payload
            if use_circuit_breaker and ckeys:
                breaker.record_success(
                    connection,
                    ckeys,
                    started,
                    probe_keys=probe_keys_by_board.get(key),
                )
            regression = detect_zero_result_regression(connection, key, len(rows), current_run_id=run_id)
            statuses = "partial cards" if errors else "checked"
            activity = []
            if refreshed or reused:
                activity.append(f"Refreshed cards: {len(refreshed)}, reused from cache: {reused}.")
            if errors:
                activity.append(f"Cards without body: {len(errors)}.")
            if regression:
                activity.append(regression["detail"])
            summary = " ".join(activity)
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                prior = {
                    row[0]
                    for row in connection.execute("SELECT posting_id FROM postings WHERE source = ?", (key,))
                }
                prior_versions = dict(
                    connection.execute(
                        """
                        SELECT posting_id, version FROM archive_observations
                        WHERE source = ? AND run_id = (
                            SELECT MAX(run_id) FROM archive_observations WHERE source = ?
                        )
                        """,
                        (key, key),
                    )
                )
                connection.executemany(
                    """
                    INSERT INTO postings(source, posting_id, title, url, location, first_seen, last_seen, last_description)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(source, posting_id) DO UPDATE SET
                        first_seen = MIN(postings.first_seen, excluded.first_seen),
                        title = excluded.title, url = excluded.url, location = excluded.location,
                        last_seen = excluded.last_seen,
                        last_description = COALESCE(NULLIF(excluded.last_description, ''), postings.last_description)
                    WHERE excluded.last_seen >= postings.last_seen
                    """,
                    [(p.source, p.posting_id, p.title, p.url, p.location, stamp, stamp, p.body) for p, _ in rows],
                )
                connection.executemany(
                    """
                    INSERT INTO posting_details(source, posting_id, listing_signature, checked_at, snapshot)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(source, posting_id) DO UPDATE SET
                        listing_signature = excluded.listing_signature,
                        checked_at = excluded.checked_at,
                        snapshot = excluded.snapshot
                    WHERE excluded.checked_at > posting_details.checked_at
                    """,
                    [
                        (source, ident, signature, checked_at, snapshot)
                        for source, ident, signature, snapshot in refreshed
                    ],
                )
                for (posting, decisions), (version, prepared) in zip(rows, versions):
                    if prepared:
                        save_version(connection, posting, stamp, prepared, store_payloads=store_payloads)
                    connection.execute(
                        "INSERT INTO archive_observations VALUES (?, ?, ?, ?, ?, ?)",
                        (
                            run_id,
                            posting.source,
                            posting.posting_id,
                            version,
                            compact({profile_name: asdict(decision) for profile_name, decision in decisions.items()}),
                            compact(parsed_fields(posting, profiles)),
                        ),
                    )
                    pkey = f"{posting.source}:{posting.posting_id}"
                    if version_by_key is not None:
                        version_by_key[pkey] = version
                    is_new_or_updated = (
                        posting.posting_id not in prior
                        or (posting.posting_id in prior_versions and prior_versions[posting.posting_id] != version)
                    )
                    if changed_keys is not None and is_new_or_updated:
                        changed_keys.add(pkey)
                new = len({p.posting_id for p, _ in rows} - prior)
                notes = "\n".join([summary, *errors[:4]]).strip()
                connection.execute(
                    "INSERT INTO source_checks VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (run_id, key, statuses, len(rows), new, len(errors), notes),
                )
                if regression:
                    record_error_event(
                        connection,
                        run_id=run_id,
                        source=key,
                        circuit_key=primary_ckey,
                        error_class="zero_result_regression",
                        http_status=0,
                        detail=regression["detail"],
                        created_at=stamp,
                    )
            results[name] = (statuses, rows, new, summary)
        if changes is not None:
            changes.extend(changes_for_run(connection, run_id))
    return stamp, results


def report(stamp, results, *, changes=None, judgments=None, version_by_key=None, judge_stats=None,
           canonical_results=None, duplicates_collapsed=0):
    view_results = results if canonical_results is None else canonical_results
    lines = ["# Personal Job Search", "", f"Run timestamp (UTC) — {stamp}", ""]
    if duplicates_collapsed:
        lines += [f"Cross-board duplicates collapsed: {duplicates_collapsed} (direct employer boards prioritized).", ""]
    if judgments and version_by_key:
        lines += ["## AI Evaluation (Gemini + Tier-2 Deep Judge)", ""]
        if judge_stats:
            deep_part = ""
            if judge_stats.get("deep_judged") or judge_stats.get("deep_cached"):
                deep_part = (
                    f" Tier-2 Hydrogen-High: +{judge_stats.get('deep_judged', 0)} "
                    f"(cached: {judge_stats.get('deep_cached', 0)}, "
                    f"remaining: {judge_stats.get('deep_remaining', 0)})."
                )
            lines.append(
                f"Eligible candidates: {judge_stats.get('eligible', 0)}, "
                f"judged now: {judge_stats.get('judged_now', 0)}, "
                f"cached: {judge_stats.get('cached', 0)}, "
                f"remaining unjudged: {judge_stats.get('unjudged', 0)}." + deep_part
            )
            if judge_stats.get("errors"):
                lines.append(f"Judge warnings: {markdown('; '.join(judge_stats['errors']))}")
            lines.append("")
        for track_key, heading in (("internship", "Internship (AI)"), ("part_time", "Part-time (AI)")):
            hits = []
            for _, rows, _, _ in view_results.values():
                for posting, _ in rows:
                    version = version_by_key.get(f"{posting.source}:{posting.posting_id}")
                    provider, model, verdict = effective_judgment(judgments, version) if version else (None, "", None)
                    if not verdict:
                        continue
                    tv = verdict.get(track_key) or {}
                    tier = tv.get("tier")
                    if tier in {"strong", "worth_discussing", "stretch"}:
                        score = int(tv.get("score") or 0)
                        rank = (
                            {"strong": 0, "worth_discussing": 1, "stretch": 2}[tier],
                            0 if provider in TIER2_PROVIDERS else 1,
                            -score,
                            posting.title,
                        )
                        hits.append((rank, posting, tv, provider, model, verdict.get("deep_notes", "")))
            hits.sort(key=lambda item: item[0])
            lines += [f"### {heading}", ""]
            if not hits:
                lines += ["No matching postings from AI evaluation.", ""]
                continue
            for _, posting, tv, provider, model, deep_notes in hits:
                tier = tv.get("tier", "")
                icon = TIER_BADGE.get(tier, "")
                lang = LANG_BADGE.get(tv.get("language_ok", "unknown"), "")
                prov_label = "Hydrogen-High" if provider == "gemini_deep" else provider
                prov = f" · {prov_label}" if prov_label else ""
                lines.append(
                    f"- {icon} **{markdown(tier)} ({tv.get('score', 0)}/100)**{prov} · {lang} · "
                    f"[{markdown(posting.title)}]({posting.url})"
                )
                lines.append(
                    f"  · {markdown(posting.employer)} · {markdown(posting.location or 'CH?')} · "
                    f"{markdown(tv.get('reason', ''))}"
                )
                if tv.get("hr_question"):
                    lines.append(f"  · HR question: {markdown(tv['hr_question'])}")
                if provider in TIER2_PROVIDERS and deep_notes:
                    lines.append(f"  · {prov_label.capitalize() if prov_label != 'Hydrogen-High' else prov_label}: {markdown(deep_notes)}")
            lines.append("")

    if changes is not None:
        lines += ["## New and Changed", ""]
        if not changes:
            lines += ["No new matches or updates for your profiles in this run.", ""]
        ordered_changes = sorted(changes, key=lambda change: all(d["lower_priority"] for _, d, _ in change[4]))
        for label, employer, title, url, profiles in ordered_changes:
            lines.append(f"- **{label}** · {markdown(employer)} · [{markdown(title)}]({url})")
            for profile, decision, previous in profiles:
                status = decision["level"]
                if previous and previous != status:
                    status = f"{previous} → {status}"
                priority = " (manual review)" if decision["lower_priority"] else ""
                lines.append(f"  - {profile} · {markdown(status)}{priority} · {markdown(decision['reason'])}")
            lines.append("")
    lines += [
        "## Source Checks",
        "",
        "| Source | Status | Postings | New | Details |",
        "|---|---|---:|---:|---|",
    ]
    for name, (status, rows, new, notes) in results.items():
        lines.append(f"| {markdown(name)} | {status} | {len(rows)} | {new} | {markdown(notes)} |")
    for kind in ("Internship", "Part-time"):
        all_rows = [(p, decisions[kind]) for _, rows, _, _ in view_results.values() for p, decisions in rows]
        totals = Counter(d.level for p, d in all_rows)
        lines += ["", f"## {kind}", "", ", ".join(f"{status} — {count}" for status, count in sorted(totals.items())), ""]
        order = {"fit": 0, "discuss terms": 1, "discuss reduction": 2, "restricted": 3}
        candidates = [(p, d) for p, d in all_rows if d.level in order]
        for job, decision in sorted(
            candidates,
            key=lambda item: (
                item[1].level == "restricted",
                item[1].lower_priority,
                order[item[1].level],
                -item[1].score,
                item[0].title,
            ),
        ):
            priority = " · manual review" if decision.lower_priority else ""
            lines.append(f"- **{markdown(decision.level)}**{priority} · [{markdown(job.title)}]({job.url})")
            lines.append(f"  · {markdown(job.employer)} · #{markdown(job.posting_id)} · {markdown(decision.reason)}")
        if not candidates:
            lines.append("No matching postings with confirmed tasks in this run.")
    return "\n".join(lines) + "\n"


def save_output(path, contents):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as output:
        output.write(contents)
    Path(output.name).replace(path)


def decision_rows(results):
    return [
        {
            "source": posting.source,
            "id": posting.posting_id,
            "title": posting.title,
            "location": posting.location,
            "url": posting.url,
            "profile": profile,
            "status": decision.level,
            "reason": decision.reason,
            "lower_priority": decision.lower_priority,
        }
        for _, rows, _, _ in results.values()
        for posting, decisions in rows
        for profile, decision in decisions.items()
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    profiles_input = parser.add_mutually_exclusive_group()
    profiles_input.add_argument("--profiles", type=Path, help="JSON or CSV file with profile rows")
    profiles_input.add_argument("--profiles-sheet", help="Google Sheets ID containing a 'Profiles' tab")
    parser.add_argument("--check-profiles", action="store_true", help="Validate profiles without scraping boards")
    parser.add_argument("--database", type=Path, default=ROOT / "data" / "jobs.sqlite")
    parser.add_argument("--report", type=Path, help="Output Markdown report path")
    parser.add_argument(
        "--source",
        action="append",
        choices=tuple(BOARDS),
        help="Check only this source. Can be passed multiple times.",
    )
    parser.add_argument(
        "--exclude-source",
        action="append",
        choices=tuple(BOARDS),
        help="Skip this source (useful in cloud CI for datacenter-IP WAF portals). Repeatable.",
    )
    parser.add_argument("--workers", type=int, default=8, help="Concurrent worker threads for scraping")
    parser.add_argument("--no-raw-payloads", action="store_true", help="Skip raw HTML/JSON blobs in SQLite (compact cloud DB)")
    parser.add_argument(
        "--prune-days",
        type=int,
        default=0,
        help="Prune non-strong/worth_discussing postings unseen for > N days and collapse redundant hourly observations (0 = off)",
    )
    parser.add_argument("--include-email-alerts", action="store_true", help="Include IMAP email alert ingestion")
    parser.add_argument("--judge", choices=("off", "auto", "gemini"), default="off", help="Enable AI judging (Gemini + Claude queue)")
    parser.add_argument("--cv-profile", type=Path, default=ROOT / "cv_profile.json", help="Anonymized CV profile for AI judging")
    parser.add_argument("--max-judge-calls", type=int, help="Maximum Tier-1 Gemini batch calls per run")
    parser.add_argument(
        "--max-deep-judge-calls",
        type=int,
        default=3,
        help="Maximum Tier-2 Gemini 4 Hydrogen (high thinking) batch calls per run (0 to disable)",
    )
    parser.add_argument(
        "--import-claude-judgments",
        action="append",
        type=Path,
        help="Import Tier-2 verdicts from claude_judgments.json or codex_judgments.json (repeatable)",
    )
    parser.add_argument("--export-claude-queue", type=Path, help="Export deep-review queue for Claude Code Cloud Routine")
    parser.add_argument("--trigger-claude-webhook", action="store_true", help="Trigger Claude Cloud Routine webhook when queue is non-empty")
    parser.add_argument("--notify-telegram", action="store_true", help="Send HTML digest to Telegram")
    parser.add_argument("--notify-mode", choices=("changes", "always", "off"), default="changes")
    parser.add_argument("--tracker-sheet", help="Google Sheets spreadsheet ID for two-way Internship/Part-time tracker sync")
    parser.add_argument(
        "--tracker-min-tier",
        choices=("strong", "worth_discussing", "stretch"),
        default="worth_discussing",
        help="Minimum AI tier synced as new rows into the Google Sheets tracker",
    )
    parser.add_argument("--prep-dir", type=Path, help="Output directory for anonymized cloud Prep briefs (My Status = Prep)")
    parser.add_argument("--max-prep-calls", type=int, default=2, help="Maximum cloud Prep brief calls per run (0 to disable)")
    parser.add_argument("--decisions-json", type=Path, help="Export all decisions to JSON for manual review")
    parser.add_argument("--export-archive", type=Path, help="Export ZIP with CSV and JSONL without scraping")
    parser.add_argument("--archive-run", type=int, help="Export a single stored run ID")
    parser.add_argument("--include-inputs", action="store_true", help="Include raw archived site payloads in export")
    parser.add_argument("--archive-history", action="store_true", help="Export all stored versions and runs")
    args = parser.parse_args()

    if args.export_archive:
        try:
            export_archive(
                args.database,
                args.export_archive,
                run_id=args.archive_run,
                sources=args.source,
                include_inputs=args.include_inputs,
                history=args.archive_history,
            )
        except (OSError, ValueError, sqlite3.Error) as error:
            parser.exit(2, f"Archive export failed. {error}\n")
        print(args.export_archive.resolve())
        return 0
    if args.archive_run is not None or args.include_inputs or args.archive_history:
        parser.error("Archive export flags require --export-archive")

    sheet_id = args.profiles_sheet
    if not args.profiles and not sheet_id:
        sheet_id = os.environ.get("PERSONAL_JOB_SEARCH_PROFILE_SHEET_ID")
    try:
        profiles = read_live_profiles(sheet_id) if sheet_id else read_profiles(args.profiles or ROOT / "profiles.json")
    except (ProfileSheetError, OSError, ValueError, KeyError) as error:
        parser.exit(2, f"Failed to load profiles. Search aborted. {error}\n")
    if args.check_profiles:
        print(
            f"Profiles valid. Source: {'Google Sheets' if sheet_id else 'file'}. "
            f"Part-time limit: {profiles.max_hours} h/wk."
        )
        return 0

    claude_imported = 0
    claude_imported_versions = set()
    for judgments_path in args.import_claude_judgments or ():
        if judgments_path and judgments_path.is_file():
            args.database.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(args.database, timeout=30)) as conn:
                claude_imported += import_claude_judgments(
                    conn, judgments_path, imported_versions=claude_imported_versions
                )
    if claude_imported:
        print(f"Imported Tier-2 judgments: {claude_imported}")

    if args.source:
        source_slug = args.source[0] if len(set(args.source)) == 1 else "selected"
        default_report = f"latest-{source_slug}.md"
    else:
        default_report = "latest.md"
    report_path = args.report or ROOT / "data" / default_report

    extra_boards = None
    if args.include_email_alerts and os.environ.get("JOB_SEARCH_IMAP_USER") and os.environ.get("JOB_SEARCH_IMAP_PASS"):
        extra_boards = {"email_alerts": ("Email Alerts (IMAP)", lambda _client: iter(fetch_email_alerts()))}

    selected_sources = args.source
    if args.exclude_source:
        excluded = set(args.exclude_source)
        base_sources = selected_sources if selected_sources is not None else tuple(BOARDS)
        selected_sources = [key for key in base_sources if key not in excluded]

    tracker_sheet_id = (args.tracker_sheet or "").strip()
    tracker_client = None
    tracker_state = None
    if tracker_sheet_id:
        try:
            tracker_client = GoogleSheetsClient(tracker_sheet_id)
            tracker_state = read_tracker_state(tracker_client)
        except TrackerSheetError as err:
            print(f"Tracker sheet read skipped: {err}")
            tracker_client = None
            tracker_state = None

    changes = []
    version_by_key = {}
    changed_keys = set()
    stamp, results = run(
        args.database,
        profiles,
        PublicClient(),
        sources=selected_sources,
        changes=changes,
        workers=max(1, args.workers),
        store_payloads=not args.no_raw_payloads,
        extra_boards=extra_boards,
        version_by_key=version_by_key,
        changed_keys=changed_keys,
    )

    canonical_results, dedupe_stats = deduplicate_results(results)
    canonical_changes = [c for c in changes if c[3] not in dedupe_stats["shadowed_urls"]]
    canonical_changed_keys = changed_keys - dedupe_stats["shadowed_keys"]

    judgments = {}
    judge_stats = None
    claude_queued = 0
    cv_profile = None
    cv_hash = ""
    if args.judge != "off" and args.cv_profile.is_file():
        cv_profile, cv_hash = load_cv_profile(args.cv_profile)
        all_items = [
            (posting, decisions, version_by_key.get(f"{posting.source}:{posting.posting_id}", ""))
            for _, rows, _, _ in canonical_results.values()
            for posting, decisions in rows
        ]
        api_key = os.environ.get("GEMINI_API_KEY", "").strip() or os.environ.get("GOOGLE_API_KEY", "").strip()
        gemini_client = GeminiJudge(api_key) if api_key else None
        if args.judge == "gemini" and gemini_client is None:
            print("Warning: --judge gemini requested, but GEMINI_API_KEY is not set.")
        with closing(sqlite3.connect(args.database, timeout=30)) as conn:
            judgments, judge_stats = judge_postings(
                conn,
                all_items,
                profiles,
                cv_profile,
                cv_hash,
                judge=gemini_client,
                max_calls=args.max_judge_calls,
            )
            priority_keys = tracker_state.priority_keys() if tracker_state else None
            skip_keys = None
            if tracker_state:
                active_tiers_by_key = {}
                for posting, _, version in all_items:
                    if not version:
                        continue
                    _, _, verdict = effective_judgment(judgments, version)
                    if verdict:
                        pkey = f"{posting.source}:{posting.posting_id}"
                        active_tiers_by_key[pkey] = {
                            "internship": (verdict.get("internship") or {}).get("tier", ""),
                            "part_time": (verdict.get("part_time") or {}).get("tier", ""),
                        }
                skip_keys = tracker_state.ignored_keys_for_tier2(active_tiers_by_key)
            judgments, deep_stats = deep_judge_postings(
                conn,
                all_items,
                judgments,
                profiles,
                cv_profile,
                cv_hash,
                judge=gemini_client,
                changed_keys=canonical_changed_keys,
                priority_keys=priority_keys,
                skip_keys=skip_keys,
                max_calls=args.max_deep_judge_calls,
            )
            judge_stats.update(deep_stats)
        if args.export_claude_queue:
            claude_queued = export_claude_queue(all_items, judgments, profiles, cv_hash, args.export_claude_queue)
            print(f"Claude queue: {claude_queued} · {args.export_claude_queue.resolve()}")
            if args.trigger_claude_webhook and claude_queued > 0:
                ok, status = trigger_claude_routine(
                    os.environ.get("CLAUDE_ROUTINE_WEBHOOK_URL", "").strip(),
                    os.environ.get("CLAUDE_ROUTINE_TOKEN", "").strip(),
                    {"queued": claude_queued, "run_stamp": stamp},
                )
                print(f"Claude webhook: {'OK' if ok else 'SKIP/ERR'} ({status})")

    ready_preps = []
    if generate_cloud_prep_briefs and tracker_state and args.prep_dir and args.max_prep_calls > 0 and cv_profile is not None:
        api_key = os.environ.get("GEMINI_API_KEY", "").strip() or os.environ.get("GOOGLE_API_KEY", "").strip()
        with closing(sqlite3.connect(args.database, timeout=30)) as conn:
            ready_preps, prep_stats = generate_cloud_prep_briefs(
                conn,
                tracker_state,
                canonical_results=canonical_results,
                judgments=judgments,
                version_by_key=version_by_key,
                profiles=profiles,
                cv_profile=cv_profile,
                cv_hash=cv_hash,
                prep_dir=args.prep_dir,
                api_key=api_key,
                max_calls=args.max_prep_calls,
                stamp=stamp,
            )
        if prep_stats["generated"] or prep_stats["cached"] or prep_stats["errors"]:
            err_note = f" · warn: {prep_stats['errors'][0]}" if prep_stats["errors"] else ""
            print(f"Cloud prep briefs: +{prep_stats['generated']} ({prep_stats['cached']} cached){err_note}")

    closed_shortlist = []
    if tracker_client and tracker_state and judgments:
        try:
            with closing(sqlite3.connect(args.database, timeout=30)) as conn:
                posting_dates = load_posting_dates(conn)
            sync_result = sync_tracker_sheet(
                tracker_client,
                tracker_state,
                canonical_results=canonical_results,
                raw_results=results,
                judgments=judgments,
                version_by_key=version_by_key,
                posting_dates=posting_dates,
                stamp=stamp,
                shadowed_keys=dedupe_stats["shadowed_keys"],
                min_tier=args.tracker_min_tier,
            )
            closed_shortlist = sync_result.get("closed_shortlist") or []
            tab_parts = [
                f"{tab} (+{s['added']} new, ~{s['updated']} upd, {s['closed']} closed)"
                for tab, s in (sync_result.get("tabs") or {}).items()
            ]
            print("Tracker sheet: " + " · ".join(tab_parts))
        except TrackerSheetError as err:
            print(f"Tracker sheet sync skipped: {err}")

    save_output(
        report_path,
        report(
            stamp,
            results,
            changes=canonical_changes,
            judgments=judgments,
            version_by_key=version_by_key,
            judge_stats=judge_stats,
            canonical_results=canonical_results,
            duplicates_collapsed=dedupe_stats["duplicates_collapsed"],
        ),
    )
    if args.decisions_json:
        save_output(args.decisions_json, json.dumps(decision_rows(canonical_results), ensure_ascii=False, indent=2) + "\n")

    if args.prune_days and args.prune_days > 0:
        tracker_protected = set()
        if tracker_state:
            for statuses in tracker_state.status_by_track.values():
                for pkey, status in statuses.items():
                    if status not in {"ignored", "rejected", "archived", "not interested", "pass"}:
                        tracker_protected.add(pkey)
        with closing(sqlite3.connect(args.database, timeout=30)) as conn:
            prune_stats = prune_database(
                conn,
                retention_days=args.prune_days,
                protected_keys=tracker_protected,
            )
        print(
            f"Prune (>{args.prune_days}d): removed {prune_stats['postings_deleted']} postings, "
            f"{prune_stats['versions_deleted']} versions, {prune_stats['observations_deleted']} observations, "
            f"{prune_stats['judgments_deleted']} judgments "
            f"(protected forever: {prune_stats['protected_postings']})"
        )

    archive_path = args.database.with_suffix(".archive.zip")
    export_archive(args.database, archive_path)

    if args.notify_telegram and args.notify_mode != "off":
        suppressed_by_track = tracker_state.suppressed_by_track() if tracker_state else None
        chunks, noteworthy = format_digest(
            stamp,
            canonical_results,
            changes=canonical_changes,
            judgments=judgments,
            version_by_key=version_by_key,
            judge_stats=judge_stats,
            claude_imported=claude_imported,
            claude_queued=claude_queued,
            changed_keys=canonical_changed_keys,
            claude_imported_versions=claude_imported_versions,
            suppressed_by_track=suppressed_by_track,
            closed_shortlist=closed_shortlist,
            ready_preps=ready_preps,
        )
        if args.notify_mode == "always" or noteworthy:
            token, chat_id = resolve_telegram_credentials()
            if token and chat_id:
                try:
                    sent = send_telegram_messages(token, chat_id, chunks)
                    print(f"Telegram: sent {sent} message(s)")
                except TelegramError as err:
                    print(f"Telegram delivery error: {err}")
            else:
                print("Telegram: skipped (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set)")
        else:
            print("Telegram: skipped (no new noteworthy matches)")

    for name, (status, rows, new, _) in results.items():
        print(f"{name} · {status} · {len(rows)} checked · {new} new")
    print(report_path.resolve())
    print(f"Archive: {archive_path.resolve()}")
    return int(all(result[0] == "list error" for result in results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
