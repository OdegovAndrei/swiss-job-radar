"""Outbound Telegram HTML digest delivery (safe alongside local-radar long polling)."""

from html import escape
import json
import os
import platform
import subprocess
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from llm_judge import effective_judgment


KEYCHAIN_SERVICE = "job-radar-telegram-token"
KEYCHAIN_ACCOUNT = "job-radar"
DEFAULT_LOCAL_CHAT_ID = ""
MAX_MESSAGE_CHARS = 3900

LANG_BADGE = {
    "yes": "🇬🇧 EN/OK",
    "stretch_fr": "🇫🇷 FR B2?",
    "no": "🚫 FR/DE C1+",
    "unknown": "🌐 Lang?",
}
TIER_BADGE = {
    "strong": "🔥",
    "worth_discussing": "🟡",
    "stretch": "⚪",
}


class TelegramError(RuntimeError):
    pass


def resolve_telegram_credentials(*, allow_keychain=True):
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token and allow_keychain and platform.system() == "Darwin":
        try:
            proc = subprocess.run(
                [
                    "security",
                    "find-generic-password",
                    "-s",
                    os.environ.get("TELEGRAM_KEYCHAIN_SERVICE", KEYCHAIN_SERVICE),
                    "-a",
                    os.environ.get("TELEGRAM_KEYCHAIN_ACCOUNT", KEYCHAIN_ACCOUNT),
                    "-w",
                ],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                token = proc.stdout.strip()
                if not chat_id:
                    chat_id = DEFAULT_LOCAL_CHAT_ID
        except OSError:
            pass
    return token, chat_id


def chunk_html_lines(lines, limit=MAX_MESSAGE_CHARS):
    chunks = []
    current = []
    size = 0
    for line in lines:
        add = len(line) + (1 if current else 0)
        if current and size + add > limit:
            chunks.append("\n".join(current))
            current = [line]
            size = len(line)
        else:
            current.append(line)
            size += add
    if current:
        chunks.append("\n".join(current))
    return chunks


def _format_candidate_block(posting, track_verdict, *, provider, label="", deep_notes=""):
    tier = track_verdict.get("tier", "")
    icon = TIER_BADGE.get(tier, "•")
    score = track_verdict.get("score")
    score_part = f" ({score}/100)" if isinstance(score, int) else ""
    lang = LANG_BADGE.get(track_verdict.get("language_ok", "unknown"), "")
    tag = f" [{escape(label)}]" if label else ""
    prov_badges = {"claude": " 🧠Claude", "codex": " 🧠Codex", "gemini_deep": " 🧠H4"}
    prov = prov_badges.get(provider, "")
    title = escape(posting.title)
    employer = escape(posting.employer)
    loc = escape(posting.location or "CH?")
    url = escape(posting.url, quote=True)
    reason = escape((track_verdict.get("reason") or "").strip())
    question = escape((track_verdict.get("hr_question") or "").strip())

    out = [f'{icon} <a href="{url}"><b>{title}</b></a>{score_part}{prov}{tag}']
    out.append(f"   {employer} · {loc} · {lang}")
    if reason:
        out.append(f"   {reason}")
    if question:
        out.append(f"   ❓ <i>{question}</i>")
    if deep_notes:
        out.append(f"   📝 {escape(deep_notes.strip()[:300])}")
    return "\n".join(out)


def _format_regex_block(posting, decision, *, label=""):
    icon = "🔥" if decision.level == "fit" else "🟡"
    tag = f" [{escape(label)}]" if label else ""
    title = escape(posting.title)
    employer = escape(posting.employer)
    loc = escape(posting.location or "CH?")
    url = escape(posting.url, quote=True)
    reason = escape(decision.reason[:260])
    return (
        f'{icon} <a href="{url}"><b>{title}</b></a> · {escape(decision.level)}{tag}\n'
        f"   {employer} · {loc}\n"
        f"   {reason}"
    )


def format_digest(
    stamp,
    results,
    *,
    changes=None,
    judgments=None,
    version_by_key=None,
    judge_stats=None,
    claude_imported=0,
    claude_queued=0,
    changed_keys=None,
    claude_imported_versions=None,
    suppressed_by_track=None,
    closed_shortlist=None,
    ready_preps=None,
    max_per_track=12,
):
    """Build concise HTML Telegram digest lines and a boolean indicating noteworthy activity."""
    judgments = judgments or {}
    version_by_key = version_by_key or {}
    changed_keys = set(changed_keys or ())
    claude_imported_versions = set(claude_imported_versions or ())
    suppressed_by_track = suppressed_by_track or {}
    closed_shortlist = list(closed_shortlist or ())
    ready_preps = list(ready_preps or ())
    change_labels = {}
    for label, _, _, url, _ in (changes or ()):
        change_labels[url] = label

    failed_sources = [
        (name, status, notes)
        for name, (status, _, _, notes) in results.items()
        if status == "list error"
    ]
    total_boards = len(results)
    ok_boards = total_boards - len(failed_sources)
    total_cards = sum(len(rows) for _, rows, _, _ in results.values())
    total_new = sum(new for _, _, new, _ in results.values())

    internship_hits = []
    part_time_hits = []
    for _, rows, _, _ in results.values():
        for posting, decisions in rows:
            key = f"{posting.source}:{posting.posting_id}"
            version = version_by_key.get(key)
            is_changed = (not changed_keys) or (key in changed_keys) or (posting.url in change_labels)
            provider, _, verdict = effective_judgment(judgments, version) if version else (None, "", None)
            label = change_labels.get(posting.url, "New" if key in changed_keys else "")

            if verdict:
                deep_notes = verdict.get("deep_notes", "") if provider in {"claude", "codex", "gemini_deep"} else ""
                is_fresh_external_tier2 = provider in {"claude", "codex"} and version in claude_imported_versions
                for track_key, bucket in (("internship", internship_hits), ("part_time", part_time_hits)):
                    if key in suppressed_by_track.get(track_key, ()):
                        continue
                    tv = verdict.get(track_key) or {}
                    tier = tv.get("tier")
                    if tier in {"strong", "worth_discussing"} and (is_changed or is_fresh_external_tier2):
                        score = int(tv.get("score") or 0)
                        rank = (
                            0 if tier == "strong" else 1,
                            0 if provider in {"claude", "codex", "gemini_deep"} else 1,
                            -score,
                            posting.title,
                        )
                        bucket.append((rank, _format_candidate_block(posting, tv, provider=provider, label=label, deep_notes=deep_notes)))
            else:
                for kind, track_key, bucket in (("Internship", "internship", internship_hits), ("Part-time", "part_time", part_time_hits)):
                    if key in suppressed_by_track.get(track_key, ()):
                        continue
                    dec = decisions[kind]
                    if dec.level in {"fit", "discuss terms", "discuss reduction"} and not dec.lower_priority and is_changed:
                        rank = (0 if dec.level == "fit" else 1, 2, -dec.score, posting.title)
                        bucket.append((rank, _format_regex_block(posting, dec, label=label)))

    internship_hits.sort(key=lambda item: item[0])
    part_time_hits.sort(key=lambda item: item[0])

    noteworthy = bool(
        internship_hits
        or part_time_hits
        or claude_imported
        or closed_shortlist
        or ready_preps
        or len(failed_sources) >= 3
    )

    lines = [
        f"🎯 <b>Job Search Digest</b> · {escape(stamp[:10])}",
        f"Boards: {ok_boards}/{total_boards} · Postings: {total_cards} · New: {total_new}",
    ]
    if judge_stats:
        deep_new = judge_stats.get("deep_judged", 0)
        deep_cached = judge_stats.get("deep_cached", 0)
        deep_part = f" · T2 H4: +{deep_new} ({deep_cached} cached)" if (deep_new or deep_cached) else ""
        lines.append(
            f"Judge: new {judge_stats.get('judged_now', 0)} · cached {judge_stats.get('cached', 0)}"
            + deep_part
            + (f" · Tier-2 imported: +{claude_imported}" if claude_imported else "")
        )
    if judge_stats and judge_stats.get("errors"):
        lines.append(f"⚠️ Judge warning: {escape(judge_stats['errors'][0][:120])}")

    if internship_hits:
        lines.append("")
        lines.append(f"<b>🎓 Internship (Jul 2027 · 10 mo) — {len(internship_hits)}</b>")
        for _, block in internship_hits[:max_per_track]:
            lines.append(block)
        if len(internship_hits) > max_per_track:
            lines.append(f"<i>…and {len(internship_hits) - max_per_track} more in report</i>")

    if part_time_hits:
        lines.append("")
        lines.append(f"<b>⏱ Part-time (Feb–Jul 2027 · ≤15h) — {len(part_time_hits)}</b>")
        for _, block in part_time_hits[:max_per_track]:
            lines.append(block)
        if len(part_time_hits) > max_per_track:
            lines.append(f"<i>…and {len(part_time_hits) - max_per_track} more in report</i>")

    if not internship_hits and not part_time_hits:
        lines.append("")
        lines.append("No new strong or worth-discussing matches in this run.")

    if ready_preps:
        lines.append("")
        lines.append(f"<b>📋 Cloud Prep Briefs Ready ({len(ready_preps)})</b>")
        for track_label, employer, title, url, outreach_preview, rel_path in ready_preps[:6]:
            head = f"[{escape(track_label)}] {escape(employer)} — {escape(title)}"
            if url and url.startswith(("https://", "http://")):
                lines.append(f'• <a href="{escape(url, quote=True)}"><b>{head}</b></a>')
            else:
                lines.append(f"• <b>{head}</b>")
            lines.append(f"   Saved on state branch: <code>{escape(rel_path)}</code>")
            if outreach_preview:
                lines.append(f"   ✉️ <i>{escape(outreach_preview[:200])}</i>")

    if closed_shortlist:
        lines.append("")
        lines.append(f"<b>⚠️ Shortlisted postings closed ({len(closed_shortlist)})</b>")
        for tab_name, employer, title, url in closed_shortlist[:10]:
            label = f"[{escape(tab_name)}] {escape(employer)} — {escape(title)}" if employer else f"[{escape(tab_name)}] {escape(title)}"
            if url and url.startswith(("https://", "http://")):
                lines.append(f'• <a href="{escape(url, quote=True)}">{label}</a>')
            else:
                lines.append(f"• {label}")

    if failed_sources:
        lines.append("")
        lines.append(f"<b>⚠️ Source failures ({len(failed_sources)})</b>")
        for name, _, notes in failed_sources[:8]:
            lines.append(f"• {escape(name)}: {escape(notes[:90])}")

    return chunk_html_lines(lines), noteworthy


def send_telegram_messages(token, chat_id, chunks, *, timeout=15):
    if not token or not chat_id:
        raise TelegramError("Telegram token or chat_id is missing.")
    sent = 0
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    for text in chunks:
        payload = {
            "chat_id": str(chat_id),
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        req = Request(
            url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(req, timeout=timeout) as resp:
                body = json.loads(resp.read().decode("utf-8", errors="replace"))
        except HTTPError as err:
            raise TelegramError(f"Telegram HTTP {err.code}") from err
        except (URLError, TimeoutError, OSError) as err:
            raise TelegramError(f"Telegram network error: {err}") from err
        if not body.get("ok"):
            raise TelegramError(f"Telegram rejected message: {body.get('description', 'unknown')}")
        sent += 1
    return sent
