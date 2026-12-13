"""Tests for the static copy of the public dashboard (api/export_static.py):
what it writes is what a visitor gets from the API, and nothing the owner
alone may see. No database: the rows are built here.

Not pytest: standalone script like the other tests.
"""

from __future__ import annotations

import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from api.export_static import STATIC_MODE_META, public_detail, public_summary, static_index, write_site
from api.main import OFFER_COLUMNS, STATIC_DIR

SEEN = datetime(2026, 12, 1, 6, 30, tzinfo=timezone.utc)
# What only the owner may read (api/main.py): the row below carries all of it.
SECRET_VERDICT = "interessante"
SECRET_PROB = 0.87


def check(label: str, got, expected) -> int:
    ok = got == expected
    print(f"[{'OK' if ok else 'FAIL'}] {label}: {got!r}" + ("" if ok else f"  (attendu {expected!r})"))
    return 0 if ok else 1


def _row(job_id: int) -> dict:
    row = {name.strip(): None for name in OFFER_COLUMNS.split(",")}
    row.update(
        id=job_id, title="Data Scientist", location="Genève", company="Exemple SA",
        url=f"https://example.test/{job_id}", status="analyse", published_at="12/11/2026",
        scraped_at=SEEN, last_seen_at=SEEN, user_verdict=SECRET_VERDICT, score=77,
        geography_zone="suisse_romande", sector="Assurance", gaps_count=1, uncertain_count=2,
        source="jobup", interest_prob=SECRET_PROB, description="Texte de l'offre",
    )
    return row


def main() -> None:
    failures = 0

    summary = public_summary(_row(1))
    failures += check("résumé : score, compteurs et dates publics",
                      (summary["score"], summary["gaps_count"], summary["first_seen_at"], summary["published_at_sortable"]),
                      (77, 1, "2026-12-01T06:30:00Z", "2026-11-12"))
    failures += check("résumé : ni avis ni probabilité d'intérêt",
                      (summary["user_verdict"], summary["interest_prob"]), (None, None))

    detail = public_detail(_row(1))
    failures += check("détail : description oui, analyse non",
                      (detail["description"], detail["matches"], detail["gaps"], detail["analysis_markdown"],
                       detail["scoring_trace"], detail["user_verdict"], detail["interest_prob"]),
                      ("Texte de l'offre", [], [], None, None, None, None))

    html = static_index((STATIC_DIR / "index.html").read_text(encoding="utf-8"))
    failures += check("index : balise du mode statique, plus aucun chemin absolu",
                      (STATIC_MODE_META in html, '"/static/' in html, 'src="static/js/main.js"' in html),
                      (True, False, True))

    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "dist"
        (out / "data").mkdir(parents=True)
        (out / "data" / "vieux.json").write_text("{}", encoding="utf-8")
        count = write_site(out, [_row(1), _row(2)], generated_at=SEEN)

        listing = json.loads((out / "data" / "offers.json").read_text(encoding="utf-8"))
        meta = json.loads((out / "data" / "meta.json").read_text(encoding="utf-8"))
        failures += check("site : deux offres, une fiche par offre",
                          (count, [o["id"] for o in listing], sorted(p.name for p in (out / "data" / "offers").iterdir())),
                          (2, [1, 2], ["1.json", "2.json"]))
        failures += check("site : date de la copie", meta, {"generated_at": "2026-12-01T06:30:00Z", "offers": 2})
        failures += check("site : page à la racine, interface copiée, ancien contenu effacé",
                          ((out / "index.html").exists(), (out / "static" / "js" / "main.js").exists(),
                           (out / "static" / "index.html").exists(), (out / "data" / "vieux.json").exists()),
                          (True, True, False, False))
        # Nothing owner-only anywhere in the files, whatever the field's name.
        written = "".join(p.read_text(encoding="utf-8") for p in (out / "data").rglob("*.json"))
        failures += check("site : aucune donnée du propriétaire dans les fichiers",
                          (SECRET_VERDICT in written, str(SECRET_PROB) in written), (False, False))

    print(f"\n{'OK' if not failures else 'ÉCHEC'} — {failures} échec(s)")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
