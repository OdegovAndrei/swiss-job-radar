"""Rank postings against the two editable profiles and retain the evidence."""

from dataclasses import dataclass
from datetime import date, datetime
import csv
import json
from pathlib import Path
import re
from textwrap import shorten
import unicodedata
from urllib.parse import urlsplit

from sources import GEM_SOURCES, Posting


ROLE_ALIASES = {
    "business analyst": ("analyste metier", "business analysis"),
    "data analyst": ("analyste de donnees", "data analysis"),
    "product / customer analyst": ("product analyst", "customer analyst", "customer analytics", "analyste produit"),
    "bi": ("business intelligence", "power bi", "tableau software"),
    "pricing": ("tarification", "actuarial pricing"),
    "forecasting": ("prevision", "time series"),
    "quantitative analyst": ("analyste quantitatif", "quantitative analysis"),
    "data scientist": ("data science", "science des donnees"),
    "applied ml / ai engineer": ("machine learning", "apprentissage automatique", "ml engineer", "ai engineer"),
    "research engineer": ("ingenieur de recherche", "research software engineer"),
    "nlp / search": ("nlp", "information retrieval", "ranking", "traitement automatique du langage"),
    "computer vision": ("vision par ordinateur",),
    "mlops": ("ml ops", "model deployment"),
    "data / analytics engineer": ("data engineer", "analytics engineer", "data engineering", "ingenieur donnees"),
    "analytique": ("analytics", "analyse de donnees", "data analysis", "business analyst", "data analyst"),
    "analyse": ("analytics", "data analysis", "business analyst", "data analyst"),
    "statistique": ("statistics", "statistical", "statistiques", "statisticien", "statisticienne"),
    "traitement de donnees": ("data processing", "data engineering"),
    "ml": ("machine learning", "applied ai", "mlops"),
    "analytics": ("analytique de donnees", "business analytics", "analyse de donnees",
                  "data analysis", "data analyst", "business analyst"),
    "statistics": ("statistique", "statistiques", "statistical", "statisticien", "statisticienne"),
    "data processing": ("traitement de donnees", "data engineering"),
}

