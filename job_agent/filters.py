import re
from datetime import UTC, datetime

_ANYWHERE = ("worldwide", "anywhere", "global")


def parse_when(value) -> datetime | None:
    """ISO text or epoch seconds -> aware datetime (naive text is taken as UTC)."""
    if value in (None, ""):
        return None
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value, UTC)
        when = datetime.fromisoformat(str(value))
    except (ValueError, OverflowError, OSError):
        return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def within_window(when: datetime | None, seconds: int | None, now: datetime | None = None) -> bool:
    """Unknown dates pass: better to keep a posting than to lose it over a missing field."""
    if seconds is None or when is None:
        return True
    return (now or datetime.now(UTC)).timestamp() - when.timestamp() <= seconds


def location_matches(wanted: str | None, offered: str | None) -> bool:
    """Remote boards list regions, not cities. A posting open to the whole world fits any place."""
    if not wanted:
        return True
    offer = (offered or "").lower().strip()
    if not offer or any(word in offer for word in _ANYWHERE):
        return True
    return wanted.lower().strip() in offer


def keyword_tokens(keywords: str) -> list[str]:
    return re.findall(r"[a-z0-9+#.]+", keywords.lower())
