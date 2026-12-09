"""Cheap rules applied before AI scoring.

Big companies list thousands of jobs. Sending all of them to the AI would
cost money for obvious misses, so we first remove jobs whose title alone
shows they are not for you. Removed jobs are kept in the database with a
reason, so you can check the rules are not too strict ("Show filtered").
"""

import re
import unicodedata
from datetime import datetime, timedelta, timezone

from locations import parse_location

# Postings older than this are removed: the role is probably filled or stale.
MAX_AGE_DAYS = 30

# Titles that signal 3+ years of experience.
SENIOR = re.compile(
    r"\b(senior|sr\.?|staff|principal|lead|head of|director|directeur|directrice|"
    r"vp|vice president|chief(?! of staff)|manager (ii|iii|iv)|expert|confirmé|confirmée|"
    r"experienced|expérimenté|expérimentée|ii|iii|iv)\b",
    re.IGNORECASE,
)

# Titles that signal an entry-level role. These win over SENIOR,
# e.g. "Intern - Lead Generation" is kept.
ENTRY = re.compile(
    r"\b(intern|internship|stage|stagiaire|graduate|new grad|junior|jr\.?|entry[- ]level|"
    r"v\.?i\.?e|early career|university grad|rotational program|rotational programme)\b",
    re.IGNORECASE,
)

# Engineering jobs are out of scope (decision 2026-12-08)...
ENGINEERING = re.compile(
    r"\b(engineer|engineering|ingénieur|ingénieure|ingenieur|developer|développeur|développeuse|"
    r"programmer|devops|sre|site reliability|architect|architecte|scientist|swe|sde)\b",
    re.IGNORECASE,
)
# ...except hybrid, customer-facing ones (solutions/sales/customer/forward-deployed engineers).
HYBRID_ENGINEERING = re.compile(
    r"\b(solutions?|sales|pre-?sales|customer|forward[- ]deployed|deployment|field|partner|"
    r"go[- ]to[- ]market|business)\b",
    re.IGNORECASE,
)

# Descriptions that ask for 3+ years of experience ("3+ years of experience", "5 ans d'expérience",
# "minimum 4 years", "expérience de 3 ans"). Scoring would hide these anyway: catching them
# here saves the AI the work.
_YEARS = r"(\d{1,2})\s*(?:\+|plus)?\s*(?:(?:-|–|à|to)\s*\d{1,2}\s*)?(?:years?|yrs|ans|années)"
EXPERIENCE_ASKED = re.compile(
    rf"{_YEARS}[^.\n]{{0,50}}?(?:experience|expérience|in a similar|dans un poste)"
    rf"|(?:experience|expérience)[^.\n]{{0,40}}?(?:of|de|d'au moins|minimum|at least)?\s*{_YEARS}",
    re.IGNORECASE,
)
MIN_YEARS_ASKED = 3


def years_asked(description: str | None) -> int | None:
    """The smallest number of years of experience the description asks for, if any."""
    found = [int(a or b) for a, b in EXPERIENCE_ASKED.findall(description or "")]
    found = [n for n in found if 0 < n < 30]
    return min(found) if found else None


# Work-study contracts are out of scope (you finish your studies in 2027).
WORK_STUDY = re.compile(
    r"\b(alternance|alternant|alternante|apprenti|apprentie|apprentissage|apprentice|apprenticeship|work[- ]study)\b",
    re.IGNORECASE,
)


# Job titles that contain a "senior" word but are not senior by themselves.
NOT_SENIOR_PHRASES = re.compile(r"chief of staff|member of (the )?technical staff", re.IGNORECASE)


# VIE and graduate programmes are kept anywhere in the world.
VIE_OR_GRADUATE_TITLE = re.compile(
    r"\bv\.?i\.?e\b|volontariat international|"
    r"\bgrad(uate)? (program|programme|scheme)\b|\bgraduate trainee\b",
    re.IGNORECASE,
)
# In descriptions "VIE" must be in capitals, so the French word "vie" (life) does not count.
VIE_OR_GRADUATE_TEXT = re.compile(
    r"\bV\.?I\.?E\b|(?i:volontariat international|graduate (program|programme|scheme))"
)


