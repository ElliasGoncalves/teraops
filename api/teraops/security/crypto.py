"""Token hashing, secret encryption, passwords and TOTP."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import time

import pyotp
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

# argon2id with the library defaults (RFC 9106 low-memory profile).
_hasher = PasswordHasher()


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def new_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def token_hash(secret_key: str, token: str, purpose: str) -> str:
    """Keyed hash used to store tokens and codes: a database leak alone does not reveal them."""
    return hmac.new(secret_key.encode(), f"{purpose}:{token}".encode(), hashlib.sha256).hexdigest()


def constant_eq(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


def _derive(secret_key: str, info: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info).derive(secret_key.encode())


def encrypt(secret_key: str, plaintext: str, purpose: str) -> str:
    key = _derive(secret_key, f"teraops:{purpose}".encode())
    nonce = os.urandom(12)
    return b64url(nonce + AESGCM(key).encrypt(nonce, plaintext.encode(), None))


def decrypt(secret_key: str, ciphertext: str, purpose: str) -> str:
    raw = b64url_decode(ciphertext)
    key = _derive(secret_key, f"teraops:{purpose}".encode())
    return AESGCM(key).decrypt(raw[:12], raw[12:], None).decode()


# --- Passwords ---


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(16))


def burn_password_check(password: str) -> None:
    """Spend the same time as a real check when the user does not exist."""
    verify_password(_DUMMY_HASH, password)


def password_problems(password: str) -> list[str]:
    problems = []
    if len(password) < 12:
        problems.append("at least 12 characters")
    if len(password) > 256:
        problems.append("at most 256 characters")
    return problems


# --- TOTP (RFC 6238, 30 s, 6 digits, SHA-1 for authenticator app compatibility) ---

TOTP_STEP = 30


def _clock() -> float:
    """Current time for TOTP checks (patched in tests)."""
    return time.time()


def new_totp_secret() -> str:
    return pyotp.random_base32()


def totp_uri(secret: str, username: str) -> str:
    return pyotp.TOTP(secret).provisioning_uri(name=username, issuer_name="TeraOps")


def totp_match(secret: str, code: str, last_counter: int, at: float | None = None) -> int | None:
    """Return the matched time counter, or None.

    Accepts the previous, current and next 30 s step, and only counters newer than the last
    accepted one, so a code cannot be used twice.
    """
    code = (code or "").strip().replace(" ", "")
    if not (code.isdigit() and len(code) == 6):
        return None
    now = _clock() if at is None else at
    current = int(now // TOTP_STEP)
    totp = pyotp.TOTP(secret)
    for counter in (current - 1, current, current + 1):
        if counter <= last_counter:
            continue
        if hmac.compare_digest(totp.generate_otp(counter), code):
            return counter
    return None


# --- Recovery codes ---


def new_recovery_codes(count: int = 10) -> list[str]:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    codes = []
    for _ in range(count):
        raw = "".join(secrets.choice(alphabet) for _ in range(10))
        codes.append(f"{raw[:5]}-{raw[5:]}")
    return codes


def normalize_recovery_code(code: str) -> str:
    raw = (code or "").strip().upper().replace("-", "").replace(" ", "")
    return f"{raw[:5]}-{raw[5:]}" if len(raw) == 10 else raw
