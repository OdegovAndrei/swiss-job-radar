"""Two-way Google Sheets application tracker sync (reads user statuses, upserts AI verdicts safely)."""

from dataclasses import dataclass
import re
from urllib.parse import quote

from llm_judge import TIER2_PROVIDERS, effective_judgment
from sources import BOARDS, GEM_SOURCES


READ_WRITE_SCOPE = "https://www.googleapis.com/auth/spreadsheets"
SHEETS_API_BASE = "https://sheets.googleapis.com/v4/spreadsheets"

TRACK_TABS = (
    ("internship", "Internship"),
    ("part_time", "Part-time"),
)

STATUS_OPTIONS = ("New", "Shortlist", "Prep", "Applied", "Interview", "Offer", "Ignored")
IGNORED_STATUSES = frozenset({"ignored", "rejected", "archived", "not interested", "pass"})
PRIORITY_STATUSES = frozenset({"shortlist", "prep"})
SUPPRESS_ALERT_STATUSES = frozenset({"ignored", "rejected", "archived", "not interested", "pass", "applied", "interview", "offer"})

HUMAN_HEADERS = ("My Status", "Applied Date", "Follow-up", "My Notes")
MACHINE_HEADERS = (
    "Listing",
    "Tier",
    "Score",
    "Judge",
    "GEM",
    "Employer",
    "Role",
    "Location",
    "Lang",
    "Reason",
    "Deep Notes (H4)",
    "HR Question",
    "First Seen",
    "Last Seen",
    "URL",
    "Posting Key",
)
ALL_HEADERS = HUMAN_HEADERS + MACHINE_HEADERS
MACHINE_START_COL = "E"
MACHINE_END_COL = "T"
ALL_END_COL = "T"

LANG_LABELS = {
    "yes": "EN/OK",
    "stretch_fr": "FR B2?",
    "no": "FR/DE C1+",
    "unknown": "Unknown",
}
JUDGE_LABELS = {
    "gemini_deep": "H4",
    "claude": "Claude",
    "codex": "Codex",
    "gemini": "T1",
}
TIER_RANK = {
    "strong": 0,
    "worth_discussing": 1,
    "stretch": 2,
    "reject": 3,
}
MIN_TIER_ALLOWED = {
    "strong": frozenset({"strong"}),
    "worth_discussing": frozenset({"strong", "worth_discussing"}),
    "stretch": frozenset({"strong", "worth_discussing", "stretch"}),
}

# Column widths (px) for A..T when initializing a new tab.
COLUMN_WIDTHS = (
    115,  # A: My Status
    105,  # B: Applied Date
    105,  # C: Follow-up
    220,  # D: My Notes
    85,   # E: Listing
    125,  # F: Tier
    65,   # G: Score
    70,   # H: Judge
    60,   # I: GEM
    165,  # J: Employer
    290,  # K: Role
    150,  # L: Location
    90,   # M: Lang
    320,  # N: Reason
    360,  # O: Deep Notes (H4)
    300,  # P: HR Question
    95,   # Q: First Seen
    95,   # R: Last Seen
    220,  # S: URL
    185,  # T: Posting Key
)


class TrackerSheetError(RuntimeError):
    pass


@dataclass
class ExistingTrackerRow:
    row_number: int
    posting_key: str
    my_status: str
    listing: str
    first_seen: str
    machine_values: tuple


