"""Passwords and authenticator codes, standard library only.

scrypt for passwords, RFC 6238 TOTP with replay protection.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time

# scrypt parameters: ~50 ms and ~32 MB per attempt, imperceptible on a login, expensive in bulk.
_N, _R, _P, _LEN = 2 ** 15, 8, 1, 32
_MAXMEM = 96 * 1024 * 1024

TOTP_STEP, TOTP_DIGITS, TOTP_DRIFT = 30, 6, 1


def hash_password(password: str) -> str:
    """`scrypt$n$r$p$salt$hash`, with a fresh salt."""
    if not password:
        raise ValueError("password must not be empty")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=_LEN, maxmem=_MAXMEM)
    return f"scrypt${_N}${_R}${_P}${base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}"


def verify_password(password: str, stored: str) -> bool:
    """Constant-time check of a password against a stored hash."""
    try:
        scheme, n, r, p, salt_b64, hash_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        expected = base64.b64decode(hash_b64)
        actual = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt_b64), n=int(n), r=int(r),
                                p=int(p), dklen=len(expected), maxmem=_MAXMEM)
    except (ValueError, TypeError, MemoryError):
        return False
    return hmac.compare_digest(actual, expected)


def new_totp_secret(length: int = 20) -> str:
    return base64.b32encode(secrets.token_bytes(length)).decode().rstrip("=")


def totp_at(secret: str, counter: int) -> str:
    key = base64.b32decode(secret.upper() + "=" * (-len(secret) % 8), casefold=True)
    mac = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    o = mac[-1] & 0x0F
    return str((struct.unpack(">I", mac[o:o + 4])[0] & 0x7FFFFFFF) % 10 ** TOTP_DIGITS).zfill(TOTP_DIGITS)


def verify_totp(code: str, secret: str, now: float | None = None, last_counter: int | None = None) -> int | None:
    """The counter the code matched (to refuse a replay of it), or None."""
    code = (code or "").strip().replace(" ", "")
    if not code.isdigit() or len(code) != TOTP_DIGITS:
        return None
    counter = int((now if now is not None else time.time()) // TOTP_STEP)
    for d in range(-TOTP_DRIFT, TOTP_DRIFT + 1):
        c = counter + d
        if last_counter is not None and c <= last_counter:
            continue
        if hmac.compare_digest(totp_at(secret, c), code):
            return c
    return None


def provisioning_uri(secret: str, account: str, issuer: str = "home-energy") -> str:
    from urllib.parse import quote
    return (f"otpauth://totp/{quote(issuer + ':' + account, safe='')}?secret={secret}&issuer={quote(issuer)}"
            f"&algorithm=SHA1&digits={TOTP_DIGITS}&period={TOTP_STEP}")