REGIONS = {
    "geneva": (
        "geneva", "geneve", "genf", "carouge", "meyrin", "vernier", "lancy", "grand-lancy", "petit-lancy",
        "plan-les-ouates", "grand-saconnex", "versoix", "onex", "thonex", "chene-bougeries", "chene-bourg",
        "bernex", "satigny", "bellevue", "pregny-chambesy", "cointrin", "acacias", "champel",
        "collonges-bellerive", "vessy", "troinex", "la plaine", "dardagny", "cologny", "confignon",
    ),
    "lausanne": (
        "lausanne", "gland", "nyon", "morges", "renens", "ecublens", "saint-sulpice", "pully", "prilly",
        "chavannes", "chavannes-pres-renens", "bussigny", "crissier", "epalinges", "vevey", "corsier-sur-vevey",
        "montreux", "rolle", "aubonne", "etoy", "coppet", "tolochenaz", "eysin", "prangins", "signy",
        "lutry", "paudex", "romanel-sur-lausanne", "lonay", "denges", "st-prex", "saint-prex",
        "vaud", "canton de vaud",
    ),
    "neuchatel": (
        "neuchatel", "serrieres", "marin-epagnier", "peseux", "corcelles", "cortaillod", "boudry", "colombier",
    ),
}
MONTHS = {
    name: month for month, aliases in enumerate((
        "janvier january", "fevrier february", "mars march", "avril april",
        "mai may", "juin june", "juillet july", "aout august",
        "septembre september", "octobre october", "novembre november", "decembre december"
    ), start=1) for name in aliases.split()
}
INTERNSHIP = r"\b(?:intern(?:ship)?|stage|stagiaire|praktikum)\b"
INTERNSHIP_OFFER = r"\b(?:this internship|internship position|ce stage|poste de stagiaire|praktikumsstelle)\b"
DOCTORAL_TRAINING = r"(?<!post-)\b(?:phd candidate|pdd candidate|doctoral student|doctorant(?:e|[.·-]e)?|doktorand\w*)\b"
POSTDOC_ROLE = re.compile(r"\bpost[- ]?doc(?:toral|torant(?:e|[.·-]e)?)?\b")
APPRENTICESHIP_ROLE = re.compile(r"\b(?:apprenti(?:e|ssage)?|cfc\b|lehre\b|berufslehre|lernende\w*|dual(?:es)? studium)\b")
EXPLICIT_INTERN = re.compile(r"\b(?:intern(?:ship)?|stagiaire|stage|trainee(?:ship)?|praktik\w*)\b")
MANAGING_INTERNS = re.compile(
    r"\b(?:head|director|manager|lead|responsable)\s+(?:of|for|de|des)\s+(?:the\s+)?(?:intern|stage|trainee|graduate)\w*\b"
)
INTERNSHIP_FORMAT_REASON = "Format — internship option is not stated in the posting."
INTERNSHIP_FORMAT_POLICIES = {
    "Declared internships only": False,
    "Review format for relevant roles": True,
}
DEFAULT_FORMAT_POLICY = "Review format for relevant roles"
EXPERIENCE_LIMIT_LABEL = "Required experience cutoff, years"
DEFAULT_EXPERIENCE_LIMIT = 5
EXPERIENCE_REVIEW_AT = 3
EARLY_CAREER = re.compile(r"\b(?:intern(?:ship)?|stagiaire|stage|trainee(?:ship)?|graduate|junior|entry[ -]level|debutant(?:e)?|praktik\w*)\b")
SENIOR_ROLE = re.compile(
    r"\b(?:senior|sr\.?|principal|lead(?! generation)|director|directeur|directrice|head of|vice president|vp\b"
    r"|chief\b|cfo|cto|ceo|coo|executive\b|partner\b|manager|responsable|leiter(?:in)?"
    r"|architect(?:e)?|architekt(?:in)?"
    r"|professeur(?:e|[.·-]e)?|professor|dozent(?::?in)?|maitre d['’]enseignement)\b"
    r"|\bchef(?:fe|[.·-]fe)?\s+(?:de|d['’]|du|des)\b"
    r"|\bstaff\s+(?:(?:software|data|machine learning)\s+)?(?:engineer|scientist)\b"
)
MIDDLE_ROLE = re.compile(r"\b(?:middle|mid[ -](?:level|senior)|intermediate|intermediaire|confirme(?:e)?)\b")
EXPERIENCE_NUMBERS = {word: number for number, spellings in enumerate((
    "one un une ein", "two deux zwei", "three trois drei", "four quatre vier", "five cinq funf",
    "six sechs", "seven sept sieben", "eight huit acht", "nine neuf neun", "ten dix zehn",
), start=1) for word in spellings.split()}
EXPERIENCE_NUMBER = r"(?:\d{1,2}(?:[.,]\d+)?|" + "|".join(EXPERIENCE_NUMBERS) + ")"
EXPERIENCE_YEARS = re.compile(
    rf"(?<![\w.,])({EXPERIENCE_NUMBER})(?:\s*(?:-|–|to|a|bis)\s*{EXPERIENCE_NUMBER}|\s*\+)?\s*(?:years?|yrs?|ans?|jahre?n?)\s*"
    r"(?:(?:of\s+)?(?:(?:relevant|professional|related|work|practical|hands-on)\s+)*experience"
    r"|d['’]\s*experience|(?:berufs)?erfahrung)\b"
)
REQUIRED_EXPERIENCE = re.compile(r"\b(?:min\.?|minimum|at least|au moins|mindestens|required|requis(?:e|es)?|exige(?:e|es)?)\b")
OPTIONAL_EXPERIENCE = re.compile(
    r"\b(?:preferred|desirable|nice to have|a plus|atout|un plus|souhaite(?:e|es)?|idealement|ideally"
    r"|von vorteil|wunschenswert|up to|jusqu['’]a|bis zu)\b"
)
REQUIREMENT_HEADINGS = {"qualifications", "requirements", "required qualifications", "minimum qualifications",
                        "titre et competences exiges", "titres et competences exiges", "qualifications requises",
                        "profil", "profil recherche", "your profile", "anforderungen", "ihr profil"}
