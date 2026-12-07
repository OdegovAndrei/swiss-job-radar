"""Preserve the input and decisions for reproducible job reviews."""

from contextlib import closing, ExitStack
import csv
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from io import TextIOWrapper
import json
from pathlib import Path
import re
from shutil import which
import sqlite3
from subprocess import run as run_command, SubprocessError
from tempfile import NamedTemporaryFile
from urllib.parse import parse_qs, urljoin, urlsplit
from zipfile import ZipFile, ZIP_DEFLATED
import zlib

from criteria import (location_matches, minimum_required_experience, required_doctorate, role_level, role_matches,
                      stated_duration, stated_hours, stated_start)
from extractors import extract_canonical_fields
from sources import Markup, lines, plain


SCHEMA = """
CREATE TABLE IF NOT EXISTS archive_versions (
    version TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    posting_id TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    posting TEXT NOT NULL,
    sections TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS archive_payloads (
    digest TEXT PRIMARY KEY,
    content BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS archive_inputs (
    version TEXT NOT NULL REFERENCES archive_versions(version),
    url TEXT NOT NULL,
    digest TEXT NOT NULL REFERENCES archive_payloads(digest),
    PRIMARY KEY (version, url, digest)
);
CREATE TABLE IF NOT EXISTS archive_observations (
    run_id INTEGER NOT NULL REFERENCES runs(id),
    source TEXT NOT NULL,
    posting_id TEXT NOT NULL,
    version TEXT NOT NULL REFERENCES archive_versions(version),
    decisions TEXT NOT NULL,
    fields TEXT NOT NULL,
    PRIMARY KEY (run_id, source, posting_id)
);
CREATE INDEX IF NOT EXISTS archive_observations_posting ON archive_observations(source, posting_id, run_id);
CREATE TABLE IF NOT EXISTS archive_profiles (
    run_id INTEGER PRIMARY KEY REFERENCES runs(id),
    settings TEXT NOT NULL
);
"""

SECTION_NAMES = {
    "companyDescription": "About the employer",
    "jobDescription": "Job description",
    "qualifications": "Qualifications",
    "additionalInformation": "Additional information",
    "ExternalDescriptionStr": "Job description",
    "ExternalResponsibilitiesStr": "Responsibilities",
    "ExternalQualificationsStr": "Qualifications",
    "CorporateDescriptionStr": "About the employer",
    "OrganizationDescriptionStr": "About the team",
}
ATTACHMENT = re.compile(r"cahier des charges|fiche de poste|description de poste|job description|job profile|job specification", re.I)


def compact(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      default=lambda value: value.isoformat() if isinstance(value, date) else str(value))


class RecordedClient:
    def __init__(self, client):
        self.client = client
        self.responses = []

    def get(self, url, **kwargs):
        raw = self.client.get(url, **kwargs)
        self.responses.append((url, raw))
        return raw

    def cookie(self, hostname, name):
        fn = getattr(self.client, "cookie", None)
        return fn(hostname, name) if callable(fn) else ""


