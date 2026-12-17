# KENT MOBILE — Telegram Support Bot

Telegram support system built with Python, aiogram 3, aiohttp webhooks and Neon PostgreSQL.

## Implemented

- Seven user-facing sections: technical support, complaint, question, idea, cooperation, my tickets and information.
- Ticket creation with saved game nickname, category guidance, subject, detailed description, preview and confirmation.
- Unique ticket IDs and PostgreSQL persistence.
- Private STAFF channel cards with take/assign, reply and status actions.
- Roles: owner, admin and specialist. Specialists can work only on assigned tickets.
- Conversation history, file history and reopenable attachments.
- Attachments: photos, videos (up to 50 MB) and documents (up to 10 MB); up to three files per new ticket.
- Telegram photo/video/document albums are collected and forwarded together where supported.
- HTTP(S) links in descriptions and messages are rendered as clickable links.
- Statuses: new, in progress, waiting, resolved, rejected and closed; status changes are visible in the user's ticket history.
- Notifications for new tickets, replies, status changes and staff assignment.
- Ratings from 1 to 5 with optional comments.
- Owner panel, staff management, audit log, staff statistics and admin /stats.
- Anti-spam controls: maximum three active tickets, two-minute ticket creation cooldown, duplicate-ticket check over 24 hours, 10 user replies per minute, permanent blacklist and temporary blocks up to seven days.

## Staff commands

- /admin — owner panel.
- /stats — statistics for admins and owners.
- /staff_add ID specialist or /staff_add ID admin — add staff.
- /staff_remove ID — remove staff (only when no active tickets are assigned).
- /reassign TICKET_ID STAFF_ID — reassign a ticket.
- /block ID reason — permanent blacklist.
- /tempblock ID MINUTES reason — temporary block, 1–10080 minutes.
- /tempblocks — list active temporary blocks.
- /unblock ID — remove a permanent or temporary restriction.

## Environment

Copy .env.example to .env for local development. Keep real secrets in local environment variables or Render Environment; never commit .env, bot tokens, database URLs or webhook secrets.

- BOT_TOKEN — Telegram bot token.
- DATABASE_URL — Neon PostgreSQL connection string.
- STAFF_CHANNEL_ID — numeric ID of the private STAFF channel.
- OWNER_IDS — comma-separated Telegram IDs of owners.
- DB_SSL — set to 1 when PostgreSQL requires SSL.
- WEBHOOK_SECRET — random secret of at least 16 characters for the Telegram webhook.
- RENDER_EXTERNAL_URL and PORT — supplied by Render.

## Run locally

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
export WEBHOOK_SECRET="replace-with-a-long-random-secret"
export RENDER_EXTERNAL_URL="https://your-public-host.example"
python bot.py
```

The local webhook also needs a public HTTPS endpoint reachable by Telegram. For Render, use build command pip install -r requirements.txt and start command python bot.py.

## Tests

See [ACCEPTANCE_TESTS.md](ACCEPTANCE_TESTS.md) for the manual Telegram acceptance checklist.


Run syntax checks and unit tests:

```bash
python -m compileall -q .
python -m unittest discover -s tests -v
```

GitHub Actions runs these checks on pushes and pull requests.

## Operations still requiring setup

- `scripts/backup_to_staff.py` creates a PostgreSQL custom-format dump and sends it to the existing private STAFF channel. It requires a separate scheduled Render Cron Job with `pg_dump` installed and the `DATABASE_URL`, `BOT_TOKEN`, and `STAFF_CHANNEL_ID` environment variables. The job is not scheduled until its Render service is created and configured; restore testing is still required.
- Render's free service tier does not guarantee continuous 24/7 availability. Choose a paid always-on plan if that uptime requirement is mandatory.
- Final acceptance testing still requires separate real Telegram user and staff accounts, including photo/video album tests in both directions.