OPTIONAL_HEADINGS = {"preferred qualifications", "nice to have", "souhaite", "atouts", "von vorteil"}
DOCTORATE = r"\b(?:ph\.?d|doctoral degree|doctorate|doctorat|doktortitel|abgeschlossene promotion)\b\.?"
DOCTORATE_PREFIX = r"(?:(?:a|an|un|une|completed|relevant|related|diplome de)\s+)*"
DOCTORATE_REQUIRED = re.compile(
    rf"{DOCTORATE}\s+(?:is\s+)?(?:required|mandatory|requis(?:e)?|exige(?:e)?|obligatoire|vorausgesetzt)\b"
    rf"|\b(?:must (?:hold|have)|requires?|titulaire d['’](?:un\s+)?)\s*{DOCTORATE_PREFIX}{DOCTORATE}"
)
DOCTORATE_STATED = re.compile(
    rf"^\W*{DOCTORATE_PREFIX}{DOCTORATE}(?!(?:[ -]level|\s+(?:candidates?|students?|supervision|program))\b)"
)
DOCTORATE_ALTERNATIVE = re.compile(
    r"\b(?:or|ou|oder|alternatively)\b.{0,70}"
    r"(?:\bmaster\b|\bm\.?sc\.?\b|\bbachelor\b|\bequivalent(?:e)?\b(?!\s+doctoral)|experience equivalente)"
    r"|\b(?:master|bachelor|m\.?sc\.?)\b.{0,70}\b(?:or|ou|oder)\b.{0,35}" + DOCTORATE
)
DOCTORATE_OPTIONAL = re.compile(
    rf"{DOCTORATE}\s+(?:candidates?\s+)?(?:is\s+)?(?:not required|non requis|non exige|optional|optionnel|welcome)\b"
)
DATA_ROLES = {"data analyst", "data / analytics engineer", "data scientist", "analytics", "data processing"}
RELATED_DATA_WORK = re.compile(
    r"\b(?:gestionnaire de donnees|gestion des donnees|data steward|data management|data quality|qualite des donnees)\b"
)
HOURS = r"(?:hours?|heures?|h|stunden)\s*(?:per|par|/|pro|a)\s*(?:week|semaine|wk|woche)"
RANGE = r"(?:\s*(?:-|–|to|a|and|et|bis)\s*(\d{1,2}(?:[.,]\d+)?))?"
START_LABEL = r"(?:date de debut|entree en fonction|prise de poste|start(?:ing)? (?:day|date|on|in)|starts? (?:on|in)|debut (?:en|le))"
AGREE_START = (
    r"date (?:est )?a convenir", r"date a discuter", r"entree en fonction.{0,45}a convenir",
    r"flexible start(?:ing)? date", r"start(?:ing)? date.{0,30}(?:flexible|negotiable|by agreement)",
    r"start date.{0,15}can be adjusted",
)
FIXED_START = (
    r"(?:start(?:ing)? date|date de debut).{0,40}(?:fixed|non.negotiable|imperative|non.negociable)",
    r"(?:fixed|non.negotiable) start(?:ing)? date",
)
EXTEND = (
    r"possibilite (?:d['’]extension|de (?:prolongation|renouvellement))",
    r"(?:option|possibility|possible) (?:to extend|of an extension)",
    r"(?:duration|duree).{0,25}(?:flexible|negotiable|can be adjusted)",
    r"prolongation possible",
)
NO_EXTEND = (
    r"(?:no extension|cannot be extended|not extendable|non renouvelable|non prolongeable)",
    r"pas de (?:prolongation|renouvellement)",
    r"(?:duration|duree).{0,25}(?:fixed|non.negotiable|non.negociable)",
)
FULL_TIME = r"\b(?:full.time|plein temps|temps plein|100\s*%)"
WORK_HOURS = r"(?:hours|workload|work rate|schedule|taux d.activite|temps de travail|horaire)"
REDUCE_HOURS = (
    WORK_HOURS + r"[^.\n]{0,45}(?:can be reduced|negotiable|peut etre reduit|negociable|a convenir)",
    r"possibilite de reduire (?:le taux|le temps de travail|les heures)",
)
FIXED_HOURS = (
    WORK_HOURS + r"[^.\n]{0,45}(?:cannot be reduced|non.negotiable|ne peut pas etre reduit|non.negociable)",
    r"(?:full.time only|no part.time|temps plein uniquement|pas de temps partiel)",
)
TASK_HEADINGS = {"description du poste", "job description", "responsibilities", "main duties",
                 "your responsibilities", "mission", "missions", "vos missions", "votre mission"}
OTHER_HEADINGS = REQUIREMENT_HEADINGS | OPTIONAL_HEADINGS | {"additional information", "informations complementaires", "contact"}
SECONDARY_TASK = re.compile(r"\b(?:occasionally|occasional|as needed|ponctuellement|a l'occasion|bei bedarf)\b")


def fold(text):
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))


def has(word, text):
    return bool(re.search(r"(?<!\w)" + re.escape(word) + r"(?!\w)", text))


@dataclass(frozen=True)
class Profiles:
    internship_start: date
    internship_months: int
    part_time_start: date
    part_time_end: date
    max_hours: int
    internship_roles: tuple[str, ...]
    part_time_roles: tuple[str, ...]
    internship_region: str
    part_time_region: str
    prefer_gem: bool
    prefer_unige: bool
    review_unconfirmed_internship: bool = True
    internship_experience_limit: int = DEFAULT_EXPERIENCE_LIMIT
    part_time_experience_limit: int = DEFAULT_EXPERIENCE_LIMIT


def read_profiles(path):
    path = Path(path)
    with path.open(encoding="utf-8-sig", newline="") as file:
        rows = list(csv.reader(file)) if path.suffix.lower() == ".csv" else json.load(file)["values"]
    return profiles_from_rows(rows)