def sections_for(posting, responses):
    sections = []
    if posting.body:
        sections.append(("Parsed text", posting.url, "text", posting.body))
    for url, raw in responses:
        if raw.lstrip().startswith("{"):
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                continue
            candidates = (data.get("jobAd") or {}).get("sections") or {}
            if posting.source == "elca" and data.get("items"):
                item = data["items"][0]
                candidates = {key: item.get(key) for key in SECTION_NAMES if key in item}
            for key, value in candidates.items():
                if isinstance(value, dict):
                    value = value.get("text", "")
                if isinstance(value, str) and (body := plain(value)):
                    sections.append((SECTION_NAMES.get(key, key), url, "text", body))
            continue
        if not raw.lstrip().startswith("<"):
            continue
        root = Markup(raw).root
        content = next((node for node in root.elements()
                        if set(node.attrs.get("class", "").split()) & {"job_description", "jobdescription"}), None)
        for node in (content or root).elements():
            if node.attrs.get("role") == "tabpanel" or "tab-pane" in node.attrs.get("class", "").split() or node.tag == "details":
                title_node = next((item for item in node.elements() if item.tag in {"summary", "h2", "h3", "h4"}), None)
                title = node.attrs.get("aria-label") or (lines(title_node) if title_node else "") or node.attrs.get("id", "")
                if (content or ATTACHMENT.search(title) or re.search(r"responsibilit|qualification|benefit|requirement", title, re.I)) and (body := lines(node)):
                    sections.append((title or "Posting section", url, "text", body))
        for link in (content or root).elements(tag="a"):
            href = link.attrs.get("href", "")
            target = urljoin(posting.url, href)
            if urlsplit(target).scheme != "https":
                continue
            title = lines(link)
            if "p_type=JOBDOC" in href or (ATTACHMENT.search(title) and urlsplit(target).path.lower().endswith(".pdf")):
                sections.append((title or "Posting document", target, "link only", ""))
            elif link.attrs.get("role") == "tab" and not href.startswith("#") and ATTACHMENT.search(title):
                sections.append((title, target, "link only", ""))
    return list(dict.fromkeys(sections))


def job_specification_pdf(posting, url):
    if posting.source not in {"chuv", "unige"}:
        return False
    card, attachment = urlsplit(posting.url), urlsplit(url)
    page_id = (parse_qs(card.query).get("p_web_page_id") or [card.path.rsplit("-", 1)[-1].split(".")[0]])[0]
    fields = parse_qs(attachment.query)
    return (attachment.scheme == "https" and attachment.netloc == card.netloc
            and attachment.path.endswith("/wd_portal.view_blob") and page_id.isdigit()
            and fields.get("p_web_page_id") == [page_id] and fields.get("p_type") == ["JOBDOC"])


def prepare_version(posting, detail_responses, listing_responses=(), *, client=None):
    snapshot = compact(asdict(posting))
    parts = sections_for(posting, detail_responses)
    documents = list(detail_responses or listing_responses)
    pdf_reader = which("pdftotext") if client is not None and hasattr(client, "get_pdf") else None
    for i, (name, url, status, _) in enumerate(parts):
        if status != "link only" or not pdf_reader or not job_specification_pdf(posting, url):
            continue
        try:
            binary = client.get_pdf(url)
            documents.append((url, binary))
            result = run_command([pdf_reader, "-layout", "-", "-"], input=binary, capture_output=True,
                                 check=True, timeout=15)
            body = result.stdout.decode("utf-8", errors="replace").replace("\f", "\n").strip()
            parts[i] = (name, url, "PDF text" if body else "PDF without text layer", body)
        except (OSError, ValueError, SubprocessError):
            parts[i] = (name, url, "unreadable", "")
    sections = compact(parts)
    version = sha256((snapshot + "\n" + sections).encode()).hexdigest()
    return version, snapshot, sections, documents


def save_version(connection, posting, captured_at, prepared, *, store_payloads=True):
    version, snapshot, sections, responses = prepared
    inserted = connection.execute("INSERT OR IGNORE INTO archive_versions VALUES (?, ?, ?, ?, ?, ?)",
                                  (version, posting.source, posting.posting_id, captured_at, snapshot, sections))
    if inserted.rowcount and store_payloads:
        for url, raw in responses:
            data = raw if isinstance(raw, bytes) else raw.encode()
            digest = sha256(data).hexdigest()
            connection.execute("INSERT OR IGNORE INTO archive_payloads VALUES (?, ?)", (digest, zlib.compress(data)))
            connection.execute("INSERT OR IGNORE INTO archive_inputs VALUES (?, ?, ?)", (version, url, digest))
    return version


