"""Tier-1 Gemini batched LLM judge and Tier-2 Claude Code Cloud Routine bridge."""

from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from criteria import (
    APPRENTICESHIP_ROLE,
    EXPERIENCE_REVIEW_AT,
    EXPLICIT_INTERN,
    INTERNSHIP,
    POSTDOC_ROLE,
    fold,
    location_matches,
    minimum_required_experience,
    required_doctorate,
    role_level,
)
from extractors import extract_canonical_fields
from vacancy_archive import compact


JUDGE_SCHEMA = """
CREATE TABLE IF NOT EXISTS llm_judgments (
    version TEXT NOT NULL,
    profile_hash TEXT NOT NULL,
    cv_hash TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    judged_at TEXT NOT NULL,
    result_json TEXT NOT NULL,
    PRIMARY KEY (version, profile_hash, cv_hash, provider)
);
CREATE INDEX IF NOT EXISTS llm_judgments_lookup
    ON llm_judgments(version, profile_hash, cv_hash);
CREATE TABLE IF NOT EXISTS llm_validation_failures (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    version TEXT NOT NULL DEFAULT '',
    posting_key TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    errors_json TEXT NOT NULL,
    raw_json TEXT NOT NULL,
    recorded_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS llm_validation_failures_key
    ON llm_validation_failures(posting_key, recorded_at);
"""

TIER_SCORE_RANGES = {
    "strong": (80, 100),
    "worth_discussing": (60, 79),
    "stretch": (40, 59),
    "reject": (0, 39),
}
VALID_LANGUAGE_OK = frozenset({"yes", "stretch_fr", "no", "unknown"})


def validate_evaluation(item, *, det_fields=None, deep=False):
    """Deterministic QA gatekeeper for one LLM evaluation object.

    Returns (is_valid, errors_list). Fails closed on schema violations,
    score/tier inversions, missing rationales, or hard deterministic guardrails.
    """
    errors = []
    if not isinstance(item, dict):
        return False, ["evaluation item must be a JSON object"]
    pkey = item.get("posting_key")
    if not isinstance(pkey, str) or not pkey.strip():
        errors.append("missing or empty posting_key")

    for track in ("internship", "part_time"):
        block = item.get(track)
        if not isinstance(block, dict):
            errors.append(f"{pkey or '<unknown>'}: missing '{track}' object")
            continue
        tier = block.get("tier")
        score = block.get("score")
        lang_ok = block.get("language_ok")
        reason = block.get("reason")
        if tier not in TIER_SCORE_RANGES:
            errors.append(f"{pkey}.{track}: invalid tier {tier!r}")
        elif not isinstance(score, int) or isinstance(score, bool):
            errors.append(f"{pkey}.{track}: score must be int, got {score!r}")
        else:
            lo, hi = TIER_SCORE_RANGES[tier]
            if not (lo <= score <= hi):
                errors.append(f"{pkey}.{track}: score {score} outside {tier!r} range [{lo}, {hi}]")
        if lang_ok not in VALID_LANGUAGE_OK:
            errors.append(f"{pkey}.{track}: invalid language_ok {lang_ok!r}")
        if not isinstance(reason, str) or not reason.strip():
            errors.append(f"{pkey}.{track}: reason must be a non-empty string")
        if det_fields and tier == "strong":
            sen = det_fields.get("seniority", "")
            if det_fields.get("phd_required") and sen != "intern":
                errors.append(f"{pkey}.{track}: tier 'strong' contradicts deterministic phd_required=True")
            if int(det_fields.get("min_years") or 0) >= 5 and sen != "intern":
                errors.append(
                    f"{pkey}.{track}: tier 'strong' contradicts deterministic min_years={det_fields.get('min_years')}"
                )
            if sen == "postdoc":
                errors.append(f"{pkey}.{track}: tier 'strong' contradicts deterministic seniority='postdoc'")

    extracted = item.get("extracted")
    if not isinstance(extracted, dict):
        errors.append(f"{pkey or '<unknown>'}: missing 'extracted' object")
    if deep and not isinstance(item.get("deep_notes"), str):
        errors.append(f"{pkey or '<unknown>'}: deep audit requires string 'deep_notes'")

    return not errors, errors


def validate_batch(evaluations, expected_keys, *, det_fields_by_key=None, deep=False):
    """Validate a batch of LLM evaluations; returns (valid_by_key, rejected_by_key, errors)."""
    det_fields_by_key = det_fields_by_key or {}
    valid_by_key = {}
    rejected_by_key = {}
    all_errors = []
    seen_keys = set()

    for item in evaluations or ():
        key = item.get("posting_key") if isinstance(item, dict) else None
        if not isinstance(key, str) or not key:
            all_errors.append("evaluation entry missing posting_key")
            continue
        if key in seen_keys:
            all_errors.append(f"duplicate evaluation for {key}")
            continue
        seen_keys.add(key)
        ok, errs = validate_evaluation(item, det_fields=det_fields_by_key.get(key), deep=deep)
        if ok:
            valid_by_key[key] = item
        else:
            rejected_by_key[key] = {"item": item, "errors": errs, "qa_verdict": "rejected"}
            all_errors.extend(errs)

    for key in expected_keys:
        if key not in seen_keys:
            all_errors.append(f"missing evaluation for requested posting_key '{key}'")

    return valid_by_key, rejected_by_key, all_errors


