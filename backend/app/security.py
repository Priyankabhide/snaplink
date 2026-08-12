"""Password hashing.

argon2id via argon2-cffi: memory-hard, and the current OWASP recommendation for
password storage. Deliberately not a bare SHA-256 — that is fast to compute,
which is exactly the wrong property for a password hash on commodity GPUs.
"""

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

_hasher = PasswordHasher()

# Verified against when the email is unknown, so an unknown email and a wrong
# password take the same time. Without this, response latency alone would tell
# an attacker which email addresses are registered.
_DUMMY_HASH = _hasher.hash("timing-equalisation-placeholder")


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    """Constant-ish time check. Returns False rather than raising, for any input."""
    try:
        return _hasher.verify(password_hash or _DUMMY_HASH, password)
    except (VerificationError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    """True if the hash used weaker parameters than the current settings.

    Lets stored hashes be upgraded transparently on next successful login if the
    cost parameters are ever raised.
    """
    try:
        return _hasher.check_needs_rehash(password_hash)
    except (VerificationError, InvalidHashError):
        return False