def parsed_fields(posting, profiles):
    """Use the same extractors as the scorer, while retaining observed and unknown values."""
    text = posting.title + "\n" + posting.body
    start, start_quote = stated_start(text)
    duration, duration_quote = stated_duration(text)
    hours, hours_quote = stated_hours(text, profiles.max_hours)
    level, level_quote = role_level(posting)
    experience, experience_quote = minimum_required_experience(posting.body)
    doctorate = required_doctorate(posting.body)
    fields = [
        ("General", "Location", posting.location, ""),
        ("General", "Source format", posting.kind, ""),
        ("General", "Source work type", posting.work_type, ""),
        ("General", "Role level", {"early": "early", "middle": "middle", "senior": "senior"}.get(level, ""), level_quote),
        ("General", "Required minimum experience, years", experience if experience else "", experience_quote),
        ("General", "Mandatory PhD", "yes" if doctorate else "", doctorate),
        ("General", "Start date", start.isoformat() if start else "", start_quote),
        ("Internship", "Duration, months", "–".join(f"{number:g}" for number in dict.fromkeys(duration)) if duration else "", duration_quote),
        ("Part-time", f"Workload check up to {profiles.max_hours} h/wk", hours, hours_quote),
    ]
    for kind, roles, region in (("Internship", profiles.internship_roles, profiles.internship_region),
                                ("Part-time", profiles.part_time_roles, profiles.part_time_region)):
        matches, secondary = role_matches(posting, roles)
        fields.append((kind, "Role task matches", ", ".join(dict.fromkeys(term for _, term in matches.values())), secondary))
        fields.append((kind, "Region match", "yes" if location_matches(posting.location, region) else "clarify", posting.location))
    canonical = extract_canonical_fields(posting)
    fields.extend([
        ("Canonical", "Detected locales", ", ".join(canonical["detected_locales"]), ""),
        ("Canonical", "Seniority", canonical["seniority"], ""),
        ("Canonical", "Work mode", canonical["work_mode"], ""),
        ("Canonical", "Technologies", ", ".join(canonical["technologies"]), ""),
        ("Canonical", "Language signals", ", ".join(canonical["language_signals"]), ""),
    ])
    return fields


def observations(connection, run_id=None, sources=None, history=False):
    where, args = [], []
    if sources:
        where.append("o.source IN (" + ",".join("?" for _ in sources) + ")")
        args.extend(sources)
    if run_id is not None:
        where.append("o.run_id = ?")
        args.append(run_id)
    elif not history:
        where.append("o.run_id = (SELECT max(a.run_id) FROM archive_observations a WHERE a.source=o.source AND a.posting_id=o.posting_id)")
    query = """SELECT o.run_id, r.started_at, v.captured_at, o.version, v.posting, v.sections, o.fields, o.decisions
               FROM archive_observations o JOIN archive_versions v ON v.version=o.version
               JOIN runs r ON r.id=o.run_id"""
    if where:
        query += " WHERE " + " AND ".join(where)
    return connection.execute(query + " ORDER BY o.source, o.posting_id, o.run_id", args)


