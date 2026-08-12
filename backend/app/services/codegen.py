"""Short-code generation and custom-alias validation."""

import re
import secrets
import string

ALPHABET = string.digits + string.ascii_uppercase + string.ascii_lowercase  # base62
CODE_LENGTH = 7
MAX_CODE_ATTEMPTS = 6

# `GET /<code>` is registered at the application root, so an alias matching any
# of these would collide with a real route. Reserved rather than sanitised: a
# silently rewritten alias is worse than a rejected one.
RESERVED_CODES = frozenset(
    {
        "api",
        "admin",
        "assets",
        "docs",
        "health",
        "login",
        "logout",
        "register",
        "static",
        "favicon.ico",
        "robots.txt",
        "sitemap.xml",
    }
)

# Base62 plus - and _ so aliases stay URL-safe without percent-encoding.
ALIAS_PATTERN = re.compile(r"^[A-Za-z0-9_-]{3,32}$")


def generate_code(length: int = CODE_LENGTH) -> str:
    """A random base62 code.

    Random, not a sequential id encoded to base62: sequential codes let anyone
    walk the whole keyspace and read every link in the system. `secrets` rather
    than `random` for the same reason — `random` is seeded predictably and is not
    meant for anything that must be unguessable.

    62**7 is about 3.5e12, so collisions are rare enough to handle by retrying,
    and the unique index on links.code is the actual guarantee.
    """
    return "".join(secrets.choice(ALPHABET) for _ in range(length))


def is_valid_alias(alias: str) -> bool:
    return bool(ALIAS_PATTERN.match(alias))


def is_reserved(alias: str) -> bool:
    return alias.lower() in RESERVED_CODES
