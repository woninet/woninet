"""Password rules and Argon2id hashing (NIST SP 800-63B-4)."""

import secrets
import unicodedata

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

MIN_PASSWORD_LENGTH = 15
MAX_PASSWORD_LENGTH = 128

# Long enough to pass the length rule, but among the first guesses. This is a
# short list of expected values, not a database of breached passwords.
BLOCKED_PASSWORDS = frozenset(
    {
        "123456789012345",
        "1234567890123456",
        "1qaz2wsx3edc4rfv",
        "adminadministrator",
        "administrator123",
        "correcthorsebatterystaple",
        "correct-horse-battery-staple",
        "iloveyouiloveyou",
        "passwordpassword",
        "password12345678",
        "qwertyuiopasdfgh",
        "qwertyuiop123456",
    }
)

# The library defaults exceed the OWASP minimum for Argon2id.
_hasher = PasswordHasher()
# Verified when the user name is unknown, so both cases take the same time.
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(32))


def normalize(password: str) -> str:
    """Give one byte form to text that different keyboards encode differently."""
    return unicodedata.normalize("NFC", password)


def password_problem(password: str, username: str) -> str | None:
    """Return why a new password is not acceptable, or `None` if it is."""
    password = normalize(password)
    if len(password) < MIN_PASSWORD_LENGTH:
        return f"Use at least {MIN_PASSWORD_LENGTH} characters."
    if len(password) > MAX_PASSWORD_LENGTH:
        return f"Use at most {MAX_PASSWORD_LENGTH} characters."

    lowered = password.casefold()
    expected = (username.casefold(), "woninet")
    repeated = any(
        lowered == (lowered[:size] * len(lowered))[: len(lowered)]
        for size in range(1, 5)
    )
    # The user or service name with only a few other letters around it.
    rest = lowered
    for word in expected:
        rest = rest.replace(word, "")
    mostly_name = rest != lowered and sum(map(str.isalpha, rest)) < 6
    if lowered in BLOCKED_PASSWORDS or repeated or mostly_name:
        return "This password is too easy to guess. Choose another one."
    return None


def hash_password(password: str) -> str:
    """Return the Argon2id hash of a password."""
    return _hasher.hash(normalize(password))


def verify_password(password_hash: str | None, password: str) -> bool:
    """Check a password. A missing hash costs the same time and fails."""
    try:
        _hasher.verify(password_hash or _DUMMY_HASH, normalize(password))
    except (VerificationError, InvalidHashError):
        return False
    return password_hash is not None


def needs_rehash(password_hash: str) -> bool:
    """Return whether a hash was made with older parameters."""
    return _hasher.check_needs_rehash(password_hash)
