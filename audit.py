#!/usr/bin/env python3
"""Read-only SQLite audit, error-triage, and Markdown digest claim verification CLI.

Opens the SQLite archive strictly in read-only URI mode (`?mode=ro`) so auditing
can never mutate production state. Inspired by colophon-group/jobseek's error-review
routine and auditable AI release verification workflows.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
from urllib.parse import quote


URL_RE = re.compile(r"https?://[^\s)>\]\"']+")
BOARD_LINE_RE = re.compile(r"^\|\s*([^|]+?)\s*\|\s*(checked|partial cards|list error|circuit open)\s*\|\s*(\d+)\s*\|", re.M)


def open_readonly(database: Path) -> sqlite3.Connection:
    resolved = database.resolve()
    uri = f"file:{quote(str(resolved))}?mode=ro"
    return sqlite3.connect(uri, uri=True, timeout=15)


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (name,),
    ).fetchone()
    return row is not None


def _triage_class(curr_count: int, prev_count: int, *, error_class: str) -> str:
    if curr_count == 0 and prev_count > 0:
        return "resolved"
    if curr_count > 0 and prev_count == 0:
        return "regression" if error_class == "zero_result_regression" else "novel"
    if curr_count >= max(3, prev_count * 2):
        return "spike"
    return "known"


def verify_digest_claims(conn: sqlite3.Connection, digest_path: Path) -> dict:
    """Verify URLs and board counts claimed in a generated Markdown digest against SQLite."""
    text = digest_path.read_text(encoding="utf-8")
    claimed_urls = sorted(set(URL_RE.findall(text)))

    logged_urls = {
        row[0]
        for row in conn.execute("SELECT DISTINCT url FROM postings WHERE url != ''")
    }
    verified_urls = [u for u in claimed_urls if u in logged_urls]
    unverified_urls = [u for u in claimed_urls if u not in logged_urls]

    latest_run = conn.execute("SELECT MAX(id) FROM runs").fetchone()[0]
    board_mismatches = []
    board_claims_checked = 0
    if latest_run is not None:
        checks = {
            row[0].casefold(): (row[1], int(row[2]))
            for row in conn.execute(
                "SELECT source, status, seen FROM source_checks WHERE run_id = ?",
                (latest_run,),
            )
        }
        for match in BOARD_LINE_RE.finditer(text):
            board_label = match.group(1).strip()
            claimed_status = match.group(2).strip()
            claimed_seen = int(match.group(3))
            key = board_label.casefold()
            if key in checks:
                board_claims_checked += 1
                actual_status, actual_seen = checks[key]
                if (actual_status, actual_seen) != (claimed_status, claimed_seen):
                    board_mismatches.append(
                        {
                            "source": board_label,
                            "claimed": {"status": claimed_status, "seen": claimed_seen},
                            "logged": {"status": actual_status, "seen": actual_seen},
                        }
                    )

    return {
        "digest_file": str(digest_path),
        "latest_run_id": latest_run,
        "claimed_urls": len(claimed_urls),
        "verified_urls": len(verified_urls),
        "unverified_urls": unverified_urls[:20],
        "board_claims_checked": board_claims_checked,
        "board_mismatches": board_mismatches,
        "audit_passed": (len(unverified_urls) == 0 and len(board_mismatches) == 0),
    }


def build_audit_bundle(
    database: Path,
    *,
    window_runs: int = 24,
    digest_path: Path | None = None,
) -> dict:
    """Inspect immutable SQLite run logs read-only and emit a redacted diagnostic bundle."""
    with closing(open_readonly(database)) as conn:
        run_rows = conn.execute(
            "SELECT id, started_at FROM runs ORDER BY id DESC LIMIT ?",
            (window_runs * 2,),
        ).fetchall()
        curr_runs = run_rows[:window_runs]
        prev_runs = run_rows[window_runs : window_runs * 2]
        curr_ids = [int(r[0]) for r in curr_runs]
        prev_ids = [int(r[0]) for r in prev_runs]

        board_health = {}
        if curr_ids:
            ph = ",".join("?" for _ in curr_ids)
            rows = conn.execute(
                f"SELECT source, status, seen, details_failed FROM source_checks WHERE run_id IN ({ph})",
                curr_ids,
            ).fetchall()
            per_source = defaultdict(lambda: {"runs": 0, "ok": 0, "errors": 0, "circuit_open": 0, "seen_sum": 0})
            for source, status, seen, _failed in rows:
                s = per_source[source]
                s["runs"] += 1
                s["seen_sum"] += int(seen)
                if status in ("checked", "partial cards"):
                    s["ok"] += 1
                elif status == "circuit open":
                    s["circuit_open"] += 1
                else:
                    s["errors"] += 1
            for source, s in sorted(per_source.items()):
                board_health[source] = {
                    **s,
                    "success_rate": round(s["ok"] / s["runs"], 3) if s["runs"] else 0.0,
                }

        # Error triage across current vs previous window.
        triage_items = []
        if _table_exists(conn, "source_error_events") and curr_ids:
            curr_counts: Counter[tuple[str, str]] = Counter()
            prev_counts: Counter[tuple[str, str]] = Counter()
            sample_detail: dict[tuple[str, str], str] = {}

            ph_c = ",".join("?" for _ in curr_ids)
            for source, err_class, detail in conn.execute(
                f"SELECT source, error_class, detail FROM source_error_events WHERE run_id IN ({ph_c}) ORDER BY id DESC",
                curr_ids,
            ):
                curr_counts[(source, err_class)] += 1
                sample_detail.setdefault((source, err_class), detail[:180])

            if prev_ids:
                ph_p = ",".join("?" for _ in prev_ids)
                for source, err_class in conn.execute(
                    f"SELECT source, error_class FROM source_error_events WHERE run_id IN ({ph_p})",
                    prev_ids,
                ):
                    prev_counts[(source, err_class)] += 1

            for pair in sorted(set(curr_counts) | set(prev_counts)):
                source, err_class = pair
                c = curr_counts[pair]
                p = prev_counts[pair]
                triage_items.append(
                    {
                        "source": source,
                        "error_class": err_class,
                        "triage": _triage_class(c, p, error_class=err_class),
                        "current_window_count": c,
                        "previous_window_count": p,
                        "sample_detail": sample_detail.get(pair, ""),
                    }
                )

        open_circuits = []
        if _table_exists(conn, "host_circuits"):
            for row in conn.execute(
                """
                SELECT circuit_key, kind, consecutive_failures, state, open_until, last_error_class
                FROM host_circuits WHERE state != 'closed' ORDER BY circuit_key
                """
            ):
                open_circuits.append(
                    {
                        "circuit_key": row[0],
                        "kind": row[1],
                        "consecutive_failures": int(row[2]),
                        "state": row[3],
                        "open_until": row[4],
                        "last_error_class": row[5],
                    }
                )

        # Deterministic vs LLM agreement & validation rejection audit.
        validation_rejections = 0
        if _table_exists(conn, "llm_validation_failures"):
            validation_rejections = int(
                conn.execute("SELECT COUNT(*) FROM llm_validation_failures").fetchone()[0]
            )

        disagreements = []
        if _table_exists(conn, "llm_judgments") and _table_exists(conn, "archive_observations"):
            latest_obs = conn.execute(
                """
                SELECT o.source, o.posting_id, o.version, o.fields
                FROM archive_observations o
                WHERE o.run_id = (
                    SELECT MAX(a.run_id) FROM archive_observations a
                    WHERE a.source = o.source AND a.posting_id = o.posting_id
                )
                """
            ).fetchall()
            judgments_by_version = defaultdict(list)
            for version, provider, raw in conn.execute(
                "SELECT version, provider, result_json FROM llm_judgments"
            ):
                try:
                    judgments_by_version[version].append((provider, json.loads(raw)))
                except json.JSONDecodeError:
                    continue

            for source, pid, version, fields_raw in latest_obs:
                if version not in judgments_by_version:
                    continue
                try:
                    fields_list = json.loads(fields_raw)
                except json.JSONDecodeError:
                    continue
                field_map = {(r[0], r[1]): r[2] for r in fields_list if isinstance(r, list) and len(r) >= 3}
                phd = field_map.get(("General", "Mandatory PhD")) == "yes"
                min_exp = int(field_map.get(("General", "Required minimum experience, years")) or 0)
                level = str(field_map.get(("General", "Role level")) or "")
                for provider, verdict in judgments_by_version[version]:
                    for track in ("internship", "part_time"):
                        tier = ((verdict.get(track) or {}).get("tier") or "").lower()
                        if tier in ("strong", "worth_discussing") and (phd or min_exp >= 5 or level == "senior"):
                            disagreements.append(
                                {
                                    "posting_key": f"{source}:{pid}",
                                    "provider": provider,
                                    "track": track,
                                    "llm_tier": tier,
                                    "deterministic_flags": {
                                        "phd_required": phd,
                                        "min_years": min_exp,
                                        "role_level": level,
                                    },
                                }
                            )

        digest_audit = verify_digest_claims(conn, digest_path) if digest_path and digest_path.is_file() else None

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "database": str(database),
        "window_runs": len(curr_ids),
        "latest_run_id": curr_ids[0] if curr_ids else None,
        "latest_run_at": curr_runs[0][1] if curr_runs else "",
        "boards_observed": len(board_health),
        "degraded_boards": [
            {"source": k, **v} for k, v in board_health.items() if v["errors"] > 0 or v["circuit_open"] > 0
        ],
        "open_circuits": open_circuits,
        "error_triage": triage_items,
        "llm_audit": {
            "validation_rejections": validation_rejections,
            "deterministic_disagreements": disagreements[:30],
            "disagreement_count": len(disagreements),
        },
        "digest_verification": digest_audit,
    }


def format_markdown(bundle: dict) -> str:
    lines = [
        "# Pipeline Audit Report (Read-Only)",
        "",
        f"- **Generated:** `{bundle['generated_at']}`",
        f"- **Window:** last `{bundle['window_runs']}` runs (latest run `#{bundle['latest_run_id']}` at `{bundle['latest_run_at']}`)",
        f"- **Boards observed:** `{bundle['boards_observed']}` · **Degraded:** `{len(bundle['degraded_boards'])}` · **Open circuits:** `{len(bundle['open_circuits'])}`",
        f"- **LLM QA:** `{bundle['llm_audit']['validation_rejections']}` validator rejections · `{bundle['llm_audit']['disagreement_count']}` deterministic disagreements",
        "",
    ]
    if bundle["open_circuits"]:
        lines.append("## Open / Half-Open Circuits")
        lines.append("| Circuit | Kind | State | Failures | Error Class | Open Until |")
        lines.append("| :--- | :--- | :--- | ---: | :--- | :--- |")
        for c in bundle["open_circuits"]:
            lines.append(
                f"| `{c['circuit_key']}` | {c['kind']} | `{c['state']}` | {c['consecutive_failures']} | `{c['last_error_class']}` | `{c['open_until']}` |"
            )
        lines.append("")

    if bundle["error_triage"]:
        lines.append("## Error Triage (Current vs. Previous Window)")
        lines.append("| Triage | Source | Error Class | Current | Previous | Sample |")
        lines.append("| :--- | :--- | :--- | ---: | ---: | :--- |")
        for item in bundle["error_triage"]:
            detail = item["sample_detail"].replace("|", "\\|")
            lines.append(
                f"| **{item['triage']}** | `{item['source']}` | `{item['error_class']}` | {item['current_window_count']} | {item['previous_window_count']} | {detail} |"
            )
        lines.append("")
    else:
        lines.append("## Error Triage\nNo error events recorded in the audited window.\n")

    if bundle["digest_verification"] is not None:
        dv = bundle["digest_verification"]
        status = "PASS" if dv["audit_passed"] else "FAIL"
        lines.append(f"## Digest Claim Verification: **{status}**")
        lines.append(
            f"- URLs verified against SQLite `postings`: `{dv['verified_urls']}/{dv['claimed_urls']}`"
        )
        lines.append(
            f"- Board status rows verified against run `#{dv['latest_run_id']}`: `{dv['board_claims_checked']}` checked, `{len(dv['board_mismatches'])}` mismatches"
        )
        for u in dv["unverified_urls"]:
            lines.append(f"  - Unverified URL: `{u}`")
        for m in dv["board_mismatches"]:
            lines.append(f"  - Board mismatch `{m['source']}`: claimed `{m['claimed']}` vs logged `{m['logged']}`")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only SQLite pipeline audit and claim verification.")
    parser.add_argument("--db", type=Path, default=Path("data/jobs.sqlite"))
    parser.add_argument("--window-runs", type=int, default=24)
    parser.add_argument("--digest", type=Path, default=None, help="Optional Markdown digest to verify against SQLite")
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    args = parser.parse_args(argv)

    bundle = build_audit_bundle(args.db, window_runs=args.window_runs, digest_path=args.digest)
    if args.format == "json":
        print(json.dumps(bundle, indent=2, ensure_ascii=False))
    else:
        print(format_markdown(bundle))
    dv = bundle.get("digest_verification")
    if dv is not None and not dv["audit_passed"]:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