def changes_for_run(connection, run_id):
    candidates = {"fit", "discuss terms", "discuss reduction"}
    changes = []
    current = connection.execute("""
        SELECT o.source, o.posting_id, o.version, v.posting, o.decisions
        FROM archive_observations o JOIN archive_versions v USING (version)
        WHERE o.run_id = ?
        ORDER BY o.source, o.posting_id
    """, (run_id,))
    for source, posting_id, version, snapshot, decision_json in current:
        posting = json.loads(snapshot)
        if not posting["body"]:
            continue
        decisions = json.loads(decision_json)
        earlier = connection.execute("""
            SELECT o.version, v.posting, o.decisions
            FROM archive_observations o JOIN archive_versions v USING (version)
            WHERE o.source = ? AND o.posting_id = ? AND o.run_id < ?
            ORDER BY o.run_id DESC
        """, (source, posting_id, run_id))
        previous = next(((old_version, json.loads(old_decisions))
                         for old_version, old_posting, old_decisions in earlier if json.loads(old_posting)["body"]), None)
        old_version, old_decisions = previous if previous else (version, {})
        revised_card = old_version != version
        revised_decision = False
        profiles = []
        for profile, decision in decisions.items():
            old = old_decisions.get(profile)
            if decision["level"] not in candidates and (not old or old["level"] not in candidates):
                continue
            changed = bool(old and any(old[field] != decision[field] for field in ("level", "reason", "lower_priority")))
            revised_decision |= changed
            if revised_card or changed or old is None:
                profiles.append((profile, decision, old["level"] if old else None))
        if not profiles:
            continue
        if previous is None:
            label = "New match"
        elif revised_card and revised_decision:
            label = "Posting and decision updated"
        elif revised_card:
            label = "Posting updated"
        else:
            label = "Decision updated"
        changes.append((label, posting["employer"], posting["title"], posting["url"], profiles))
    return changes