def profiles_from_rows(rows):
    wanted = {"Internship", "Part-time"}
    data = {(row[0], row[1]): str(row[2]).strip() for row in rows if len(row) >= 3 and row[0] in wanted}

    def value(profile, criterion):
        v = data.get((profile, criterion))
        if not v:
            raise ValueError(f"Profile '{profile}' is missing criterion '{criterion}'")
        return v

    def day(text, fmt):
        return datetime.strptime(text, fmt).date()

    def terms(*texts):
        return tuple(dict.fromkeys(fold(v.strip()) for text in texts for v in text.split(",") if v.strip()))

    internship = "Internship"
    part_time = "Part-time"
    format_policy = data.get((internship, "Role format"), DEFAULT_FORMAT_POLICY)
    if format_policy not in INTERNSHIP_FORMAT_POLICIES:
        raise ValueError(f"Unknown internship format policy: {format_policy}")
    result = Profiles(
        day(value(internship, "Earliest start"), "%d.%m.%Y"),
        int(value(internship, "Target duration, months")),
        day(value(part_time, "Target start month"), "%m.%Y"),
        day(value(part_time, "Target end month"), "%m.%Y"),
        int(value(part_time, "Max hours per week")),
        terms(value(internship, "Analytics roles"), value(internship, "Data and ML roles")),
        terms(value(part_time, "Relevant tasks").split(" and other")[0]),
        value(internship, "Region"),
        value(part_time, "Geography"),
        has("gem", fold(value(internship, "Employer priority"))),
        "unige" in fold(value(part_time, "Early start option")),
        INTERNSHIP_FORMAT_POLICIES[format_policy],
        int(data.get((internship, EXPERIENCE_LIMIT_LABEL), DEFAULT_EXPERIENCE_LIMIT)),
        int(data.get((part_time, EXPERIENCE_LIMIT_LABEL), DEFAULT_EXPERIENCE_LIMIT)),
    )
    if result.max_hours <= 0 or result.internship_months <= 0 or result.part_time_end < result.part_time_start:
        raise ValueError("Check months, dates, and weekly hours in profiles")
    if min(result.internship_experience_limit, result.part_time_experience_limit) < 1:
        raise ValueError("Required experience cutoff must be at least 1 year")
    return result


def location_matches(location, region):
    """Expand supported areas. Additional cities can be typed in their local spelling."""
    choices = [fold(x.strip()) for x in region.split(",") if x.strip()]
    terms = []
    for choice in choices:
        region_words = re.split(r"\s+and\s+(?:surroundings|area)", choice)[0]
        terms.extend(REGIONS.get(region_words, (region_words,)))
    return any(has(x, fold(location)) for x in terms)


def evidence(text, patterns):
    searchable = fold(text)
    for pattern in patterns:
        match = re.search(pattern, searchable)
        if match:
            return " ".join(text[max(0, match.start() - 14):match.end() + 24].split())
    return ""


def flexibility(text, positive, negative):
    if quote := evidence(text, negative):
        return "restricted", quote
    if quote := evidence(text, positive):
        return "flexible", quote
    return "unknown", ""


def stated_start(text):
    normal = fold(text)
    months = "|".join(MONTHS)
    label = START_LABEL + r"\s*[:–-]?\s*"
    patterns = (
        (label + r"(\d{1,2})[./](\d{1,2})[./](\d{4})\b", lambda m: (int(m[3]), int(m[2]), int(m[1]))),
        (label + r"(\d{4})-(\d{2})-(\d{2})\b", lambda m: tuple(int(n) for n in m.groups())),
        (label + rf"(?:(\d{{1,2}})(?:er|st|nd|rd|th)?\s+)?({months})\s+(\d{{4}})\b",
         lambda m: (int(m[3]), MONTHS[m[2]], int(m[1] or 1))),
    )
    for pattern, parts in patterns:
        m = re.search(pattern, normal)
        if not m:
            continue
        try:
            return date(*parts(m)), " ".join(text[m.start():m.end()].split())
        except ValueError:
            continue
    return None, ""


def stated_duration(text):
    months = r"(?<!\d)(\d{1,2})" + RANGE + r"[-\s]*(?:months?|mois|monate)\b"
    context = r"\b(?:duration|duree|internship(?: of| for)?|stage(?: de)?|contract(?: of| for)?|contrat(?: de)?)"
    patterns = (context + r"\s*[:–-]?\s*" + months, months + r"\s+(?:internship|stage|contract|contrat)\b")
    for pattern in patterns:
        if m := re.search(pattern, fold(text)):
            bounds = tuple(sorted(float(n.replace(',', '.')) for n in (m[1], m[2] or m[1])))
            return bounds, " ".join(text[m.start():m.end()].split())
    return None, ""


def stated_hours(text, maximum):
    number = r"(\d{1,2}(?:[.,]\d+)?)"
    norm = fold(text)
    full_basis = re.search(r"(?:full.time equivalent|base (?:a |de )?100\s*%|plein temps)\s*(?:is|est de|:|=)?\s*"
                           + number + r"\s*" + HOURS, norm)
    workload_pattern = r"\b" + number + RANGE + r"\s*" + HOURS
    workload = next((m for m in re.finditer(workload_pattern, norm)
                     if not full_basis or not (full_basis.start() <= m.start() < full_basis.end())), None)
    rate_number = r"(?<![\d.,])(\d{1,3}(?:[.,]\d+)?)"
    percent = rate_number + r"(?:\s*%?\s*(?:-|–|to|a|and|et|bis)\s*(\d{1,3}(?:[.,]\d+)?))?"
    rate = re.search(r"(?:taux d.activite|workload|work rate)\s*[:–-]?\s*" + percent + r"\s*%?", norm)
    if not rate:
        rate = re.search(percent + r"\s*%", fold(text.split("\n", 1)[0]))
    conversion = ""
    if workload:
        bounds = [float(n.replace(",", ".")) for n in (workload[1], workload[2] or workload[1])]
    elif full_basis and rate:
        basis = float(full_basis[1].replace(",", "."))
        bounds = [float(n.replace(",", ".")) * basis / 100 for n in (rate[1], rate[2] or rate[1])]
        rate_label = f"{rate[1]}–{rate[2]}%" if rate[2] else f"{rate[1]}%"
        hours_label = f"{bounds[0]:g}–{bounds[1]:g}" if bounds[0] != bounds[1] else f"{bounds[0]:g}"
        conversion = f"{rate_label} of {basis:g} h/wk = {hours_label} h/wk"
    else:
        return "clarify hours", text[rate.start():rate.end()].strip() if rate else ""
    low, high = sorted(bounds)
    status = "above limit" if low > maximum else "within limit" if high <= maximum else "clarify hours"
    return status, conversion or " ".join(text[workload.start():workload.end()].split())


