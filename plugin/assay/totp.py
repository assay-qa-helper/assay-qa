"""Authenticator-app codes (TOTP, RFC 6238, HMAC-SHA1) from a stored base32 secret. The secret is never printed."""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import struct
import time

from assay.errors import Invalid

PERIOD = 30


def _key(secret_b32: str) -> bytes:
    text = "".join(secret_b32.split()).upper()
    text += "=" * (-len(text) % 8)
    try:
        key = base64.b32decode(text)
    except (binascii.Error, ValueError):
        key = b""
    if not key:
        raise Invalid("the authenticator secret is not valid base32 (check how it was copied)", code="bad_totp_secret")
    return key


def code(secret_b32: str, at: float | None = None, digits: int = 6, period: int = PERIOD) -> str:
    """The code an authenticator app shows at time `at` (default: now)."""
    counter = int((time.time() if at is None else at) // period)
    digest = hmac.new(_key(secret_b32), struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10 ** digits).zfill(digits)


def valid_for_seconds(at: float | None = None, period: int = PERIOD) -> int:
    return period - int(time.time() if at is None else at) % period