def record_validation_failure(connection, *, version, posting_key, provider, model, errors, raw_item):
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    connection.execute(
        """
        INSERT INTO llm_validation_failures(version, posting_key, provider, model, errors_json, raw_json, recorded_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (version, posting_key, provider, model, compact(errors), compact(raw_item), stamp),
    )

DEFAULT_GEMINI_MODELS = (
    "gemini-4-hydrogen",
    "gemini-3.8-flash",
    "gemini-3.5-flash-lite",
)
DEEP_GEMINI_MODEL = "gemini-4-hydrogen"

# Obvious clinical / trades / non-analytics titles to skip in Stage-1 unless data/tech/intern signals appear.
NON_RELEVANT_TITLE = re.compile(
    r"\b(?:"
    r"infirmier\w*|aide[ -]soignant\w*|medecin(?:[ -]assistant)?|chirurgien\w*|sage[ -]femme|"
    r"pharmacien\w*|physiotherap\w*|ergotherap\w*|logopedist\w*|dieteticien\w*|ambulancier\w*|"
    r"brancardier\w*|radiologi\w*|anesthesi\w*|pediatr\w*|cardiolog\w*|psychiatr\w*|dentist\w*|"
    r"hygieniste|technicien(?:ne)? en radiologie|technicien(?:ne)? de salle|"
    r"cuisinier\w*|nettoyage|concierge|chauffeur|plombier|electricien\w*|menuisier|"
    r"jardinier|peintre|housekeep\w*|cleaner|reception(?:ist|niste)?|steward(?:ess)?|"
    r"barista|waiter|waitress|security guard|agent de securite"
    r")\b"
)
TECH_TITLE_SIGNAL = re.compile(
    r"\b(?:"
    r"data|donne\w*|analyt\w*|analyst\w*|statist\w*|machine learning|deep learning|"
    r"artificial intelligence|intelligence artificielle|mlops|nlp|computer vision|"
    r"bioinform\w*|biostat\w*|python|sql|power bi|tableau|quant\w*|pricing|forecast\w*|"
    r"prevision\w*|econometr\w*|business intelligence|ai\b|ml\b|llm|agentic|research"
    r")\b"
)
TECH_BODY_SIGNAL = re.compile(
    r"\b(?:"
    r"python|sql|machine learning|deep learning|data science|data analysis|analyse de donnees|"
    r"analytics|statist\w*|nlp|computer vision|llm|agentic|power bi|tableau|"
    r"forecast\w*|pricing|quant\w*|mlops|pytorch|tensorflow|scikit-learn|bioinform\w*"
    r")\b"
)
EXEC_OR_SENIOR_TITLE = re.compile(
    r"\b(?:"
    r"director|directeur|directrice|vice president|vp\b|chief\b|ceo|cfo|cto|coo|"
    r"executive\b|partner\b|head of|senior|sr\.?|principal|manager|responsable|leiter(?:in)?|"
    r"architect(?:e)?|architekt(?:in)?|staff\s+(?:software|data|ml|engineer|scientist)|"
    r"chef(?:fe|[.·-]fe)?\s+(?:de|d['’]|du|des)|professeur(?:e|[.·-]e)?|professor|dozent(?::?in)?"
    r")\b"
)
EARLY_OVERRIDE = re.compile(
    r"\b(?:intern(?:ship)?|stage|stagiaire|thesis|memoire|student|etudiant|junior|trainee|graduate)\b"
)

RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "evaluations": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "posting_key": {"type": "STRING"},
                    "internship": {
                        "type": "OBJECT",
                        "properties": {
                            "tier": {"type": "STRING", "enum": ["strong", "worth_discussing", "stretch", "reject"]},
                            "score": {"type": "INTEGER"},
                            "language_ok": {"type": "STRING", "enum": ["yes", "stretch_fr", "no", "unknown"]},
                            "reason": {"type": "STRING"},
                            "hr_question": {"type": "STRING"},
                        },
                        "required": ["tier", "score", "language_ok", "reason", "hr_question"],
                    },
                    "part_time": {
                        "type": "OBJECT",
                        "properties": {
                            "tier": {"type": "STRING", "enum": ["strong", "worth_discussing", "stretch", "reject"]},
                            "score": {"type": "INTEGER"},
                            "language_ok": {"type": "STRING", "enum": ["yes", "stretch_fr", "no", "unknown"]},
                            "reason": {"type": "STRING"},
                            "hr_question": {"type": "STRING"},
                        },
                        "required": ["tier", "score", "language_ok", "reason", "hr_question"],
                    },
                    "extracted": {
                        "type": "OBJECT",
                        "properties": {
                            "languages_required": {"type": "STRING"},
                            "seniority": {"type": "STRING"},
                            "min_years": {"type": "NUMBER", "nullable": True},
                            "phd_required": {"type": "BOOLEAN"},
                            "permit_restriction": {"type": "STRING"},
                            "work_mode": {"type": "STRING"},
                        },
                        "required": ["languages_required", "seniority", "phd_required", "permit_restriction", "work_mode"],
                    },
                },
                "required": ["posting_key", "internship", "part_time", "extracted"],
            },
        }
    },
    "required": ["evaluations"],
}

DEEP_RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "evaluations": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    **RESPONSE_SCHEMA["properties"]["evaluations"]["items"]["properties"],
                    "deep_notes": {"type": "STRING"},
                },
                "required": ["posting_key", "internship", "part_time", "extracted", "deep_notes"],
            },
        }
    },
    "required": ["evaluations"],
}


def load_cv_profile(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    raw = compact(data)
    return data, sha256(raw.encode("utf-8")).hexdigest()[:16]


def profile_digest(profiles):
    return sha256(compact(asdict(profiles)).encode("utf-8")).hexdigest()[:16]


def is_judge_eligible(posting, decisions, profiles):
    """Conservative Stage-1 filter: keep high recall while dropping obvious noise before LLM calls."""
    if not posting.body.strip():
        return False
    # Always verify anything deterministic rules considered shortlisted or negotiable.
    if any(d.level in {"fit", "discuss terms", "discuss reduction"} for d in decisions.values()):
        return True
    # Drop clearly foreign postings.
    country = posting.location.rpartition(",")[2].strip().lower()
    outside = not location_matches(posting.location, profiles.internship_region)
    if outside and re.fullmatch(r"[a-z]{2}", country) and country != "ch":
        return False

    title_norm = fold(posting.title)
    body_norm = fold(posting.body[:2500])
    has_early = bool(EARLY_OVERRIDE.search(title_norm) or re.search(INTERNSHIP, fold(posting.kind)))

    if POSTDOC_ROLE.search(title_norm):
        return False
    if APPRENTICESHIP_ROLE.search(title_norm) and not EXPLICIT_INTERN.search(title_norm):
        return False
    # Skip obvious clinical/trades titles unless clear data/analytics/ML signals appear in the title.
    if NON_RELEVANT_TITLE.search(title_norm) and not TECH_TITLE_SIGNAL.search(title_norm):
        return False
    # Skip unmistakable executive/senior titles unless early-career override is present.
    if EXEC_OR_SENIOR_TITLE.search(title_norm) and not has_early:
        return False
    level, _ = role_level(posting)
    if level == "senior" and not has_early:
        return False
    # Skip explicit mandatory PhD or >= experience_limit unless internship/thesis.
    if not has_early:
        if required_doctorate(posting.body):
            return False
        min_exp, _ = minimum_required_experience(posting.body)
        if min_exp >= min(profiles.internship_experience_limit, profiles.part_time_experience_limit):
            return False

    # Pass anything with an analytical/ML/data/research title signal, OR an early-career/internship role with technical body signals.
    if TECH_TITLE_SIGNAL.search(title_norm):
        return True
    if has_early and TECH_BODY_SIGNAL.search(body_norm):
        return True
    return False


def build_judge_prompt(cv_profile, profiles, batch):
    rules = {
        "internship_earliest_start": profiles.internship_start.isoformat(),
        "internship_target_months": profiles.internship_months,
        "internship_region": profiles.internship_region,
        "part_time_window": f"{profiles.part_time_start:%Y-%m} to {profiles.part_time_end:%Y-%m}",
        "part_time_max_hours": profiles.max_hours,
        "part_time_region": profiles.part_time_region,
        "experience_reject_years": profiles.internship_experience_limit,
        "experience_review_years": EXPERIENCE_REVIEW_AT,
    }
    postings_payload = [
        {
            "posting_key": f"{p.source}:{p.posting_id}",
            "employer": p.employer,
            "source": p.source,
            "title": p.title,
            "location": p.location,
            "kind": p.kind,
            "work_type": p.work_type,
            "deterministic_fields": extract_canonical_fields(p),
            "body": p.body[:3200],
        }
        for p in batch
    ]
    return (
        "You are a strict, realistic career advisor evaluating Swiss job postings against the supplied candidate profile "
        "and search rules.\n\n"
        "CANDIDATE PROFILE (anonymized):\n"
        f"{json.dumps(cv_profile, ensure_ascii=False)}\n\n"
        "ACTIVE SEARCH SETTINGS:\n"
        f"{json.dumps(rules, ensure_ascii=False)}\n\n"
        "EVALUATION RULES:\n"
        "1. Judge EACH posting independently for BOTH tracks: `internship` and `part_time`.\n"
        "2. Tiers:\n"
        "   - `strong` (score 80-100): Direct analytics/data/ML/AI/quant/pricing/BI/research fit, right seniority (intern/junior/thesis/student), workable language & location.\n"
        "   - `worth_discussing` (score 60-79): Good core task fit, but needs negotiation on duration (e.g. 6m -> 10m), start date (Jul 2027), internship framing, workload (20h -> 15h), commute, or French level.\n"
        "   - `stretch` (score 40-59): Adjacent tasks, mid-level/3-4y exp, outside Romandie (Zurich/Basel/Bern), or French C1/fluent required.\n"
        "   - `reject` (score 0-39): Unrelated field (clinical/sales/legal/HR/trades/M&A/pure devops without data), Senior/Lead/Director/5+ yrs required, mandatory PhD, or explicit EU/CH-only citizenship restriction.\n"
        "3. Language check vs candidate (English C1, French B1):\n"
        "   - `yes`: English working language or French <= B1/optional.\n"
        "   - `stretch_fr`: French B2/good French preferred or bilingual workplace.\n"
        "   - `no`: Fluent/C1/C2/native French or German explicitly required.\n"
        "   - `unknown`: Not stated.\n"
        "4. Write `reason` concisely in English (max 220 chars), grounded ONLY in facts from the posting.\n"
        "5. Write `hr_question` in English (max 160 chars): the single most important question to ask HR if applying, or empty string if `reject`.\n"
        "6. Return an evaluation for EVERY `posting_key` in the input array.\n\n"
        "POSTINGS TO EVALUATE:\n"
        f"{json.dumps(postings_payload, ensure_ascii=False)}"
    )


def build_deep_judge_prompt(cv_profile, profiles, batch):
    rules = {
        "internship_earliest_start": profiles.internship_start.isoformat(),
        "internship_target_months": profiles.internship_months,
        "internship_region": profiles.internship_region,
        "part_time_window": f"{profiles.part_time_start:%Y-%m} to {profiles.part_time_end:%Y-%m}",
        "part_time_max_hours": profiles.max_hours,
        "part_time_region": profiles.part_time_region,
        "experience_reject_years": profiles.internship_experience_limit,
        "experience_review_years": EXPERIENCE_REVIEW_AT,
    }
    postings_payload = [
        {
            "posting_key": f"{p.source}:{p.posting_id}",
            "employer": p.employer,
            "source": p.source,
            "title": p.title,
            "location": p.location,
            "kind": p.kind,
            "work_type": p.work_type,
            "deterministic_fields": extract_canonical_fields(p),
            "body": p.body[:5500],
            "tier1_verdict": t1,
        }
        for p, t1 in batch
    ]
    return (
        "You are the Tier-2 Deep Career Judge doing a rigorous second-pass audit of shortlisted Swiss job postings "
        "against the supplied candidate profile and active search settings.\n\n"
        "CANDIDATE PROFILE (anonymized):\n"
        f"{json.dumps(cv_profile, ensure_ascii=False)}\n\n"
        "ACTIVE SEARCH SETTINGS:\n"
        f"{json.dumps(rules, ensure_ascii=False)}\n\n"
        "DEEP AUDIT RULES:\n"
        "1. Independently audit every posting against the FULL description (do not blindly trust `tier1_verdict` — downgrade inflated scores if real seniority, language, citizenship, or scope does not fit).\n"
        "2. Check explicitly:\n"
        "   - Real seniority vs. title (downgrade stealth 4-5+ yr / senior roles disguised as analyst/engineer).\n"
        "   - Language vs. candidate (English C1, French B1): `yes` (EN or FR<=B1), `stretch_fr` (FR B2/bilingual), `no` (fluent/C1/native FR or DE required), `unknown`.\n"
        "   - Permit / citizenship restrictions (flag EU/EFTA/Swiss-only requirements explicitly).\n"
        "   - Realistic negotiability: internship duration/start alignment or part-time weekly hour cap specified in active search settings.\n"
        "3. Tiers: `strong` (80-100), `worth_discussing` (60-79), `stretch` (40-59), `reject` (0-39).\n"
        "4. Write concise English `reason` (max 220 chars) and `hr_question` (max 160 chars, empty if reject) grounded ONLY in posting facts.\n"
        "5. Write `deep_notes` in English (max 280 chars) for `strong` or `worth_discussing` roles on either track:\n"
        "   (a) strongest CV angle to highlight (e.g., 2y pricing/segmentation/MLflow DS or BM25+LLM reranking RA),\n"
        "   (b) main risk/gap (e.g., language level, duration extension, work-permit constraints),\n"
        "   (c) concrete negotiation angle for HR. Use empty string if both tracks are stretch/reject.\n"
        "6. Return an evaluation for EVERY `posting_key` in the input array.\n\n"
        "SHORTLISTED POSTINGS TO DEEP-AUDIT:\n"
        f"{json.dumps(postings_payload, ensure_ascii=False)}"
    )


def gemini_model_chain(preferred=None):
    raw = preferred or os.environ.get("GEMINI_MODEL", "")
    models = [m.strip() for m in raw.split(",") if m.strip()]
    for fallback in DEFAULT_GEMINI_MODELS:
        if fallback not in models:
            models.append(fallback)
    return tuple(models)


class GeminiJudgeError(RuntimeError):
    def __init__(self, message, *, status=None, retryable=False):
        super().__init__(message)
        self.status = status
        self.retryable = retryable


class GeminiJudge:
    """Zero-dependency stdlib client for Gemini generateContent structured JSON mode."""

    def __init__(self, api_key, *, models=None, batch_size=6, pause_seconds=4.5, timeout=90):
        self.api_key = api_key
        self.models = gemini_model_chain(models)
        self.batch_size = max(1, int(batch_size))
        self.pause_seconds = max(0.0, float(pause_seconds))
        self.timeout = timeout
        self._active_model_index = 0

    def _call_model(self, model, prompt, *, schema=None, thinking_level="medium", timeout=None):
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        generation_config = {
            "responseMimeType": "application/json",
            "responseSchema": schema or RESPONSE_SCHEMA,
        }
        if model.startswith("gemini-4-"):
            generation_config["thinkingConfig"] = {"thinkingLevel": thinking_level}
        else:
            generation_config["temperature"] = 0.1
        body = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": generation_config,
        }
        request = Request(
            url,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": self.api_key,
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=timeout or self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
        except HTTPError as err:
            detail = ""
            try:
                detail = err.read().decode("utf-8", errors="replace")[:240]
            except OSError:
                pass
            retryable = err.code in {429, 500, 502, 503, 504}
            raise GeminiJudgeError(
                f"Gemini HTTP {err.code} on {model}: {detail}",
                status=err.code,
                retryable=retryable,
            ) from err
        except (URLError, TimeoutError, OSError) as err:
            raise GeminiJudgeError(f"Gemini network error on {model}: {err}", retryable=True) from err

        candidates = data.get("candidates") or []
        if not candidates:
            raise GeminiJudgeError(f"Gemini returned no candidates on {model}", retryable=True)
        parts = ((candidates[0].get("content") or {}).get("parts")) or []
        text = "".join(
            part.get("text", "")
            for part in parts
            if isinstance(part, dict) and not part.get("thought")
        ).strip()
        if not text:
            raise GeminiJudgeError(f"Gemini returned empty text on {model}", retryable=True)
        parsed = json.loads(text)
        evaluations = parsed.get("evaluations")
        if not isinstance(evaluations, list):
            raise GeminiJudgeError(f"Gemini JSON missing evaluations list on {model}", retryable=True)
        return evaluations

    def evaluate_batch(self, cv_profile, profiles, batch, *, max_validation_retries=2):
        base_prompt = build_judge_prompt(cv_profile, profiles, batch)
        expected_keys = [f"{p.source}:{p.posting_id}" for p in batch]
        det_by_key = {f"{p.source}:{p.posting_id}": extract_canonical_fields(p) for p in batch}
        last_error = None
        while self._active_model_index < len(self.models):
            model = self.models[self._active_model_index]
            prompt = base_prompt
            validation_retries = 0
            for attempt in range(3 + max_validation_retries):
                try:
                    evaluations = self._call_model(model, prompt)
                    valid_by_key, rejected_by_key, errors = validate_batch(
                        evaluations,
                        expected_keys,
                        det_fields_by_key=det_by_key,
                        deep=False,
                    )
                    if not errors:
                        self.last_rejected = {}
                        return model, valid_by_key
                    if validation_retries < max_validation_retries:
                        validation_retries += 1
                        feedback = "\n".join(f"- {e}" for e in errors[:10])
                        prompt = (
                            f"{base_prompt}\n\n"
                            f"## PREVIOUS ATTEMPT FAILED VALIDATION\n"
                            f"Fix EVERY issue below and return valid JSON for all requested postings:\n"
                            f"{feedback}"
                        )
                        continue
                    self.last_rejected = rejected_by_key
                    return model, valid_by_key
                except GeminiJudgeError as err:
                    last_error = err
                    if err.status == 404 or err.status == 400:
                        # Model unavailable or schema rejected on this model; try next model immediately.
                        print(f"Gemini fallback from {model}: {err}")
                        break
                    if err.status == 429:
                        if attempt < 2:
                            sleep(8 * (attempt + 1))
                            continue
                        # Quota exhausted on this model; try next fallback model.
                        print(f"Gemini fallback from {model} (quota): {err}")
                        break
                    if err.retryable and attempt < 2:
                        sleep(3 * (attempt + 1))
                        continue
                    print(f"Gemini fallback from {model}: {err}")
                    break
            self._active_model_index += 1
        raise last_error or GeminiJudgeError("No Gemini model succeeded")

    def evaluate_deep_batch(
        self,
        cv_profile,
        profiles,
        batch,
        *,
        model=DEEP_GEMINI_MODEL,
        thinking_level="high",
        max_validation_retries=2,
    ):
        """Run Tier-2 deep audit strictly on Gemini 4 Hydrogen (high thinking), with validator-gated retries."""
        base_prompt = build_deep_judge_prompt(cv_profile, profiles, batch)
        expected_keys = [f"{p.source}:{p.posting_id}" for p, _ in batch]
        det_by_key = {f"{p.source}:{p.posting_id}": extract_canonical_fields(p) for p, _ in batch}
        prompt = base_prompt
        validation_retries = 0
        last_error = None
        for attempt in range(2 + max_validation_retries):
            try:
                evaluations = self._call_model(
                    model,
                    prompt,
                    schema=DEEP_RESPONSE_SCHEMA,
                    thinking_level=thinking_level,
                    timeout=max(self.timeout, 120),
                )
                valid_by_key, rejected_by_key, errors = validate_batch(
                    evaluations,
                    expected_keys,
                    det_fields_by_key=det_by_key,
                    deep=True,
                )
                if not errors:
                    self.last_rejected = {}
                    return f"{model}:{thinking_level}", valid_by_key
                if validation_retries < max_validation_retries:
                    validation_retries += 1
                    feedback = "\n".join(f"- {e}" for e in errors[:10])
                    prompt = (
                        f"{base_prompt}\n\n"
                        f"## PREVIOUS ATTEMPT FAILED VALIDATION\n"
                        f"Fix EVERY issue below and return valid JSON for all requested postings:\n"
                        f"{feedback}"
                    )
                    continue
                self.last_rejected = rejected_by_key
                return f"{model}:{thinking_level}", valid_by_key
            except GeminiJudgeError as err:
                last_error = err
                if err.status == 429 and attempt == 0:
                    sleep(16)
                    continue
                if err.retryable and attempt == 0:
                    sleep(5)
                    continue
                break
        raise last_error or GeminiJudgeError(f"Tier-2 deep judge failed on {model}")


def get_cached_judgments(connection, versions, profile_hash, cv_hash):
    """Return {(version, provider): (model, result_dict)} for the given versions."""
    if not versions:
        return {}
    placeholders = ",".join("?" for _ in versions)
    rows = connection.execute(
        f"SELECT version, provider, model, result_json FROM llm_judgments "
        f"WHERE profile_hash = ? AND cv_hash = ? AND version IN ({placeholders})",
        [profile_hash, cv_hash, *versions],
    ).fetchall()
    cached = {}
    for version, provider, model, raw in rows:
        try:
            cached[(version, provider)] = (model, json.loads(raw))
        except json.JSONDecodeError:
            continue
    return cached


def save_judgment(connection, version, profile_hash, cv_hash, provider, model, result):
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    connection.execute(
        """
        INSERT INTO llm_judgments(version, profile_hash, cv_hash, provider, model, judged_at, result_json)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(version, profile_hash, cv_hash, provider) DO UPDATE SET
            model = excluded.model,
            judged_at = excluded.judged_at,
            result_json = excluded.result_json
        """,
        (version, profile_hash, cv_hash, provider, model, stamp, compact(result)),
    )


TIER2_PROVIDERS = ("claude", "codex", "gemini_deep")


def effective_judgment(cached, version):
    """Prefer Tier-2 deep review (Claude or Codex) over Tier-1 Gemini when both exist."""
    for provider in (*TIER2_PROVIDERS, "gemini"):
        if (version, provider) in cached:
            model, data = cached[(version, provider)]
            return provider, model, data
    return None, "", None


def judge_postings(
    connection,
    items,
    profiles,
    cv_profile,
    cv_hash,
    *,
    judge=None,
    max_calls=None,
):
    """
    items: list of (posting, decisions, version)
    Returns (cached_map, stats_dict) where stats_dict tracks judged/reused/skipped/failed/unjudged.
    """
    connection.executescript(JUDGE_SCHEMA)
    p_hash = profile_digest(profiles)
    eligible = [(p, d, v) for p, d, v in items if is_judge_eligible(p, d, profiles)]
    versions = sorted({v for _, _, v in items if v})
    cached = get_cached_judgments(connection, versions, p_hash, cv_hash)

    to_judge = []
    seen_versions = set()
    for posting, decisions, version in eligible:
        if version in seen_versions:
            continue
        seen_versions.add(version)
        if (version, "gemini") not in cached and not any((version, p) in cached for p in TIER2_PROVIDERS):
            to_judge.append((posting, version))

    stats = {
        "total": len(items),
        "eligible": len(eligible),
        "cached": len(seen_versions) - len(to_judge),
        "judged_now": 0,
        "validation_rejected": 0,
        "unjudged": len(to_judge),
        "errors": [],
    }
    if not judge or not to_judge:
        return cached, stats

    calls = 0
    for idx in range(0, len(to_judge), judge.batch_size):
        if max_calls is not None and calls >= max_calls:
            break
        if calls > 0 and judge.pause_seconds > 0:
            sleep(judge.pause_seconds)
        chunk = to_judge[idx : idx + judge.batch_size]
        batch_postings = [p for p, _ in chunk]
        key_to_version = {f"{p.source}:{p.posting_id}": v for p, v in chunk}
        try:
            model, by_key = judge.evaluate_batch(cv_profile, profiles, batch_postings)
            calls += 1
            rejected = getattr(judge, "last_rejected", None) or {}
            with connection:
                for key, result in by_key.items():
                    version = key_to_version.get(key)
                    if not version:
                        continue
                    save_judgment(connection, version, p_hash, cv_hash, "gemini", model, result)
                    cached[(version, "gemini")] = (model, result)
                    stats["judged_now"] += 1
                for key, rej in rejected.items():
                    record_validation_failure(
                        connection,
                        version=key_to_version.get(key, ""),
                        posting_key=key,
                        provider="gemini",
                        model=model,
                        errors=rej.get("errors") or [],
                        raw_item=rej.get("item") or {},
                    )
                    stats["validation_rejected"] += 1
        except GeminiJudgeError as err:
            stats["errors"].append(str(err)[:200])
            break

    stats["unjudged"] = sum(
        1
        for _, v in to_judge
        if (v, "gemini") not in cached and not any((v, p) in cached for p in TIER2_PROVIDERS)
    )
    return cached, stats


def deep_judge_postings(
    connection,
    items,
    cached,
    profiles,
    cv_profile,
    cv_hash,
    *,
    judge=None,
    changed_keys=None,
    priority_keys=None,
    skip_keys=None,
    max_calls=3,
    batch_size=3,
    pause_seconds=16.0,
):
    """Run Tier-2 Gemini 4 Hydrogen (high thinking) deep audit on top Tier-1 matches."""
    connection.executescript(JUDGE_SCHEMA)
    p_hash = profile_digest(profiles)
    changed_keys = set(changed_keys or ())
    priority_keys = set(priority_keys or ())
    skip_keys = set(skip_keys or ())
    seen = set()
    pending = []
    deep_cached = 0
    deep_skipped = 0

    for posting, decisions, version in items:
        if not version or version in seen or not is_judge_eligible(posting, decisions, profiles):
            continue
        seen.add(version)
        if any((version, p) in cached for p in TIER2_PROVIDERS):
            deep_cached += 1
            continue
        gem = cached.get((version, "gemini"))
        if gem is None:
            continue
        _, gdata = gem
        scores = [
            int((gdata.get("internship") or {}).get("score") or 0),
            int((gdata.get("part_time") or {}).get("score") or 0),
        ]
        tiers = {
            (gdata.get("internship") or {}).get("tier"),
            (gdata.get("part_time") or {}).get("tier"),
        }
        if max(scores) >= 65 or bool(tiers & {"strong", "worth_discussing"}):
            pkey = f"{posting.source}:{posting.posting_id}"
            if pkey in skip_keys and pkey not in priority_keys:
                deep_skipped += 1
                continue
            prio = 0 if pkey in priority_keys else (1 if pkey in changed_keys else 2)
            pending.append((prio, -max(scores), posting, version, gdata))

    pending.sort(key=lambda row: (row[0], row[1], row[2].title))
    stats = {
        "deep_judged": 0,
        "deep_cached": deep_cached,
        "deep_remaining": len(pending),
        "deep_skipped": deep_skipped,
        "deep_errors": [],
    }
    if not judge or not pending or (max_calls is not None and max_calls <= 0):
        return cached, stats

    calls = 0
    step = max(1, int(batch_size))
    for idx in range(0, len(pending), step):
        if max_calls is not None and calls >= max_calls:
            break
        if calls > 0 and pause_seconds > 0:
            sleep(pause_seconds)
        chunk = pending[idx : idx + step]
        batch_input = [(p, gdata) for _, _, p, _, gdata in chunk]
        key_to_version = {f"{p.source}:{p.posting_id}": v for _, _, p, v, _ in chunk}
        try:
            model_label, verdicts = judge.evaluate_deep_batch(cv_profile, profiles, batch_input)
            calls += 1
            with connection:
                for pkey, result in verdicts.items():
                    version = key_to_version.get(pkey)
                    if not version:
                        continue
                    save_judgment(connection, version, p_hash, cv_hash, "gemini_deep", model_label, result)
                    cached[(version, "gemini_deep")] = (model_label, result)
                    stats["deep_judged"] += 1
        except GeminiJudgeError as err:
            print(f"Tier-2 Hydrogen deep judge paused: {err}")
            stats["deep_errors"].append(str(err)[:200])
            break

    stats["deep_remaining"] = sum(
        1 for _, _, _, v, _ in pending if not any((v, p) in cached for p in TIER2_PROVIDERS)
    )
    return cached, stats


def export_claude_queue(
    items,
    cached,
    profiles,
    cv_hash,
    destination,
    *,
    max_items=25,
):
    """Export top Gemini matches (deep review) and any unjudged eligible cards (fallback) for Claude Cloud Routine."""
    p_hash = profile_digest(profiles)
    deep_review = []
    fallback = []
    seen = set()

    for posting, decisions, version in items:
        if not version or version in seen or not is_judge_eligible(posting, decisions, profiles):
            continue
        seen.add(version)
        if any((version, p) in cached for p in TIER2_PROVIDERS):
            continue
        gem = cached.get((version, "gemini"))
        entry = {
            "posting_key": f"{posting.source}:{posting.posting_id}",
            "version": version,
            "employer": posting.employer,
            "source": posting.source,
            "title": posting.title,
            "location": posting.location,
            "url": posting.url,
            "kind": posting.kind,
            "work_type": posting.work_type,
            "body": posting.body[:6000],
            "regex_decisions": {k: asdict(v) for k, v in decisions.items()},
        }
        if gem is None:
            entry["queue_reason"] = "fallback_judge"
            fallback.append(entry)
        else:
            model, gdata = gem
            scores = [
                int((gdata.get("internship") or {}).get("score") or 0),
                int((gdata.get("part_time") or {}).get("score") or 0),
            ]
            tiers = {
                (gdata.get("internship") or {}).get("tier"),
                (gdata.get("part_time") or {}).get("tier"),
            }
            if max(scores) >= 65 or bool(tiers & {"strong", "worth_discussing"}):
                entry["queue_reason"] = "deep_review"
                entry["gemini_model"] = model
                entry["gemini_verdict"] = gdata
                deep_review.append((max(scores), entry))

    deep_review.sort(key=lambda pair: -pair[0])
    selected = [entry for _, entry in deep_review] + fallback
    selected = selected[:max_items]

    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "profile_hash": p_hash,
        "cv_hash": cv_hash,
        "counts": {
            "deep_review": sum(1 for x in selected if x["queue_reason"] == "deep_review"),
            "fallback_judge": sum(1 for x in selected if x["queue_reason"] == "fallback_judge"),
            "total": len(selected),
        },
        "items": selected,
    }
    dest = Path(destination)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return payload["counts"]["total"]


def import_claude_judgments(connection, path, *, imported_versions=None, provider=None):
    """Ingest new or updated Tier-2 verdicts (Claude or Codex) into SQLite."""
    source_path = Path(path)
    if not source_path.is_file():
        return 0
    data = json.loads(source_path.read_text(encoding="utf-8"))
    p_hash = data.get("profile_hash", "")
    cv_hash = data.get("cv_hash", "")
    model = str(data.get("model") or "claude-cloud-routine")
    resolved_provider = (
        provider
        or data.get("provider")
        or ("codex" if "codex" in model.casefold() or "codex" in source_path.name.casefold() else "claude")
    )
    if resolved_provider not in TIER2_PROVIDERS:
        resolved_provider = "claude"
    evaluations = data.get("evaluations") or []
    if not p_hash or not cv_hash or not isinstance(evaluations, list):
        return 0
    connection.executescript(JUDGE_SCHEMA)
    existing = {
        row[0]: row[1]
        for row in connection.execute(
            "SELECT version, result_json FROM llm_judgments WHERE profile_hash = ? AND cv_hash = ? AND provider = ?",
            (p_hash, cv_hash, resolved_provider),
        )
    }
    imported = 0
    with connection:
        for item in evaluations:
            if not isinstance(item, dict):
                continue
            version = item.get("version")
            if not isinstance(version, str) or not version or version.startswith("<"):
                continue
            serialized = compact(item)
            if existing.get(version) == serialized:
                continue
            save_judgment(connection, version, p_hash, cv_hash, resolved_provider, model, item)
            existing[version] = serialized
            if imported_versions is not None:
                imported_versions.add(version)
            imported += 1
    return imported


def extract_judgments_from_markdown(text, *, default_provider="codex", default_model="codex-pr-review"):
    """Extract a valid Tier-2 evaluations JSON payload from a PR review/comment markdown body."""
    if not text:
        return None
    candidates = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.S | re.I)
    stripped = text.strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        candidates.append(stripped)
    for raw in reversed(candidates):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(data, dict):
            continue
        evals = data.get("evaluations")
        if not isinstance(evals, list) or not evals:
            continue
        valid_evals = [
            item for item in evals
            if isinstance(item, dict)
            and isinstance(item.get("version"), str)
            and len(item["version"]) >= 8
            and not item["version"].startswith("<")
            and isinstance(item.get("internship"), dict)
            and isinstance(item.get("part_time"), dict)
            and item["internship"].get("tier") in {"strong", "worth_discussing", "stretch", "reject"}
            and item["part_time"].get("tier") in {"strong", "worth_discussing", "stretch", "reject"}
        ]
        if not valid_evals:
            continue
        p_hash = str(data.get("profile_hash") or "").strip()
        cv_hash = str(data.get("cv_hash") or "").strip()
        if not p_hash or not cv_hash or p_hash.startswith("<") or cv_hash.startswith("<"):
            continue
        return {
            "generated_at": str(data.get("generated_at") or datetime.now(timezone.utc).isoformat(timespec="seconds")),
            "profile_hash": p_hash,
            "cv_hash": cv_hash,
            "provider": str(data.get("provider") or default_provider),
            "model": str(data.get("model") or default_model),
            "evaluations": valid_evals,
        }
    return None


def trigger_claude_routine(webhook_url, token, payload):
    """Fire Anthropic Claude Code Routine API trigger if configured."""
    if not webhook_url:
        return False, "no webhook configured"
    headers = {
        "Content-Type": "application/json",
        "anthropic-beta": "experimental-cc-routine-2026-04-01",
        "anthropic-version": "2023-06-01",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if isinstance(payload, dict) and "text" in payload and len(payload) == 1:
        body = payload
    elif isinstance(payload, str):
        body = {"text": payload}
    else:
        body = {"text": json.dumps(payload, ensure_ascii=False)}
    req = Request(
        webhook_url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urlopen(req, timeout=15) as resp:
            return 200 <= resp.status < 300, f"HTTP {resp.status}"
    except HTTPError as err:
        detail = ""
        try:
            detail = " ".join(err.read().decode("utf-8", errors="replace").split())[:120]
        except OSError:
            pass
        return False, f"HTTP {err.code}: {detail}" if detail else f"HTTP {err.code}"
    except (URLError, TimeoutError, OSError) as err:
        return False, str(err)[:160]