def task_text(body):
    lines = []
    in_tasks = True
    for line in body.splitlines():
        heading = fold(line).strip().rstrip(":").rstrip()
        if heading in TASK_HEADINGS:
            in_tasks = True
        elif heading in OTHER_HEADINGS:
            in_tasks = False
        elif in_tasks:
            lines.append(line)
    return "\n".join(lines)


def role_level(posting):
    for label in (posting.title, posting.kind):
        normal = fold(label)
        # Some job boards group mid-level and senior roles under a single label.
        separate_levels = re.sub(r"\bmid[ -]senior\b", "mid-level", normal)
        if EXPLICIT_INTERN.search(separate_levels) and not MANAGING_INTERNS.search(separate_levels):
            return "early", label
        early = EARLY_CAREER.search(separate_levels)
        senior = SENIOR_ROLE.search(separate_levels)
        if early and (senior is None or early.start() < senior.start()):
            return "early", label
        if senior and not re.search(r"\bassistant(?:e)? (?:to|du|de la)\b", normal):
            return "senior", label
        if MIDDLE_ROLE.search(normal):
            return "middle", label
    return "", ""


def requirement_statements(body):
    in_requirements = False
    body = re.sub(r"\n\s*((?:or|ou|oder|alternatively)\s+)", r" \1", body, flags=re.I)
    for line in body.splitlines():
        heading = fold(line).strip().rstrip(":").strip()
        if heading in REQUIREMENT_HEADINGS:
            in_requirements = True
            continue
        if heading in OPTIONAL_HEADINGS:
            in_requirements = None
            continue
        if heading in TASK_HEADINGS or heading in OTHER_HEADINGS:
            in_requirements = False
            continue
        if in_requirements is None:
            continue
        for sentence in re.split(r";|(?<!ph\.d\.)(?<=[.!?])\s+", line, flags=re.I):
            yield sentence, in_requirements


def minimum_required_experience(body):
    minimum, quote = 0, ""
    for sentence, in_requirements in requirement_statements(body):
        normal = fold(sentence)
        if OPTIONAL_EXPERIENCE.search(normal) or not (in_requirements or REQUIRED_EXPERIENCE.search(normal)):
            continue
        years = [EXPERIENCE_NUMBERS[match[1]] if match[1] in EXPERIENCE_NUMBERS else float(match[1].replace(",", "."))
                 for match in EXPERIENCE_YEARS.finditer(normal)]
        if years:
            required = min(years) if re.search(r"\b(?:or|ou|oder)\b", normal) else max(years)
            if required > minimum:
                minimum, quote = required, " ".join(sentence.split()).rstrip(".")
    return minimum, quote


def required_doctorate(body):
    for sentence, in_requirements in requirement_statements(body):
        normal = fold(sentence.strip())
        if not (DOCTORATE_REQUIRED.search(normal) or (in_requirements and DOCTORATE_STATED.search(normal))):
            continue
        if OPTIONAL_EXPERIENCE.search(normal) or DOCTORATE_OPTIONAL.search(normal) or DOCTORATE_ALTERNATIVE.search(normal):
            continue
        return " ".join(sentence.split()).rstrip(".")
    return ""


def role_matches(posting, choices):
    title = fold(posting.title)
    tasks = re.split(r"[\n;]+|(?<=[.!?])\s+", task_text(posting.body))
    primary = "\n".join(fold(task) for task in tasks if not SECONDARY_TASK.search(fold(task)))
    secondary = [task.strip() for task in tasks if SECONDARY_TASK.search(fold(task))]
    matches = {}
    secondary_evidence = ""
    for role in choices:
        for term in (role, *ROLE_ALIASES.get(role, ())):
            if has(term, title):
                matches[role] = (2, term)
                break
            if has(term, primary):
                matches.setdefault(role, (1, term))
            elif not secondary_evidence:
                secondary_evidence = next((task for task in secondary if has(term, fold(task))), "")
    return matches, secondary_evidence


@dataclass(frozen=True)
class Decision:
    level: str
    reason: str
    score: int = 0
    lower_priority: bool = False


