"""Deterministic canonical field extraction and normalization before LLM judging.

Produces normalized structured fields (locations, detected locales, seniority,
min_years, phd_required, workload_pct, work_mode, technologies, language requirements)
inspired by colophon-group/jobseek's core field-resolution layer, using stdlib Python only.
"""

from __future__ import annotations

import re

from criteria import (
    APPRENTICESHIP_ROLE,
    EXPLICIT_INTERN,
    INTERNSHIP,
    POSTDOC_ROLE,
    fold,
    minimum_required_experience,
    required_doctorate,
    role_level,
)


_EN_STOPWORDS = frozenset(
    {
        "the", "and", "with", "you", "will", "for", "our", "your", "team", "experience", "skills",
        "work", "working", "data", "in", "to", "of", "on", "is", "position", "role", "english",
        "language", "required", "student", "internship", "starting", "build", "models",
    }
)
_FR_STOPWORDS = frozenset(
    {
        "les", "des", "pour", "avec", "vous", "nous", "dans", "une", "sur", "votre", "equipe",
        "poste", "stage", "donnees", "de", "du", "la", "le", "et", "en", "un", "francais",
        "recherchons", "stagiaire", "requis", "souhaite", "maitrise", "obligatoire",
    }
)
_DE_STOPWORDS = frozenset(
    {
        "und", "mit", "fur", "sie", "wir", "ihre", "oder", "ein", "eine", "einen", "stelle",
        "erfahrung", "kenntnisse", "daten", "der", "die", "das", "im", "zu", "unser", "suchen",
        "deutsch", "englisch", "erforderlich", "werkstudent", "moglich",
    }
)

_WORK_MODE_REMOTE = re.compile(
    r"\b(?:100\s*%\s*remote|fully\s+remote|remote[- ]only|full[- ]remote|teletravail\s+complet|100\s*%\s*homeoffice)\b",
    re.I,
)
_WORK_MODE_HYBRID = re.compile(
    r"\b(?:hybrid(?:e)?|teletravail|home[- ]?office|flexible\s+working|partial\s+remote|work\s+from\s+home)\b",
    re.I,
)
_WORK_MODE_ONSITE = re.compile(
    r"\b(?:on[- ]?site|in[- ]?office|sur\s+site|presentiel|vor\s+ort)\b",
    re.I,
)

_WORKLOAD_PCT_RE = re.compile(
    r"\b(100|[1-9]\d)\s*(?:%|percent)?\s*(?:[-–—to/àa]+\s*(100|[1-9]\d)\s*)?%",
    re.I,
)

_TECH_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("python", re.compile(r"\bpython\b", re.I)),
    ("sql", re.compile(r"\b(?:sql|postgresql|postgres|mysql|bigquery|snowflake)\b", re.I)),
    ("r", re.compile(r"(?:^|[\s,;/(\[])r(?:$|[\s,;/)])|\brstudio\b|\bapplied\s+r\b", re.I)),
    ("pytorch", re.compile(r"\bpytorch\b", re.I)),
    ("tensorflow", re.compile(r"\btensorflow\b|\bkeras\b", re.I)),
    ("huggingface", re.compile(r"\bhugging\s*face\b|\btransformers\b", re.I)),
    ("llm", re.compile(r"\b(?:llm|llms|large\s+language\s+model|genai|generative\s+ai|rag|agentic)\b", re.I)),
    ("scikit-learn", re.compile(r"\bscikit[- ]?learn\b|\bsklearn\b", re.I)),
    ("pandas", re.compile(r"\bpandas\b", re.I)),
    ("mlflow", re.compile(r"\bmlflow\b", re.I)),
    ("docker", re.compile(r"\bdocker\b|\bkubernetes\b|\bk8s\b", re.I)),
    ("aws", re.compile(r"\baws\b|\bamazon\s+web\s+services\b|\bs3\b", re.I)),
    ("azure", re.compile(r"\bazure\b", re.I)),
    ("gcp", re.compile(r"\bgcp\b|\bgoogle\s+cloud\b", re.I)),
    ("spark", re.compile(r"\b(?:pyspark|apache\s+spark|spark|databricks)\b", re.I)),
    ("dbt", re.compile(r"\bdbt\b", re.I)),
    ("fastapi", re.compile(r"\bfastapi\b", re.I)),
    ("powerbi", re.compile(r"\bpower\s*bi\b", re.I)),
    ("tableau", re.compile(r"\btableau\b", re.I)),
    ("git", re.compile(r"\bgit\b|\bgithub\b|\bgitlab\b|\bci/cd\b", re.I)),
    ("cpp", re.compile(r"(?<!\w)c\+\+(?!\w)|\bcpp\b", re.I)),
    ("nlp", re.compile(r"\bnlp\b|\bnatural\s+language\s+processing\b|\binformation\s+retrieval\b", re.I)),
    ("computer-vision", re.compile(r"\bcomputer\s+vision\b|\bopencv\b|\byolo\b", re.I)),
)

