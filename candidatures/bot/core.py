"""The bot's logic, without the network loop (bot/run.py) so that it can be
tested offline with a fake Telegram client and a throwaway database.

Three jobs:
  - notify: each en_attente dossier, once per version (files_hash), with
    its two PDFs, after checking that the PDFs on disk ARE that version.
    A dossier whose channel has a submitter is first tried on the site
    (session 32): the notification carries the trial's captures and every
    value it typed, and the questions it could not answer come first;
  - decide: ✅ (then a confirmation) or ❌ from the owner's chat only, bound
    to the files shown; after a trial that filled the form, ✅ sends it;
    anything else is ignored and logged;
  - schedule: the daily batch of dossiers, then a recap in the evening.

Neon free tier bills the time the database is awake: the bot reads it only
at start, after a batch and when the owner acts, never on every poll.
"""

from __future__ import annotations

import json
import logging
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
from pathlib import Path
from typing import Callable

from bot import messages
from bot.telegram import TelegramClient, TelegramError
from storage.applications import (
    ApplicationConflict, approve, counts_by_status, get_application, ignore, last_trial, pending_questions,
    record_event, reopen_for_retry, retry_blocker, save_answer, to_notify, trial_passed,
)

logger = logging.getLogger(__name__)

BATCH_HOUR = 10   # after the 08:00 collection (GitHub Actions, often late)
RECAP_HOUR = 19
NOTIFY_EVERY = 300   # s: a dossier prepared outside the bot (CLI, dashboard) is sent within 5 min

BatchRunner = Callable[[], dict[str, list[int]]]


@dataclass
class State:
    """Kept in applications/.bot_state.json (local, never versioned)."""
    offset: int | None = None
    last_batch: str | None = None      # ISO day of the last batch started
    last_recap: str | None = None
    last_batch_result: dict = field(default_factory=dict)
    typed_questions: dict = field(default_factory=dict)   # message_id -> [job_id, question index]

    @classmethod
    def load(cls, path: Path) -> "State":
        if not path.exists():
            return cls()
        data = json.loads(path.read_text(encoding="utf-8"))
        known = {f.name for f in fields(cls)}
        if (dropped := sorted(set(data) - known)):
            # Left by a removed feature (e.g. the mail follow-up, session 32):
            # the bot must still start.
            logger.warning("État du bot : clés inconnues ignorées %s", dropped)
        return cls(**{k: v for k, v in data.items() if k in known})

    def save(self, path: Path) -> None:
        path.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")


def pdf_fingerprint(folder: Path) -> str | None:
    """Same fingerprint as apply.prepare.files_hash (cv.pdf then lettre.pdf);
    None if a file is missing."""
    import hashlib

    paths = [folder / "cv.pdf", folder / "lettre.pdf"]
    if not all(p.exists() for p in paths):
        return None
    digest = hashlib.sha256()
    for p in paths:
        digest.update(p.read_bytes())
    return digest.hexdigest()


