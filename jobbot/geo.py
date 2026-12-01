"""Geography: where you'd move, and how livable it is *for you*.

Geo fit is computed locally (no LLM) from three criteria you defined:
  dl      - can the driving test be taken in English (for an Indian licence holder)
  visa    - how simple the work visa route is
  vehicle - how easy it is to own a car or bike

Each is rated good / mixed / poor -> 1.0 / 0.5 / 0.0, weighted by your
preferences, and you can override any rating in the app.

IMPORTANT: rules change. Ratings were researched in November 2026 and are a
starting point for prioritising, not legal advice. Check official sources
(the country's licensing authority and immigration office) before deciding.
Notes marked "unverified" were not checked against a source.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

LEVEL = {"good": 1.0, "mixed": 0.5, "poor": 0.0}
CRITERIA = ("dl", "visa", "vehicle")
CRITERIA_LABELS = {"dl": "Driving test in English", "visa": "Visa simplicity", "vehicle": "Car/bike ownership"}
CHECKED = "Nov 2026"


@dataclass(frozen=True)
class Country:
    code: str                      # ISO 3166-1 alpha-2, lower case
    name: str
    flag: str
    cities: tuple[str, ...]
    ratings: dict[str, str]        # criterion -> good/mixed/poor
    notes: dict[str, str]          # criterion -> one line
    hubs: dict[str, int]           # automotive / motorsport / data_ai -> 0..3
    hub_note: str = ""
    aliases: tuple[str, ...] = ()  # extra spellings found in job locations


CATALOG: dict[str, Country] = {c.code: c for c in [
    Country(
        "in", "India", "🇮🇳",
        ("Bengaluru", "Pune", "Chennai", "Hyderabad", "Gurugram", "Mumbai"),
        {"dl": "good", "visa": "good", "vehicle": "good"},
        {"dl": "You already hold a licence.", "visa": "No visa needed.", "vehicle": "Easy."},
        {"automotive": 3, "motorsport": 1, "data_ai": 3},
        "OEM and tier-1 R&D and GCCs (Bosch, Mercedes-Benz R&D, Continental, Tata Elxsi).",
        ("bangalore", "gurgaon", "bombay", "ncr", "noida", "karnataka", "maharashtra", "tamil nadu", "telangana"),
    ),
    Country(
        "de", "Germany", "🇩🇪",
        ("Munich", "Stuttgart", "Wolfsburg", "Ingolstadt", "Berlin", "Cologne"),
        {"dl": "good", "visa": "good", "vehicle": "good"},
        {"dl": "Theory test offered in English (and about 11 other languages). An Indian licence isn't directly "
               "exchangeable, so after 6 months you need the theory and practical tests.",
         "visa": "EU Blue Card with a job offer: €50,700/yr standard or €45,934.20 for shortage roles (2026).",
         "vehicle": "Easy. Large used-car market."},
        {"automotive": 3, "motorsport": 2, "data_ai": 2},
        "OEMs (VW, BMW, Mercedes, Porsche, Audi), tier-1s (Bosch, ZF, Continental), Nürburgring.",
        ("deutschland", "münchen", "munchen", "köln", "koln", "frankfurt", "hamburg", "bavaria", "bayern",
         "baden-württemberg", "baden-wurttemberg", "nürnberg", "nuremberg", "düsseldorf", "dusseldorf"),
    ),
    Country(
        "gb", "United Kingdom", "🇬🇧",
        ("London", "Milton Keynes", "Oxford", "Banbury", "Coventry", "Woking"),
        {"dl": "good", "visa": "mixed", "vehicle": "good"},
        {"dl": "Tests are in English. An Indian licence works for 12 months, then you need the theory and practical tests.",
         "visa": "Skilled Worker visa: sponsor needed, £41,700 or the role's going rate (whichever is higher), "
                 "degree-level role, B2 English. Sponsors pay high fees, so fewer of them sponsor.",
         "vehicle": "Easy, though insurance is expensive for drivers new to the UK (unverified)."},
        {"automotive": 2, "motorsport": 3, "data_ai": 3},
        "Motorsport Valley: most F1 teams, plus JLR, McLaren and Aston Martin.",
        ("uk", "england", "scotland", "wales", "britain", "oxfordshire", "northamptonshire", "silverstone",
         "brackley", "enstone", "grove", "surrey", "manchester", "birmingham", "cambridge"),
    ),
    Country(
        "nl", "Netherlands", "🇳🇱",
        ("Eindhoven", "Amsterdam", "Helmond", "Rotterdam", "Delft"),
        {"dl": "good", "visa": "good", "vehicle": "mixed"},
        {"dl": "The CBR theory exam can be taken in English (extra fee).",
         "visa": "Highly Skilled Migrant route through a recognised sponsor. Check the current IND salary "
                 "criteria (unverified).",
         "vehicle": "Possible but costly (tax, parking). Bikes are the default."},
        {"automotive": 1, "motorsport": 1, "data_ai": 3},
        "Brainport Eindhoven (DAF, NXP, VDL), automotive software, Zandvoort.",
        ("holland", "the netherlands", "noord-brabant", "north brabant", "utrecht", "the hague", "den haag"),
    ),
    Country(
        "se", "Sweden", "🇸🇪",
        ("Gothenburg", "Stockholm", "Södertälje", "Lund"),
        {"dl": "good", "visa": "mixed", "vehicle": "good"},
        {"dl": "The car theory test is offered in British English (one of 15 languages).",
         "visa": "Employer-sponsored work permit. Processing times vary (unverified).",
         "vehicle": "Easy."},
        {"automotive": 3, "motorsport": 1, "data_ai": 2},
        "Volvo Cars, Polestar, Scania, Volvo Group, Zenseact, Koenigsegg.",
        ("göteborg", "goteborg", "sverige", "malmö", "malmo", "sodertalje"),
    ),
    Country(
        "es", "Spain", "🇪🇸",
        ("Barcelona", "Madrid", "Valencia", "Tarragona", "Martorell"),
        {"dl": "mixed", "visa": "mixed", "vehicle": "good"},
        {"dl": "The car theory test can be taken in English, but practical-test examiners speak Spanish.",
         "visa": "EU Blue Card or highly-qualified-professional route (unverified).",
         "vehicle": "Easy."},
        {"automotive": 2, "motorsport": 2, "data_ai": 2},
        "SEAT/CUPRA, Applus IDIADA proving ground, Ford Valencia, Circuit de Barcelona.",
        ("españa", "espana", "catalonia", "cataluña", "catalunya"),
    ),
    Country(
        "cz", "Czechia", "🇨🇿",
        ("Mladá Boleslav", "Prague", "Brno", "Ostrava"),
        {"dl": "poor", "visa": "mixed", "vehicle": "good"},
        {"dl": "Theory test in Czech only (an interpreter is allowed). Sources disagree on whether convention "
               "licences can be exchanged directly, so check with the local registry.",
         "visa": "Employee Card or EU Blue Card (unverified).",
         "vehicle": "Easy."},
        {"automotive": 3, "motorsport": 1, "data_ai": 1},
        "Škoda Auto, Hyundai, Toyota, and a large tier-1 supplier base.",
        ("czech republic", "česko", "cesko", "praha", "mlada boleslav"),
    ),
    Country(
        "it", "Italy", "🇮🇹",
        ("Modena", "Maranello", "Bologna", "Turin", "Milan"),
        {"dl": "poor", "visa": "mixed", "vehicle": "good"},
        {"dl": "Theory test in Italian only since 2011 (French and German only in two autonomous regions).",
         "visa": "EU Blue Card. General work permits follow annual quotas (unverified).",
         "vehicle": "Easy."},
        {"automotive": 3, "motorsport": 3, "data_ai": 1},
        "Motor Valley (Ferrari, Lamborghini, Maserati, Ducati, Dallara), Stellantis in Turin.",
        ("italia", "torino", "milano", "emilia-romagna", "piedmont", "piemonte", "sant'agata"),
    ),
    Country(
        "jp", "Japan", "🇯🇵",
        ("Tokyo", "Nagoya", "Toyota City", "Yokohama", "Utsunomiya", "Hamamatsu"),
        {"dl": "mixed", "visa": "good", "vehicle": "mixed"},
        {"dl": "Indian licence: a 10-question knowledge test (available in English) plus a practical test on a "
               "closed course.",
         "visa": "Employer-sponsored work visa. The Highly Skilled Professional points route speeds things up "
                 "(unverified).",
         "vehicle": "Regular cars need proof of a parking space within 2 km of home. Kei cars are often exempt, "
                    "and bikes are simpler."},
        {"automotive": 3, "motorsport": 2, "data_ai": 2},
        "Toyota, Honda, Nissan, Denso, Woven by Toyota, Suzuka, Fuji Speedway.",
        ("nippon", "aichi", "kanagawa", "osaka", "kyoto", "tochigi", "shizuoka"),
    ),
    Country(
        "ae", "UAE", "🇦🇪",
        ("Dubai", "Abu Dhabi"),
        {"dl": "mixed", "visa": "good", "vehicle": "good"},
        {"dl": "Indian licences can't be swapped directly, so you need UAE tests (offered in English). "
               "Sources differ on whether a road test alone is enough.",
         "visa": "Employer-sponsored residence visa, generally quick (unverified).",
         "vehicle": "Easy."},
        {"automotive": 1, "motorsport": 1, "data_ai": 2},
        "Yas Marina, Dubai Autodrome, and a growing data/AI sector.",
        ("united arab emirates", "u.a.e", "sharjah"),
    ),
]}


# ------------------------------------------------------------------ locations
@dataclass(frozen=True)
class Place:
    label: str          # as stored in the profile, e.g. "Munich, Germany"
    city: str = ""
    country: str = ""   # iso2 lower, "" if unknown
    remote: bool = False


def location_options() -> list[str]:
    """Labels for the multi-select: Remote, each country, then each preset city."""
    opts = ["Remote"]
    for c in CATALOG.values():
        opts.append(f"{c.name} (anywhere)")
    for code in SEARCH_ONLY_TARGETS:
        opts.append(f"{country_name(code)} (anywhere)")
    for c in CATALOG.values():
        opts += [f"{city}, {c.name}" for city in c.cities]
    for code, cities in SEARCH_ONLY_TARGETS.items():
        opts += [f"{city}, {country_name(code)}" for city in cities]
    return opts


# Target countries (see CLAUDE.md) that aren't in CATALOG yet: searchable as locations,
# but without livability ratings until the geo model v2 work adds them.
SEARCH_ONLY_TARGETS: dict[str, tuple[str, ...]] = {
    "at": ("Vienna", "Graz"), "ie": ("Dublin", "Cork"), "fi": ("Helsinki", "Espoo"), "ee": ("Tallinn",),
    "lt": ("Vilnius",), "lu": (), "pl": ("Warsaw", "Kraków", "Wrocław"), "au": ("Sydney", "Melbourne"),
    "no": ("Oslo",), "dk": ("Copenhagen",),
}


def parse_location(label: str) -> Place:
    s = label.strip()
    if not s:
        return Place(label)
    if s.lower() in ("remote", "anywhere", "work from home"):
        return Place(s, remote=True)
    m = re.match(r"^(.*?)\s*\(anywhere\)$", s, re.I)
    if m:
        return Place(s, "", infer_country(m.group(1)) or "")
    if "," in s:
        city, rest = [p.strip() for p in s.rsplit(",", 1)]
        return Place(s, city, infer_country(rest) or infer_country(city) or "")
    cc = infer_country(s)
    if cc and country_name(cc).lower() == s.lower():
        return Place(s, "", cc)
    return Place(s, s, cc or "")


_ISO_NAMES = {c.code: c for c in CATALOG.values()}

# Countries outside CATALOG: no livability ratings, but searches must still target the
# right market (otherwise JSearch falls back to JOBBOT_COUNTRY and searches the wrong one).
EXTRA_COUNTRIES: dict[str, tuple[str, ...]] = {
    "at": ("Austria", "österreich", "osterreich", "vienna", "wien", "graz", "linz"),
    "ch": ("Switzerland", "schweiz", "suisse", "zurich", "zürich", "geneva", "genève", "basel", "bern", "lausanne"),
    "au": ("Australia", "sydney", "melbourne", "brisbane", "perth", "adelaide", "canberra"),
    "nz": ("New Zealand", "auckland", "wellington", "christchurch"),
    "us": ("United States", "usa", "u.s.", "new york", "california", "detroit", "michigan", "texas"),
    "ca": ("Canada", "toronto", "vancouver", "montreal", "ottawa", "calgary"),
    "ie": ("Ireland", "dublin", "cork", "galway"),
    "fr": ("France", "paris", "lyon", "toulouse"),
    "be": ("Belgium", "brussels", "bruxelles", "antwerp", "ghent"),
    "lu": ("Luxembourg",),
    "dk": ("Denmark", "copenhagen", "aarhus"),
    "no": ("Norway", "oslo", "bergen"),
    "fi": ("Finland", "helsinki", "espoo", "tampere"),
    "pl": ("Poland", "warsaw", "kraków", "krakow", "wrocław", "wroclaw", "gdańsk", "gdansk"),
    "ee": ("Estonia", "tallinn", "tartu"),
    "lt": ("Lithuania", "vilnius", "kaunas", "klaipėda", "klaipeda"),
    "pt": ("Portugal", "lisbon", "lisboa", "porto"),
    "hu": ("Hungary", "budapest"),
    "ro": ("Romania", "bucharest", "cluj"),
    "sg": ("Singapore",),
    "kr": ("South Korea", "korea", "seoul"),
    "cn": ("China", "shanghai", "beijing", "shenzhen"),
    "my": ("Malaysia", "kuala lumpur"),
    "sa": ("Saudi Arabia", "riyadh", "jeddah"),
    "qa": ("Qatar", "doha"),
    "il": ("Israel", "tel aviv"),
    "za": ("South Africa", "johannesburg", "cape town"),
    "mx": ("Mexico", "mexico city", "monterrey"),
    "br": ("Brazil", "são paulo", "sao paulo"),
}


def country_name(code: str) -> str:
    if code in CATALOG:
        return CATALOG[code].name
    return EXTRA_COUNTRIES[code][0] if code in EXTRA_COUNTRIES else ""


def infer_country(text: str | None) -> str | None:
    """Best-effort country code from free-text location ('Brackley, England, UK' -> 'gb')."""
    if not text:
        return None
    t = f" {text.lower()} "
    # A trailing ISO code as its own comma-separated part ("Bengaluru, KA, IN", "Munich, DE").
    last = text.strip().rsplit(",", 1)[-1].strip().lower()
    if len(last) == 2 and (last in _ISO_NAMES or last in EXTRA_COUNTRIES) and "," in text:
        return last
    if last in ("uk", "u.k."):
        return "gb"
    best: tuple[int, str] | None = None
    candidates = [(c.code, (c.name.lower(),) + tuple(x.lower() for x in c.cities) + c.aliases)
                  for c in CATALOG.values()]
    candidates += [(code, tuple(n.lower() for n in names)) for code, names in EXTRA_COUNTRIES.items()]
    for code, names in candidates:
        for n in names:
            if re.search(rf"(?<![a-z]){re.escape(n)}(?![a-z])", t):
                if best is None or len(n) > best[0]:
                    best = (len(n), code)
    return best[1] if best else None


# ------------------------------------------------------------------ scoring
DEFAULT_WEIGHTS = {"dl": 1.0, "visa": 1.0, "vehicle": 1.0}


def effective_ratings(code: str, overrides: dict | None = None) -> dict[str, str] | None:
    c = CATALOG.get(code)
    if not c:
        return (overrides or {}).get(code)
    r = dict(c.ratings)
    r.update((overrides or {}).get(code, {}))
    return r


def geo_fit(code: str | None, weights: dict | None = None, overrides: dict | None = None,
            remote: bool = False) -> float | None:
    """0..1, or None when the country is unknown."""
    if remote:
        return 1.0
    if not code:
        return None
    ratings = effective_ratings(code, overrides)
    if not ratings:
        return None
    w = {**DEFAULT_WEIGHTS, **(weights or {})}
    total = sum(w[k] for k in CRITERIA) or 1.0
    return round(sum(w[k] * LEVEL.get(ratings.get(k, "mixed"), 0.5) for k in CRITERIA) / total, 3)


def job_geo(job: dict, weights=None, overrides=None) -> tuple[float | None, str | None]:
    """Geo fit for a stored job row. Returns (fit, country_code)."""
    loc = (job.get("location") or "").lower()
    remote = bool(job.get("remote")) or "remote" in loc
    cc = job.get("country") or infer_country(job.get("location"))
    if remote and not cc:
        return 1.0, None
    return geo_fit(cc, weights, overrides), cc


def overall(fit: int | None, geo: float | None, geo_share: float = 0.2) -> int | None:
    if fit is None:
        return None
    if geo is None:
        return int(fit)
    # Geo fit is shown next to each job as a note for your decision; it no longer changes
    # the ranking or filters anything out. geo_share is kept so old saved profiles load.
    return int(fit)


# ------------------------------------------------------------------ recommendations
_DOMAIN_KEYS = {
    "automotive": ("automotive", "vehicle", "oem", "powertrain", "adas", "ev", "battery", "calibration", "can"),
    "motorsport": ("motorsport", "racing", "formula", "race", "sportscar", "vehicle dynamics", "telemetry"),
    "data_ai": ("data", "ai", "machine learning", "ml", "analytics", "python", "spark", "scala"),
}


@dataclass
class Recommendation:
    country: Country
    geo: float
    hub: float          # 0..1 relevance to your domains
    score: float        # blended
    ratings: dict[str, str] = field(default_factory=dict)


def recommend(domains: list[str], skills: list[str], weights=None, overrides=None,
              exclude: tuple[str, ...] = ("in",)) -> list[Recommendation]:
    text = " ".join(domains + skills).lower()
    interest = {k: (1.0 if any(w in text for w in keys) else 0.3) for k, keys in _DOMAIN_KEYS.items()}
    out = []
    for c in CATALOG.values():
        if c.code in exclude:
            continue
        g = geo_fit(c.code, weights, overrides) or 0.0
        hub = sum(interest[k] * c.hubs.get(k, 0) for k in interest) / (3 * sum(interest.values()))
        out.append(Recommendation(c, g, round(hub, 3), round(0.6 * g + 0.4 * hub, 3),
                                  effective_ratings(c.code, overrides) or {}))
    return sorted(out, key=lambda r: r.score, reverse=True)
