"""Understand free-text locations, so you can filter jobs by any place you type.

Two directions:
  - a job's location text ("Boulogne-Billancourt, FR / London") becomes a list
    of places: city, region, country, continent.
  - what you type in the filter ("Île-de-France", "Germany", "Europe", "EMEA")
    becomes a list of things to look for in those places.

The place names come from GeoNames (via the geonamescache library): about
34,000 cities with more than 15,000 inhabitants, every country and continent.
"""

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache

import geonamescache

_gc = geonamescache.GeonamesCache()

CONTINENTS = {"EU": "Europe", "NA": "North America", "SA": "South America", "AS": "Asia",
              "AF": "Africa", "OC": "Oceania", "AN": "Antarctica"}

# Region names for the countries that matter most here. GeoNames gives each
# city a region code ("admin1"); these tables turn the code into a name.
REGIONS = {
    "FR": {"11": "Île-de-France", "84": "Auvergne-Rhône-Alpes", "93": "Provence-Alpes-Côte d'Azur",
           "76": "Occitanie", "75": "Nouvelle-Aquitaine", "32": "Hauts-de-France", "44": "Grand Est",
           "52": "Pays de la Loire", "53": "Bretagne", "28": "Normandie", "24": "Centre-Val de Loire",
           "27": "Bourgogne-Franche-Comté", "94": "Corse"},
    "GB": {"ENG": "England", "SCT": "Scotland", "WLS": "Wales", "NIR": "Northern Ireland"},
    "US": {code: state["name"] for code, state in _gc.get_us_states().items()},
}


def norm(text: str) -> str:
    """Lowercase, no accents, single spaces: 'Île-de-France' -> 'ile de france'."""
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text.lower()).split())


# --------------------------------------------------------------- lookup tables

COUNTRIES = _gc.get_countries()  # {"FR": {"name": "France", "continentcode": "EU", ...}}
COUNTRY_BY_NAME = {norm(c["name"]): code for code, c in COUNTRIES.items()}
COUNTRY_BY_NAME.update({n.removeprefix("the "): code for n, code in list(COUNTRY_BY_NAME.items())})
COUNTRY_BY_NAME.update({  # common other names
    "uk": "GB", "great britain": "GB", "britain": "GB", "england": "GB", "scotland": "GB",
    "usa": "US", "us": "US", "u s": "US", "united states of america": "US", "america": "US",
    "uae": "AE", "emirates": "AE", "holland": "NL", "the netherlands": "NL", "czechia": "CZ",
    "south korea": "KR", "korea": "KR", "russia": "RU", "deutschland": "DE", "allemagne": "DE",
    "espagne": "ES", "italie": "IT", "suisse": "CH", "belgique": "BE", "royaume uni": "GB",
    "etats unis": "US", "pays bas": "NL", "brasil": "BR", "bresil": "BR",
})

REGION_BY_NAME = {norm(name): (country, name)
                  for country, regions in REGIONS.items() for name in regions.values()}
REGION_BY_NAME.update({"idf": ("FR", "Île-de-France"), "ile de france": ("FR", "Île-de-France"),
                       "paris region": ("FR", "Île-de-France"), "region parisienne": ("FR", "Île-de-France"),
                       "paca": ("FR", "Provence-Alpes-Côte d'Azur")})


def _build_city_index() -> dict[str, list[dict]]:
    index: dict[str, list[dict]] = {}
    # The GeoNames file has ~20 fields per city; keep only the 4 we use, so
    # the dashboard holds ~35k small records instead of the whole file.
    raw = list(_gc.get_cities().values())
    slim = [{k: c[k] for k in ("name", "countrycode", "admin1code", "population")} for c in raw]
    for city, full in zip(slim, raw):
        for name in {full["name"], full.get("asciiname") or full["name"]}:
            index.setdefault(norm(name), []).append(city)
    # Other names of big cities (München, Bangalore, Francfort...). Only long
    # names and only if no city already has that name, to avoid false matches.
    for city, full in zip(slim, raw):
        if city["population"] >= 300_000:
            for alt in full.get("alternatenames") or []:
                key = norm(alt)
                if len(key) >= 5 and key.replace(" ", "").isalpha() and key not in index:
                    index.setdefault(key, []).append(city)
    # Short forms used by US companies.
    for short, full in {"sf": "san francisco", "nyc": "new york city", "chi": "chicago", "sea": "seattle",
                        "atl": "atlanta", "tor": "toronto", "dc": "washington"}.items():
        if full in index:
            index[short] = index[full]
    for cities in index.values():
        cities.sort(key=lambda c: -c["population"])  # biggest first
    # Words that are city names somewhere but almost never mean a city in a job ad.
    for word in ("remote", "hybrid", "office", "home", "anywhere", "europe", "global", "worldwide",
                 "central", "north", "south", "east", "west", "of", "la", "le", "san", "santa"):
        index.pop(word, None)
    return index


