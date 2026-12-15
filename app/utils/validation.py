"""Small, dependency-free validation helpers shared across modules."""

from __future__ import annotations

import re
from email.utils import parseaddr

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def is_valid_email_address(value: str) -> bool:
    """Return True for a single plain RFC-style email address without a display name."""
    candidate = (value or "").strip()
    if not candidate or any(ch in candidate for ch in "\r\n"):
        return False
    name, address = parseaddr(candidate)
    if name or address != candidate:
        return False
    return bool(_EMAIL_RE.match(address))
