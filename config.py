import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    bot_token: str
    database_url: str
    staff_channel_id: int | None
    owner_ids: frozenset[int]
    db_ssl: bool


def _parse_ids(raw: str) -> frozenset[int]:
    values: set[int] = set()
    for item in raw.split(","):
        item = item.strip()
        if item:
            try:
                values.add(int(item))
            except ValueError as exc:
                raise ValueError("OWNER_IDS must contain comma-separated numeric Telegram IDs") from exc
    return frozenset(values)


def load_settings() -> Settings:
    token = os.getenv("BOT_TOKEN", "").strip()
    database_url = os.getenv("DATABASE_URL", "").strip()
    if not token:
        raise RuntimeError("BOT_TOKEN is not configured")
    if not database_url:
        raise RuntimeError("DATABASE_URL is not configured")

    raw_channel_id = os.getenv("STAFF_CHANNEL_ID", "").strip()
    try:
        channel_id = int(raw_channel_id) if raw_channel_id else None
    except ValueError as exc:
        raise RuntimeError("STAFF_CHANNEL_ID must be a numeric Telegram channel ID") from exc

    return Settings(
        bot_token=token,
        database_url=database_url,
        staff_channel_id=channel_id,
        owner_ids=_parse_ids(os.getenv("OWNER_IDS", "")),
        db_ssl=os.getenv("DB_SSL", "1").strip().lower() not in {"0", "false", "no"},
    )
