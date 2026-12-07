"""Typed failure taxonomy, SQLite half-open host/provider circuit breakers, and regression checks."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import re
import sqlite3
from statistics import median
from urllib.error import HTTPError, URLError


RESILIENCE_SCHEMA = """
CREATE TABLE IF NOT EXISTS host_circuits (
    circuit_key TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    failed_tenants TEXT NOT NULL DEFAULT '[]',
    state TEXT NOT NULL DEFAULT 'closed',
    opened_at TEXT NOT NULL DEFAULT '',
    open_until TEXT NOT NULL DEFAULT '',
    last_error_class TEXT NOT NULL DEFAULT '',
    last_error TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS source_error_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES runs(id),
    source TEXT NOT NULL,
    circuit_key TEXT NOT NULL DEFAULT '',
    error_class TEXT NOT NULL,
    http_status INTEGER NOT NULL DEFAULT 0,
    detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS source_error_events_run
    ON source_error_events(run_id, source);
CREATE INDEX IF NOT EXISTS source_error_events_class
    ON source_error_events(source, error_class, run_id);
"""

# Transient upstream classes that are allowed to advance a shared host/provider circuit.
# Parser / schema mismatches after a reachable response must NEVER trip a shared host circuit.
CIRCUIT_TRIPPING_CLASSES = frozenset(
    {
        "rate_limited_429",
        "waf_challenge",
        "upstream_5xx",
        "transport_error",
    }
)

WAF_PATTERNS = re.compile(
    r"cloudflare|just a moment|attention required|verify you are human|captcha|access denied|waf|bot challenge|akamai|imperva",
    re.I,
)
RATE_LIMIT_PATTERNS = re.compile(r"429|too many requests|rate limit|throttl", re.I)
HTTP_STATUS_RE = re.compile(r"\bHTTP\s+(?:Error\s+)?([1-5]\d{2})\b", re.I)


def classify_error(error: BaseException | str) -> tuple[str, int]:
    """Return (error_class, http_status) for a board fetch or parse failure."""
    if isinstance(error, HTTPError):
        status = int(getattr(error, "code", 0) or 0)
        message = str(error)
        if status == 429:
            return "rate_limited_429", status
        if status in (403, 503) and WAF_PATTERNS.search(message):
            return "waf_challenge", status
        if status == 403:
            return "waf_challenge", status
        if status == 303 or 500 <= status <= 599:
            return "upstream_5xx", status
        if status in (408, 425):
            return "transport_error", status
        return "http_4xx", status

    if isinstance(error, (TimeoutError, URLError, OSError)):
        message = str(error)
        if RATE_LIMIT_PATTERNS.search(message):
            return "rate_limited_429", 429
        if WAF_PATTERNS.search(message):
            return "waf_challenge", 403
        return "transport_error", 0

    if isinstance(error, (ValueError, KeyError, TypeError, AttributeError, json.JSONDecodeError)):
        message = str(error)
        if RATE_LIMIT_PATTERNS.search(message):
            return "rate_limited_429", 429
        if WAF_PATTERNS.search(message):
            return "waf_challenge", 403
        match = HTTP_STATUS_RE.search(message)
        if match:
            status = int(match.group(1))
            if status == 429:
                return "rate_limited_429", status
            if status == 303 or 500 <= status <= 599:
                return "upstream_5xx", status
            if status == 403:
                return "waf_challenge", status
        return "parser_mismatch", 0

    message = str(error)
    if RATE_LIMIT_PATTERNS.search(message):
        return "rate_limited_429", 429
    if WAF_PATTERNS.search(message):
        return "waf_challenge", 403
    return "unknown_error", 0


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def _parse_iso(value: str) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


class CircuitBreaker:
    """SQLite-persisted host and provider-quorum circuit breaker with half-open probing."""

    def __init__(
        self,
        *,
        host_threshold: int = 3,
        provider_tenant_quorum: int = 3,
        cooldown_minutes: int = 30,
    ):
        self.host_threshold = host_threshold
        self.provider_tenant_quorum = provider_tenant_quorum
        self.cooldown = timedelta(minutes=cooldown_minutes)

    def ensure_schema(self, connection: sqlite3.Connection) -> None:
        connection.executescript(RESILIENCE_SCHEMA)

    def evaluate_gate(
        self,
        connection: sqlite3.Connection,
        circuit_keys: list[tuple[str, str]],
        now: datetime,
    ) -> tuple[bool, str, list[str]]:
        """
        Inspect ordered [(circuit_key, kind), ...] for a board before making network calls.
        Returns (should_skip, reason, half_open_probe_keys).
        """
        probe_keys: list[str] = []
        for circuit_key, _kind in circuit_keys:
            if not circuit_key:
                continue
            row = connection.execute(
                "SELECT state, open_until, last_error_class FROM host_circuits WHERE circuit_key = ?",
                (circuit_key,),
            ).fetchone()
            if not row:
                continue
            state, open_until_raw, last_err_class = row
            open_until = _parse_iso(open_until_raw)
            if state == "open":
                if open_until is not None and now < open_until:
                    return (
                        True,
                        f"circuit_open ({circuit_key}: {last_err_class or 'transient'} until {open_until_raw})",
                        [],
                    )
                # Cooldown elapsed: admit exactly one half-open probe and keep siblings deferred.
                with connection:
                    connection.execute(
                        "UPDATE host_circuits SET state = 'half_open', updated_at = ? WHERE circuit_key = ?",
                        (_iso(now), circuit_key),
                    )
                probe_keys.append(circuit_key)
            elif state == "half_open":
                # Another board already holds the single half-open probe slot for this run.
                return (
                    True,
                    f"circuit_half_open_probe_busy ({circuit_key})",
                    [],
                )
        return False, "", probe_keys

    def record_success(
        self,
        connection: sqlite3.Connection,
        circuit_keys: list[tuple[str, str]],
        now: datetime,
        *,
        probe_keys: list[str] | None = None,
    ) -> None:
        probe_set = set(probe_keys or ())
        stamp = _iso(now)
        with connection:
            for circuit_key, kind in circuit_keys:
                if not circuit_key:
                    continue
                row = connection.execute(
                    "SELECT state FROM host_circuits WHERE circuit_key = ?",
                    (circuit_key,),
                ).fetchone()
                if not row:
                    continue
                state = row[0]
                # A late non-probe success cannot prematurely close an open/half-open circuit.
                if state in {"open", "half_open"} and circuit_key not in probe_set:
                    continue
                connection.execute(
                    """
                    UPDATE host_circuits
                    SET consecutive_failures = 0,
                        failed_tenants = '[]',
                        state = 'closed',
                        opened_at = '',
                        open_until = '',
                        updated_at = ?
                    WHERE circuit_key = ? AND kind = ?
                    """,
                    (stamp, circuit_key, kind),
                )

    def record_failure(
        self,
        connection: sqlite3.Connection,
        circuit_keys: list[tuple[str, str]],
        *,
        tenant: str,
        error_class: str,
        detail: str,
        now: datetime,
        probe_keys: list[str] | None = None,
    ) -> None:
        """Advance circuit state only for transient upstream failure classes."""
        if error_class not in CIRCUIT_TRIPPING_CLASSES:
            return
        probe_set = set(probe_keys or ())
        stamp = _iso(now)
        open_until = _iso(now + self.cooldown)
        trimmed = " ".join(detail.split())[:200]

        with connection:
            for circuit_key, kind in circuit_keys:
                if not circuit_key:
                    continue
                row = connection.execute(
                    "SELECT consecutive_failures, failed_tenants, state FROM host_circuits WHERE circuit_key = ?",
                    (circuit_key,),
                ).fetchone()
                prev_failures = int(row[0]) if row else 0
                try:
                    tenants = list(json.loads(row[1])) if row and row[1] else []
                except json.JSONDecodeError:
                    tenants = []
                prev_state = row[2] if row else "closed"

                if kind == "provider":
                    if tenant and tenant not in tenants:
                        tenants.append(tenant)
                    failures = len(tenants)
                    trip = failures >= self.provider_tenant_quorum or circuit_key in probe_set
                else:
                    failures = prev_failures + 1
                    if tenant and tenant not in tenants:
                        tenants.append(tenant)
                    trip = failures >= self.host_threshold or circuit_key in probe_set

                new_state = "open" if trip else prev_state
                opened_at = stamp if trip else ""
                until_val = open_until if trip else ""

                connection.execute(
                    """
                    INSERT INTO host_circuits(
                        circuit_key, kind, consecutive_failures, failed_tenants,
                        state, opened_at, open_until, last_error_class, last_error, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(circuit_key) DO UPDATE SET
                        consecutive_failures = excluded.consecutive_failures,
                        failed_tenants = excluded.failed_tenants,
                        state = excluded.state,
                        opened_at = CASE WHEN excluded.state = 'open' THEN excluded.opened_at ELSE host_circuits.opened_at END,
                        open_until = CASE WHEN excluded.state = 'open' THEN excluded.open_until ELSE host_circuits.open_until END,
                        last_error_class = excluded.last_error_class,
                        last_error = excluded.last_error,
                        updated_at = excluded.updated_at
                    """,
                    (
                        circuit_key,
                        kind,
                        failures,
                        json.dumps(tenants, ensure_ascii=False),
                        new_state,
                        opened_at,
                        until_val,
                        error_class,
                        trimmed,
                        stamp,
                    ),
                )


def record_error_event(
    connection: sqlite3.Connection,
    *,
    run_id: int,
    source: str,
    circuit_key: str,
    error_class: str,
    http_status: int,
    detail: str,
    created_at: str,
) -> None:
    connection.execute(
        """
        INSERT INTO source_error_events(run_id, source, circuit_key, error_class, http_status, detail, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (run_id, source, circuit_key, error_class, http_status, " ".join(detail.split())[:240], created_at),
    )


def detect_zero_result_regression(
    connection: sqlite3.Connection,
    source: str,
    current_seen: int,
    *,
    current_run_id: int,
    lookback_runs: int = 5,
    min_healthy_runs: int = 2,
    min_baseline_median: int = 5,
) -> dict | None:
    """Flag when a board with a stable non-empty baseline suddenly drops to zero postings."""
    if current_seen > 0:
        return None
    rows = connection.execute(
        """
        SELECT seen FROM source_checks
        WHERE source = ? AND run_id < ? AND status IN ('checked', 'partial cards') AND seen > 0
        ORDER BY run_id DESC
        LIMIT ?
        """,
        (source, current_run_id, lookback_runs),
    ).fetchall()
    counts = [int(r[0]) for r in rows]
    if len(counts) < min_healthy_runs:
        return None
    baseline = float(median(counts))
    if baseline < min_baseline_median:
        return None
    return {
        "source": source,
        "baseline_median": baseline,
        "recent_counts": counts,
        "detail": (
            f"Zero-result regression: returned 0 postings vs. recent healthy median "
            f"{baseline:.1f} (last {len(counts)} runs: {counts})."
        ),
    }


def list_open_circuits(connection: sqlite3.Connection, now: datetime | None = None) -> list[dict]:
    """Return currently open or half-open circuits for diagnostics and audit bundles."""
    rows = connection.execute(
        """
        SELECT circuit_key, kind, consecutive_failures, failed_tenants, state,
               opened_at, open_until, last_error_class, last_error, updated_at
        FROM host_circuits
        WHERE state != 'closed'
        ORDER BY circuit_key
        """
    ).fetchall()
    out = []
    for r in rows:
        try:
            tenants = json.loads(r[3]) if r[3] else []
        except json.JSONDecodeError:
            tenants = []
        expired = False
        if now is not None and r[6]:
            until_dt = _parse_iso(r[6])
            expired = bool(until_dt and now >= until_dt)
        out.append(
            {
                "circuit_key": r[0],
                "kind": r[1],
                "consecutive_failures": int(r[2]),
                "failed_tenants": tenants,
                "state": r[4],
                "opened_at": r[5],
                "open_until": r[6],
                "cooldown_expired": expired,
                "last_error_class": r[7],
                "last_error": r[8],
                "updated_at": r[9],
            }
        )
    return out