def assess(posting: Posting, profiles: Profiles, *, reviewed_focus: str | None = None):
    """Apply the same conditions to automated matches and reviewed task relevance."""
    title_and_type = fold(" ".join((posting.title, posting.kind, posting.work_type)))
    text = posting.title + "\n" + posting.body
    tasks = task_text(posting.body)
    internship = bool(re.search(INTERNSHIP, title_and_type) or re.search(INTERNSHIP_OFFER, fold(tasks)))
    doctoral_training = bool(re.search(DOCTORAL_TRAINING, title_and_type))
    postdoc = bool(POSTDOC_ROLE.search(title_and_type))
    apprenticeship = bool(
        APPRENTICESHIP_ROLE.search(title_and_type)
        and not EXPLICIT_INTERN.search(title_and_type)
        and not re.search(r"\b(?:master|m\.?sc\.?)\b", title_and_type)
    )
    seniority, level_evidence = role_level(posting)
    experience, experience_evidence = minimum_required_experience(posting.body)
    doctorate = required_doctorate(posting.body)
    data_evidence = next((shorten(line, 140, placeholder="…") for line in f"{posting.title}\n{tasks}".splitlines()
                          if RELATED_DATA_WORK.search(fold(line))), "")
    conditions = {}
    for kind, choices, area, experience_limit in (
        ("Internship", profiles.internship_roles, profiles.internship_region, profiles.internship_experience_limit),
        ("Part-time", profiles.part_time_roles, profiles.part_time_region, profiles.part_time_experience_limit),
    ):
        outside = not location_matches(posting.location, area)
        country = posting.location.rpartition(",")[2].strip().lower()
        foreign = outside and bool(re.fullmatch(r"[a-z]{2}", country)) and country != "ch"
        if foreign and not posting.body:
            conditions[kind] = Decision("out of scope", f"Location — {posting.location} is outside the commuting area.")
            continue
        if not posting.body:
            conditions[kind] = Decision("unchecked", "Full posting details were not loaded.")
            continue
        blockers, questions = [], []
        lower_priority = False
        if postdoc:
            blockers.append("Education — postdoctoral role (requires PhD).")
        elif doctorate:
            blockers.append(f"Education — mandatory PhD (\"{shorten(doctorate, 160, placeholder='…')}\").")
        if apprenticeship:
            blockers.append("Format — vocational apprenticeship (CFC/Lehre).")
        if seniority == "senior":
            blockers.append(f"Level — senior or leadership role \"{level_evidence}\".")
        elif seniority == "middle":
            questions.append(f"Level — verify candidate seniority requirements for \"{level_evidence}\".")
            lower_priority = True
        if experience >= experience_limit:
            blockers.append(f"Experience — required minimum {experience:g} years (\"{experience_evidence[:160]}\").")
        elif experience >= EXPERIENCE_REVIEW_AT:
            questions.append(f"Experience — check CV against required minimum of {experience:g} years.")
            lower_priority = True
        if foreign:
            blockers.append(f"Location — {posting.location} is outside the commuting area.")
        elif outside:
            questions.append(f"Check commute to office ({posting.location})." if posting.location
                             else "Clarify office address and onsite schedule.")
            lower_priority |= bool(posting.location)
        secondary_task = ""
        if reviewed_focus is None:
            matches, secondary_task = role_matches(posting, choices)
            fit = ", ".join(dict.fromkeys(v[1] for v in matches.values()))
            score = sum(v[0] for v in matches.values())
        else:
            fit = reviewed_focus
            score = int(bool(fit))
        if not fit and secondary_task:
            blockers.append(f"Scope — matched only on a secondary task \"{secondary_task.rstrip('.')[:160]}\".")
        elif not fit and data_evidence and DATA_ROLES.intersection(choices):
            questions.append(f"Scope — adjacent data work (\"{data_evidence}\"). Clarify share of analytical tasks.")
            lower_priority = True
        elif not fit:
            blockers.append("Scope — core duties do not match the selected target roles.")
        details = [f"Scope — {fit}."]
        restrictions = []
        needs_reduction = False
        if kind == "Internship":
            if doctoral_training:
                blockers.append("Format — PhD program intake.")
            elif not internship and profiles.review_unconfirmed_internship:
                questions.append("Clarify whether the employer can frame this role as a UniGE internship.")
            elif not internship:
                blockers.append(INTERNSHIP_FORMAT_REASON)
            else:
                start, start_quote = stated_start(text)
                duration, duration_quote = stated_duration(text)
                start_flex, _ = flexibility(text, AGREE_START, FIXED_START)
                length_flex, _ = flexibility(text, EXTEND, NO_EXTEND)
                if start and start < profiles.internship_start and start_flex == "restricted":
                    restrictions.append(f"Start — fixed to {start:%d.%m.%Y}, earlier than {profiles.internship_start:%d.%m.%Y}.")
                elif not start or start < profiles.internship_start:
                    questions.append(f"Clarify whether a {profiles.internship_start:%m.%Y} start is possible."
                                     + (f" Start flexibility: {start_flex}." if start else ""))
                if duration and max(duration) < profiles.internship_months and length_flex == "restricted":
                    restrictions.append(f"Duration — up to {max(duration):g} months without extension to {profiles.internship_months} months.")
                elif not duration or min(duration) < profiles.internship_months:
                    questions.append(f"Clarify whether a {profiles.internship_months}-month duration is possible."
                                     + (f" Duration flexibility: {length_flex}." if duration else ""))
                details.extend(filter(None, (start_quote, duration_quote)))
            priority = score + int(profiles.prefer_gem and posting.source in GEM_SOURCES)
        else:
            if doctoral_training:
                blockers.append("Format — PhD program intake.")
            start, start_quote = stated_start(text)
            start_flex, _ = flexibility(text, AGREE_START, FIXED_START)
            hours, quote = stated_hours(text, profiles.max_hours)
            advertised_full_time = bool(re.search(FULL_TIME, title_and_type) or
                                        (hours == "clarify hours" and re.search(r"\b100\s*%\s*$", quote)))
            if advertised_full_time and hours == "clarify hours":
                quote = "Advertised as full-time."
            outside_window = start and not profiles.part_time_start <= start < date_after_month(profiles.part_time_end)
            if outside_window and start_flex == "restricted":
                restrictions.append(f"Start — fixed to {start:%d.%m.%Y}, outside the part-time window.")
            elif not start or outside_window:
                questions.append(f"Clarify start within {profiles.part_time_start:%m.%Y}–{profiles.part_time_end:%m.%Y}.")
            if (posting.source == "unige" and profiles.prefer_unige and start
                    and profiles.part_time_start <= start < date_after_month(profiles.part_time_start)):
                questions.append("Clarify early-start work permit approval.")
            priority = score + int(bool(re.search(r"\b(?:research|recherche)\b", fold(posting.title))))
            flexibility_status, _ = flexibility(text, REDUCE_HOURS, FIXED_HOURS)
            above_limit = hours == "above limit" or (advertised_full_time and hours == "clarify hours")
            if above_limit and flexibility_status == "restricted":
                restrictions.append(f"Workload — {quote.rstrip('.')}. Reducing to {profiles.max_hours} h/wk is excluded.")
            elif above_limit:
                needs_reduction = True
                lower_priority = lower_priority or (advertised_full_time and flexibility_status == "unknown")
                questions.append(f"Can workload be reduced to {profiles.max_hours} h/wk? {quote.rstrip('.')}. "
                                 f"Reduction flexibility: {flexibility_status}.")
            elif hours == "clarify hours":
                questions.append(f"Clarify whether up to {profiles.max_hours} h/wk is possible.")
            details.extend(filter(None, (quote, start_quote)))
        if blockers:
            level, reasons = "out of scope", blockers + restrictions
        elif restrictions:
            level, reasons = "restricted", restrictions
        elif questions:
            level, reasons = "discuss reduction" if needs_reduction else "discuss terms", questions
        else:
            level, reasons = "fit", details
        conditions[kind] = Decision(level, " · ".join(reasons), priority,
                                    lower_priority and level in {"discuss terms", "discuss reduction"})
    return conditions


