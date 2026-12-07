"""Optional Gmail/IMAP job-alert bridge for bot-blocked or auth-gated portals.

Set JOB_SEARCH_IMAP_USER and JOB_SEARCH_IMAP_PASS (a free Gmail App Password)
and route native alerts from Pictet, Richemont, Lombard Odier, jobup.ch, jobs.ch,
LinkedIn, Swissinterns, or emploi.unige.ch into the `JobAlerts` Gmail label.
"""

from datetime import datetime, timedelta, timezone
from email import message_from_bytes
from email.header import decode_header
from hashlib import sha256
import imaplib
import os
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sources import Markup, Posting, lines, plain


TRACKING_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "trk", "trkEmail", "refId", "trackingId", "midToken", "midSig", "lipi",
    "eid", "otpToken", "mc_cid", "mc_eid", "fbclid", "gclid",
}
JOB_LINK_HINT = re.compile(
    r"(?:job|jobs|career|careers|vacanc|position|offer|offre|emploi|stage|intern|postes|apply|"
    r"smartrecruiters|myworkdayjobs|successfactors|greenhouse|lever|ashby|jobup\.ch|jobs\.ch|"
    r"linkedin\.com/comm/jobs|linkedin\.com/jobs|swissinterns|talendo|unige\.ch)",
    re.I,
)
SKIP_LINK_HINT = re.compile(
    r"(?:unsubscribe|manage[_-]?alert|preferences|privacy|terms|settings|help|support|"
    r"facebook\.com|instagram\.com|twitter\.com|x\.com|youtube\.com|mailto:)",
    re.I,
)


def decode_mime_header(value):
    if not value:
        return ""
    parts = []
    for chunk, charset in decode_header(value):
        if isinstance(chunk, bytes):
            parts.append(chunk.decode(charset or "utf-8", errors="replace"))
        else:
            parts.append(str(chunk))
    return " ".join("".join(parts).split())


def canonical_url(url):
    parsed = urlsplit(url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    filtered = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True) if k not in TRACKING_PARAMS]
    return urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path, urlencode(filtered), ""))


def extract_email_parts(msg):
    html_parts, text_parts = [], []
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_disposition() == "attachment":
                continue
            ctype = part.get_content_type()
            payload = part.get_payload(decode=True)
            if not payload:
                continue
            charset = part.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace")
            if ctype == "text/html":
                html_parts.append(decoded)
            elif ctype == "text/plain":
                text_parts.append(decoded)
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace")
            if msg.get_content_type() == "text/html":
                html_parts.append(decoded)
            else:
                text_parts.append(decoded)
    return "\n".join(html_parts), "\n".join(text_parts)


def parse_alert_email(raw_bytes):
    """Extract Posting objects from a single job-alert email."""
    msg = message_from_bytes(raw_bytes)
    subject = decode_mime_header(msg.get("Subject", ""))
    sender = decode_mime_header(msg.get("From", ""))
    date_header = msg.get("Date", "")
    html_body, text_body = extract_email_parts(msg)
    full_text = plain(html_body) if html_body else text_body.strip()
    if not full_text:
        return []

    links = []
    seen_urls = set()
    if html_body:
        root = Markup(html_body).root
        for anchor in root.elements(tag="a"):
            href = canonical_url(anchor.attrs.get("href", ""))
            if not href or href in seen_urls or SKIP_LINK_HINT.search(href):
                continue
            anchor_text = " ".join(lines(anchor).split())
            if len(anchor_text) < 4 or SKIP_LINK_HINT.search(anchor_text):
                continue
            if JOB_LINK_HINT.search(href) or JOB_LINK_HINT.search(anchor_text):
                seen_urls.add(href)
                links.append((anchor_text[:160], href))

    employer = re.sub(r"<[^>]+>", "", sender).strip().strip('"') or "Email Alert"
    postings = []
    if links:
        for title, url in links[:20]:
            pid = sha256(url.encode("utf-8")).hexdigest()[:20]
            snippet = f"Email Alert Subject: {subject}\nSender: {sender}\nLink Label: {title}\n\n{full_text[:2800]}"
            postings.append(
                Posting(
                    source="email_alerts",
                    posting_id=pid,
                    title=title,
                    employer=employer[:80],
                    location="Switzerland",
                    url=url,
                    detail_url="",
                    body=snippet,
                    revision=date_header[:40],
                )
            )
    else:
        pid = sha256(f"{subject}\0{date_header}".encode("utf-8")).hexdigest()[:20]
        postings.append(
            Posting(
                source="email_alerts",
                posting_id=pid,
                title=subject[:160] or "Job Alert Email",
                employer=employer[:80],
                location="Switzerland",
                url=f"email://alert/{pid}",
                detail_url="",
                body=f"Email Alert Subject: {subject}\nSender: {sender}\n\n{full_text[:3500]}",
                revision=date_header[:40],
            )
        )
    return postings


def fetch_email_alerts(*, lookback_days=7):
    """Fetch recent alert emails via IMAP when JOB_SEARCH_IMAP_USER and JOB_SEARCH_IMAP_PASS are configured."""
    user = os.environ.get("JOB_SEARCH_IMAP_USER", "").strip()
    password = os.environ.get("JOB_SEARCH_IMAP_PASS", "").strip()
    if not user or not password:
        return []
    host = os.environ.get("JOB_SEARCH_IMAP_HOST", "imap.gmail.com").strip()
    mailbox = os.environ.get("JOB_SEARCH_IMAP_MAILBOX", "JobAlerts").strip()
    since = (datetime.now(timezone.utc) - timedelta(days=lookback_days)).strftime("%d-%b-%Y")

    results = {}
    with imaplib.IMAP4_SSL(host, 993, timeout=20) as client:
        client.login(user, password)
        status, _ = client.select(f'"{mailbox}"', readonly=True)
        if status != "OK":
            raise ValueError(f"IMAP mailbox {mailbox!r} not found")
        status, data = client.search(None, "SINCE", since)
        if status != "OK":
            return []
        ids = (data[0] or b"").split()[-50:]
        for msg_id in ids:
            status, fetched = client.fetch(msg_id, "(RFC822)")
            if status != "OK" or not fetched or not isinstance(fetched[0], tuple):
                continue
            for posting in parse_alert_email(fetched[0][1]):
                results[posting.posting_id] = posting
    return list(results.values())