CITY_INDEX = _build_city_index()

# Names you may type that stand for several places at once.
GROUPS = {
    "emea": {"continents": {"EU", "AF"}, "countries": {"AE", "SA", "QA", "IL", "TR", "EG", "JO", "KW", "BH", "OM", "LB"}},
    "apac": {"continents": {"AS", "OC"}},
    "latam": {"continents": {"SA"}, "countries": {"MX", "GT", "CR", "PA", "CU", "DO", "PR"}},
    "americas": {"continents": {"NA", "SA"}},
    "dach": {"countries": {"DE", "AT", "CH"}},
    "benelux": {"countries": {"BE", "NL", "LU"}},
    "nordics": {"countries": {"SE", "NO", "DK", "FI", "IS"}},
    "middle east": {"countries": {"AE", "SA", "QA", "IL", "TR", "JO", "KW", "BH", "OM", "LB"}},
    "bay area": {"cities": {"san francisco", "san jose", "oakland", "palo alto", "mountain view",
                            "menlo park", "sunnyvale", "redwood city", "berkeley", "san mateo"}},
    "nyc": {"cities": {"new york city", "new york"}},
    "sf": {"cities": {"san francisco"}},
}


# ------------------------------------------------------ job location -> places

@dataclass(frozen=True)
class Place:
    city: str | None      # normalized city name
    city_label: str | None
    region: str | None    # region name as written in REGIONS
    country: str | None   # ISO code, e.g. "FR"
    continent: str | None # code, e.g. "EU"

    def label(self) -> str:
        if self.city_label is None and self.country is None:
            return CONTINENTS.get(self.continent, "?")
        place = self.city_label or self.region
        parts = [place, COUNTRIES[self.country]["name"] if self.country else None]
        return ", ".join(p for p in parts if p)


def _split_segments(text: str) -> list[str]:
    """'Paris / London; Berlin or Remote' -> ['Paris', 'London', 'Berlin', 'Remote']"""
    return [s for s in re.split(r"\s*(?:/|;|\||\bor\b|\+)\s*", text) if s.strip()]


def _find_countries_and_states(segment: str) -> tuple[set[str], set[str]]:
    countries, states = set(), set()
    n = f" {norm(segment)} "
    for name, code in COUNTRY_BY_NAME.items():
        # "new jersey" / "new mexico" are US states, not Jersey or Mexico.
        if len(name) > 2 and f" {name} " in n and f" new {name} " not in n:
            countries.add(code)
    # Two-letter capital codes: "San Francisco, CA" (US state) or "Paris, FR" (country).
    for token in re.findall(r"\b[A-Z]{2}\b", segment):
        if token in REGIONS["US"]:
            states.add(token)
        if token in COUNTRIES and token not in REGIONS["US"]:
            countries.add(token)
        if token in ("US", "UK"):
            countries.add("US" if token == "US" else "GB")
    # US states written in full: "Remote - Texas", "New Jersey".
    for code, name in REGIONS["US"].items():
        if f" {norm(name)} " in n and not (norm(name) == "georgia" and not states and "US" not in countries):
            states.add(code)
    if "GA" in states:
        countries.discard("GE")  # "Atlanta, Georgia" is the US state, not the country
    return countries, states


# Continent and group words that appear in job locations ("Remote (EMEA)").
LOCATION_AREAS = {"europe": "EU", "emea": "EU", "apac": "AS", "asia": "AS", "north america": "NA",
                  "latam": "SA", "south america": "SA", "africa": "AF", "oceania": "OC"}


def _pick_city(candidates: list[dict], countries: set[str], states: set[str]) -> dict | None:
    """Several cities share a name (London UK / London Canada). Pick the right one."""
    # 1. A city in a country or US state that the same text names.
    for city in candidates:
        if city["countrycode"] in countries or (city["countrycode"] == "US" and city["admin1code"] in states):
            return city
    # 2. No country named: the biggest city with that name.
    if not countries and not states:
        return candidates[0]
    # 3. The text names another country: accept only a big city (else it's a namesake).
    return candidates[0] if candidates[0]["population"] >= 100_000 else None


def _find_cities(segment: str, countries: set[str], states: set[str]) -> list[dict]:
    words = norm(segment).split()
    found, i = [], 0
    while i < len(words):
        for size in (4, 3, 2, 1):  # longest name first: "new york" before "york"
            if i + size > len(words):
                continue
            candidates = CITY_INDEX.get(" ".join(words[i:i + size]))
            if candidates:
                city = _pick_city(candidates, countries, states)
                if city:
                    found.append(city)
                i += size
                break
        else:
            i += 1
    return found