@dataclass
class TrackerState:
    rows_by_track: dict
    status_by_track: dict
    sheet_ids_by_tab: dict
    row_counts_by_tab: dict
    existing_headers_by_tab: dict
    next_row_by_tab: dict = None

    def priority_keys(self):
        """Keys marked Shortlist or Prep on any track jump to the front of Tier-2 Hydrogen High."""
        out = set()
        for statuses in self.status_by_track.values():
            for pkey, status in statuses.items():
                if status in PRIORITY_STATUSES:
                    out.add(pkey)
        return out

    def ignored_keys_for_tier2(self, active_tiers_by_key=None):
        """
        Keys that the user explicitly marked Ignored on every track where the role is relevant
        (or on every track where the role appears in the tracker).
        """
        all_keys = set()
        for statuses in self.status_by_track.values():
            all_keys.update(statuses)
        skipped = set()
        for pkey in all_keys:
            relevant_tracks = []
            if active_tiers_by_key and pkey in active_tiers_by_key:
                relevant_tracks = [
                    track
                    for track, tier in active_tiers_by_key[pkey].items()
                    if tier in {"strong", "worth_discussing"}
                ]
            if not relevant_tracks:
                relevant_tracks = [track for track, statuses in self.status_by_track.items() if pkey in statuses]
            if relevant_tracks and all(
                self.status_by_track.get(track, {}).get(pkey, "") in IGNORED_STATUSES
                for track in relevant_tracks
            ):
                skipped.add(pkey)
        return skipped

    def suppressed_by_track(self):
        """Per-track posting keys whose Telegram alerts should be suppressed (already handled by user)."""
        return {
            track: {pkey for pkey, status in statuses.items() if status in SUPPRESS_ALERT_STATUSES}
            for track, statuses in self.status_by_track.items()
        }


def validate_spreadsheet_id(spreadsheet_id):
    cleaned = str(spreadsheet_id or "").strip()
    if not cleaned or not re.fullmatch(r"[A-Za-z0-9_-]+", cleaned):
        raise TrackerSheetError("Provide a valid Google Sheets spreadsheet ID.")
    return cleaned


def normalize_status(value):
    return " ".join(str(value or "").strip().lower().split())


def safe_text_cell(value, *, max_len=None):
    text = " ".join(str(value or "").split())
    if max_len is not None and len(text) > max_len:
        text = text[: max_len - 1].rstrip() + "…"
    if text.startswith(("=", "+", "-", "@")):
        return "'" + text
    return text


def hyperlink_cell(url, title):
    clean_title = " ".join(str(title or "").split())[:220]
    clean_url = str(url or "").strip()
    if not clean_url.startswith(("https://", "http://")):
        return safe_text_cell(clean_title)
    safe_url = clean_url.replace('"', "%22")
    safe_title = clean_title.replace('"', '""')
    return f'=HYPERLINK("{safe_url}", "{safe_title}")'


def short_date(stamp):
    text = str(stamp or "").strip()
    return text[:10] if len(text) >= 10 else text


def date_text_cell(stamp):
    """Force ISO YYYY-MM-DD text under USER_ENTERED so Google Sheets does not convert to serial numbers."""
    day = short_date(stamp)
    return ("'" + day) if day else ""


def _quote_tab(tab_name):
    escaped = tab_name.replace("'", "''")
    return f"'{escaped}'"