def is_vie(title: str, description: str | None = None) -> bool:
    """A VIE (the French international volunteer programme): kept in any country."""
    return bool(re.search(r"\bv\.?i\.?e\b|volontariat international", title, re.IGNORECASE)
                or (description and re.search(r"\bV\.?I\.?E\b|(?i:volontariat international)", description)))


def is_vie_or_graduate(title: str, description: str | None = None) -> bool:
    return bool(VIE_OR_GRADUATE_TITLE.search(title)
                or (description and VIE_OR_GRADUATE_TEXT.search(description)))


def outside_europe(location: str | None) -> bool:
    """True only when we recognise the places and none of them is in Europe.
    Unknown or vague locations ("Remote", "Hybrid") are kept, to be safe."""
    places = parse_location(location)
    return bool(places) and not any(p.continent == "EU" for p in places)


# Decisions 2026-12-08: Paris region and London for any role; Switzerland, the US,
# Canada and Australia for entry programmes only (graduate, new grad, internships...).
ABROAD_COUNTRIES = {"CH", "US", "CA", "AU"}


def target_area(location: str | None) -> str:
    """'home' (Paris region or London), 'abroad' (Switzerland, US, Canada, Australia),
    'vague' (no place, or only a country/continent that may hide Paris), or 'out'."""
    places = parse_location(location)
    if not places:
        return "vague"
    if any(p.region == "Île-de-France" or p.city == "london" for p in places):
        return "home"
    if any(p.city is None and p.region is None and p.country in (None, "FR", "GB") for p in places):
        return "vague"
    if any(p.country in ABROAD_COUNTRIES for p in places):
        return "abroad"
    return "out"


def in_us(location: str | None) -> bool:
    """True when one of the recognised places is in the United States."""
    return any(p.country == "US" for p in parse_location(location))


# Languages other than French and English (English and French names).
OTHER_LANGUAGES = (
    r"german|deutsch|allemand|spanish|espagnol|italian|italien|dutch|flemish|n[ée]erlandais|portuguese|portugais|"
    r"polish|polonais|swedish|su[ée]dois|danish|danois|norwegian|norv[ée]gien|finnish|finnois|nordic languages?|"
    r"japanese|japonais|korean|cor[ée]en|mandarin|chinese|chinois|cantonese|arabic|arabe|hebrew|h[ée]breu|"
    r"turkish|turc|russian|russe|czech|tch[èe]que|greek|grec|hungarian|hongrois|romanian|roumain|hindi|thai|"
    r"vietnamese|indonesian|ukrainian|ukrainien"
)
LANGUAGE_IN_TITLE = re.compile(rf"\b({OTHER_LANGUAGES})\b", re.IGNORECASE)
LANGUAGE_WORD = re.compile(rf"\b({OTHER_LANGUAGES})\b", re.IGNORECASE)
# Words that make a language a requirement...
REQUIRED = re.compile(
    r"\b(fluent|fluency|fluently|native|proficien\w*|business[- ]level|professional working|"
    r"c1|c2|bilingual|bilingue|courant|ma[iî]trise|required|requis|mandatory|obligatoire|must|"
    r"speak|speaking|speaker|parl\w+|excellent (written|verbal|command))\b", re.IGNORECASE)
# ...unless the same sentence says it is optional...
OPTIONAL = re.compile(
    r"\b(plus|bonus|nice[- ]to[- ]have|preferred|preferably|advantage|advantageous|ideally|asset|"
    r"desirable|welcome|appreciated|apprécié|atout|optional|beneficial|a benefit|"
    r"not (strictly |necessarily )?(required|mandatory|necessary)|pas (obligatoire|requis|nécessaire))\b",
    re.IGNORECASE)
# ...or French is enough ("French or German", "French and/or Dutch")...
FRENCH_ALTERNATIVE = re.compile(r"\b(french|fran[çc]ais)\b.{0,40}\b(or|ou)\b|\b(or|ou)\b.{0,40}\b(french|fran[çc]ais)\b",
                                re.IGNORECASE)
