"""What the bot writes: one notification per dossier, the confirmation step,
the daily recap. Telegram HTML mode; every value coming from an offer or a
model is escaped (an offer is data, never markup or instructions).

Button data (callback_data, 64 bytes max) carries the action, the offer and
the first 32 hex characters of files_hash: a click validates the files that
were shown, as on the dashboard (ADR-015).
"""

from __future__ import annotations

from html import escape

HASH_PREFIX = 32
ZONES = {"rhone_alpes": "Rhône-Alpes", "suisse_romande": "Suisse romande"}
STATUS_LABELS = {
    "en_attente": "à décider", "validee": "validées, à envoyer", "a_completer": "à compléter",
    "envoyee": "envoyées", "erreur": "en erreur", "ignoree": "ignorées",
}


def _e(value: object) -> str:
    return escape(str(value), quote=False)


def _cut(text: str, n: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def callback(action: str, job_id: int, files_hash: str) -> str:
    return f"{action}:{job_id}:{files_hash[:HASH_PREFIX]}"


def parse_callback(data: str) -> tuple[str, int, str] | None:
    parts = (data or "").split(":")
    if len(parts) != 3 or not parts[1].isdigit() or len(parts[2]) != HASH_PREFIX:
        return None
    return parts[0], int(parts[1]), parts[2]


def decision_keyboard(job_id: int, files_hash: str, url: str) -> dict:
    return {"inline_keyboard": [
        [{"text": "✅ Postuler", "callback_data": callback("ok", job_id, files_hash)},
         {"text": "❌ Ignorer", "callback_data": callback("no", job_id, files_hash)}],
        [{"text": "🔗 Voir l'offre", "url": url}],
    ]}


def confirm_keyboard(job_id: int, files_hash: str, url: str) -> dict:
    """Second step of ✅: a stray tap on a phone validates nothing."""
    return {"inline_keyboard": [
        [{"text": "✅ Confirmer : valider ce CV et cette lettre", "callback_data": callback("yes", job_id, files_hash)}],
        [{"text": "↩ Annuler", "callback_data": callback("back", job_id, files_hash)},
         {"text": "🔗 Voir l'offre", "url": url}],
    ]}


def notification(app: dict) -> str:
    """The dossier to decide on. `app` is a row of storage.applications.to_notify."""
    strengths = [m.get("skill") for m in (app.get("matches") or []) if m.get("skill")][:2]
    gaps = [g for g in (app.get("gaps") or []) if g.get("skill")]
    fact = (app.get("dossier") or {}).get("company_fact") or {}
    channel = app.get("channel") or "inconnu"
    lines = [
        f"<b>{_e(app['title'])}</b>",
        f"{_e(app.get('company') or 'entreprise non précisée')} · {_e(app.get('location') or '')}",
        f"Score <b>{_e(app.get('score'))}</b> · {_e(ZONES.get(app.get('geography_zone'), app.get('geography_zone')))}",
        "",
        "<b>Points forts</b> : " + (", ".join(_e(s) for s in strengths) or "aucun relevé"),
        "<b>Écarts</b> :" if gaps else "<b>Écarts</b> : aucun",
        *[f"• {_e(g['skill'])} : {_e(_cut(g.get('note') or '', 110))}" for g in gaps[:5]],
        *([f"• … et {len(gaps) - 5} autre(s)"] if len(gaps) > 5 else []),
        "",
        f"<b>Canal</b> : {_e(channel)}" + (f" ({_e(app['ats'])})" if app.get("ats") else ""),
    ]
    if (fact.get("quote") or "").strip():
        lines.append(f"<b>Accroche</b> : « {_e(_cut(fact['quote'], 220))} »")
    if (app.get("dossier") or {}).get("injection_suspected"):
        lines += ["", "⚠️ Possible consigne cachée dans l'offre : relis l'offre avant de valider."]
    lines += ["", "<i>✅ valide ces deux PDF. Rien n'est envoyé automatiquement pour l'instant.</i>"]
    return "\n".join(lines)


def decided(app_title: str, status: str, destination: str | None, url: str) -> str:
    """What the notification becomes once decided (buttons removed)."""
    if status == "validee":
        link = destination if destination and destination.startswith("http") else url
        return (f"✅ <b>Validée</b> : {_e(app_title)}\n\nRien n'est parti : envoie les PDF toi-même "
                f"(<a href=\"{escape(link, quote=True)}\">candidater</a>), puis « Marquer comme envoyée » "
                "dans le dashboard.")
    return f"❌ <b>Ignorée</b> : {_e(app_title)}"


def recap(counts: dict[str, int], batch: dict[str, list[int]] | None) -> str:
    lines = ["<b>Récap candidatures</b>"]
    if batch is not None:
        lines.append(f"Lot du jour : {len(batch.get('pret', []))} dossier(s) prêt(s), "
                     f"{len(batch.get('refusee', []))} offre(s) écartée(s), {len(batch.get('echec', []))} échec(s)")
    for status, label in STATUS_LABELS.items():
        if counts.get(status):
            lines.append(f"• {counts[status]} {label}")
    lines.append(f"• {counts.get('envoyees_jour', 0)} envoyée(s) aujourd'hui · {counts.get('reponses', 0)} réponse(s) "
                 f"reçue(s) · {counts.get('relances', 0)} relance(s) prévue(s)")
    return "\n".join(lines)


HELP = ("Je t'envoie chaque dossier préparé (CV, lettre, résumé) avec ✅ / ❌.\n"
        "/recap : l'état des candidatures\n/preparer : lancer le lot de dossiers maintenant")