class GoogleSheetsClient:
    """Thin Google Sheets API v4 REST client using ADC / Workload Identity Federation."""

    def __init__(self, spreadsheet_id, *, timeout=20):
        self.spreadsheet_id = validate_spreadsheet_id(spreadsheet_id)
        self.timeout = timeout
        self._session = None

    def _get_session(self):
        if self._session is not None:
            return self._session
        try:
            from google.auth import default
            from google.auth.exceptions import GoogleAuthError
            from google.auth.transport.requests import AuthorizedSession
        except ImportError as error:
            raise TrackerSheetError("Install google-auth[requests] to sync the Google Sheets tracker.") from error
        try:
            credentials, _ = default(scopes=[READ_WRITE_SCOPE])
            self._session = AuthorizedSession(credentials)
            return self._session
        except GoogleAuthError as error:
            raise TrackerSheetError("Missing valid Google credentials for the tracker spreadsheet.") from error

    def _request(self, method, path, *, params=None, json_body=None):
        try:
            from requests.exceptions import RequestException
        except ImportError as error:
            raise TrackerSheetError("Install google-auth[requests] to sync the Google Sheets tracker.") from error

        session = self._get_session()
        url = f"{SHEETS_API_BASE}/{self.spreadsheet_id}{path}"
        try:
            response = session.request(method, url, params=params, json=json_body, timeout=self.timeout)
            response.raise_for_status()
            return response.json() if response.content else {}
        except RequestException as error:
            resp = getattr(error, "response", None)
            code = resp.status_code if resp is not None else None
            if code in (401, 403):
                action = "write to" if method != "GET" else "read"
                raise TrackerSheetError(
                    f"Google Sheets denied permission to {action} the spreadsheet (HTTP {code}). "
                    "Share the sheet as Editor with your GCP service account (JOB_SEARCH_GOOGLE_READER)."
                ) from error
            if code == 404:
                raise TrackerSheetError(
                    f"Google Sheet '{self.spreadsheet_id}' was not found (HTTP 404). Verify the sheet ID."
                ) from error
            detail = ""
            if resp is not None:
                detail = f" (HTTP {code}: {' '.join(resp.text.split())[:160]})"
            raise TrackerSheetError(f"Google Sheets API {method} failed{detail}.") from error

    def get_spreadsheet_tabs(self):
        data = self._request("GET", "", params={"fields": "sheets.properties(sheetId,title,gridProperties(rowCount))"})
        tabs = {}
        row_counts = {}
        for sheet in data.get("sheets") or ():
            props = sheet.get("properties") or {}
            title = props.get("title")
            sheet_id = props.get("sheetId")
            grid = props.get("gridProperties") or {}
            if isinstance(title, str) and isinstance(sheet_id, int):
                tabs[title] = sheet_id
                row_counts[title] = int(grid.get("rowCount") or 1000)
        return tabs, row_counts

    def get_values(self, cell_range, *, render_option="FORMATTED_VALUE"):
        encoded = quote(cell_range, safe="")
        data = self._request("GET", f"/values/{encoded}", params={"valueRenderOption": render_option})
        return data.get("values") or []

    def batch_update_spreadsheet(self, requests):
        if not requests:
            return {}
        return self._request("POST", ":batchUpdate", json_body={"requests": requests})

    def batch_update_values(self, value_ranges, *, value_input_option="USER_ENTERED"):
        if not value_ranges:
            return {}
        return self._request(
            "POST",
            "/values:batchUpdate",
            json_body={"valueInputOption": value_input_option, "data": value_ranges},
        )


def _header_index(headers, name, default_idx):
    target = name.strip().lower()
    for idx, cell in enumerate(headers):
        if str(cell or "").strip().lower() == target:
            return idx
    return default_idx


def _cell(row, idx):
    return str(row[idx]).strip() if idx is not None and idx < len(row) else ""


def _parse_existing_tab(rows):
    """Parse existing sheet rows into {posting_key: ExistingTrackerRow}."""
    if not rows:
        return {}, False
    header = [str(c or "").strip() for c in rows[0]]
    has_header = bool(any(header))
    key_idx = _header_index(header, "Posting Key", len(ALL_HEADERS) - 1)
    status_idx = _header_index(header, "My Status", 0)
    listing_idx = _header_index(header, "Listing", 4)
    first_seen_idx = _header_index(header, "First Seen", 16)
    machine_start = len(HUMAN_HEADERS)
    machine_count = len(MACHINE_HEADERS)

    parsed = {}
    for row_number, raw_row in enumerate(rows[1:], start=2):
        pkey = _cell(raw_row, key_idx)
        if not pkey:
            continue
        padded = list(raw_row) + [""] * max(0, len(ALL_HEADERS) - len(raw_row))
        machine_slice = tuple(str(padded[machine_start + i] if machine_start + i < len(padded) else "") for i in range(machine_count))
        parsed[pkey] = ExistingTrackerRow(
            row_number=row_number,
            posting_key=pkey,
            my_status=normalize_status(_cell(raw_row, status_idx)),
            listing=_cell(raw_row, listing_idx) or "Open",
            first_seen=_cell(raw_row, first_seen_idx),
            machine_values=machine_slice,
        )
    return parsed, has_header


