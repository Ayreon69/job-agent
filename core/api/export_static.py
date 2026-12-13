"""Static copy of the public dashboard: the same page, with the public
answers of GET /offers and GET /offers/{id} written to JSON files.

Why: the deployed API (render.yaml) sleeps on its free plan, so a visitor
waits up to a minute for data that only changes once a day, when the
GitHub Actions batch runs. This export is written after that batch and
served by a static host: nothing to wake.

Only what a visitor already gets from the API is written. The rows go
through api.main._summary_fields(row, owner=False), the same function the
endpoints use, so a field that becomes owner-only there is owner-only here
too: no verdict, no interest probability, no analysis, no candidature.

The owner's dashboard (verdicts, analyses, candidatures) stays on the API:
none of it can work from static files, and none of it is copied.

Usage (from the repository root, PYTHONPATH=core, DATABASE_URL set):
    python -m api.export_static --out dist

Layout written to --out:
    index.html            the dashboard, in static mode (see js/api.js)
    static/               core/api/static, copied as-is
    data/offers.json      GET /offers, public view
    data/offers/<id>.json GET /offers/<id>, public view
    data/meta.json        when the export ran, how many offers
"""

from __future__ import annotations

import argparse
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from api.main import OFFER_COLUMNS, STATIC_DIR, _fetch_dicts, _summary_fields
from api.schemas import OfferDetailResponse, OfferSummary

# Read by js/api.js: with this tag the page reads data/*.json instead of
# calling the API.
STATIC_MODE_META = '<meta name="ja-mode" content="static">'


def public_summary(row: dict) -> dict:
    """One offer as GET /offers sends it to a visitor."""
    return OfferSummary(**_summary_fields(row, owner=False)).model_dump(mode="json")


def public_detail(row: dict) -> dict:
    """One offer as GET /offers/{id} sends it to a visitor: the summary and
    the scraped description, never the analysis."""
    fields = {**_summary_fields(row, owner=False), "description": row["description"]}
    return OfferDetailResponse(**fields).model_dump(mode="json")


def static_index(html: str) -> str:
    """index.html for a static host: asset paths relative, so the site also
    works under a sub-path, and the tag that switches js/api.js."""
    if "/static/" not in html or "<head>" not in html:
        raise ValueError("index.html inattendu : chemins /static/ ou <head> introuvables")
    return html.replace('"/static/', '"static/').replace("<head>", f"<head>\n{STATIC_MODE_META}", 1)


def _write_json(path: Path, payload) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def write_site(out_dir: Path, rows: Iterable[dict], *, generated_at: datetime, static_dir: Path = STATIC_DIR) -> int:
    """Write the whole site into out_dir (emptied first) from jobs rows
    holding OFFER_COLUMNS + description. Returns the number of offers."""
    if out_dir.exists():
        shutil.rmtree(out_dir)
    shutil.copytree(static_dir, out_dir / "static")
    # index.html is served from the root, like the API serves it at "/".
    (out_dir / "static" / "index.html").unlink()
    (out_dir / "index.html").write_text(
        static_index((static_dir / "index.html").read_text(encoding="utf-8")), encoding="utf-8"
    )

    details_dir = out_dir / "data" / "offers"
    details_dir.mkdir(parents=True)
    listing = []
    for row in rows:
        listing.append(public_summary(row))
        _write_json(details_dir / f"{row['id']}.json", public_detail(row))
    _write_json(out_dir / "data" / "offers.json", listing)
    _write_json(
        out_dir / "data" / "meta.json",
        {
            "generated_at": generated_at.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
            "offers": len(listing),
        },
    )
    return len(listing)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, default=Path("dist"), help="dossier de sortie, vidé avant écriture")
    args = parser.parse_args()

    from storage.db import connect

    # Same rows and order as GET /offers: archived offers are left out.
    with connect() as conn:
        rows = _fetch_dicts(conn, f"SELECT {OFFER_COLUMNS}, description FROM jobs WHERE archived_at IS NULL ORDER BY id")
    count = write_site(args.out, rows, generated_at=datetime.now(timezone.utc))
    print(f"{count} offres exportées dans {args.out}/")


if __name__ == "__main__":
    main()
