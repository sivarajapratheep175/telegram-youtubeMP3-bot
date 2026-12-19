"""Find supported media links in a user's message."""

import re
from urllib.parse import urlsplit


SUPPORTED_HOSTS = (
    "youtube.com",
    "youtu.be",
    "instagram.com",
    "tiktok.com",
    "x.com",
    "twitter.com",
    "threads.net",
    "bsky.app",
    "facebook.com",
    "fb.watch",
    "linkedin.com",
    "spotify.com",
    "spotify.link",
)

_HOST_PATTERN = "|".join(
    re.escape(host) for host in sorted(SUPPORTED_HOSTS, key=len, reverse=True)
)
_LINK_PATTERN = re.compile(
    rf"(?<![\w.-])(?:(?:https?://)[^\s<>]+|"
    rf"(?:www\.)?(?:{_HOST_PATTERN})(?![\w.-])(?:/[^\s<>]*)?)",
    re.IGNORECASE,
)
_TRAILING_PUNCTUATION = ".,!?;:)]}}\"'"


def _is_supported_host(hostname):
    return any(
        hostname == host or hostname.endswith(f".{host}")
        for host in SUPPORTED_HOSTS
    )


def extract_supported_url(text):
    """Return the first supported HTTP(S) URL found in text, if any."""
    for match in _LINK_PATTERN.finditer(text):
        if text[:match.start()].endswith("://"):
            continue

        candidate = match.group(0).rstrip(_TRAILING_PUNCTUATION)
        if not candidate.lower().startswith(("http://", "https://")):
            candidate = f"https://{candidate}"

        try:
            parsed = urlsplit(candidate)
        except ValueError:
            continue

        hostname = (parsed.hostname or "").lower().rstrip(".")
        if (
            parsed.scheme.lower() in {"http", "https"}
            and not parsed.username
            and not parsed.password
            and _is_supported_host(hostname)
        ):
            return candidate

    return None