def read_tracker_state(client):
    """Read existing statuses and row positions from the Internship and Part-time tracker tabs."""
    tabs_info = client.get_spreadsheet_tabs()
    if isinstance(tabs_info, tuple):
        tabs, row_counts = tabs_info
    else:
        tabs, row_counts = tabs_info, {name: 1000 for name in tabs_info}
    rows_by_track = {}
    status_by_track = {}
    existing_headers_by_tab = {}
    next_row_by_tab = {}

    for track_key, tab_name in TRACK_TABS:
        if tab_name not in tabs:
            rows_by_track[track_key] = {}
            status_by_track[track_key] = {}
            existing_headers_by_tab[tab_name] = False
            next_row_by_tab[tab_name] = 2
            continue
        raw_rows = client.get_values(f"{_quote_tab(tab_name)}!A:{ALL_END_COL}", render_option="FORMULA")
        parsed, has_header = _parse_existing_tab(raw_rows)
        rows_by_track[track_key] = parsed
        status_by_track[track_key] = {pkey: row.my_status for pkey, row in parsed.items() if row.my_status}
        existing_headers_by_tab[tab_name] = has_header
        next_row_by_tab[tab_name] = max(len(raw_rows), 1) + 1

    return TrackerState(
        rows_by_track=rows_by_track,
        status_by_track=status_by_track,
        sheet_ids_by_tab=tabs,
        row_counts_by_tab=row_counts,
        existing_headers_by_tab=existing_headers_by_tab,
        next_row_by_tab=next_row_by_tab,
    )


def _tab_init_requests(sheet_id):
    """Build one-time formatting, freeze, filter, dropdown, and conditional formatting requests for a new tab."""
    num_cols = len(ALL_HEADERS)
    requests = [
        {
            "updateSheetProperties": {
                "properties": {
                    "sheetId": sheet_id,
                    "gridProperties": {"frozenRowCount": 1},
                },
                "fields": "gridProperties.frozenRowCount",
            }
        },
        {
            "repeatCell": {
                "range": {
                    "sheetId": sheet_id,
                    "startRowIndex": 0,
                    "endRowIndex": 1,
                    "startColumnIndex": 0,
                    "endColumnIndex": num_cols,
                },
                "cell": {
                    "userEnteredFormat": {
                        "backgroundColor": {"red": 0.14, "green": 0.2, "blue": 0.3},
                        "textFormat": {
                            "bold": True,
                            "foregroundColor": {"red": 1.0, "green": 1.0, "blue": 1.0},
                        },
                        "verticalAlignment": "MIDDLE",
                    }
                },
                "fields": "userEnteredFormat(backgroundColor,textFormat,verticalAlignment)",
            }
        },
        {
            "repeatCell": {
                "range": {
                    "sheetId": sheet_id,
                    "startRowIndex": 1,
                    "startColumnIndex": 0,
                    "endColumnIndex": num_cols,
                },
                "cell": {
                    "userEnteredFormat": {
                        "wrapStrategy": "WRAP",
                        "verticalAlignment": "TOP",
                    }
                },
                "fields": "userEnteredFormat(wrapStrategy,verticalAlignment)",
            }
        },
        {
            "setBasicFilter": {
                "filter": {
                    "range": {
                        "sheetId": sheet_id,
                        "startRowIndex": 0,
                        "startColumnIndex": 0,
                        "endColumnIndex": num_cols,
                    }
                }
            }
        },
        {
            "setDataValidation": {
                "range": {
                    "sheetId": sheet_id,
                    "startRowIndex": 1,
                    "startColumnIndex": 0,
                    "endColumnIndex": 1,
                },
                "rule": {
                    "condition": {
                        "type": "ONE_OF_LIST",
                        "values": [{"userEnteredValue": option} for option in STATUS_OPTIONS],
                    },
                    "showCustomUi": True,
                    "strict": False,
                },
            }
        },
    ]

    for col_idx, width in enumerate(COLUMN_WIDTHS):
        requests.append(
            {
                "updateDimensionProperties": {
                    "range": {
                        "sheetId": sheet_id,
                        "dimension": "COLUMNS",
                        "startIndex": col_idx,
                        "endIndex": col_idx + 1,
                    },
                    "properties": {"pixelSize": width},
                    "fields": "pixelSize",
                }
            }
        )

    # Subtle conditional formatting on My Status (col A), Listing (col E), and Tier (col F).
    cond_specs = [
        (0, 1, "TEXT_EQ", "Shortlist", {"red": 1.0, "green": 0.95, "blue": 0.78}, None),
        (0, 1, "TEXT_EQ", "Prep", {"red": 0.87, "green": 0.93, "blue": 1.0}, None),
        (0, 1, "TEXT_EQ", "Applied", {"red": 0.85, "green": 0.95, "blue": 0.86}, None),
        (0, 1, "TEXT_EQ", "Interview", {"red": 0.72, "green": 0.92, "blue": 0.78}, None),
        (0, 1, "TEXT_EQ", "Offer", {"red": 0.62, "green": 0.88, "blue": 0.7}, None),
        (0, 1, "TEXT_EQ", "Ignored", {"red": 0.93, "green": 0.93, "blue": 0.93}, {"red": 0.45, "green": 0.45, "blue": 0.45}),
        (4, 5, "TEXT_EQ", "Closed", {"red": 0.95, "green": 0.92, "blue": 0.92}, {"red": 0.5, "green": 0.35, "blue": 0.35}),
        (4, 5, "TEXT_EQ", "Duplicate", {"red": 0.93, "green": 0.93, "blue": 0.93}, {"red": 0.45, "green": 0.45, "blue": 0.45}),
        (5, 6, "TEXT_EQ", "strong", {"red": 0.86, "green": 0.96, "blue": 0.88}, None),
    ]
    for rule_idx, (start_col, end_col, cond_type, val, bg, fg) in enumerate(cond_specs):
        cell_fmt = {"backgroundColor": bg}
        if fg:
            cell_fmt["textFormat"] = {"foregroundColor": fg}
        requests.append(
            {
                "addConditionalFormatRule": {
                    "index": rule_idx,
                    "rule": {
                        "ranges": [
                            {
                                "sheetId": sheet_id,
                                "startRowIndex": 1,
                                "startColumnIndex": start_col,
                                "endColumnIndex": end_col,
                            }
                        ],
                        "booleanRule": {
                            "condition": {"type": cond_type, "values": [{"userEnteredValue": val}]},
                            "format": cell_fmt,
                        },
                    },
                }
            }
        )
    return requests


