"""Web Push delivery with VAPID.

VAPID_PRIVATE_KEY is the raw P-256 private scalar, base64url (as scripts/gen-secrets writes it). The public
key served to browsers is derived from it, so there is only one secret to manage.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Any

from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from ..security.crypto import b64url, b64url_decode

log = logging.getLogger("teraops.push")


@dataclass
class Delivery:
    ok: bool
    status: int = 0
    gone: bool = False  # the browser dropped the subscription; delete it


class PushSender:
    def __init__(self, private_key: str, subject: str):
        self.subject = subject
        self.public_key = ""
        self._vapid = None
        if not private_key:
            return
        try:
            from py_vapid import Vapid02

            raw = b64url_decode(private_key)
            if len(raw) != 32:
                raise ValueError("expected a 32-byte P-256 scalar")
            self._vapid = Vapid02.from_raw(private_key.strip().encode())
            point = self._vapid.public_key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
            self.public_key = b64url(point)
        except Exception as exc:  # noqa: BLE001 - a bad key disables push, it must not stop the API
            log.error("VAPID_PRIVATE_KEY is invalid, push disabled: %s", type(exc).__name__)
            self._vapid = None

    @property
    def enabled(self) -> bool:
        return self._vapid is not None

    def _send_sync(self, subscription: dict[str, Any], payload: dict[str, Any]) -> Delivery:
        from pywebpush import WebPushException, webpush

        try:
            resp = webpush(
                subscription_info=subscription,
                data=json.dumps(payload),
                vapid_private_key=self._vapid,
                vapid_claims={"sub": self.subject},
                ttl=3600,
                timeout=10,
            )
            return Delivery(ok=True, status=getattr(resp, "status_code", 201))
        except WebPushException as exc:
            status = exc.response.status_code if exc.response is not None else 0
            return Delivery(ok=False, status=status, gone=status in (404, 410))
        except Exception:  # noqa: BLE001 - network problems are reported, not raised
            return Delivery(ok=False)

    async def send(self, subscription: dict[str, Any], payload: dict[str, Any]) -> Delivery:
        if not self.enabled:
            return Delivery(ok=False)
        return await asyncio.to_thread(self._send_sync, subscription, payload)


class MemoryPushSender(PushSender):
    """Test double: records payloads; endpoints listed in `gone` answer 410."""

    def __init__(self) -> None:
        super().__init__("", "mailto:test@example.invalid")
        self.public_key = "test-public-key"
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.gone: set[str] = set()

    @property
    def enabled(self) -> bool:
        return True

    async def send(self, subscription: dict[str, Any], payload: dict[str, Any]) -> Delivery:
        endpoint = subscription["endpoint"]
        if endpoint in self.gone:
            return Delivery(ok=False, status=410, gone=True)
        self.sent.append((endpoint, payload))
        return Delivery(ok=True, status=201)