# ...or the word means the country, not the language ("German work rights").
COUNTRY_USE = re.compile(
    rf"\b({OTHER_LANGUAGES})\s+(work|working|security|clearance|citizenship|nationality|residency|resident|"
    r"market|entity|law|legal|government|office|subsidiary|tax|customers|clients|companies)\b", re.IGNORECASE)
# Show one English name whatever language the posting is in.
LANGUAGE_NAMES = {"deutsch": "German", "allemand": "German", "espagnol": "Spanish", "italien": "Italian",
                  "néerlandais": "Dutch", "neerlandais": "Dutch", "flemish": "Dutch", "portugais": "Portuguese",
                  "polonais": "Polish", "suédois": "Swedish", "suedois": "Swedish", "japonais": "Japanese",
                  "chinois": "Chinese", "arabe": "Arabic", "russe": "Russian", "turc": "Turkish"}


def _language_name(word: str) -> str:
    return LANGUAGE_NAMES.get(word.lower(), word.capitalize())


def other_language_required(title: str, description: str | None) -> str | None:
    """The language a job requires besides French and English, or None.
    Looks at the title, then at each sentence of the description."""
    found = LANGUAGE_IN_TITLE.search(title or "")
    if found:
        return _language_name(found.group(1))
    for sentence in re.split(r"(?<=[.!?;])\s+|\n", description or ""):
        language = LANGUAGE_WORD.search(COUNTRY_USE.sub(" ", sentence))
        if (language and REQUIRED.search(sentence) and not OPTIONAL.search(sentence)
                and not FRENCH_ALTERNATIVE.search(sentence)):
            return _language_name(language.group(1))
    return None


def too_old(posted_at) -> bool:
    """True if the posting date (datetime or ISO text) is more than MAX_AGE_DAYS ago."""
    if not posted_at:
        return False
    if isinstance(posted_at, str):
        posted_at = datetime.fromisoformat(posted_at)
    if posted_at.tzinfo is None:
        posted_at = posted_at.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - posted_at > timedelta(days=MAX_AGE_DAYS)


def _plain(text: str) -> str:
    """Lower case, without accents or invisible characters: "Stratégie" -> "strategie"."""
    return "".join(c for c in unicodedata.normalize("NFKD", text)
                   if not unicodedata.combining(c) and unicodedata.category(c) != "Cf").lower()


def title_matches(title: str, keywords: list[str]) -> bool:
    """True if the title contains one of the keywords as a whole word (or words).
    Case and accents don't matter; "IA" matches "Ingénieur IA" but not "Mécanicien"."""
    plain = _plain(title)
    return any(re.search(r"(?<![a-z0-9])" + re.escape(_plain(k)) + r"(?![a-z0-9])", plain) for k in keywords)


# Big companies list thousands of jobs that have nothing to do with tech, AI or data
# (insurance agents, shop staff, factory work). For them, only these titles go to scoring.
CORPORATE_TITLES = [
    "data", "digital", "numérique", "IA", "AI", "GenAI", "tech", "technology", "IT", "informatique",
    "stratégie", "stratégique", "stratégiques", "strategy", "strategic", "transformation", "innovation",
    "analyst", "analytics", "business analyst", "product", "produit", "cyber", "cybersécurité",
    "machine learning", "software", "cloud", "automation", "automatisation", "solutions", "agent", "agents",
    "agentique", "données", "chief of staff", "M&A", "corporate development", "venture", "business development",
    "marketing intelligence",
]
# (Being an internship, VIE or junior role is checked separately: a bare "Stage" title is not enough.)
BIGTECH_TITLES = CORPORATE_TITLES + [
    "consultant", "customer success", "customer engineer", "program manager", "programme manager",
    "operations", "deployment", "partner manager", "specialist", "product owner", "designer",
]
TITLES_BY_CATEGORY = {"corporate": CORPORATE_TITLES, "bigtech": BIGTECH_TITLES}
# ...unless the title is clearly site, warehouse or support work.
BIG_COMPANY_NOT_TITLES = [
    "technician", "technicien", "technicienne", "maintenance", "fulfillment", "fulfilment", "warehouse",
    "night shift", "AMZL", "superviseur", "superviseuse", "supervisor", "area manager", "responsable de secteur",
    "construction", "IT support", "data center", "datacenter", "shift", "shifts",
]