def _ensure_tabs(client, state):
    """Create missing Internship / Part-time tabs and initialize formatting once on brand-new/empty tabs."""
    missing = [tab_name for _, tab_name in TRACK_TABS if tab_name not in state.sheet_ids_by_tab]
    newly_created = set()
    if missing:
        resp = client.batch_update_spreadsheet(
            [{"addSheet": {"properties": {"title": tab_name}}} for tab_name in missing]
        )
        for reply in resp.get("replies") or ():
            props = (reply.get("addSheet") or {}).get("properties") or {}
            title = props.get("title")
            sheet_id = props.get("sheetId")
            if isinstance(title, str) and isinstance(sheet_id, int):
                state.sheet_ids_by_tab[title] = sheet_id
                state.row_counts_by_tab[title] = int((props.get("gridProperties") or {}).get("rowCount") or 1000)
                state.existing_headers_by_tab[title] = False
                newly_created.add(title)

    header_updates = []
    format_requests = []
    for _, tab_name in TRACK_TABS:
        if not state.existing_headers_by_tab.get(tab_name, False):
            header_updates.append(
                {
                    "range": f"{_quote_tab(tab_name)}!A1:{ALL_END_COL}1",
                    "values": [list(ALL_HEADERS)],
                }
            )
            sheet_id = state.sheet_ids_by_tab.get(tab_name)
            if sheet_id is not None:
                format_requests.extend(_tab_init_requests(sheet_id))
            state.existing_headers_by_tab[tab_name] = True

    if header_updates:
        client.batch_update_values(header_updates, value_input_option="RAW")
    if format_requests:
        client.batch_update_spreadsheet(format_requests)