_FR_FLUENT_RE = re.compile(
    r"(?:fluent|native|c1|c2|courant|parfaite\s+maitrise|excellente\s+maitrise|bilingue)\s+(?:in\s+)?(?:french|francais)"
    r"|(?:french|francais)\s*(?:[:(\-]\s*)?(?:fluent|native|c1|c2|courant|indispensable|obligatoire|required|mother\s+tongue)",
    re.I,
)
_FR_PREFERRED_RE = re.compile(
    r"(?:french|francais)\s*(?:is\s+)?(?:a\s+plus|preferred|asset|desired|bonus|souhaite|un\s+atout|b1|b2|intermediate)"
    r"|(?:knowledge|good\s+command|notions)\s+of\s+(?:french|francais)",
    re.I,
)
_DE_FLUENT_RE = re.compile(
    r"(?:fluent|native|c1|c2|fliessend|verhandlungssicher|muttersprache)\s+(?:in\s+)?(?:german|deutsch|allemand)"
    r"|(?:german|deutsch|allemand)\s*(?:[:(\-]\s*)?(?:fluent|native|c1|c2|fliessend|verhandlungssicher|required|mandatory)",
    re.I,
)
_EN_MENTION_RE = re.compile(r"\b(?:english|anglais|englisch)\b", re.I)

_CITIZENSHIP_RE = re.compile(
    r"\b(?:swiss\s+(?:or\s+)?eu(?:/efta)?\s+(?:citizen|national|passport)|"
    r"eu(?:/efta)?\s+citizenship\s+(?:is\s+)?required|"
    r"valid\s+swiss\s+or\s+eu/efta\s+work\s+permit\s+required|"
    r"nationalite\s+suisse\s+ou\s+ue/aele|"
    r"security\s+clearance\s+required)\b",
    re.I,
)


def normalize_locations(raw_location: str) -> list[str]:
    if not raw_location:
        return []
    parts = [p.strip(" ,;-") for p in re.split(r"[;|/]+|\band\b", raw_location) if p.strip(" ,;-")]
    seen: list[str] = []
    lower_seen: set[str] = set()
    for part in parts:
        cleaned = " ".join(part.split())
        key = fold(cleaned)
        if key and key not in lower_seen:
            lower_seen.add(key)
            seen.append(cleaned)
    return seen


def detect_locales(text: str) -> list[str]:
    tokens = re.findall(r"[a-z]{2,}", fold(text))
    if not tokens:
        return []
    counts = {
        "en": sum(1 for t in tokens if t in _EN_STOPWORDS),
        "fr": sum(1 for t in tokens if t in _FR_STOPWORDS),
        "de": sum(1 for t in tokens if t in _DE_STOPWORDS),
    }
    best = max(counts.values())
    if best < 2:
        return []
    locales = [lang for lang, c in sorted(counts.items(), key=lambda kv: -kv[1]) if c >= max(2, best * 0.45)]
    return locales


_WORKLOAD_HOURS_RE = re.compile(
    r"\b([1-4]\d)\s*(?:[-–—to/àa]+\s*([1-4]\d)\s*)?(?:hours?|hrs?|h)\s*(?:/|per\s+)?(?:week|wk|semaine|woche)\b",
    re.I,
)


