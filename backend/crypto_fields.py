"""AES-256-GCM encryption for sensitive text fields. NEVER used for passwords (those are only hashed).

Token format:  "v1:" + base64(12-byte nonce + ciphertext + tag).  The prefix allows key rotation later.
The key is FIELD_ENC_KEY (32 random bytes, base64). Losing it means losing the encrypted data."""
import base64
import binascii
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

PREFIX = "v1:"


def load_key() -> bytes:
    raw = os.environ.get("FIELD_ENC_KEY", "").strip()
    if not raw:
        raise RuntimeError("FIELD_ENC_KEY is not set. See README: Encryption key.")
    try:
        key = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError):
        raise RuntimeError("FIELD_ENC_KEY is not valid base64.") from None
    if len(key) != 32:
        raise RuntimeError("FIELD_ENC_KEY must decode to exactly 32 bytes.")
    return key


_aes = AESGCM(load_key())        # checked at import time: the server refuses to start without a good key


def encrypt(text):
    if text is None or text == "":
        return text
    nonce = os.urandom(12)
    return PREFIX + base64.b64encode(nonce + _aes.encrypt(nonce, str(text).encode(), None)).decode()


def decrypt(token):
    """Plain (not yet migrated) values are returned unchanged. A wrong key or edited token raises."""
    if not isinstance(token, str) or not token.startswith(PREFIX):
        return token
    blob = base64.b64decode(token[len(PREFIX):], validate=True)
    return _aes.decrypt(blob[:12], blob[12:], None).decode()
