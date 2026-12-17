"""Create, encrypt and deliver a PostgreSQL backup to the private STAFF channel.

Required environment: DATABASE_URL, BOT_TOKEN, STAFF_CHANNEL_ID,
BACKUP_ENCRYPTION_KEY (URL-safe base64 encoding of 32 random bytes).
The runtime image must provide pg_dump (PostgreSQL client tools).
"""
import asyncio
import base64
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import FSInputFile
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


def load_encryption_key() -> bytes:
    raw = os.getenv("BACKUP_ENCRYPTION_KEY", "").strip()
    if not raw:
        raise RuntimeError("BACKUP_ENCRYPTION_KEY is not configured")
    try:
        key = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
    except Exception as exc:
        raise RuntimeError("BACKUP_ENCRYPTION_KEY is invalid") from exc
    if len(key) != 32:
        raise RuntimeError("BACKUP_ENCRYPTION_KEY must decode to exactly 32 bytes")
    return key


async def main() -> None:
    database_url = os.getenv("DATABASE_URL", "").strip()
    bot_token = os.getenv("BOT_TOKEN", "").strip()
    channel_raw = os.getenv("STAFF_CHANNEL_ID", "").strip()
    key = load_encryption_key()
    if not database_url or not bot_token or not channel_raw:
        raise RuntimeError("DATABASE_URL, BOT_TOKEN and STAFF_CHANNEL_ID must be configured")
    try:
        channel_id = int(channel_raw)
    except ValueError as exc:
        raise RuntimeError("STAFF_CHANNEL_ID must be a numeric Telegram chat ID") from exc

    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H-%M-UTC")
    filename = f"kent-mobile-postgres-{timestamp}.dump.enc"

    with tempfile.TemporaryDirectory(prefix="kent-backup-") as temp_dir:
        dump_path = Path(temp_dir) / "database.dump"
        encrypted_path = Path(temp_dir) / filename
        env = os.environ.copy()
        env.setdefault("PGSSLMODE", "require")
        process = await asyncio.create_subprocess_exec(
            "pg_dump", "--format=custom", "--no-owner", "--no-acl",
            "--dbname", database_url, "--file", str(dump_path),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        try:
            _, _stderr = await asyncio.wait_for(process.communicate(), timeout=900)
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()
            raise RuntimeError("pg_dump exceeded the 15-minute time limit")
        if process.returncode != 0:
            raise RuntimeError(f"pg_dump failed with exit code {process.returncode}; inspect Render logs")
        if not dump_path.is_file() or dump_path.stat().st_size == 0:
            raise RuntimeError("pg_dump produced an empty backup file")

        # Authenticated AES-256-GCM encryption. The file contains a version marker,
        # a fresh 12-byte nonce and the authenticated ciphertext.
        nonce = os.urandom(12)
        plaintext = dump_path.read_bytes()
        encrypted = b"KENTBK01" + nonce + AESGCM(key).encrypt(nonce, plaintext, b"KENT-MOBILE-BACKUP")
        encrypted_path.write_bytes(encrypted)
        size_mb = encrypted_path.stat().st_size / (1024 * 1024)
        if size_mb > 49:
            raise RuntimeError(f"Encrypted backup is {size_mb:.1f} MB; exceeds the safe Telegram upload limit")

        bot = Bot(token=bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
        try:
            await bot.send_document(
                chat_id=channel_id,
                document=FSInputFile(encrypted_path, filename=filename),
                caption=(
                    "🗄 <b>ЗАШИФРОВАННАЯ КОПИЯ · KENT MOBILE</b>\n"
                    f"Создано: <code>{timestamp}</code>\n"
                    f"Размер: <b>{size_mb:.2f} MB</b>\n"
                    "Шифрование: <b>AES-256-GCM</b>"
                ),
            )
        finally:
            await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
