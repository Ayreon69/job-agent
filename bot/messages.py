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


def retry_keyboard(job_id: int, files_hash: str) -> dict:
    """Under an « À compléter » a submitter left before its final click."""
    return {"inline_keyboard": [[{"text": "🔁 Resoumettre",
                                  "callback_data": callback("rl", job_id, files_hash)}]]}


SubmitMode = tuple[str, bool] | None   # (submitter name, dry_run), None: no submitter for the channel


def after_approval(mode: SubmitMode) -> str:
    """What ✅ will lead to, said before the click (ADR-015: the gesture is
    made knowing what it triggers)."""
    if mode is None:
        return "✅ valide ces deux PDF. Pas de soumetteur pour ce canal : tu les enverras toi-même."
    name, dry_run = mode
    if dry_run:
        return (f"✅ valide ces deux PDF, puis le soumetteur {_e(name)} fait un essai : formulaire rempli, "
                "captures, rien n'est envoyé.")
    return f"✅ valide ces deux PDF <b>et les envoie</b> via {_e(name)}."


def notification(app: dict, mode: SubmitMode = None) -> str:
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
    lines += ["", f"<i>{after_approval(mode)}</i>"]
    return "\n".join(lines)


def decided(app_title: str, status: str, destination: str | None, url: str, mode: SubmitMode = None) -> str:
    """What the notification becomes once decided (buttons removed)."""
    if status == "validee" and mode is not None:
        name, dry_run = mode
        return (f"✅ <b>Validée</b> : {_e(app_title)}\n\n"
                + (f"Essai du soumetteur {_e(name)} en cours (rien n'est envoyé)" if dry_run
                   else f"Envoi via {_e(name)} en cours") + " : je te dis ce qu'il a fait.")
    if status == "validee":
        link = destination if destination and destination.startswith("http") else url
        return (f"✅ <b>Validée</b> : {_e(app_title)}\n\nRien n'est parti : envoie les PDF toi-même "
                f"(<a href=\"{escape(link, quote=True)}\">candidater</a>), puis « Marquer comme envoyée » "
                "dans le dashboard.")
    return f"❌ <b>Ignorée</b> : {_e(app_title)}"


def submission(report, url: str) -> str:
    """What a submitter did (apply.submit.run.SubmitReport). Every value
    typed is listed with its source: the candidate reads what was (or would
    have been) submitted in their name."""
    title = _e(report.title)
    manual = (f"Envoie les PDF toi-même (<a href=\"{escape(url, quote=True)}\">candidater</a>), "
              "puis « Marquer comme envoyée » dans le dashboard.")
    if report.refused:
        return f"⏸ <b>Pas de soumission automatique</b> : {title}\n{_e(report.refused)}\n\n{manual}"
    r = report.result
    filled = [f"• {_e(f.name)} ← {_e(f.source)}" for f in r.filled]
    if report.dry_run:
        head = f"🧪 <b>Essai {_e(report.submitter)}</b> : {title}\nRien n'a été envoyé."
        verdict = ("Formulaire rempli jusqu'au bouton d'envoi : voir les captures." if r.outcome == "essai"
                   else f"En mode réel, il se serait arrêté : {_e(r.reason)}")
        lines = [head, "", verdict]
        if filled:
            lines += ["", "<b>Champs remplis</b> :", *filled]
        key = _e(report.mode_key or report.submitter)
        lines += ["", f"<i>Pour passer {key} en réel après avoir vu les captures : ajouter {key} à "
                      f"SUBMIT_REAL dans .env, puis redémarrer le bot. "
                      f"Cette candidature reste validée : {manual}</i>"]
        return "\n".join(lines)
    if r.outcome == "envoyee":
        return "\n".join([f"📨 <b>Envoyée</b> via {_e(report.submitter)} : {title}",
                          "Preuve : page de confirmation détectée, capture jointe.", "", "<b>Champs remplis</b> :",
                          *filled])
    if r.outcome == "incertain":
        return (f"⚠️ <b>Envoi incertain</b> ({_e(report.submitter)}) : {title}\n{_e(r.reason)}\n\n"
                "Vérifie sur le site ou dans tes mails avant toute action : elle ne sera pas renvoyée automatiquement.")
    if r.outcome == "questions":
        return (f"❓ <b>{len(r.questions)} question(s)</b> pour {title} ({_e(report.submitter)}) : le profil ne "
                "permet pas d'y répondre. Réponds ci-dessous ; je reprends la candidature dès que tout est "
                "répondu (rien n'a été envoyé). Tes réponses resservent pour les mêmes questions ailleurs.")
    question = f"\n\n❓ {_e(r.question)}" if r.question else ""
    return f"✋ <b>À compléter</b> ({_e(report.submitter)}) : {title}\n{_e(r.reason)}{question}\n\n{manual}"


def answer_callback(job_id: int, question_index: int, option_index: int) -> str:
    return f"r:{job_id}:{question_index}:{option_index}"


def parse_answer_callback(data: str) -> tuple[int, int, int] | None:
    parts = (data or "").split(":")
    if len(parts) != 4 or parts[0] != "r" or not all(p.isdigit() for p in parts[1:]):
        return None
    return int(parts[1]), int(parts[2]), int(parts[3])


MAX_BUTTONS = 8


def typed(question: dict) -> bool:
    """Answered by a typed reply: free text, or too many options to tap."""
    return not question["options"] or len(question["options"]) > MAX_BUTTONS


def question_message(job_id: int, title: str, index: int, question: dict) -> tuple[str, dict]:
    """One question of a submitter (rule 8): its options as buttons, or a
    message to answer with Telegram's « Répondre »."""
    text = f"❓ <b>{_e(title)}</b>, question {index + 1} :\n« {_e(question['question'])} »"
    if not typed(question):
        return text, {"inline_keyboard": [[{"text": o, "callback_data": answer_callback(job_id, index, i)}
                                           for i, o in enumerate(question["options"])]]}
    options = question["options"]
    if options:
        shown = ", ".join(_e(o) for o in options[:15]) + (", …" if len(options) > 15 else "")
        text += f"\n\nRéponds à ce message avec l'une des options : {shown}"
    else:
        text += "\n\nRéponds à ce message avec ta réponse, telle qu'elle doit figurer dans le formulaire."
    return text, {"force_reply": True, "input_field_placeholder": "Ta réponse"}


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
        "/recap : l'état des candidatures\n/preparer : lancer le lot de dossiers maintenant\n"
        "/soumettre &lt;offre&gt; : passer au soumetteur un dossier validé sur le dashboard")
