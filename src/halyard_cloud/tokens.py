"""A sender's token: how one is made, and how one is read.

A token is written ``identity.secret`` and is cut at its first dot. The
identity says which sender it is and may be shown. The secret is handed over
once, when it is made; Cloud keeps its SHA-256 digest and nothing else.

A secret is 32 random bytes that Cloud made, so a plain digest is enough and
a wrong token costs almost nothing to refuse.
"""

import hashlib
import re
import secrets

KINDS = ("beacon", "fleet")

# Letters, digits, "-" and "_", 64 at most.
_IDENTITY = re.compile(rb"[A-Za-z0-9_-]{1,64}")

# A secret has no spaces and is 512 at most. Counted in bytes here, which is
# the stricter reading: every secret Cloud makes is plain ASCII.
_SECRET_MOST = 512


def make(kind: str) -> tuple[str, str]:
    """Make a new sender's identity and secret."""
    return f"{kind}-{secrets.token_hex(5)}", make_secret()


def make_secret() -> str:
    """Make a secret, for a new sender or in place of the one a sender has."""
    return secrets.token_urlsafe(32)


def digest(secret: bytes) -> bytes:
    """The digest Cloud keeps in place of a secret."""
    return hashlib.sha256(secret).digest()


def read(authorization: bytes | None) -> tuple[str, bytes] | None:
    """Read the token in an Authorization header: its identity and secret.

    The answer is None where the header holds no token, and says nothing of
    why: in a header that is not a token, any part may be the secret.
    """
    if authorization is None:
        return None
    scheme, _, token = authorization.partition(b" ")
    if scheme.lower() != b"bearer":
        return None
    identity, dot, secret = token.partition(b".")
    if not dot or not _IDENTITY.fullmatch(identity):
        return None
    if not secret or len(secret) > _SECRET_MOST:
        return None
    # Nothing that is a space, or that could end or break a header.
    if any(byte <= 0x20 or byte == 0x7F for byte in secret):
        return None
    return identity.decode("ascii"), secret