def _machine_row_values(
    posting,
    track_verdict,
    *,
    provider,
    deep_notes,
    listing_status,
    first_seen,
    last_seen,
):
    pkey = f"{posting.source}:{posting.posting_id}"
    tier = str(track_verdict.get("tier") or "")
    score = int(track_verdict.get("score") or 0)
    judge_label = JUDGE_LABELS.get(provider, provider or "T1")
    gem_flag = "Yes" if posting.source in GEM_SOURCES else ""
    lang = LANG_LABELS.get(track_verdict.get("language_ok", "unknown"), "Unknown")
    reason = safe_text_cell(track_verdict.get("reason", ""), max_len=260)
    notes = safe_text_cell(deep_notes if provider in TIER2_PROVIDERS else "", max_len=340)
    hr_q = safe_text_cell(track_verdict.get("hr_question", ""), max_len=200)
    return [
        listing_status,
        tier,
        score,
        judge_label,
        gem_flag,
        safe_text_cell(posting.employer, max_len=100),
        hyperlink_cell(posting.url, posting.title),
        safe_text_cell(posting.location or "CH?", max_len=100),
        lang,
        reason,
        notes,
        hr_q,
        date_text_cell(first_seen),
        date_text_cell(last_seen),
        safe_text_cell(posting.url),
        safe_text_cell(pkey),
    ]


def _normalize_cell_for_compare(value):
    text = str(value)
    if text.startswith("'"):
        text = text[1:]
    # Normalize minor spacing differences Google Sheets may apply to HYPERLINK formulas.
    if text.startswith("=HYPERLINK("):
        text = re.sub(r'",\s*"', '","', text)
    return text


def _normalize_compare(values):
    return tuple(_normalize_cell_for_compare(v) for v in values)


def load_posting_dates(connection):
    """Load {source:posting_id: (first_seen, last_seen)} from jobs.sqlite."""
    dates = {}
    for source, posting_id, first_seen, last_seen in connection.execute(
        "SELECT source, posting_id, first_seen, last_seen FROM postings"
    ):
        dates[f"{source}:{posting_id}"] = (first_seen or "", last_seen or "")
    return dates


