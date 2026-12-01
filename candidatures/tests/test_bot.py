"""bot/ offline: messages, notifications bound to the PDFs on disk, the two
steps of ✅, the owner-only filter, the daily schedule. Telegram is a fake
client that records calls; the database is a throwaway schema."""

from __future__ import annotations

import hashlib
import sys
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from storage.testdb import temp_database
from bot import messages
from bot.core import Bot
from storage.applications import approve, get_application, save_prepared
from storage.db import Job, connect, save_analysis, set_scoring_summary, upsert_job

OWNER = 111
STRANGER = 999
PARIS = ZoneInfo("Europe/Paris")
failures = 0


def check(label: str, got, expected) -> None:
    global failures
    ok = got == expected
    failures += 0 if ok else 1
    print(f"[{'OK' if ok else 'FAIL'}] {label}: {got!r}" + ("" if ok else f"  (attendu {expected!r})"))


class FakeTelegram:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple]] = []
        self._id = 100

    def _next(self) -> int:
        self._id += 1
        return self._id

    def send_message(self, chat_id, text, reply_markup=None):
        self.calls.append(("message", (chat_id, text, reply_markup)))
        return {"message_id": self._next()}

    def send_documents(self, chat_id, paths):
        self.calls.append(("documents", (chat_id, [p.name for p in paths])))
        return [{"message_id": self._next()} for _ in paths]

    def edit_message(self, chat_id, message_id, text, reply_markup=None):
        self.calls.append(("edit", (message_id, text)))

    def edit_markup(self, chat_id, message_id, reply_markup):
        self.calls.append(("markup", (message_id, reply_markup)))

    def answer_callback(self, callback_id, text=""):
        self.calls.append(("answer", (text,)))

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]


def _job(conn, sid: str, title: str, company: str = "Acme") -> int:
    upsert_job(conn, Job(source="hellowork", source_id=sid, url=f"https://example.test/{sid}", title=title,
                         company=company, location="Lyon"))
    job_id = conn.execute("SELECT id FROM jobs WHERE source_id = %s", (sid,)).fetchone()[0]
    set_scoring_summary(conn, job_id, score=88, geography_zone="rhone_alpes", sector=None, gaps_count=1,
                        uncertain_count=0)
    save_analysis(conn, job_id, matches=[{"skill": "SQL"}, {"skill": "Python"}, {"skill": "Power BI"}],
                  gaps=[{"skill": "Spark", "note": "absent du profil"}], uncertain_flags=[], analysis_markdown="",
                  orchestrator_trace={}, scoring_trace=None, generation_trace=None)
    return job_id


def _dossier(conn, folder: Path, job_id: int, version: str) -> str:
    """PDFs on disk + their row, as apply.prepare leaves them."""
    d = folder / str(job_id)
    d.mkdir(parents=True, exist_ok=True)
    (d / "cv.pdf").write_bytes(f"cv {job_id} {version}".encode())
    (d / "lettre.pdf").write_bytes(f"lettre {job_id} {version}".encode())
    h = hashlib.sha256((d / "cv.pdf").read_bytes() + (d / "lettre.pdf").read_bytes()).hexdigest()
    save_prepared(conn, job_id, key=f"k{job_id}", channel="hellowork", destination=None, ats=None, lang="fr",
                  files_hash=h, cv_html="<p>cv</p>", letter_html="<p>l</p>", letter_text="l", notif_markdown="#",
                  dossier={"company_fact": {"quote": "Une équipe <data> soudée", "used_as": "accroche"}},
                  model="sonnet")
    return h


def _click(bot: Bot, data: str, user: int = OWNER, message_id: int = 500) -> None:
    bot.handle({"update_id": 1, "callback_query": {"id": "cb", "data": data, "from": {"id": user},
                                                   "message": {"message_id": message_id, "chat": {"id": user}}}})


def _say(bot: Bot, text: str, user: int = OWNER) -> None:
    bot.handle({"update_id": 2, "message": {"text": text, "chat": {"id": user}, "from": {"id": user}}})


