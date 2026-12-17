"""Ed25519 signing of commands sent to agents.

The signed bytes are exactly the bytes the agent receives (base64url-encoded JSON payload), so no JSON
canonicalisation is needed on either side.
"""

from __future__ import annotations

import json
import secrets
import time
from dataclasses import dataclass
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from ..security.crypto import b64url, b64url_decode

PROTOCOL_VERSION = 1


@dataclass
class SignedCommand:
    payload: str  # base64url of the JSON bytes
    signature: str  # base64url Ed25519 signature over the JSON bytes
    body: dict[str, Any]

    def message(self) -> dict[str, Any]:
        return {"type": "command", "payload": self.payload, "signature": self.signature}


class CommandSigner:
    def __init__(self, seed_b64url: str) -> None:
        seed = b64url_decode(seed_b64url)
        if len(seed) != 32:
            raise ValueError("COMMAND_SIGNING_KEY must decode to 32 bytes")
        self._key = Ed25519PrivateKey.from_private_bytes(seed)
        self.public_key = b64url(self._key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw))

    def sign(
        self,
        *,
        command_id: str,
        device_id: str,
        action: str,
        params: dict[str, Any],
        ttl_seconds: int,
        nonce: str | None = None,
        now: float | None = None,
    ) -> SignedCommand:
        issued = int(now if now is not None else time.time())
        body = {
            "v": PROTOCOL_VERSION,
            "id": command_id,
            "device_id": device_id,
            "action": action,
            "params": params,
            "nonce": nonce or secrets.token_hex(16),
            "issued_at": issued,
            "expires_at": issued + ttl_seconds,
        }
        raw = json.dumps(body, separators=(",", ":"), sort_keys=True).encode()
        return SignedCommand(payload=b64url(raw), signature=b64url(self._key.sign(raw)), body=body)


def verify(public_key_b64url: str, payload_b64url: str, signature_b64url: str) -> dict[str, Any]:
    """Reference verification (the Go agent implements the same check)."""
    key = Ed25519PublicKey.from_public_bytes(b64url_decode(public_key_b64url))
    raw = b64url_decode(payload_b64url)
    key.verify(b64url_decode(signature_b64url), raw)
    return json.loads(raw)
