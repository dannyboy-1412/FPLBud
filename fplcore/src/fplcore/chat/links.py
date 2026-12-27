"""Links a user pastes into the chat.

The model never sees a web address. It gets "[link 1: bbc.co.uk]" and asks for link 1, so the only pages
that can be opened are ones the user chose, and nothing the model reads can make it send data out in a URL.
"""

from __future__ import annotations

import ipaddress
import re
from typing import Any
from urllib.parse import urlsplit

from fplcore.chat.guard import sanitise_text

_LINK = re.compile(r"(?:https?://|www\.)[^\s<>\"]+", re.IGNORECASE)
_TRAILING = ".,;:!?'\"”’*_"
_MAX_URL = 600
_PRIVATE_SUFFIXES = (".local", ".localhost", ".internal", ".lan", ".home", ".test", ".example", ".invalid")
UNREADABLE = "[link that cannot be opened]"


def _trim(raw: str) -> str:
    """The address without the punctuation of the sentence around it."""
    url = raw.rstrip(_TRAILING)
    while url.endswith((")", "]")):
        opening = "(" if url.endswith(")") else "["
        if url.count(opening) >= url.count(url[-1]):
            break
        url = url[:-1].rstrip(_TRAILING)
    return url


def safe_url(raw: str) -> str | None:
    """A public web page address, or None."""
    url = raw if raw.lower().startswith("http") else f"https://{raw}"
    if len(url) > _MAX_URL:
        return None
    try:
        parts = urlsplit(url)
        host, port = (parts.hostname or "").rstrip("."), parts.port
    except ValueError:
        return None
    if parts.scheme.lower() not in {"http", "https"} or parts.username is not None or port not in {None, 80, 443}:
        return None
    if "." not in host or host.endswith(_PRIVATE_SUFFIXES):
        return None
    # The last label of a real site is never a number, which also rules out short forms such as 127.1.
    if host.rsplit(".", 1)[-1].isdigit():
        return None
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return url
    return None


def host_of(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def sanitise_question(text: str, *, limit: int) -> tuple[str, bool]:
    """Clean a question like any untrusted text, but keep the addresses of the links in it."""
    kept: list[str] = []

    def hold(match: re.Match[str]) -> str:
        url = _trim(match.group(0))
        kept.append(url)
        return f" \ue000{len(kept) - 1}\ue001{match.group(0)[len(url):]}"

    held = _LINK.sub(hold, text.replace("\ue000", "").replace("\ue001", ""))
    clean, suspected = sanitise_text(held, limit=limit)
    return re.sub(r"\ue000(\d+)\ue001", lambda match: kept[int(match.group(1))], clean), suspected


def number_links(text: str, links: list[str]) -> str:
    """The text as the model reads it. New links are added to `links`; link n is links[n - 1]."""

    def label(match: re.Match[str]) -> str:
        raw = _trim(match.group(0))
        rest = match.group(0)[len(raw):]
        url = safe_url(raw)
        if url is None:
            return UNREADABLE + rest
        if url not in links:
            links.append(url)
        return f"[link {links.index(url) + 1}: {host_of(url).removeprefix('www.')}]{rest}"

    return _LINK.sub(label, text)


def number_history(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    """A thread's rows with links numbered in the order the user sent them."""
    links: list[str] = []
    numbered = [
        {**row, "content": number_links(str(row.get("content") or ""), links)} if row["role"] == "user" else row
        for row in rows
    ]
    return numbered, links


def without_links(text: str) -> str:
    return " ".join(_LINK.sub(" ", text).split())
