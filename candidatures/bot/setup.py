"""One-off help to connect the bot (session 29).

1. Create the bot with @BotFather, put its token in .env:
       TELEGRAM_BOT_TOKEN=...
2. Send /start to your bot from your Telegram account, then:
       .venv/Scripts/python.exe -m bot.setup
   It lists who wrote to the bot: put YOUR id in .env (TELEGRAM_CHAT_ID=...).
3. Check: .venv/Scripts/python.exe -m bot.setup --test
"""

from __future__ import annotations

import argparse
import os

from dotenv import load_dotenv

from bot.telegram import TelegramClient


def main() -> None:
    parser = argparse.ArgumentParser(description="Relier le bot Telegram à ton compte")
    parser.add_argument("--test", action="store_true", help="envoyer un message d'essai à TELEGRAM_CHAT_ID")
    args = parser.parse_args()
    load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), ".env"))
    client = TelegramClient(os.environ.get("TELEGRAM_BOT_TOKEN", "").strip())
    me = client.call("getMe")
    print(f"Bot : @{me['username']}")
    if args.test:
        chat_id = int(os.environ["TELEGRAM_CHAT_ID"])
        client.send_message(chat_id, "✅ job-agent est relié à ce chat. Seul ce chat sera écouté.")
        print("Message d'essai envoyé.")
        return
    chats = {}
    for update in client.call("getUpdates", timeout=0):
        msg = update.get("message") or {}
        chat = msg.get("chat") or {}
        if chat:
            chats[chat["id"]] = (chat.get("type"), chat.get("first_name") or chat.get("title"), chat.get("username"))
    if not chats:
        print("Personne n'a encore écrit au bot : envoie-lui /start depuis ton compte, puis relance.")
    for chat_id, (kind, name, username) in chats.items():
        print(f"TELEGRAM_CHAT_ID={chat_id}   ({kind}, {name}, @{username})")


if __name__ == "__main__":
    main()