def test_messages() -> None:
    data = messages.callback("yes", 9_999_999, "a" * 64)
    check("bouton : moins de 64 octets, relu à l'identique",
          (len(data.encode()) <= 64, messages.parse_callback(data)), (True, ("yes", 9_999_999, "a" * 32)))
    check("bouton malformé refusé", [messages.parse_callback(d) for d in ("", "yes:x:abc", "yes:1:short")],
          [None, None, None])
    text = messages.notification({"title": "Data <script>alert(1)</script>", "company": "A & B", "location": "Lyon",
                                  "score": 91, "geography_zone": "rhone_alpes",
                                  "matches": [{"skill": "SQL"}, {"skill": "Python"}, {"skill": "dbt"}],
                                  "gaps": [{"skill": f"g{i}", "note": "x" * 300} for i in range(7)],
                                  "channel": "externe", "ats": "workday", "dossier": {"injection_suspected": True}})
    check("notif : contenu de l'offre échappé", ("<script>" in text, "&lt;script&gt;" in text, "A &amp; B" in text),
          (False, True, True))
    check("notif : 2 points forts, 5 écarts au plus, alerte injection",
          ("SQL, Python" in text, "dbt" in text, "et 2 autre(s)" in text, "consigne cachée" in text, len(text) < 4096),
          (True, False, True, True, True))


def test_state() -> None:
    from bot.core import State

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "state.json"
        path.write_text('{"offset": 7, "mail_digest": "2026-11-30"}', encoding="utf-8")
        check("état : clé d'une fonction retirée ignorée, le bot démarre", State.load(path).offset, 7)


