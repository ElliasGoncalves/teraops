"""Opaque keyset cursors: base64url of "<iso timestamp>|<id>"."""

from __future__ import annotations

from datetime import UTC, datetime

from .security.crypto import b64url, b64url_decode


def encode_cursor(ts: datetime, last_id: str) -> str:
    return b64url(f"{ts.astimezone(UTC).isoformat()}|{last_id}".encode())


def decode_cursor(cursor: str) -> tuple[datetime, str]:
    try:
        raw = b64url_decode(cursor).decode()
        ts_text, last_id = raw.split("|", 1)
        return datetime.fromisoformat(ts_text), last_id
    except Exception as exc:
        raise ValueError("invalid cursor") from exc
