"""Tests for scoring/geography.py, covering every case from check_geography_rules_spec.md."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scoring.geography import check_geography_rules

CASES = [
    ("Genève, Suisse", "suisse_romande", 1, True),
    ("Zurich (ZH)", "suisse_autre", 3, True),
    ("Lyon 3e arrondissement", "rhone_alpes", 2, False),
    ("Civrieux (01)", "rhone_alpes", 2, False),
    ("Bourgoin-Jallieu (38300)", "rhone_alpes", 2, False),
    ("Villefranche-sur-Saône, 69400", "rhone_alpes", 2, False),
    ("Dubai, UAE", "uae_gcc", 5, True),
    ("Paris 8e", "autre_france", 4, False),
    ("Suisse", "inconnu", None, False),
    ("Full remote", "inconnu", None, False),
    ("Fribourg", "suisse_romande", 1, True),
    # Correctif session 11 (scraping jobup.ch réel) : villes vaudoises/
    # neuchâteloises réelles absentes de SUISSE_ROMANDE_VILLES à l'origine,
    # découvert par un scraping réel (4/34 offres mal classées avant
    # correctif — voir ROADMAP.md).
    ("Gland", "suisse_romande", 1, True),
    ("Renens VD", "suisse_romande", 1, True),
    ("Palézieux", "suisse_romande", 1, True),
    ("Marin-Epagnier (NE)", "suisse_romande", 1, True),
    # Repli abréviation cantonale (SUISSE_ROMANDE_CANTON_ABBR_RE) pour une
    # commune non énumérée explicitement — le mécanisme générique, pas
    # seulement les 4 villes ci-dessus qui ont aussi été ajoutées en dur.
    ("Villaz-Saint-Pierre FR", "suisse_romande", 1, True),
    # Non-régression : une abréviation cantonale suisse-alémanique connue ne
    # doit jamais être classée romande — la ville connue (suisse_autre) doit
    # gagner avant que le repli cantonal romand ne soit même consulté.
    ("Winterthur ZH", "suisse_autre", 3, True),
    # Session 19 : correspondance par mot entier. En sous-chaîne, "romande"
    # contenait "oman" (-> uae_gcc) et "Crolles" contenait "rolle" (-> une
    # offre iséroise classée Suisse romande, vue en base).
    ("Suisse romande", "suisse_romande", 1, True),
    ("Crolles - 38", "rhone_alpes", 2, False),
    ("Nord vaudois", "suisse_romande", 1, True),
    ("Les Geneveys-sur-Coffrane", "suisse_romande", 1, True),
    # Formats LinkedIn (session 19).
    ("Geneva Metropolitan Area", "suisse_romande", 1, True),
    ("Étoy, Vaud, Switzerland", "suisse_romande", 1, True),
    ("United Arab Emirates", "uae_gcc", 5, True),
    ("Abu Dhabi Emirate, United Arab Emirates", "uae_gcc", 5, True),
    ("Greater Lyon Area", "rhone_alpes", 2, False),
    ("Zurich, Zurich, Switzerland", "suisse_autre", 3, True),
    ("Lisbon, Portugal", "inconnu", None, False),
    # Session 25 : communes genevoises/vaudoises/neuchâteloises vues en base,
    # classées à tort autre_france (règle de ton France sur une offre suisse).
    ("Meyrin", "suisse_romande", 1, True),
    ("Carouge", "suisse_romande", 1, True),
    ("Chêne-Bourg", "suisse_romande", 1, True),
    ("Plan-les-Ouates, Epalinges", "suisse_romande", 1, True),
    ("Le Grand-Saconnex", "suisse_romande", 1, True),
    ("Château d'Oex", "suisse_romande", 1, True),
    ("Prilly", "suisse_romande", 1, True),
    ("Fleurier", "suisse_romande", 1, True),
    ("Genf", "suisse_romande", 1, True),
    # Homonyme français volontairement absent de la liste : sans source, il
    # reste français (une offre Hellowork « Aubonne » est dans le Doubs).
    ("Aubonne", "autre_france", 4, False),
    # Villes françaises nommées sans « France » ni département.
    ("Aix-en-Provence, Blagnac", "autre_france", 4, False),
    ("Clermont-Ferrand - 63", "autre_france", 4, False),
]

# (location, source, zone attendue, méthode attendue) — repli jobup : jobup
# n'est interrogé que sur Genève, Vaud et Neuchâtel (session 25).
SOURCE_CASES = [
    ("Aubonne", "jobup", "suisse_romande", "source_jobup"),
    ("Boussens", "jobup", "suisse_romande", "source_jobup"),
    ("", "jobup", "suisse_romande", "source_jobup"),
    ("Aix-en-Provence, Blagnac", "jobup", "autre_france", "ville_connue"),
    ("Annecy, France", "jobup", "rhone_alpes", "ville_connue"),
    ("Remote, France", "jobup", "autre_france", "aucun"),
    ("Minneapolis, New York, Chicago", "jobup", "inconnu", "aucun"),
    ("Boudry, Agno", "jobup", "suisse_romande", "ville_connue"),
    ("Zurich", "jobup", "suisse_autre", "ville_connue"),
    # Hors jobup, rien ne change.
    ("Aubonne", "hellowork", "autre_france", "aucun"),
    ("Boussens", None, "autre_france", "aucun"),
]


def main() -> None:
    failures = 0
    for location, expected_zone, expected_rank, expected_mobility in CASES:
        verdict = check_geography_rules(location)
        ok = (
            verdict.zone == expected_zone
            and verdict.priority_rank == expected_rank
            and verdict.mobility_signal_allowed == expected_mobility
        )
        status = "OK" if ok else "FAIL"
        if not ok:
            failures += 1
        print(
            f"[{status}] {location!r:40} -> zone={verdict.zone!r} rank={verdict.priority_rank} "
            f"mobility={verdict.mobility_signal_allowed} method={verdict.match_method} "
            f"matched={verdict.matched_keyword!r}"
        )
        if not ok:
            print(f"       attendu: zone={expected_zone!r} rank={expected_rank} mobility={expected_mobility}")

    for location, source, expected_zone, expected_method in SOURCE_CASES:
        verdict = check_geography_rules(location, source)
        ok = verdict.zone == expected_zone and verdict.match_method == expected_method
        failures += not ok
        print(
            f"[{'OK' if ok else 'FAIL'}] {location!r:40} source={source!r:11} -> zone={verdict.zone!r} "
            f"method={verdict.match_method}" + ("" if ok else f"  (attendu {expected_zone!r} / {expected_method})")
        )

    total = len(CASES) + len(SOURCE_CASES)
    print(f"\n{total - failures}/{total} cas passés")
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