def sync_tracker_sheet(
    client,
    state,
    *,
    canonical_results,
    raw_results,
    judgments,
    version_by_key,
    posting_dates,
    stamp,
    shadowed_keys=None,
    min_tier="worth_discussing",
):
    """
    Upsert AI-evaluated postings into the Internship and Part-time Google Sheets tabs.

    - Never overwrites human columns A:D on existing rows.
    - Updates machine columns E:T only on rows whose values actually changed.
    - Appends newly qualifying rows sorted by (tier, Tier-2 first, score desc, GEM desc, title).
    - Marks vanished rows Closed (or Duplicate if shadowed) ONLY when their source was checked in this run.
    Returns summary dict including any Shortlist/Prep roles that just transitioned Open -> Closed.
    """
    allowed_tiers = MIN_TIER_ALLOWED.get(min_tier, MIN_TIER_ALLOWED["worth_discussing"])
    shadowed_keys = set(shadowed_keys or ())
    _ensure_tabs(client, state)

    # Identify source keys whose listing check succeeded in this run (avoid false Closed on list error or partial runs).
    board_name_to_key = {display_name: key for key, (display_name, _) in BOARDS.items()}
    checked_sources = set()
    for board_name, (status, rows, _, _) in raw_results.items():
        if status != "list error":
            mapped = board_name_to_key.get(board_name)
            if mapped:
                checked_sources.add(mapped)
            for posting, _ in rows:
                checked_sources.add(posting.source)

    active_by_key = {}
    for _, rows, _, _ in canonical_results.values():
        for posting, _ in rows:
            active_by_key[f"{posting.source}:{posting.posting_id}"] = posting

    value_updates = []
    resize_requests = []
    stats = {}
    closed_shortlist = []

    for track_key, tab_name in TRACK_TABS:
        existing_rows = state.rows_by_track.get(track_key) or {}
        next_row = max(
            (state.next_row_by_tab or {}).get(tab_name, 2),
            max((row.row_number for row in existing_rows.values()), default=1) + 1,
        )
        updated_count = 0
        closed_count = 0
        to_append = []

        # 1. Process all active canonical postings for this track.
        for pkey, posting in active_by_key.items():
            version = version_by_key.get(pkey)
            provider, _, verdict = effective_judgment(judgments, version) if version else (None, "", None)
            if not verdict:
                continue
            tv = verdict.get(track_key) or {}
            tier = str(tv.get("tier") or "")
            existing = existing_rows.get(pkey)
            if existing is None and tier not in allowed_tiers:
                continue

            db_first, db_last = posting_dates.get(pkey, (stamp, stamp))
            first_seen = (existing.first_seen if existing and existing.first_seen else db_first) or stamp
            last_seen = db_last or stamp
            machine_vals = _machine_row_values(
                posting,
                tv,
                provider=provider,
                deep_notes=verdict.get("deep_notes", ""),
                listing_status="Open",
                first_seen=first_seen,
                last_seen=last_seen,
            )

            if existing is not None:
                if _normalize_compare(machine_vals) != _normalize_compare(existing.machine_values):
                    r = existing.row_number
                    value_updates.append(
                        {
                            "range": f"{_quote_tab(tab_name)}!{MACHINE_START_COL}{r}:{MACHINE_END_COL}{r}",
                            "values": [machine_vals],
                        }
                    )
                    updated_count += 1
            else:
                score = int(tv.get("score") or 0)
                rank = (
                    TIER_RANK.get(tier, 9),
                    0 if provider in TIER2_PROVIDERS else 1,
                    -score,
                    0 if posting.source in GEM_SOURCES else 1,
                    posting.title.lower(),
                )
                full_row = ["New", "", "", ""] + machine_vals
                to_append.append((rank, full_row))

        # 2. Mark vanished rows as Closed or Duplicate if their source succeeded in this run.
        for pkey, existing in existing_rows.items():
            if pkey in active_by_key:
                continue
            source_key = pkey.split(":", 1)[0]
            if pkey in shadowed_keys:
                target_listing = "Duplicate"
            elif source_key in checked_sources:
                target_listing = "Closed"
            else:
                continue
            if existing.listing != target_listing:
                r = existing.row_number
                value_updates.append(
                    {
                        "range": f"{_quote_tab(tab_name)}!{MACHINE_START_COL}{r}",
                        "values": [[target_listing]],
                    }
                )
                closed_count += 1
                if target_listing == "Closed" and existing.my_status in PRIORITY_STATUSES:
                    # Extract Employer (col J -> machine index 5), Role (col K -> machine index 6), URL (col S -> machine index 14)
                    emp = existing.machine_values[5] if len(existing.machine_values) > 5 else ""
                    role_raw = existing.machine_values[6] if len(existing.machine_values) > 6 else pkey
                    url_val = existing.machine_values[14] if len(existing.machine_values) > 14 else ""
                    m_title = re.match(r'^=HYPERLINK\("[^"]*",\s*"(.*)"\)$', role_raw)
                    title = m_title.group(1).replace('""', '"') if m_title else role_raw
                    closed_shortlist.append((tab_name, emp, title, url_val))

        # 3. Append new rows in clean priority order.
        to_append.sort(key=lambda item: item[0])
        if to_append:
            end_row = next_row + len(to_append) - 1
            current_rows = state.row_counts_by_tab.get(tab_name, 1000)
            sheet_id = state.sheet_ids_by_tab.get(tab_name)
            if sheet_id is not None and end_row > current_rows:
                add_rows = (end_row - current_rows) + 200
                resize_requests.append(
                    {
                        "appendDimension": {
                            "sheetId": sheet_id,
                            "dimension": "ROWS",
                            "length": add_rows,
                        }
                    }
                )
                state.row_counts_by_tab[tab_name] = current_rows + add_rows
            value_updates.append(
                {
                    "range": f"{_quote_tab(tab_name)}!A{next_row}:{ALL_END_COL}{end_row}",
                    "values": [row for _, row in to_append],
                }
            )

        stats[tab_name] = {
            "added": len(to_append),
            "updated": updated_count,
            "closed": closed_count,
        }

    if resize_requests:
        client.batch_update_spreadsheet(resize_requests)
    if value_updates:
        client.batch_update_values(value_updates, value_input_option="USER_ENTERED")

    return {"tabs": stats, "closed_shortlist": closed_shortlist}