class Bot:
    def __init__(self, client: TelegramClient, chat_id: int, connect: Callable, applications_dir: Path,
                 state_path: Path, run_batch: BatchRunner, now: Callable[[], datetime], *,
                 submit: Callable[[int], object] | None = None,
                 submit_mode: Callable[[dict], messages.SubmitMode] | None = None,
                 answer_memory: object | None = None) -> None:
        """submit(job_id, trial=False) -> apply.submit.run.SubmitReport: the
        trial before the notification, or the run after a ✅; submit_mode(app)
        says which submitter takes it and whether it is kept in trials
        (None: no submitter for that channel)."""
        self.submit = submit
        self.submit_mode = submit_mode or (lambda app: None)
        self.answer_memory = answer_memory   # None: scoring/profile/answers.yaml
        self._submit_executor = ThreadPoolExecutor(max_workers=1)  # one browser at a time
        # (future, offer url, (job_id, files_hash) of a trial before the notification, else None)
        self._submissions: list[tuple[Future, str, tuple[int, str] | None]] = []
        self._trying: set[tuple[int, str]] = set()          # (job_id, files_hash) trials running
        self._untried: set[tuple[int, str]] = set()         # trials that could not run: notified without
        self.client = client
        self.chat_id = chat_id
        self.connect = connect
        self.dir = applications_dir
        self.state_path = state_path
        self.state = State.load(state_path)
        self.run_batch = run_batch
        self.now = now
        self._executor = ThreadPoolExecutor(max_workers=1)
        self._batch: Future | None = None
        self._unsendable: set[tuple[int, str]] = set()
        self._last_notify_check = time.monotonic()

    # -----------------------------------------------------------------
    # Notifications
    # -----------------------------------------------------------------

    def notify_pending(self) -> int:
        """Send every dossier waiting for a decision; returns how many."""
        self._last_notify_check = time.monotonic()
        with self.connect() as conn:
            rows = to_notify(conn)
        sent = 0
        for app in rows:
            key = (app["job_id"], app["files_hash"])
            folder = self.dir / str(app["job_id"])
            local = pdf_fingerprint(folder)
            if local != app["files_hash"]:
                # The PDFs here are not the version in the database (prepared
                # elsewhere, or redone with --local): never send other files
                # than the ones a click would validate.
                if key not in self._unsendable:
                    logger.error("Candidature %d : PDF locaux %s, différents du dossier en base : pas de notif",
                                 app["job_id"], "absents" if local is None else "modifiés")
                    self._unsendable.add(key)
                continue
            mode = self.submit_mode(app)
            trial = last_trial(app)
            if mode is not None and self.submit and key not in self._untried:
                if key in self._trying:
                    continue
                if trial is None or (trial["event"] == "questions_posees" and self._answered(app, trial)):
                    self._start(app["job_id"], app["url"], trial_of=key)
                    continue
                if trial["event"] == "questions_posees":
                    continue          # waiting for the candidate's answers (asked when the trial stopped)
            self.client.send_documents(self.chat_id, [folder / "cv.pdf", folder / "lettre.pdf"])
            captures = [folder / "captures" / name for name in (trial or {}).get("captures") or []]
            captures = [p for p in captures if p.exists()][:10]
            if captures:
                self.client.send_documents(self.chat_id, captures)
            msg = self.client.send_message(self.chat_id, messages.notification(app, mode, trial),
                                           messages.decision_keyboard(app["job_id"], app["files_hash"], app["url"]))
            with self.connect() as conn:
                record_event(conn, app["job_id"], "notif_telegram", files_hash=app["files_hash"],
                             message_id=msg["message_id"])
            logger.info("Candidature %d notifiée (message %d)", app["job_id"], msg["message_id"])
            sent += 1
        return sent

    @staticmethod
    def _answered(app: dict, trial: dict) -> bool:
        """Every question of a trial's stop has the candidate's answer."""
        from apply.submit.answers import norm

        given = app.get("answers") or {}
        return all(norm(q["question"]) in given for q in trial.get("questions") or [])

    def _start(self, job_id: int, url: str, trial_of: tuple[int, str] | None = None) -> None:
        """Hand a dossier to its submitter, in the background (one browser at
        a time): the trial before the notification (`trial_of`), or a run
        on a validated dossier."""
        if trial_of is not None:
            self._trying.add(trial_of)
            logger.info("Candidature %d : essai du soumetteur avant la notification", job_id)
            future = self._submit_executor.submit(self.submit, job_id, trial=True)
        else:
            future = self._submit_executor.submit(self.submit, job_id)
        self._submissions.append((future, url, trial_of))

    def send_recap(self) -> None:
        with self.connect() as conn:
            conn.execute("SET TRANSACTION READ ONLY")
            counts = counts_by_status(conn)
        today = self.now().date().isoformat()
        batch = self.state.last_batch_result if self.state.last_batch == today else None
        self.client.send_message(self.chat_id, messages.recap(counts, batch))

    # -----------------------------------------------------------------
    # Updates from Telegram
    # -----------------------------------------------------------------

    def handle(self, update: dict) -> None:
        if "callback_query" in update:
            self._on_callback(update["callback_query"])
        elif "message" in update:
            self._on_message(update["message"])

    def _authorized(self, chat_id: int | None, user_id: int | None) -> bool:
        # A private chat with the owner: chat id and user id are both theirs.
        return chat_id == self.chat_id and user_id == self.chat_id

    def _on_message(self, message: dict) -> None:
        chat, user = message.get("chat", {}).get("id"), message.get("from", {}).get("id")
        if not self._authorized(chat, user):
            logger.warning("Message ignoré : chat %s non autorisé", chat)
            return
        replied = str((message.get("reply_to_message") or {}).get("message_id", ""))
        if replied in self.state.typed_questions and message.get("text"):
            job_id, q_index = self.state.typed_questions[replied]
            self._on_typed_answer(job_id, q_index, message["text"].strip(), replied)
            return
        command = (message.get("text") or "").split()[0].split("@")[0].lower() if message.get("text") else ""
        if command == "/recap":
            self.send_recap()
        elif command == "/soumettre" and self.submit:
            # A dossier validated on the dashboard (no ✅ here): the gates of
            # apply.submit.run still apply (validee, same files...).
            args = (message.get("text") or "").split()[1:]
            if len(args) != 1 or not args[0].isdigit():
                self.client.send_message(self.chat_id, "Usage : /soumettre &lt;numéro de l'offre&gt;")
                return
            job_id = int(args[0])
            with self.connect() as conn:
                url = conn.execute("SELECT url FROM jobs WHERE id = %s", (job_id,)).fetchone()
                app = get_application(conn, job_id) if url else None
                if app is not None and app["status"] == "a_completer":
                    # /soumettre on a stopped candidature is the resubmission gesture.
                    try:
                        reopen_for_retry(conn, job_id, via="telegram:/soumettre")
                    except ApplicationConflict as exc:
                        self.client.send_message(self.chat_id, messages._e(str(exc)))
                        return
                    logger.info("Candidature %d : resoumise via /soumettre", job_id)
            if url is None:
                self.client.send_message(self.chat_id, f"Offre {job_id} introuvable.")
                return
            self._start(job_id, url[0])
            self.client.send_message(self.chat_id, f"Soumission de l'offre {job_id} lancée : je te dis ce qu'il en est.")
        elif command == "/preparer":
            started = self.start_batch()
            self.client.send_message(self.chat_id, "Lot lancé : je t'envoie les dossiers dès qu'ils sont prêts."
                                     if started else "Un lot est déjà en cours.")
        else:
            self.client.send_message(self.chat_id, messages.HELP)

    def _on_callback(self, cq: dict) -> None:
        message = cq.get("message") or {}
        chat, user = message.get("chat", {}).get("id"), cq.get("from", {}).get("id")
        if not self._authorized(chat, user):
            logger.warning("Bouton ignoré : chat %s / utilisateur %s non autorisé", chat, user)
            return
        answer = messages.parse_answer_callback(cq.get("data", ""))
        if answer is not None:
            self._on_answer(cq, *answer)
            return
        parsed = messages.parse_callback(cq.get("data", ""))
        if parsed is None:
            self.client.answer_callback(cq["id"], "Bouton inconnu.")
            return
        action, job_id, prefix = parsed
        message_id = message["message_id"]
        with self.connect() as conn:
            app = get_application(conn, job_id)
            if app is None:
                self.client.answer_callback(cq["id"], "Candidature introuvable.")
                return
            current = app["files_hash"] or ""
            if not current.startswith(prefix):
                self.client.edit_markup(self.chat_id, message_id, None)
                self.client.answer_callback(cq["id"], "Dossier régénéré depuis : utilise la notification la plus récente.")
                logger.info("Candidature %d : bouton d'une ancienne version, refusé", job_id)
                return
            url = conn.execute("SELECT url, title FROM jobs WHERE id = %s", (job_id,)).fetchone()
            if action == "rl" and self.submit:
                self.client.edit_markup(self.chat_id, message_id, None)
                try:
                    reopen_for_retry(conn, job_id, via="telegram")
                except ApplicationConflict as exc:
                    self.client.answer_callback(cq["id"], str(exc)[:190])
                    logger.info("Candidature %d : %s", job_id, exc)
                    return
                self.client.answer_callback(cq["id"], "Resoumise.")
                logger.info("Candidature %d : resoumise via Telegram", job_id)
                self._start(job_id, url[0])
                self.client.send_message(self.chat_id, f"🔁 Resoumission de « {messages._e(url[1])} » : je te dis ce "
                                                       "qu'il en est.")
                return
            if action == "go" and self.submit:
                # 📨 under a trial run on a validated dossier: the real send.
                self.client.edit_markup(self.chat_id, message_id, None)
                if app["status"] != "validee" or not trial_passed(app):
                    self.client.answer_callback(cq["id"], f"Pas d'envoi : statut {app['status']}, ou pas d'essai "
                                                          "réussi sur ces fichiers.")
                    return
                record_event(conn, job_id, "envoi_demande", via="telegram", files_hash=current)
                self.client.answer_callback(cq["id"], "Envoi lancé.")
                logger.info("Candidature %d : envoi demandé via 📨", job_id)
                self._start(job_id, url[0])
                self.client.send_message(self.chat_id, f"📨 Envoi de « {messages._e(url[1])} » en cours : je te dis "
                                                       "ce qu'il en est.")
                return
            if action == "ok":
                sends = messages.sends_on_approval(self.submit_mode({**app, "url": url[0]}), last_trial(app))
                self.client.edit_markup(self.chat_id, message_id,
                                        messages.confirm_keyboard(job_id, current, url[0], sends))
                self.client.answer_callback(cq["id"], "Confirme pour envoyer." if sends else "Confirme pour valider.")
                return
            if action == "back":
                self.client.edit_markup(self.chat_id, message_id, messages.decision_keyboard(job_id, current, url[0]))
                self.client.answer_callback(cq["id"])
                return
            try:
                if action == "yes":
                    row = approve(conn, job_id, via="telegram", files_hash=current)
                elif action == "no":
                    row = ignore(conn, job_id, via="telegram")
                else:
                    self.client.answer_callback(cq["id"], "Bouton inconnu.")
                    return
            except ApplicationConflict as exc:
                self.client.edit_markup(self.chat_id, message_id, None)
                self.client.answer_callback(cq["id"], str(exc)[:190])
                logger.info("Candidature %d : %s", job_id, exc)
                return
        sender = None
        if row["status"] == "validee" and self.submit:
            # Sent only after a trial that filled the form on these files: the
            # notification showed it. Otherwise the candidate sends it.
            mode = self.submit_mode({**row, "url": url[0]})
            if messages.sends_on_approval(mode, last_trial(row)) and trial_passed(row):
                sender = mode[0]
        self.client.edit_message(self.chat_id, message_id,
                                 messages.decided(url[1], row["status"], row["destination"], url[0], sender))
        self.client.answer_callback(cq["id"], "Validée." if row["status"] == "validee" else "Ignorée.")
        logger.info("Candidature %d : %s via Telegram%s", job_id, row["status"], f", envoi via {sender}" if sender else "")
        if sender:
            self._start(job_id, url[0])

    def _on_answer(self, cq: dict, job_id: int, q_index: int, o_index: int) -> None:
        """The candidate taps an option of a submitter's question (rule 8)."""
        message_id = cq["message"]["message_id"]
        with self.connect() as conn:
            app = get_application(conn, job_id)
            questions = pending_questions(app) if app else []
        if q_index >= len(questions) or o_index >= len(questions[q_index]["options"]):
            self.client.edit_markup(self.chat_id, message_id, None)
            self.client.answer_callback(cq["id"], "Question périmée.")
            return
        q = questions[q_index]
        value = q["options"][o_index]
        self.client.edit_message(self.chat_id, message_id,
                                 f"✅ « {messages._e(value)} » : {messages._e(q['question'])}")
        self.client.answer_callback(cq["id"], "Réponse enregistrée.")
        self._keep_answer(job_id, q_index, q, value, questions)

    def _on_typed_answer(self, job_id: int, q_index: int, text: str, message_id: str) -> None:
        """The candidate replies to a question that takes a typed answer:
        free text, or one of too many options for buttons."""
        from apply.submit.form import match_option

        with self.connect() as conn:
            app = get_application(conn, job_id)
            questions = pending_questions(app) if app else []
        if q_index >= len(questions):
            self.state.typed_questions.pop(message_id, None)
            self.state.save(self.state_path)
            self.client.send_message(self.chat_id, "Question périmée : la candidature a avancé depuis.")
            return
        q = questions[q_index]
        value = text
        if q["options"]:
            value = match_option(q["options"], text)
            if value is None:
                self.client.send_message(self.chat_id, f"« {messages._e(text)} » ne correspond à aucune option de "
                                                       f"« {messages._e(q['question'])} » : réponds de nouveau au "
                                                       "message de la question.")
                return
        self.state.typed_questions.pop(message_id, None)
        self.state.save(self.state_path)
        self.client.send_message(self.chat_id, f"✅ « {messages._e(value)} » : {messages._e(q['question'])}")
        self._keep_answer(job_id, q_index, q, value, questions)

    def _keep_answer(self, job_id: int, q_index: int, q: dict, value: str, questions: list[dict]) -> None:
        """Kept for this candidature and in the shared memory (salary aside,
        apply/submit/answers.py); once every question of the stop is
        answered, the submitter resumes: the trial again before the
        notification, or the run of a validated dossier (the ✅ still holds)."""
        from apply.submit.answers import AnswerMemory, Question, norm

        with self.connect() as conn:
            row = save_answer(conn, job_id, key=norm(q["question"]), question=q["question"], answer=value,
                              via="telegram")
            job = conn.execute("SELECT url, title FROM jobs WHERE id = %s", (job_id,)).fetchone()
        memory = self.answer_memory or AnswerMemory()
        memory.put(Question(q["question"], tuple(q["options"])), value, job_id, self.now().date())
        logger.info("Candidature %d : réponse à la question %d enregistrée", job_id, q_index + 1)
        given = row["answers"] or {}
        if not (self.submit and all(norm(x["question"]) in given for x in questions)):
            return
        if row["status"] == "en_attente":
            self.client.send_message(self.chat_id, f"Toutes les réponses reçues : je refais l'essai de « "
                                                   f"{messages._e(job[1])} », puis je t'envoie le dossier.")
            self._start(job_id, job[0], trial_of=(job_id, row["files_hash"]))
        elif row["status"] == "validee":
            self.client.send_message(self.chat_id, f"Toutes les réponses reçues : je reprends « "
                                                   f"{messages._e(job[1])} ».")
            self._start(job_id, job[0])

    # -----------------------------------------------------------------
    # Schedule
    # -----------------------------------------------------------------

    def start_batch(self) -> bool:
        self._collect_batch()
        if self._batch is not None:
            return False
        self.state.last_batch = self.now().date().isoformat()
        self.state.save(self.state_path)
        logger.info("Lot de dossiers lancé")
        self._batch = self._executor.submit(self.run_batch)
        return True

    def tick(self) -> None:
        """Called between two polls: start what is due, finish what ended."""
        now = self.now()
        today = now.date().isoformat()
        self._collect_batch()
        self._collect_submissions()
        running = self._batch is not None
        if not running and time.monotonic() - self._last_notify_check >= NOTIFY_EVERY:
            self.notify_pending()
        if not running and now.hour >= BATCH_HOUR and self.state.last_batch != today:
            self.start_batch()
            running = True
        if not running and now.hour >= RECAP_HOUR and self.state.last_recap != today:
            self.send_recap()
            self.state.last_recap = today
            self.state.save(self.state_path)

    def _collect_batch(self) -> None:
        """A finished batch: keep its result, send its dossiers."""
        if self._batch is None or not self._batch.done():
            return
        batch, self._batch = self._batch, None
        try:
            self.state.last_batch_result = batch.result()
        except Exception as exc:  # the batch thread died: say it, keep the bot alive
            logger.exception("Le lot de dossiers a échoué")
            self.state.last_batch_result = {}
            self._safe_send(f"⚠️ Le lot de dossiers a échoué ({type(exc).__name__}). Voir applications/bot.log.")
        self.state.save(self.state_path)
        self.notify_pending()

    def _collect_submissions(self) -> None:
        """Finished submissions: what the submitter did, with its captures. A
        finished trial is not reported on its own: the notification shows it
        (unless it stopped on questions, asked now, or may have sent)."""
        pending, renotify = [], False
        for future, url, trial_of in self._submissions:
            if not future.done():
                pending.append((future, url, trial_of))
                continue
            if trial_of is not None:
                self._trying.discard(trial_of)
            try:
                report = future.result()
            except Exception as exc:  # a gate or the database failed: nothing was attempted on the site
                logger.exception("Soumission : erreur avant le site")
                if trial_of is not None:
                    self._untried.add(trial_of)       # notified without a trial, sent by hand
                    renotify = True
                    continue
                self._safe_send(f"⚠️ Soumission non lancée ({type(exc).__name__}). Voir applications/bot.log.")
                continue
            if trial_of is not None and report.status != "a_completer":
                if report.refused or report.result is None:
                    logger.warning("Candidature %d : essai impossible (%s), notifiée sans essai", report.job_id,
                                   report.refused)
                    self._untried.add(trial_of)
                if not (report.result and report.result.outcome == "questions"):
                    renotify = True
                    continue
            keyboard = None
            if report.status == "a_completer":
                with self.connect() as conn:
                    app = get_application(conn, report.job_id)
                if app is not None and retry_blocker(app) is None:
                    keyboard = messages.retry_keyboard(report.job_id, app["files_hash"])
            elif (report.status == "validee" and not report.trial and report.dry_run and not report.trial_only
                  and report.result and report.result.outcome == "essai"):
                with self.connect() as conn:
                    app = get_application(conn, report.job_id)
                if app is not None and trial_passed(app):
                    keyboard = messages.send_keyboard(report.job_id, app["files_hash"])
            self.client.send_message(self.chat_id, messages.submission(report, url), keyboard)
            captures = [p for p in (report.result.captures if report.result else []) if p.exists()][:10]
            if captures:
                self.client.send_documents(self.chat_id, captures)
            if report.result and report.result.outcome == "questions":
                for i, question in enumerate(report.result.questions):
                    text, keyboard = messages.question_message(report.job_id, report.title, i, question)
                    sent = self.client.send_message(self.chat_id, text, keyboard)
                    if messages.typed(question):
                        self.state.typed_questions[str(sent["message_id"])] = [report.job_id, i]
                        self.state.save(self.state_path)
        self._submissions = pending
        if renotify:
            self.notify_pending()

    def wait_submissions(self, timeout: float | None = None) -> None:
        """Tests: wait for the submission threads."""
        for future, _, _ in self._submissions:
            future.exception(timeout)

    def _safe_send(self, text: str) -> None:
        try:
            self.client.send_message(self.chat_id, text)
        except TelegramError:
            logger.exception("Message Telegram non envoyé")

    def wait_batch(self, timeout: float | None = None) -> None:
        """Tests: wait for the batch thread."""
        if self._batch is not None:
            self._batch.exception(timeout)
