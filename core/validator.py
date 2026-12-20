# -*- coding: utf-8 -*-
"""
core/validator.py — 7-stage URL safety pipeline + search sanitisation.

Stage 1: Pattern blacklist (regex)
Stage 2: Blacklisted domain exact-match
Stage 3: Blacklisted TLD match
Stage 4: Provider whitelist (YouTube, Spotify)
Stage 5: Audio file extension check
Stage 6: Async content-type sniffing (HEAD request)
Stage 7: Search query sanitisation (strip NSFW/harmful terms)
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Optional
from urllib.parse import urlparse

import aiohttp

logger = logging.getLogger(__name__)

# ── Stage 1: URL pattern blacklist ────────────────────────────────────────────

_PATTERN_BLACKLIST = [
    re.compile(r"\b(porn|xxx|hentai|sex|nude|nsfw|onlyfans|xvideos|pornhub)\b", re.I),
    re.compile(r"\b(gambling|casino|poker|slots|bet365|betway)\b", re.I),
    re.compile(r"\b(drug|cocaine|heroin|methamphetamine|fentanyl)\b", re.I),
    re.compile(r"\b(piracy|torrent|warez|nulled|cracked)\b", re.I),
    re.compile(r"\b(โป๊|หนังโป๊|เสียว|อีโรติก|ลามก)\b", re.I | re.UNICODE),
    re.compile(r"\b(การพนัน|บาคาร่า|สล็อต|เดิมพัน)\b", re.I | re.UNICODE),
]

# ── Stage 2: Domain blacklist ─────────────────────────────────────────────────

_DOMAIN_BLACKLIST = frozenset([
    "pornhub.com", "xvideos.com", "xnxx.com", "xhamster.com",
    "redtube.com", "onlyfans.com", "chaturbate.com",
    "bet365.com", "betway.com", "pokerstars.com",
])

# ── Stage 3: TLD blacklist ────────────────────────────────────────────────────

_TLD_BLACKLIST = frozenset([".xxx", ".adult", ".sex", ".porn"])

# ── Stage 4: Provider whitelist ───────────────────────────────────────────────

_PROVIDER_WHITELIST = frozenset([
    "youtube.com", "youtu.be", "music.youtube.com",
    "m.youtube.com", "open.spotify.com",
    "soundcloud.com", "bandcamp.com",
])

# ── Stage 5: Audio extensions whitelist ───────────────────────────────────────

_AUDIO_EXTENSIONS = frozenset([
    ".mp3", ".wav", ".flac", ".ogg", ".m4a", ".aac", ".wma",
    ".opus", ".webm", ".mp4",
])

# ── Search query word blacklist ───────────────────────────────────────────────

_SEARCH_BLACKLIST = [
    re.compile(r"\b(porn|xxx|sex|nude|hentai|nsfw)\b", re.I),
    re.compile(r"\b(โป๊|เสียว|ลามก)\b", re.I | re.UNICODE),
]


def validate_search_query(query: str) -> tuple[bool, str]:
    """
    Stage 7: Sanitise a search query.
    Returns (is_safe, reason_if_unsafe).
    """
    for pattern in _SEARCH_BLACKLIST:
        if pattern.search(query):
            return False, "Search query contains inappropriate content."
    return True, ""


async def _is_public_host(host: str) -> tuple[bool, str]:
    """Reject loopback, private, link-local, multicast, and reserved IPs (SSRF guard)."""
    import ipaddress
    import socket

    if not host:
        return False, "Missing hostname."
    low = host.lower().strip(".")
    if low in ("localhost", "localhost.localdomain") or low.endswith(".localhost") or low.endswith(".local"):
        return False, "Local/internal hostnames are not allowed."

    # 1. Direct IP literal check
    try:
        ip_obj = ipaddress.ip_address(low)
        if not ip_obj.is_global:
            return False, "Private or internal IP addresses are not allowed."
        return True, ""
    except ValueError:
        pass

    # 2. DNS resolution check (non-blocking)
    try:
        loop = asyncio.get_running_loop()
        infos = await asyncio.wait_for(
            loop.getaddrinfo(low, None, proto=socket.IPPROTO_TCP),
            timeout=2.5,
        )
        for _fam, _type, _proto, _cname, sockaddr in infos:
            ip_str = sockaddr[0]
            ip_obj = ipaddress.ip_address(ip_str)
            if not ip_obj.is_global:
                return False, "Hostname resolves to a private or internal IP address."
    except Exception:
        # Offline / unresolvable hostname: allow caller to fail normally on connect,
        # but never permit known internal names/IPs above.
        pass
    return True, ""


async def validate_url(
    url: str,
    session: Optional[aiohttp.ClientSession] = None,
) -> tuple[bool, str]:
    """
    Run a URL through all 7 stages (including scheme & SSRF guards).
    Returns (is_safe, reason_if_blocked).

    Args:
        url:     The URL to validate.
        session: Optional shared aiohttp session for Stage 6 content-type check.
    """
    url = url.strip()

    try:
        parsed = urlparse(url)
    except Exception:
        return False, "Malformed URL."

    # Stage 0: Scheme & hostname validation (blocks file://, ftp://, javascript:, etc.)
    if parsed.scheme.lower() not in ("http", "https"):
        return False, "Only http:// and https:// URLs are allowed."

    host = (parsed.hostname or "").lower()
    if not host:
        return False, "Malformed URL (missing host)."
    domain = host.removeprefix("www.")
    path   = parsed.path.lower()

    # Stage 1: Pattern blacklist
    for pattern in _PATTERN_BLACKLIST:
        if pattern.search(url):
            return False, "URL contains blacklisted content pattern."

    # Stage 2: Domain blacklist (exact or subdomain)
    for blocked in _DOMAIN_BLACKLIST:
        if domain == blocked or domain.endswith(f".{blocked}"):
            return False, f"Domain '{domain}' is not allowed."

    # Stage 3: TLD blacklist (check hostname without :port)
    for tld in _TLD_BLACKLIST:
        if host.endswith(tld):
            return False, f"Top-level domain '{tld}' is not allowed."

    # Stage 4: Provider whitelist (if recognised, skip further checks)
    for provider in _PROVIDER_WHITELIST:
        if domain == provider or domain.endswith(f".{provider}"):
            return True, ""

    # SSRF guard before allowing arbitrary direct media extensions or HEAD requests
    is_pub, reason = await _is_public_host(host)
    if not is_pub:
        return False, reason

    # Stage 5: Audio extension check (allow direct public audio file URLs)
    for ext in _AUDIO_EXTENSIONS:
        if path.endswith(ext):
            return True, ""

    # Stage 6: Async content-type sniffing (validate redirects manually to prevent SSRF)
    if session:
        try:
            from urllib.parse import urljoin
            cur_url = url
            async with asyncio.timeout(5.0):
                for _ in range(4):
                    async with session.head(cur_url, allow_redirects=False) as resp:
                        if resp.status in (301, 302, 303, 307, 308) and resp.headers.get("Location"):
                            next_url = urljoin(cur_url, resp.headers["Location"])
                            np = urlparse(next_url)
                            if np.scheme.lower() not in ("http", "https"):
                                return False, "Redirect to non-HTTP scheme blocked."
                            ok_hop, hop_reason = await _is_public_host((np.hostname or "").lower())
                            if not ok_hop:
                                return False, hop_reason
                            cur_url = next_url
                            continue
                        ct = resp.headers.get("Content-Type", "")
                        if any(t in ct for t in ("audio/", "video/", "application/ogg")):
                            return True, ""
                        break
        except Exception:
            pass

    # Default: unknown URL, block for safety
    return False, "URL is not from a recognised or allowed source."
