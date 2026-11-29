"""Deterministic geography classification for job offers.

Not RAG-based on purpose: semantic retrieval proved unable to reliably tell
Suisse romande apart from Suisse alémanique/italienne (see ROADMAP.md,
session 2 retest, 2026-07-11). This module does plain keyword/department
matching instead. See check_geography_rules_spec.md for the full spec this
implements.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Literal

Zone = Literal["suisse_romande", "rhone_alpes", "uae_gcc", "suisse_autre", "autre_france", "inconnu"]
MatchMethod = Literal["departement", "ville_connue", "canton_abbr", "source_jobup", "aucun"]


@dataclass
class GeographyVerdict:
    zone: Zone
    priority_rank: int | None
    mobility_signal_allowed: bool
    matched_keyword: str | None
    match_method: MatchMethod


# Règle de ton par zone, lue par son id (session 26). Avant, une recherche
# sémantique sur une requête par zone : elle ne renvoyait jamais la règle
# romande ni la règle UAE (en base, 285 analyses romandes et 200 UAE écrites
# sous la règle Suisse alémanique, 22 romandes sous la règle Lyon). La zone
# est déjà déterministe (ADR-001) : chercher sa règle par similarité ne
# pouvait qu'ajouter de l'erreur. "inconnu" n'a pas de règle.
ZONE_TO_TONE_CHUNK = {
    "rhone_alpes": "geography_rules::rule_lyon_no_mobility",
    "autre_france": "geography_rules::rule_lyon_no_mobility",
    "suisse_romande": "geography_rules::rule_switzerland_mobility",
    "suisse_autre": "geography_rules::rule_switzerland_other_mobility",
    "uae_gcc": "geography_rules::rule_uae_middle_east",
}


# Départements de la région Auvergne-Rhône-Alpes (deux premiers chiffres du code postal).
RHONE_ALPES_DEPARTEMENTS = {"01", "07", "26", "38", "42", "69", "73", "74"}

# Rhône-Alpes : grandes villes connues, utilisées en repli si aucun département
# n'est identifiable dans le texte (cf. spec, point 2).
RHONE_ALPES_VILLES = [
    "lyon", "villeurbanne", "grenoble", "annecy", "saint-etienne", "saint etienne",
    "chambery", "valence", "bourg-en-bresse", "bourg en bresse", "vienne", "civrieux",
    "rhone-alpes", "rhone alpes", "auvergne-rhone-alpes", "auvergne rhone alpes",
]

# Suisse romande : Fribourg est traité comme romand par approximation documentée
# (canton majoritairement francophone), voir spec "Cas particuliers".
#
# Complété en session 11 (correctif jobup.ch) : un scraping réel sur jobup.ch
# a révélé que "Gland", "Renens", "Palezieux", "Marin-Epagnier" (villes
# vaudoises/neuchâteloises réelles, vues sur des offres réelles) n'étaient
# pas reconnues et retombaient à tort en "autre_france" (4 offres sur 34
# scrapées mal classées lors du premier test réel de cette source — voir
# ROADMAP.md session 11). La spec d'origine (check_geography_rules_spec.md)
# ne prévoyait qu'une liste fermée de grandes villes pour la Suisse romande,
# sans mécanisme de repli comme le département pour Rhône-Alpes — gap
# jamais détecté avant parce que jobup.ch (la vraie source de la priorité 1
# géographique) n'avait jamais été scrapée jusqu'ici.
SUISSE_ROMANDE_VILLES = [
    "geneve", "geneva", "lausanne", "neuchatel", "yverdon-les-bains", "yverdon",
    "nyon", "vevey", "montreux", "fribourg", "freiburg", "sion", "vaud", "valais",
    "gland", "renens", "palezieux", "marin-epagnier", "marin epagnier",
    "morges", "rolle", "aigle", "bulle", "delemont", "la chaux-de-fonds",
    "la chaux de fonds", "le locle", "suisse romande", "romandie",
    # Formes dérivées que la correspondance par sous-chaîne attrapait par
    # hasard avant le passage au mot entier (session 19) : "Nord vaudois",
    # "Les Geneveys-sur-Coffrane" (NE), vues en base.
    "vaudois", "vaudoise", "genevois", "genevoise", "geneveys", "neuchatelois",
    "neuchateloise", "valaisan", "valaisanne", "fribourgeois", "fribourgeoise",
    # Session 25 : communes vues en base sur jobup et classées à tort
    # autre_france (Meyrin, Carouge...). Les homonymes de communes françaises
    # (Aubonne, Lavigny, Boussens, Saint-Blaise) n'y sont pas : une offre
    # Hellowork du même nom passerait suisse. Le repli jobup les couvre.
    "genf", "carouge", "meyrin", "thonex", "chene-bourg", "chene bourg",
    "chene-bougeries", "plan-les-ouates", "plan les ouates", "lancy",
    "grand-lancy", "petit-lancy", "le grand-saconnex", "grand-saconnex",
    "les acacias", "acacias", "le lignon", "coppet", "vernier", "onex",
    "prilly", "pully", "paudex", "ecublens", "epalinges", "crissier",
    "bussigny", "echandens", "tolochenaz", "echallens", "yvonand", "payerne",
    "bex", "chateau-d'oex", "chateau d'oex", "lausanne-ouest",
    "fleurier", "boudry", "bevaix", "cernier", "le cret-du-locle", "les brenets",
]

# Suffixe d'abréviation cantonale suisse tel qu'utilisé par jobup.ch (ex:
# "Renens VD", "Marin-Epagnier (NE)") : un signal fort et générique en
# complément de la liste de villes ci-dessus, qui ne peut pas énumérer
# toutes les communes vaudoises/neuchâteloises/genevoises/fribourgeoises/
# valaisannes existantes — même principe que le repli département pour
# Rhône-Alpes (_find_departement_code), appliqué au format cantonal suisse.
# VD=Vaud, NE=Neuchâtel, GE=Genève, FR=Fribourg, VS=Valais.
SUISSE_ROMANDE_CANTON_ABBR_RE = re.compile(r"\b(VD|NE|GE|FR|VS)\b")

# "united arab emirates"/"emirate(s)" : LinkedIn (session 19) écrit souvent le
# pays seul, en anglais ("United Arab Emirates", 9 offres sur 20 d'une
# recherche Abu Dhabi), qui retombait à tort en "autre_france".
UAE_GCC_VILLES = [
    "dubai", "abu dhabi", "abou dabi", "uae", "emirats", "sharjah",
    "united arab emirates", "emirates", "emirate",
    "doha", "qatar", "riyadh", "riyad", "arabie saoudite", "saudi arabia",
    "koweit", "kuwait", "bahrain", "bahreïn", "bahrein", "oman", "muscat",
]

# France hors Rhône-Alpes, nommée sans département ni « France » : sert à
# ne pas basculer une offre jobup française (« Aix-en-Provence, Blagnac »,
# vue en base) dans le repli jobup -> suisse_romande.
FRANCE_VILLES = [
    "paris", "marseille", "toulouse", "lille", "nantes", "bordeaux",
    "strasbourg", "nice", "montpellier", "rennes", "aix-en-provence",
    "aix en provence", "blagnac", "clermont-ferrand", "dijon", "besancon",
    "mulhouse", "metz", "nancy", "tours", "orleans", "rouen", "sophia antipolis",
]

# Suisse hors Romandie : "suisse alemanique" et "deutschschweiz" servent à détecter
# une mention explicite de la zone sans nom de ville précis (cf. cas particuliers).
SUISSE_AUTRE_VILLES = [
    "zurich", "zuerich", "bale", "basel", "berne", "bern", "lucerne", "lucerna",
    "winterthur", "lugano", "tessin", "ticino", "suisse alemanique", "deutschschweiz",
]

# Pays étrangers hors des zones ci-dessus, vus dans les offres scrapées (ex:
# Hellowork remonte occasionnellement des offres Belgique/Luxembourg). Sert
# uniquement à éviter de classer ces offres en "autre_france" par défaut — elles
# doivent rester "inconnu" plutôt que de forcer la règle Lyon/France à tort.
FOREIGN_NON_TARGET_COUNTRIES = [
    "belgique", "belgium", "luxembourg", "allemagne", "germany", "espagne", "spain",
    "italie", "italy", "royaume-uni", "royaume uni", "united kingdom", "pays-bas",
    "pays bas", "netherlands", "canada", "etats-unis", "etats unis", "usa",
    # Noms anglais et zones larges tels que LinkedIn les écrit (session 19).
    "united states", "portugal", "ireland", "austria", "poland", "india",
    "europe", "emea",
    # Villes étrangères vues dans des offres jobup multi-sites (session 25).
    "new york", "san francisco", "chicago", "seattle", "boston", "london",
    "londres", "singapore", "singapour", "hong kong",
]

# priority_rank n'ordonne que la file du batch (orchestrator/run.py) : il
# n'entre plus dans le score (session 25, la zone y est neutre). Légère
# préférence pour la Suisse, puis Lyon ; les UAE ne sont plus collectées
# mais restent classées, si la collecte reprend un jour.
ZONE_CONFIG: dict[Zone, dict] = {
    "suisse_romande": {"priority_rank": 1, "mobility_signal_allowed": True},
    "rhone_alpes": {"priority_rank": 2, "mobility_signal_allowed": False},
    "suisse_autre": {"priority_rank": 3, "mobility_signal_allowed": True},
    "autre_france": {"priority_rank": 4, "mobility_signal_allowed": False},
    "uae_gcc": {"priority_rank": 5, "mobility_signal_allowed": True},
    "inconnu": {"priority_rank": None, "mobility_signal_allowed": False},
}

POSTAL_CODE_RE = re.compile(r"\b(\d{5})\b")
# "(38)" / "dept 38" / "département 38" / "- 69" (format Hellowork "Ville - NN") —
# un numéro de département à deux chiffres isolé, entre parenthèses, précédé du
# mot "département"/"dept", ou précédé d'un tiret en fin de texte.
DEPARTEMENT_MENTION_RE = re.compile(
    r"(?:d[eé]partement|dept\.?)\s*(\d{2})\b|\((\d{2})\)|-\s*(\d{2})\s*$"
)


def _normalize(text: str) -> str:
    """Lowercase and strip accents for accent/case-insensitive matching."""
    decomposed = unicodedata.normalize("NFD", text)
    without_accents = "".join(c for c in decomposed if unicodedata.category(c) != "Mn")
    return without_accents.lower()


def _find_departement_code(text: str) -> str | None:
    """Extract a 2-digit département code from a postal code or explicit mention."""
    postal_match = POSTAL_CODE_RE.search(text)
    if postal_match:
        return postal_match.group(1)[:2]

    dept_match = DEPARTEMENT_MENTION_RE.search(text)
    if dept_match:
        return dept_match.group(1) or dept_match.group(2) or dept_match.group(3)

    return None


def _find_first_keyword(normalized_text: str, keywords: list[str]) -> str | None:
    """Return the first keyword (longest first, to prefer specific matches)
    found as a whole word. Plain substring matching classified "Suisse
    romande" as uae_gcc ("oman" inside "romande") — found while adding
    LinkedIn (session 19), no stored offer affected.
    """
    for keyword in sorted(keywords, key=len, reverse=True):
        if re.search(rf"(?<![a-z0-9]){re.escape(keyword)}(?![a-z0-9])", normalized_text):
            return keyword
    return None


def _make_verdict(zone: Zone, matched_keyword: str | None, match_method: MatchMethod) -> GeographyVerdict:
    config = ZONE_CONFIG[zone]
    return GeographyVerdict(
        zone=zone,
        priority_rank=config["priority_rank"],
        mobility_signal_allowed=config["mobility_signal_allowed"],
        matched_keyword=matched_keyword,
        match_method=match_method,
    )


def check_geography_rules(offer_location: str, source: str | None = None) -> GeographyVerdict:
    """Classify a raw job-offer location string into a geography zone.

    Matching order (most specific first, per spec "Ordre de priorité dans le
    matching"): city-name keywords first (ville_connue), then département /
    postal code, so an explicit city name always wins over a broader region
    code that might also appear in the same string.

    `source` (session 25) : jobup.ch n'est interrogé que sur Genève, Vaud et
    Neuchâtel (scraper/jobup.py), donc une offre jobup sans aucun signal
    étranger ni français est romande, même si sa commune n'est dans aucune
    liste. Sans source, comportement inchangé.
    """
    text = offer_location or ""
    normalized = _normalize(text)

    # 1. Ville connue la plus spécifique, toutes zones confondues, en priorité.
    for zone, villes in (
        ("suisse_romande", SUISSE_ROMANDE_VILLES),
        ("suisse_autre", SUISSE_AUTRE_VILLES),
        ("uae_gcc", UAE_GCC_VILLES),
        ("rhone_alpes", RHONE_ALPES_VILLES),
        ("autre_france", FRANCE_VILLES),
    ):
        keyword = _find_first_keyword(normalized, villes)
        if keyword:
            return _make_verdict(zone, keyword, "ville_connue")

    # 2. Pas de ville connue : abréviation cantonale suisse romande (VD/NE/GE/
    #    FR/VS, cf. commentaire sur SUISSE_ROMANDE_CANTON_ABBR_RE) — repli pour
    #    les communes non énumérées dans SUISSE_ROMANDE_VILLES, même principe
    #    que le repli département pour Rhône-Alpes ci-dessous. Matché sur le
    #    texte BRUT (pas `normalized`, qui est en minuscules) car ces
    #    abréviations sont significatives en majuscules seulement — "ne" en
    #    minuscules serait un simple fragment de mot français, pas un signal.
    canton_match = SUISSE_ROMANDE_CANTON_ABBR_RE.search(text)
    if canton_match:
        return _make_verdict("suisse_romande", canton_match.group(1), "canton_abbr")

    # 3. Toujours pas de ville connue : tenter un matching par département
    #    (Rhône-Alpes uniquement, cf. spec — les autres zones n'ont pas de
    #    logique département).
    dept_code = _find_departement_code(text)
    if dept_code and dept_code in RHONE_ALPES_DEPARTEMENTS:
        return _make_verdict("rhone_alpes", dept_code, "departement")

    # 3 bis. Offre jobup sans ville connue ni département : romande, sauf
    #    signal français ou étranger explicite.
    if source == "jobup":
        if re.search(r"\bfrance\b", normalized):
            return _make_verdict("autre_france", None, "aucun")
        foreign_keyword = _find_first_keyword(normalized, FOREIGN_NON_TARGET_COUNTRIES)
        if foreign_keyword:
            return _make_verdict("inconnu", foreign_keyword, "aucun")
        return _make_verdict("suisse_romande", None, "source_jobup")

    # 4. "Suisse" seul, sans ville précisée : ne jamais présumer romande.
    if re.search(r"\bsuisse\b|\bswitzerland\b", normalized) and dept_code is None:
        return _make_verdict("inconnu", None, "aucun")

    # 5. Mention générique de la France, sans ville/département identifiable.
    if re.search(r"\bfrance\b", normalized):
        return _make_verdict("autre_france", None, "aucun")

    # 6. Pays étranger connu mais hors des zones ciblées (ex: Belgique, Luxembourg) :
    #    ne jamais classer en "autre_france" par défaut, ce qui appliquerait à tort
    #    la règle "zéro signal de mobilité" pensée pour la France.
    foreign_keyword = _find_first_keyword(normalized, FOREIGN_NON_TARGET_COUNTRIES)
    if foreign_keyword:
        return _make_verdict("inconnu", foreign_keyword, "aucun")

    # 7. Mot-clé générique "remote"/"télétravail" sans pays précisé.
    if re.search(r"\bremote\b|\bt[ée]l[ée]travail\b", normalized):
        return _make_verdict("inconnu", None, "aucun")

    # 8. Reste : par défaut prudent, seul un texte non vide sans aucun signal
    #    d'un pays étranger est traité comme "autre_france" (cf. spec: "Paris 8e"
    #    doit donner autre_france sans mention explicite de "France").
    if text.strip():
        return _make_verdict("autre_france", None, "aucun")

    return _make_verdict("inconnu", None, "aucun")