def date_after_month(day):
    return date(day.year + (day.month == 12), day.month % 12 + 1, 1)


SPECIALIZED_AGGREGATORS = {"epflip", "biopole", "myscience", "swissaijob", "talendo"}
BROAD_AGGREGATORS = {"jseek", "jobroom", "email_alerts"}

EMPLOYER_ALIASES = (
    (("msc cruises", "msc croisiere"), "msc cruises"),
    (("msc mediterranean shipping", "mediterranean shipping", "msc"), "msc"),
    (("swiss federal institute of technology lausanne", "ecole polytechnique federale de lausanne", "epfl"), "epfl"),
    (("hopitaux universitaires de geneve", "hug"), "hug"),
    (("universite de geneve", "university of geneva", "unige"), "unige"),
    (("centre hospitalier universitaire vaudois", "chuv"), "chuv"),
    (("universite de neuchatel", "university of neuchatel", "unine"), "unine"),
    (("etat de vaud", "canton de vaud", "canton of vaud"), "etat de vaud"),
    (("becton dickinson", "bd"), "bd"),
    (("bristol myers squibb", "bms"), "bms"),
    (("philip morris", "pmi"), "pmi"),
    (("procter gamble", "procter and gamble", "p g"), "pg"),
    (("louis dreyfus", "ldc"), "ldc"),
    (("dsm firmenich", "firmenich"), "dsm firmenich"),
    (("jp morgan", "j p morgan", "jpmorgan"), "jpmorgan"),
    (("union bancaire privee", "ubp"), "ubp"),
    (("banque cantonale vaudoise", "bcv"), "bcv"),
    (("banque cantonale de geneve", "bcge"), "bcge"),
    (("bnp paribas",), "bnp paribas"),
    (("swiss institute of bioinformatics", "sib"), "sib"),
    (("swiss data science center", "sdsc"), "sdsc"),
    (("international committee of the red cross", "icrc", "cicr"), "icrc"),
    (("ernst young", "ey"), "ey"),
    (("japan tobacco international", "jti"), "jti"),
    (("lombard odier",), "lombard odier"),
    (("banque pictet", "pictet"), "pictet"),
    (("ares trading", "merck serono", "merck"), "merck"),
    (("logitech",), "logitech"),
    (("rolex",), "rolex"),
    (("deloitte",), "deloitte"),
    (("swisscom",), "swisscom"),
    (("proton",), "proton"),
    (("ferring",), "ferring"),
    (("gunvor",), "gunvor"),
    (("richemont",), "richemont"),
    (("swissquote",), "swissquote"),
    (("vaudoise",), "vaudoise"),
    (("nestle",), "nestle"),
    (("cern",), "cern"),
    (("csem",), "csem"),
    (("elca",), "elca"),
    (("ubs",), "ubs"),
    (("sgs",), "sgs"),
)
LEGAL_SUFFIXES = re.compile(
    r"\b(?:sa|s\s*a|sarl|s\s*a\s*r\s*l|ag|gmbh|ltd|limited|inc|corp|corporation|llc|"
    r"suisse|switzerland|schweiz|europe|group|international|holdings?|pharma|"
    r"liability|company|management|services|trading|bank)\b"
)
TITLE_NOISE = re.compile(
    r"\((?:h/f(?:/[dx])?|f/h(?:/[dx])?|m/f(?:/[dx])?|f/m(?:/[dx])?|m/w(?:/[dx])?|w/m(?:/[dx])?|"
    r"all genders|tous genres|\d{1,3}\s*%?\s*(?:[-–/]|to|a)\s*\d{1,3}\s*%|\d{1,3}\s*%)\)"
    r"|\b\d{1,3}\s*%?\s*(?:[-–/]|to|a)\s*\d{1,3}\s*%"
    r"|\b\d{1,3}\s*%"
    r"|\b(?:h/f(?:/[dx])?|f/h(?:/[dx])?|m/f(?:/[dx])?|f/m(?:/[dx])?|m/w(?:/[dx])?|w/m(?:/[dx])?)\b"
)


