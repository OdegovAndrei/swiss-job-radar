"""Reusable ATS monitor adapters wired to the declarative boards.json registry.

Supports 11 shared ATS families plus a generic Schema.org JobPosting JSON-LD adapter
(inspired by colophon-group/jobseek's modular monitor design), keeping stdlib-only Python.
"""

from __future__ import annotations

from hashlib import sha256
import re
from urllib.parse import urljoin


def jsonld_adapter(client, source: str, employer: str, url: str, *, swiss_only: bool = False):
    """Generic Schema.org JobPosting JSON-LD monitor for any career page."""
    import sources

    root = sources.Markup(client.get(url)).root
    seen = set()
    for item in sources.schema_postings(root):
        title = re.sub(r"\s+", " ", str(item.get("title") or "")).strip()
        if not title:
            continue
        link = urljoin(url, str(item.get("url") or url))
        ident_obj = item.get("identifier")
        if isinstance(ident_obj, dict):
            pid = str(ident_obj.get("value") or "").strip()
        elif isinstance(ident_obj, str):
            pid = ident_obj.strip()
        else:
            pid = ""
        if not pid:
            pid = sha256(f"{title}|{link}".encode("utf-8")).hexdigest()[:16]
        if pid in seen:
            continue
        seen.add(pid)
        location = sources.job_location(item, include_all=True, swiss_only=swiss_only)
        if swiss_only and not location:
            continue
        body = sources.plain(str(item.get("description") or ""))
        emp_type = item.get("employmentType")
        if isinstance(emp_type, list):
            kind = ", ".join(str(x) for x in emp_type if x)
        else:
            kind = str(emp_type or "")
        work_type = "Remote" if str(item.get("jobLocationType") or "").upper() == "TELECOMMUTE" else ""
        yield sources.Posting(
            source=source,
            posting_id=pid,
            title=title,
            employer=employer,
            location=location,
            url=link,
            detail_url=link,
            kind=kind,
            work_type=work_type,
            body=body,
        )


def build_adapter_callable(spec):
    """Build a standard `fetch(client) -> Iterator[Posting]` callable from a BoardSpec."""
    import sources

    adapter = spec.adapter
    key = spec.key
    p = spec.params

    if adapter == "smartrecruiters":
        return lambda client: sources.smart_postings(
            client, key, p["company"], p["employer"], p.get("country", "")
        )
    if adapter == "workday":
        return lambda client: sources.workday_jobs(
            client, key, p["employer"], p["host"], p["site"], facet_mode=p.get("facet_mode", "country")
        )
    if adapter == "oracle_hcm":
        return lambda client: sources.oracle_jobs(
            client,
            key,
            p["employer"],
            p["host"],
            p["site"],
            location_filter=p.get("location_filter", ""),
            lang=p.get("lang", "en"),
            size=int(p.get("size", 10)),
        )
    if adapter == "successfactors":
        return lambda client: sources.sap_category(client, p["url"], key, p["employer"])
    if adapter == "radancy":
        return lambda client: sources.radancy_jobs(
            client, key, p["employer"], p["listing"], page_in_path=bool(p.get("page_in_path", False))
        )
    if adapter == "phenom":
        return lambda client: sources.phenom_jobs(
            client, key, p["employer"], p["base"], landing=bool(p.get("landing", False))
        )
    if adapter == "phenom_widget":
        return lambda client: sources.phenom_widgets_jobs(
            client,
            key,
            p["employer"],
            p["host"],
            lang=p["lang"],
            country=p["country"],
            path_prefix=p["path_prefix"],
        )
    if adapter == "eightfold_pcsx":
        return lambda client: sources.eightfold_pcsx_jobs(
            client, key, p["employer"], p["host"], p["domain"]
        )
    if adapter == "greenhouse":
        return lambda client: sources.greenhouse_jobs(
            client, key, p["employer"], p["slug"], board_host=p.get("board_host", "job-boards.greenhouse.io")
        )
    if adapter == "workable":
        return lambda client: sources.workable_jobs(client, key, p["employer"], p["slug"])
    if adapter == "jibe":
        return lambda client: sources.jibe_jobs(
            client, key, p["employer"], p["host"], path_prefix=p.get("path_prefix", "")
        )
    if adapter == "csod":
        return lambda client: sources.csod_jobs(
            client, key, p["employer"], p["host"], p["api_host"], site_id=int(p["site_id"]), corp=p["corp"]
        )
    if adapter == "jsonld":
        return lambda client: jsonld_adapter(
            client, key, p["employer"], p["url"], swiss_only=bool(p.get("swiss_only", False))
        )
    if adapter == "custom":
        fn = getattr(sources, key, None)
        if callable(fn):
            return fn
    raise ValueError(f"Unsupported adapter '{adapter}' for board '{key}'")