def extract_workload_pct(posting) -> list[int] | None:
    text = f"{posting.title}\n{posting.kind}\n{posting.body}"
    m = _WORKLOAD_PCT_RE.search(text)
    if m:
        lo = int(m.group(1))
        hi = int(m.group(2)) if m.group(2) else lo
        if 10 <= lo <= 100 and 10 <= hi <= 100:
            return [min(lo, hi), max(lo, hi)]
    mh = _WORKLOAD_HOURS_RE.search(text)
    if mh:
        lo_h = int(mh.group(1))
        hi_h = int(mh.group(2)) if mh.group(2) else lo_h
        if 4 <= lo_h <= 45 and 4 <= hi_h <= 45:
            lo_p = max(10, min(100, round(lo_h / 42.0 * 100)))
            hi_p = max(10, min(100, round(hi_h / 42.0 * 100)))
            return [min(lo_p, hi_p), max(lo_p, hi_p)]
    return None


def extract_work_mode(posting) -> str:
    text = f"{posting.work_type}\n{posting.location}\n{posting.body[:3500]}"
    if _WORK_MODE_REMOTE.search(text):
        return "remote"
    if _WORK_MODE_HYBRID.search(text):
        return "hybrid"
    if _WORK_MODE_ONSITE.search(text):
        return "onsite"
    return "unknown"


def extract_seniority(posting) -> str:
    title_norm = fold(posting.title)
    kind_norm = fold(posting.kind)
    if POSTDOC_ROLE.search(title_norm):
        return "postdoc"
    if APPRENTICESHIP_ROLE.search(title_norm) and not EXPLICIT_INTERN.search(title_norm):
        return "apprenticeship"
    if EXPLICIT_INTERN.search(title_norm) or re.search(INTERNSHIP, kind_norm):
        return "intern"
    level, _ = role_level(posting)
    if level == "senior":
        return "senior"
    if level == "mid":
        return "mid"
    if re.search(r"\b(?:junior|graduate|entry[- ]?level|associate|student|research\s+assistant|working\s+student)\b", title_norm):
        return "junior"
    return "unspecified"


def extract_technologies(text: str) -> list[str]:
    return [name for name, pat in _TECH_PATTERNS if pat.search(text)]


def extract_language_signals(text: str) -> list[str]:
    folded = fold(text)
    signals: list[str] = []
    if _EN_MENTION_RE.search(folded):
        signals.append("en")
    if _FR_FLUENT_RE.search(folded):
        signals.append("fr_fluent")
    elif _FR_PREFERRED_RE.search(folded):
        signals.append("fr_preferred")
    if _DE_FLUENT_RE.search(folded):
        signals.append("de_fluent")
    return signals


_EXTRA_EXP_RE = re.compile(
    r"\b(?:at\s+least|min\.?|minimum|minimum\s+of|au\s+moins|mindestens)\s+(\d{1,2})\+?\s*(?:years?|yrs?|ans?|jahre?n?)\s+"
    r"(?:of\s+)?(?:[a-z-]+\s+){0,3}(?:experience|erfahrung)\b",
    re.I,
)
_EXTRA_PHD_RE = re.compile(
    r"\b(?:ph\.?d|doctorate|doctoral\s+degree|doctorat)\b[^.\n]{0,65}\b(?:is\s+)?(?:required|mandatory|obligatoire|requis(?:e)?)\b",
    re.I,
)


def extract_canonical_fields(posting) -> dict:
    """Return normalized deterministic fields for archival, pre-filtering, and LLM auditing."""
    full_text = f"{posting.title}\n{posting.body}"
    min_years, _ = minimum_required_experience(posting.body)
    if min_years == 0:
        matches = [int(m.group(1)) for m in _EXTRA_EXP_RE.finditer(fold(posting.body)) if int(m.group(1)) <= 20]
        if matches:
            min_years = min(matches)
    phd_req = bool(required_doctorate(posting.body))
    if not phd_req and _EXTRA_PHD_RE.search(fold(posting.body)):
        if not re.search(r"\b(?:or\s+(?:master|m\.?sc|equivalent)|optional|not\s+required|plus|asset)\b", fold(posting.body)):
            phd_req = True
    return {
        "locations": normalize_locations(posting.location),
        "detected_locales": detect_locales(full_text[:4000]),
        "seniority": extract_seniority(posting),
        "min_years": int(min_years),
        "phd_required": phd_req,
        "workload_pct": extract_workload_pct(posting),
        "work_mode": extract_work_mode(posting),
        "technologies": extract_technologies(full_text[:5000]),
        "language_signals": extract_language_signals(full_text[:5000]),
        "citizenship_restriction_signal": bool(_CITIZENSHIP_RE.search(fold(full_text[:5000]))),
    }