def source_authority(source):
    if source in BROAD_AGGREGATORS:
        return 2
    if source in SPECIALIZED_AGGREGATORS:
        return 1
    return 0


def canonical_title(title):
    cleaned = TITLE_NOISE.sub(" ", fold(title or ""))
    return re.sub(r"[^a-z0-9]+", " ", cleaned).strip()


def canonical_employer(employer):
    cleaned = re.sub(r"[^a-z0-9]+", " ", fold(employer or "")).strip()
    if not cleaned:
        return ""
    for patterns, canonical in EMPLOYER_ALIASES:
        for pat in patterns:
            if re.search(rf"(?:^|\s){re.escape(pat)}(?:$|\s)", cleaned):
                return canonical
    stripped = LEGAL_SUFFIXES.sub(" ", cleaned)
    return re.sub(r"\s+", " ", stripped).strip() or cleaned


def canonical_posting_url(url):
    parsed = urlsplit((url or "").strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return ""
    path = parsed.path.rstrip("/")
    if len(path) < 8 or path.endswith(("/careers", "/jobs", "/emplois")):
        return ""
    return f"{parsed.hostname.casefold()}{path}"


def deduplicate_results(results):
    """Collapse cross-board duplicates, keeping direct employer boards over aggregators."""
    entries = []
    for board_name, (status, rows, new, summary) in results.items():
        for idx, (posting, decisions) in enumerate(rows):
            entries.append((board_name, idx, posting, decisions))

    def winner_rank(posting):
        return (
            source_authority(posting.source),
            0 if posting.source in GEM_SOURCES else 1,
            0 if posting.body.strip() else 1,
            -len(posting.body),
            posting.source,
            posting.posting_id,
        )

    ordered = sorted(entries, key=lambda item: winner_rank(item[2]))
    claimed_url = {}
    claimed_et = {}
    shadowed_positions = set()
    shadowed_urls = set()
    shadowed_keys = set()

    for board_name, idx, posting, _ in ordered:
        url_key = canonical_posting_url(posting.url)
        emp_key = canonical_employer(posting.employer)
        title_key = canonical_title(posting.title)
        et_key = (emp_key, title_key) if emp_key and title_key else None

        existing_src = None
        if url_key and url_key in claimed_url and claimed_url[url_key] != posting.source:
            existing_src = claimed_url[url_key]
        elif et_key and et_key in claimed_et and claimed_et[et_key] != posting.source:
            existing_src = claimed_et[et_key]

        if existing_src is not None:
            shadowed_positions.add((board_name, idx))
            if posting.url:
                shadowed_urls.add(posting.url)
            shadowed_keys.add(f"{posting.source}:{posting.posting_id}")
        else:
            if url_key and url_key not in claimed_url:
                claimed_url[url_key] = posting.source
            if et_key and et_key not in claimed_et:
                claimed_et[et_key] = posting.source

    canonical_results = {}
    for board_name, (status, rows, new, summary) in results.items():
        kept = [row for idx, row in enumerate(rows) if (board_name, idx) not in shadowed_positions]
        canonical_results[board_name] = (status, kept, new, summary)

    return canonical_results, {
        "duplicates_collapsed": len(shadowed_positions),
        "shadowed_urls": shadowed_urls,
        "shadowed_keys": shadowed_keys,
    }