def csv_cell(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


TABLE_HEADERS = {
    "vacancies.csv": ("ID", "Version", "Run", "Source", "Employer", "Title", "Location", "URL", "Captured UTC", "Text"),
    "texts.csv": ("ID", "Version", "Section", "Link", "Status", "Full text"),
    "fields.csv": ("ID", "Version", "Run", "Profile", "Field", "Value", "Evidence"),
    "decisions.csv": ("ID", "Version", "Run", "Profile", "Decision", "Reason", "Manual review"),
}


def export_archive(database, destination, *, run_id=None, sources=None, include_inputs=False, history=False):
    """Export consistently from SQLite, with no profile or employer network access."""
    destination = Path(destination)
    if not Path(database).is_file():
        raise ValueError("Archive database not found.")
    if destination.resolve() == Path(database).resolve():
        raise ValueError("Choose a separate ZIP file path for export.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=destination.parent, delete=False) as temp:
        temporary = Path(temp.name)
    try:
        with closing(sqlite3.connect(database)) as connection, ZipFile(temporary, "w", ZIP_DEFLATED) as bundle:
            connection.execute("BEGIN")
            with ExitStack() as files:
                tables = {}
                # Write the ZIP members sequentially. Temporary files keep export memory bounded.
                for name, headers in TABLE_HEADERS.items():
                    stream = files.enter_context(NamedTemporaryFile(mode="w+", encoding="utf-8-sig", newline=""))
                    writer = csv.writer(stream)
                    writer.writerow(headers)
                    tables[name] = stream, writer
                profiles = {}
                versions = set()
                with TextIOWrapper(bundle.open("vacancies.jsonl", "w"), encoding="utf-8") as output:
                    for run, started, captured, version, snapshot, sections, fields, decisions in observations(connection, run_id, sources, history):
                        card = json.loads(snapshot)
                        id_ = f"{card['source']}:{card['posting_id']}"
                        sections, fields, decisions = map(json.loads, (sections, fields, decisions))
                        if run not in profiles:
                            settings, = connection.execute("SELECT settings FROM archive_profiles WHERE run_id=?", (run,)).fetchone()
                            profiles[run] = {"run": run, "observed_at": started, "profiles": json.loads(settings)}
                        output.write(compact({"id": id_, "version": version, "run": run, "observed_at": started,
                                              "captured_at": captured, "vacancy": card,
                                              "sections": [dict(zip(("label", "url", "status", "text"), section)) for section in sections],
                                              "parsed_fields": [dict(zip(("profile", "field", "value", "evidence"), field)) for field in fields],
                                              "decisions": decisions}) + "\n")
                        tables["vacancies.csv"][1].writerow(map(csv_cell, (id_, version, run, card["source"], card["employer"],
                                                                          card["title"], card["location"], card["url"], captured,
                                                                          "saved" if card["body"] else "unavailable")))
                        if version not in versions:
                            versions.add(version)
                            for section in sections:
                                tables["texts.csv"][1].writerow(map(csv_cell, (id_, version, *section)))
                        for field in fields:
                            tables["fields.csv"][1].writerow(map(csv_cell, (id_, version, run, *field)))
                        for profile, d in decisions.items():
                            tables["decisions.csv"][1].writerow(map(csv_cell, (id_, version, run, profile, d["level"], d["reason"],
                                                                              "yes" if d["lower_priority"] else "")))
                bundle.writestr("runs.json", compact(list(profiles.values())))
                for name, (stream, _) in tables.items():
                    stream.flush()
                    bundle.write(stream.name, name)
                write_source_checks(connection, bundle, run_id, sources, history)
                if include_inputs:
                    write_inputs(connection, bundle, versions)
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


def write_source_checks(connection, bundle, run_id, sources, history):
    query = "SELECT run_id,source,status,seen,new,details_failed,notes FROM source_checks"
    where, arguments = [], []
    if run_id is not None:
        where.append("run_id = ?")
        arguments.append(run_id)
    elif not history:
        where.append("run_id = (SELECT max(a.run_id) FROM source_checks a WHERE a.source=source_checks.source)")
    if sources:
        where.append("source IN (" + ",".join("?" for _ in sources) + ")")
        arguments.extend(sources)
    if where:
        query += " WHERE " + " AND ".join(where)
    with TextIOWrapper(bundle.open("source_checks.csv", "w"), encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("Run", "Source", "Status", "Postings", "New", "Detail errors", "Details"))
        for row in connection.execute(query + " ORDER BY run_id, source", arguments):
            writer.writerow(map(csv_cell, row))


def write_inputs(connection, bundle, versions):
    written = {}
    with NamedTemporaryFile(mode="w+", encoding="utf-8-sig", newline="") as index:
        writer = csv.writer(index)
        writer.writerow(("Version", "Source URL", "Archive file"))
        for version in sorted(versions):
            for url, digest in connection.execute("SELECT url, digest FROM archive_inputs WHERE version = ?", (version,)):
                if digest not in written:
                    content, = connection.execute("SELECT content FROM archive_payloads WHERE digest = ?", (digest,)).fetchone()
                    raw = zlib.decompress(content)
                    path = f"inputs/{digest}.{'pdf' if raw.startswith(b'%PDF-') else 'txt'}"
                    bundle.writestr(path, raw)
                    written[digest] = path
                writer.writerow(map(csv_cell, (version, url, written[digest])))
        index.flush()
        bundle.write(index.name, "inputs.csv")


KEEP_FOREVER_TIERS = frozenset({"strong", "worth_discussing"})
_TIER2_PROVIDER_ORDER = ("claude", "codex", "gemini_deep")


def _protected_keys_from_judgments(connection):
    """Return {(source, posting_id)} whose effective AI verdict is strong or worth_discussing."""
    has_judgments = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='llm_judgments'"
    ).fetchone()
    if not has_judgments:
        return set(), set()

    # Map each version -> {provider: result_dict}
    by_version = {}
    for version, provider, raw in connection.execute(
        "SELECT version, provider, result_json FROM llm_judgments"
    ):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        by_version.setdefault(version, {})[provider] = data

    protected_versions = set()
    for version, providers in by_version.items():
        verdict = None
        for prov in (*_TIER2_PROVIDER_ORDER, "gemini"):
            if prov in providers:
                verdict = providers[prov]
                break
        if not isinstance(verdict, dict):
            continue
        tiers = {
            (verdict.get("internship") or {}).get("tier"),
            (verdict.get("part_time") or {}).get("tier"),
        }
        if tiers & KEEP_FOREVER_TIERS:
            protected_versions.add(version)

    if not protected_versions:
        return set(), set()

    protected_pairs = set()
    for version, source, posting_id in connection.execute(
        "SELECT version, source, posting_id FROM archive_versions"
    ):
        if version in protected_versions:
            protected_pairs.add((source, posting_id))
    return protected_pairs, protected_versions


def prune_database(connection, *, retention_days=14, protected_keys=None, now=None):
    """
    Keep all strong/worth_discussing (and tracker-protected) postings, versions, and judgments forever.
    Delete non-protected postings unseen for > retention_days, collapse redundant unchanged hourly
    archive_observations while preserving latest per source and change history, and VACUUM reclaimed space.
    """
    days = int(retention_days or 0)
    if days <= 0:
        return {
            "protected_postings": 0,
            "postings_deleted": 0,
            "versions_deleted": 0,
            "observations_deleted": 0,
            "judgments_deleted": 0,
            "runs_deleted": 0,
        }

    now_dt = now if isinstance(now, datetime) else datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    cutoff = (now_dt - timedelta(days=days)).isoformat(timespec="seconds")

    protected_pairs, _ = _protected_keys_from_judgments(connection)
    for pkey in protected_keys or ():
        if isinstance(pkey, tuple) and len(pkey) == 2:
            protected_pairs.add((str(pkey[0]), str(pkey[1])))
        elif isinstance(pkey, str) and ":" in pkey:
            src, pid = pkey.split(":", 1)
            protected_pairs.add((src, pid))

    has_judgments = bool(
        connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='llm_judgments'"
        ).fetchone()
    )
    has_posting_details = bool(
        connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='posting_details'"
        ).fetchone()
    )

    with connection:
        # 1. Identify non-protected postings unseen for > retention_days.
        stale_pairs = [
            (source, posting_id)
            for source, posting_id in connection.execute(
                "SELECT source, posting_id FROM postings WHERE last_seen < ?",
                (cutoff,),
            )
            if (source, posting_id) not in protected_pairs
        ]
        stale_set = set(stale_pairs)

        postings_deleted = 0
        observations_deleted = 0
        if stale_pairs:
            connection.executemany(
                "DELETE FROM postings WHERE source = ? AND posting_id = ?",
                stale_pairs,
            )
            postings_deleted = len(stale_pairs)
            if has_posting_details:
                connection.executemany(
                    "DELETE FROM posting_details WHERE source = ? AND posting_id = ?",
                    stale_pairs,
                )
            cur = connection.executemany(
                "DELETE FROM archive_observations WHERE source = ? AND posting_id = ?",
                stale_pairs,
            )
            observations_deleted += max(0, cur.rowcount)

        # Expire stale detail-cache rows older than retention_days regardless of protection.
        if has_posting_details:
            connection.execute("DELETE FROM posting_details WHERE checked_at < ?", (cutoff,))

        # 2. Collapse redundant consecutive unchanged archive_observations while always preserving:
        #    - every row in the latest run_id per source (required by prior_versions in job_search.py)
        #    - the latest observation per (source, posting_id)
        #    - for protected (strong/worth_discussing) postings: every distinct (version, decisions) transition forever
        #    - for non-protected postings: transitions only within the last retention_days
        latest_run_by_source = dict(
            connection.execute("SELECT source, MAX(run_id) FROM archive_observations GROUP BY source")
        )
        run_started_at = dict(connection.execute("SELECT id, started_at FROM runs"))
        obs_to_delete = []
        current_key = None
        group_rows = []

        def flush_group(rows):
            nonlocal obs_to_delete
            if len(rows) <= 1:
                return
            last_idx = len(rows) - 1
            pair = (rows[0][1], rows[0][2])
            is_protected = pair in protected_pairs
            prev_sig = None
            for idx, (run_id, source, posting_id, version, decisions) in enumerate(rows):
                sig = (version, decisions)
                is_latest_for_posting = idx == last_idx
                is_latest_for_source = run_id == latest_run_by_source.get(source)
                is_recent = (run_started_at.get(run_id) or "") >= cutoff
                is_transition = sig != prev_sig
                keep_transition = is_transition and (is_protected or is_recent)
                if is_latest_for_posting or is_latest_for_source or keep_transition:
                    prev_sig = sig
                else:
                    obs_to_delete.append((run_id, source, posting_id))

        for row in connection.execute(
            "SELECT run_id, source, posting_id, version, decisions "
            "FROM archive_observations ORDER BY source, posting_id, run_id"
        ):
            key = (row[1], row[2])
            if key != current_key:
                if group_rows:
                    flush_group(group_rows)
                current_key = key
                group_rows = [row]
            else:
                group_rows.append(row)
        if group_rows:
            flush_group(group_rows)

        if obs_to_delete:
            connection.executemany(
                "DELETE FROM archive_observations WHERE run_id = ? AND source = ? AND posting_id = ?",
                obs_to_delete,
            )
            observations_deleted += len(obs_to_delete)

        # 3. Delete archive_versions no longer tied to any protected posting or remaining observation.
        keep_versions = {
            row[0]
            for row in connection.execute("SELECT DISTINCT version FROM archive_observations")
        }
        if protected_pairs:
            for version, source, posting_id in connection.execute(
                "SELECT version, source, posting_id FROM archive_versions"
            ):
                if (source, posting_id) in protected_pairs:
                    keep_versions.add(version)

        all_versions = [
            row[0]
            for row in connection.execute("SELECT version FROM archive_versions")
        ]
        orphan_versions = [v for v in all_versions if v not in keep_versions]
        versions_deleted = 0
        judgments_deleted = 0
        if orphan_versions:
            connection.executemany(
                "DELETE FROM archive_inputs WHERE version = ?",
                [(v,) for v in orphan_versions],
            )
            if has_judgments:
                cur_j = connection.executemany(
                    "DELETE FROM llm_judgments WHERE version = ?",
                    [(v,) for v in orphan_versions],
                )
                judgments_deleted = max(0, cur_j.rowcount)
            cur_v = connection.executemany(
                "DELETE FROM archive_versions WHERE version = ?",
                [(v,) for v in orphan_versions],
            )
            versions_deleted = max(0, cur_v.rowcount)
            connection.execute(
                "DELETE FROM archive_payloads WHERE digest NOT IN (SELECT DISTINCT digest FROM archive_inputs)"
            )

        # Also clean up any llm_judgments whose version no longer exists in archive_versions.
        if has_judgments:
            cur_orphan_j = connection.execute(
                "DELETE FROM llm_judgments WHERE version NOT IN (SELECT version FROM archive_versions)"
            )
            judgments_deleted += max(0, cur_orphan_j.rowcount)

        # 4. Delete runs/source_checks/archive_profiles older than retention_days when unreferenced.
        referenced_runs = {
            row[0]
            for row in connection.execute("SELECT DISTINCT run_id FROM archive_observations")
        }
        old_runs = [
            row[0]
            for row in connection.execute("SELECT id FROM runs WHERE started_at < ?", (cutoff,))
            if row[0] not in referenced_runs
        ]
        runs_deleted = 0
        if old_runs:
            run_params = [(rid,) for rid in old_runs]
            connection.executemany("DELETE FROM source_checks WHERE run_id = ?", run_params)
            connection.executemany("DELETE FROM archive_profiles WHERE run_id = ?", run_params)
            connection.executemany("DELETE FROM runs WHERE id = ?", run_params)
            runs_deleted = len(old_runs)

    if any((postings_deleted, versions_deleted, observations_deleted, judgments_deleted, runs_deleted)):
        connection.execute("VACUUM")

    return {
        "protected_postings": len(protected_pairs),
        "postings_deleted": postings_deleted,
        "versions_deleted": versions_deleted,
        "observations_deleted": observations_deleted,
        "judgments_deleted": judgments_deleted,
        "runs_deleted": runs_deleted,
    }
