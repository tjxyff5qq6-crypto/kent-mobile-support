# KENT MOBILE — Telegram Support Bot

Telegram support system built with Python, aiogram 3 and Neon PostgreSQL.

## Current milestone

- Basic bot startup and polling.
- PostgreSQL connection and initial schema creation.
- Automatic user registration on `/start`.
- Main menu, profile preview and information section.
- Five approved ticket categories.

Ticket submission, staff-channel workflows, permissions, notifications, ratings and analytics are implemented in subsequent milestones.

## Environment variables

Copy `.env.example` to `.env` for local development and fill in the values locally. Never commit `.env` or share bot tokens and database connection strings in chat.

- `BOT_TOKEN` — Telegram bot token.
- `DATABASE_URL` — Neon PostgreSQL connection string.
- `STAFF_CHANNEL_ID` — numeric ID of the private staff channel (used in a later milestone).
- `OWNER_IDS` — comma-separated Telegram IDs of owners.
- `DB_SSL` — set to `1` for Neon SSL.

## Run locally

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python bot.py
```

For Render, use build command `pip install -r requirements.txt` and start command `python bot.py`.