def filter_reason(title: str, location: str | None = None, description: str | None = None,
                  posted_at=None, *, starred: bool = False, category: str | None = None) -> str | None:
    """Return why a job is filtered out, or None to keep it.
    `starred`: the company is starred, so its US jobs are kept too.
    `category`: big companies (corporate, bigtech) only keep tech, AI or data titles."""
    if too_old(posted_at):
        return "posted over a month ago"
    keywords = TITLES_BY_CATEGORY.get(category or "")
    if keywords and (not title_matches(title, keywords) or title_matches(title, BIG_COMPANY_NOT_TITLES)):
        return "not a tech, AI or data title (big company)"
    if keywords and not (ENTRY.search(title) or is_vie_or_graduate(title, description)):
        return "not an internship, VIE or junior role (big company)"
    if ENGINEERING.search(title) and not HYBRID_ENGINEERING.search(title):
        return "engineering role"
    if WORK_STUDY.search(title):
        return "work-study contract"
    title_for_seniority = NOT_SENIOR_PHRASES.sub(" ", title)
    if SENIOR.search(title_for_seniority) and not ENTRY.search(title):
        return "senior title"
    years = years_asked(description)
    if years is not None and years >= MIN_YEARS_ASKED and not ENTRY.search(title):
        return f"asks for {years}+ years of experience"
    where = target_area(location)
    starred_us = starred and in_us(location)  # a starred company's US jobs: every role
    if where == "out" and not is_vie(title, description) and not starred_us:
        return "outside the target countries"
    if where == "abroad" and not (ENTRY.search(title) or is_vie_or_graduate(title, description) or starred_us):
        return "outside Paris and London: only graduate programmes and internships"
    language = other_language_required(title, description)
    if language:
        return f"requires {language}"
    return None


# ------------------------------------------------------------ location buckets

PARIS = ("paris", "île-de-france", "ile-de-france", "la défense", "la defense", "boulogne",
         "issy", "levallois", "neuilly", "saint-denis", "courbevoie", "puteaux", "nanterre",
         "massy", "saclay", "rueil", "montrouge", "clichy")
FRANCE = ("france", "lyon", "marseille", "toulouse", "bordeaux", "lille", "nantes", "grenoble",
          "nice", "sophia", "montpellier", "rennes", "strasbourg")
EUROPE = ("london", "united kingdom", "uk", "england", "berlin", "munich", "germany", "amsterdam",
          "netherlands", "dublin", "ireland", "zurich", "geneva", "switzerland", "madrid",
          "barcelona", "spain", "lisbon", "portugal", "milan", "italy", "brussels", "belgium",
          "luxembourg", "stockholm", "sweden", "copenhagen", "denmark", "oslo", "helsinki",
          "warsaw", "poland", "vienna", "austria", "prague", "emea", "europe")


def _words_regex(names: tuple[str, ...]) -> re.Pattern:
    # \b = word boundary, so "uk" matches "London, UK" but not "Ukraine".
    return re.compile(r"\b(" + "|".join(re.escape(n) for n in names) + r")\b", re.IGNORECASE)


BUCKETS = [("Paris", _words_regex(PARIS)), ("France", _words_regex(FRANCE)), ("Europe", _words_regex(EUROPE))]


def location_bucket(location: str | None, remote: str | None = None) -> str:
    """Group a free-text location into Paris / France / Europe / Remote / Other."""
    text = (location or "").lower()
    for bucket, pattern in BUCKETS:
        if pattern.search(text):
            return bucket
    if remote == "remote" or "remote" in text:
        return "Remote"
    if not text:
        return "Unknown"
    return "Other"