# French regions, as job sites write them (French and English names). A small town missing
# from the city list ("Vedène, Provence-Alpes-Côte d'Azur Region, France") still tells us
# it isn't Paris.
FRENCH_REGION_NAMES = {
    **{norm(name): name for name in REGIONS["FR"].values()},
    "paris region": "Île-de-France", "brittany": "Bretagne", "normandy": "Normandie",
    "corsica": "Corse", "burgundy franche comte": "Bourgogne-Franche-Comté",
    "provence": "Provence-Alpes-Côte d'Azur", "paca": "Provence-Alpes-Côte d'Azur",
}


def _find_french_regions(segment: str) -> list[str]:
    n = f" {norm(segment)} "
    return list(dict.fromkeys(region for name, region in FRENCH_REGION_NAMES.items() if f" {name} " in n))


@lru_cache(maxsize=50_000)
def parse_location(text: str | None) -> tuple[Place, ...]:
    """Every place mentioned in a job's location text."""
    places: list[Place] = []
    for segment in _split_segments(text or ""):
        countries, states = _find_countries_and_states(segment)
        cities = _find_cities(segment, countries, states)
        if any(c["countrycode"] == "US" for c in cities):
            countries.discard("GE")  # "Atlanta, Georgia" is the US state, not the country
        for city in cities:
            country = city["countrycode"]
            places.append(Place(
                city=norm(city["name"]), city_label=city["name"],
                region=REGIONS.get(country, {}).get(city["admin1code"]),
                country=country, continent=COUNTRIES.get(country, {}).get("continentcode"),
            ))
        regions = _find_french_regions(segment) if not cities and countries <= {"FR"} else []
        for region in regions:
            places.append(Place(None, None, region, "FR", "EU"))
        for code in countries - {c["countrycode"] for c in cities} - ({"FR"} if regions else set()):
            places.append(Place(None, None, None, code, COUNTRIES[code]["continentcode"]))
        if states and not cities:
            for state in states:
                places.append(Place(None, None, REGIONS["US"][state], "US", "NA"))
        if not places:
            n = f" {norm(segment)} "
            for word, continent in LOCATION_AREAS.items():
                if f" {word} " in n:
                    places.append(Place(None, None, None, None, continent))
    return tuple(dict.fromkeys(places))  # remove duplicates, keep order


def is_remote(text: str | None, remote: str | None = None) -> bool:
    return remote == "remote" or "remote" in norm(text)


def short_label(text: str | None) -> str:
    """A tidy location for display: 'Paris, France' or 'Paris, France +2'."""
    places = parse_location(text)
    if not places:
        return text or "—"
    first = places[0].label()
    return first + (f" +{len(places) - 1}" if len(places) > 1 else "")


# ------------------------------------------------------ what you type -> query

@dataclass
class PlaceQuery:
    raw: str
    cities: set[str]
    regions: set[str]
    countries: set[str]
    continents: set[str]
    remote: bool = False

    def describe(self) -> str:
        if self.remote:
            return "remote"
        if self.continents or self.countries or self.regions or self.cities:
            return "place"
        return "text"


@lru_cache(maxsize=1000)
def parse_query(term: str) -> PlaceQuery:
    """Turn one typed term into the places it stands for."""
    n = norm(term)
    q = PlaceQuery(term, set(), set(), set(), set())
    if n in ("remote", "teletravail", "full remote", "anywhere"):
        q.remote = True
        return q
    if n in GROUPS:
        g = GROUPS[n]
        q.cities |= g.get("cities", set())
        q.countries |= g.get("countries", set())
        q.continents |= g.get("continents", set())
        return q
    for code, name in CONTINENTS.items():
        if n == norm(name):
            q.continents.add(code)
            return q
    if n in REGION_BY_NAME:
        q.regions.add(REGION_BY_NAME[n][1])
        return q
    if n in COUNTRY_BY_NAME or term.upper() in COUNTRIES:
        q.countries.add(COUNTRY_BY_NAME.get(n) or term.upper())
        return q
    if n in CITY_INDEX:
        q.cities.add(n)
    return q


def matches(location_text: str | None, remote: str | None, terms: list[str]) -> bool:
    """True if the job's location matches ANY of the typed terms."""
    places = parse_location(location_text)
    raw = norm(location_text)
    for term in terms:
        q = parse_query(term)
        if q.remote and is_remote(location_text, remote):
            return True
        for p in places:
            if (p.city in q.cities or p.region in q.regions
                    or p.country in q.countries or p.continent in q.continents):
                return True
        if q.describe() == "text" and norm(term) and norm(term) in raw:
            return True  # unknown word: plain text search in the location
    return False


SUGGESTIONS = ["Paris", "Île-de-France", "France", "Lyon", "London", "Europe", "Remote",
               "Germany", "Berlin", "Amsterdam", "Switzerland", "EMEA", "United States",
               "New York", "Bay Area", "Canada", "Singapore", "Dubai"]
