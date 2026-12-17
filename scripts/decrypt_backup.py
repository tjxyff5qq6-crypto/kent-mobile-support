"""Decrypt a KENT MOBILE .dump.enc backup.

Set BACKUP_ENCRYPTION_KEY in your local environment, then run:
python scripts/decrypt_backup.py encrypted.dump.enc database.dump
"""
import base64
import os
import sys
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


def main() -> None:
    if len(sys.argv) != 3:
        raise SystemExit("Usage: python scripts/decrypt_backup.py INPUT.dump.enc OUTPUT.dump")
    raw_key = os.getenv("BACKUP_ENCRYPTION_KEY", "").strip()
    if not raw_key:
        raise SystemExit("BACKUP_ENCRYPTION_KEY is not set")
    try:
        key = base64.urlsafe_b64decode(raw_key + "=" * (-len(raw_key) % 4))
    except Exception as exc:
        raise SystemExit("Invalid BACKUP_ENCRYPTION_KEY") from exc
    if len(key) != 32:
        raise SystemExit("BACKUP_ENCRYPTION_KEY must decode to exactly 32 bytes")

    source = Path(sys.argv[1])
    target = Path(sys.argv[2])
    blob = source.read_bytes()
    if len(blob) < 36 or blob[:8] != b"KENTBK01":
        raise SystemExit("Unknown or damaged backup format")
    nonce, ciphertext = blob[8:20], blob[20:]
    try:
        plaintext = AESGCM(key).decrypt(nonce, ciphertext, b"KENT-MOBILE-BACKUP")
    except Exception as exc:
        raise SystemExit("Decryption failed: wrong key or damaged file") from exc
    target.write_bytes(plaintext)
    print(f"Decrypted backup saved to: {target}")


if __name__ == "__main__":
    main()
