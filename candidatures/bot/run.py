"""The Telegram bot, in long polling on the candidate's PC (session 29):
nothing is exposed on the Internet, no secret on Render, and the dossiers
(applications/<job_id>/) never leave the PC except as the PDFs sent to the
owner's own chat.

    .venv/Scripts/python.exe -m bot.run          (console)
    .venv/Scripts/pythonw.exe -m bot.run         (no window: the Windows task)

Clicks made while the PC is off wait at Telegram (kept 24 h) and are handled
at the next start. Logs: applications/bot.log (never the token, see
bot/telegram.py).
"""

from __future__ import annotations

import logging
import os
import sys
import time
from datetime import date, datetime
from logging.handlers import RotatingFileHandler
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

from apply.prepare import APPLICATIONS_DIR, MIN_SCORE, pending, run_batch
from apply.submit.run import submit_application, submit_mode, trial_only
from bot.core import Bot
from bot.telegram import TelegramClient, TelegramError
from storage.db import connect

logger = logging.getLogger("bot")

BATCH_LIMIT = 5          # dossiers per day (one claude -p call each, ~1 min)
PARIS = ZoneInfo("Europe/Paris")


def daily_batch() -> dict[str, list[int]]:
    return run_batch(pending(MIN_SCORE), model="sonnet", effort="medium", min_score=MIN_SCORE, force=False,
                     today=date.today(), limit=BATCH_LIMIT)


def setup_logging() -> None:
    APPLICATIONS_DIR.mkdir(exist_ok=True)
    handlers: list[logging.Handler] = [RotatingFileHandler(APPLICATIONS_DIR / "bot.log", maxBytes=2_000_000,
                                                           backupCount=3, encoding="utf-8")]
    if sys.stderr is not None:  # pythonw has no console
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=handlers)


def single_instance() -> object:
    """Two bots would fight over getUpdates (Telegram answers 409 to the
    second) and could run two batches: the second start exits. The lock is
    released by Windows when the process ends, even killed."""
    import msvcrt

    handle = open(APPLICATIONS_DIR / ".bot.lock", "a+")
    try:
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        logger.warning("Un bot tourne déjà sur ce PC : arrêt de cette instance")
        raise SystemExit(0)
    return handle


def main() -> None:
    load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), ".env"))
    setup_logging()
    lock = single_instance()  # noqa: F841  (kept open for the life of the process)
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not chat_id.lstrip("-").isdigit():
        raise SystemExit("TELEGRAM_CHAT_ID manquant ou invalide dans .env (voir python -m bot.setup)")
    client = TelegramClient(os.environ.get("TELEGRAM_BOT_TOKEN", "").strip())
    bot = Bot(client, int(chat_id), connect, APPLICATIONS_DIR, APPLICATIONS_DIR / ".bot_state.json",
              daily_batch, lambda: datetime.now(PARIS), submit=submit_application, submit_mode=submit_mode)
    logger.info("Bot démarré (lot à %dh, %d dossiers max, récap à %dh ; soumetteurs en essai seul : %s)", 10,
                BATCH_LIMIT, 19, ", ".join(sorted(trial_only())) or "aucun")
    bot.notify_pending()

    while True:
        try:
            updates = client.get_updates(bot.state.offset, timeout=30)
        except TelegramError as exc:
            logger.warning("%s ; nouvel essai dans 15 s", exc)
            time.sleep(15)
            updates = []
        for update in updates:
            # Acknowledged before handling: an update that crashes the
            # handler is not replayed forever.
            bot.state.offset = update["update_id"] + 1
            bot.state.save(bot.state_path)
            try:
                bot.handle(update)
            except Exception:
                logger.exception("Mise à jour %d non traitée", update["update_id"])
                bot._safe_send("⚠️ Action non traitée (erreur, voir applications/bot.log). Réessaie.")
        try:
            bot.tick()
        except Exception:
            logger.exception("Planification : erreur")
            time.sleep(15)


if __name__ == "__main__":
    main()