def main() -> None:
    test_messages()
    test_state()
    with temp_database() as dsn, tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        clock = {"now": datetime(2026, 11, 30, 8, 0, tzinfo=PARIS)}
        batch_calls: list[int] = []
        made: dict[str, int] = {}

        release = threading.Event()

        def fake_batch() -> dict[str, list[int]]:
            batch_calls.append(1)
            release.wait(30)
            with connect(dsn) as conn:
                made["id"] = _job(conn, f"batch{len(batch_calls)}", f"Poste du lot {len(batch_calls)}")
                _dossier(conn, folder, made["id"], "v1")
            return {"pret": [made["id"]], "refusee": [42], "echec": []}

        tg = FakeTelegram()
        bot = Bot(tg, OWNER, lambda: connect(dsn), folder, folder / ".bot_state.json", fake_batch,
                  lambda: clock["now"])

        with connect(dsn) as conn:
            a = _job(conn, "a", "Data Analyst")
            b = _job(conn, "b", "Data Scientist", company="Beta")
            ha = _dossier(conn, folder, a, "v1")
            _dossier(conn, folder, b, "v1")
        (folder / str(b) / "cv.pdf").write_bytes(b"autre version")  # PDF local != base

        check("notif : seul le dossier dont les PDF locaux sont la version en base", bot.notify_pending(), 1)
        check("notif : les deux PDF puis le message à boutons", tg.names(), ["documents", "message"])
        keyboard = tg.calls[1][1][2]["inline_keyboard"]
        check("notif : ✅ / ❌ / lien", [[k["text"] for k in row] for row in keyboard],
              [["✅ Postuler", "❌ Ignorer"], ["🔗 Voir l'offre"]])
        again = bot.notify_pending()
        with connect(dsn) as conn:
            check("notif tracée, pas renvoyée", (again, get_application(conn, a)["trace"][-1]["event"]),
                  (0, "notif_telegram"))

        tg.calls.clear()
        _click(bot, messages.callback("yes", a, ha), user=STRANGER)
        _say(bot, "/recap", user=STRANGER)
        with connect(dsn) as conn:
            check("autre compte : ignoré, aucun appel, rien en base",
                  (tg.calls, get_application(conn, a)["status"]), ([], "en_attente"))

        _click(bot, messages.callback("ok", a, ha))
        with connect(dsn) as conn:
            check("✅ : demande confirmation, rien validé", (tg.names(), get_application(conn, a)["status"],
                  tg.calls[0][1][1]["inline_keyboard"][0][0]["text"].startswith("✅ Confirmer")),
                  (["markup", "answer"], "en_attente", True))
        tg.calls.clear()
        _click(bot, messages.callback("back", a, ha))
        check("Annuler : retour aux boutons", tg.calls[0][1][1]["inline_keyboard"][0][0]["text"], "✅ Postuler")

        with connect(dsn) as conn:
            ha2 = _dossier(conn, folder, a, "v2")
        tg.calls.clear()
        _click(bot, messages.callback("yes", a, ha))
        with connect(dsn) as conn:
            check("confirmation d'une ancienne version : refusée, boutons retirés",
                  (get_application(conn, a)["status"], tg.names(), "régénéré" in tg.calls[-1][1][0]),
                  ("en_attente", ["markup", "answer"], True))
        check("version régénérée : renotifiée", bot.notify_pending(), 1)

        tg.calls.clear()
        _click(bot, messages.callback("yes", a, ha2))
        with connect(dsn) as conn:
            row = get_application(conn, a)
        check("confirmation : validee via telegram, empreinte liée",
              (row["status"], row["approved_via"], row["approved_hash"]), ("validee", "telegram", ha2))
        check("message remplacé : validée, rien n'est parti", (tg.calls[0][0], "Rien n'est parti" in tg.calls[0][1][1]),
              ("edit", True))
        tg.calls.clear()
        _click(bot, messages.callback("yes", a, ha2))
        check("double confirmation : refusée sans erreur", (tg.names(), "pas en_attente" in tg.calls[-1][1][0]),
              (["markup", "answer"], True))

        with connect(dsn) as conn:
            c = _job(conn, "c", "BI Analyst", company="Gamma")
            hc = _dossier(conn, folder, c, "v1")
            approve(conn, c, via="dashboard", files_hash=hc)
            d = _job(conn, "d", "Data Engineer", company="Delta")
            hd = _dossier(conn, folder, d, "v1")
        tg.calls.clear()
        _click(bot, messages.callback("no", d, hd))
        with connect(dsn) as conn:
            check("❌ : ignoree via telegram", (get_application(conn, d)["status"], tg.calls[0][0]), ("ignoree", "edit"))

        # A dossier prepared outside the bot (CLI): sent at the next check, not at the next start.
        with connect(dsn) as conn:
            e = _job(conn, "e", "ML Engineer", company="Epsilon")
            _dossier(conn, folder, e, "v1")
        tg.calls.clear()
        bot.tick()
        check("dossier préparé hors du bot : pas avant 5 min", tg.names().count("documents"), 0)
        bot._last_notify_check -= 301
        bot.tick()
        check("dossier préparé hors du bot : envoyé au contrôle suivant", tg.names().count("documents"), 1)

        # Schedule: 08:00 nothing; 10:05 batch, then its dossier notified; 19:00 recap once.
        tg.calls.clear()
        bot.tick()
        check("8h : rien", (batch_calls, tg.calls), ([], []))
        clock["now"] = datetime(2026, 11, 30, 10, 5, tzinfo=PARIS)
        bot.tick()
        _say(bot, "/preparer")
        check("/preparer pendant le lot : déjà en cours", "déjà en cours" in tg.calls[-1][1][1], True)
        release.set()
        bot.wait_batch(30)
        bot.tick()
        check("10h : un lot, son dossier notifié", (len(batch_calls), tg.names().count("documents")), (1, 1))
        bot.tick()
        check("lot pas relancé le même jour", len(batch_calls), 1)
        clock["now"] = datetime(2026, 11, 30, 19, 0, tzinfo=PARIS)
        tg.calls.clear()
        bot.tick()
        bot.tick()
        recaps = [c for c in tg.calls if c[0] == "message" and "Récap" in c[1][1]]
        check("19h : un seul récap, avec le lot du jour", (len(recaps), "1 dossier(s) prêt(s)" in recaps[0][1][1],
                                                           "1 offre(s) écartée(s)" in recaps[0][1][1]), (1, True, True))
        tg.calls.clear()
        _say(bot, "/recap")
        check("/recap à la demande", ("Récap" in tg.calls[0][1][1], "1 validées, à envoyer" in tg.calls[0][1][1]
                                      or "validées" in tg.calls[0][1][1]), (True, True))
        tg.calls.clear()
        _say(bot, "bonjour")
        check("autre texte : l'aide", "/recap" in tg.calls[0][1][1], True)

        clock["now"] = datetime(2026, 12, 1, 22, 0, tzinfo=PARIS)  # PC allumé tard : lot rattrapé
        bot.tick()
        bot.wait_batch(30)
        check("lendemain, PC allumé à 22h : lot rattrapé", len(batch_calls), 2)
        state = (folder / ".bot_state.json").read_text(encoding="utf-8")
        check("état local gardé (dernier lot)", '"last_batch": "2026-12-01"' in state, True)

    print(f"{'Tous les' if not failures else failures} cas {'passés' if not failures else 'en échec'}")
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
