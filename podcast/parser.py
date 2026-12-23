# -*- coding: utf-8 -*-
"""podcast/parser.py — Native Podcast RSS XML Parser (Pure Python Standard Library)."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from dataclasses import dataclass
import logging
import time
from typing import Optional, Union
import xml.etree.ElementTree as ET

import aiohttp

logger = logging.getLogger(__name__)

# Standard namespaces used in podcast RSS feeds
_ITUNES_NS = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"
_PODCAST_CACHE: OrderedDict[str, tuple[PodcastShow, float]] = OrderedDict()
_PODCAST_CACHE_TTL = 300.0
_PODCAST_CACHE_MAX = 32


@dataclass
class PodcastEpisode:
    title: str
    audio_url: str
    duration: int = 0  # seconds
    pub_date: str = ""
    description: str = ""


@dataclass
class PodcastShow:
    title: str
    description: str
    image_url: Optional[str]
    episodes: list[PodcastEpisode]


def _parse_itunes_duration(duration_str: str) -> int:
    """Parse iTunes duration (seconds, MM:SS, or HH:MM:SS) into total seconds."""
    if not duration_str:
        return 0
    raw = duration_str.strip()
    if ":" in raw:
        parts = raw.split(":")
        try:
            if len(parts) == 2:
                return int(parts[0]) * 60 + int(parts[1])
            elif len(parts) == 3:
                return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
        except ValueError:
            return 0
    try:
        return int(float(raw))
    except ValueError:
        return 0


def parse_podcast_xml(xml_content: Union[str, bytes]) -> Optional[PodcastShow]:
    """Parse podcast RSS XML using C-backed lxml (XXE-safe & recover=True) with stdlib ET fallback."""
    try:
        raw_bytes = xml_content.encode("utf-8") if isinstance(xml_content, str) else xml_content
        try:
            from lxml import etree as _lxml_et  # type: ignore[import-not-found]
            parser = _lxml_et.XMLParser(resolve_entities=False, no_network=True, recover=True)
            root = _lxml_et.fromstring(raw_bytes, parser=parser)
        except ImportError:
            root = ET.fromstring(raw_bytes)
    except Exception as exc:
        logger.warning("Failed to parse podcast XML: %s", exc)
        return None
    if root is None:
        return None

    channel = root.find("channel")
    if channel is None:
        return None

    # Extract show title & description
    show_title = getattr(channel.find("title"), "text", None) or "Unknown Podcast"
    show_desc = getattr(channel.find("description"), "text", None) or ""

    # Extract show artwork
    image_url: Optional[str] = None
    itunes_img = channel.find(f"{_ITUNES_NS}image")
    if itunes_img is not None and "href" in itunes_img.attrib:
        image_url = itunes_img.attrib["href"]
    else:
        img_node = channel.find("image")
        if img_node is not None:
            url_node = img_node.find("url")
            if url_node is not None and url_node.text:
                image_url = url_node.text.strip()

    if image_url:
        image_url = image_url.strip()
        if not image_url.startswith(("http://", "https://")):
            image_url = None

    episodes: list[PodcastEpisode] = []

    for item in channel.findall("item"):
        title_node = item.find("title")
        title = title_node.text.strip() if title_node is not None and title_node.text else "Untitled Episode"

        # Find audio enclosure
        enclosure = item.find("enclosure")
        if enclosure is None:
            continue
        audio_url = enclosure.attrib.get("url")
        if not audio_url:
            continue
        audio_url = audio_url.strip()
        if not (audio_url.startswith("http://") or audio_url.startswith("https://")):
            continue

        # Duration
        dur_node = item.find(f"{_ITUNES_NS}duration")
        duration = _parse_itunes_duration(dur_node.text) if dur_node is not None and dur_node.text else 0

        # Pub Date
        pub_node = item.find("pubDate")
        pub_date = pub_node.text.strip() if pub_node is not None and pub_node.text else ""

        # Description
        desc_node = item.find("description")
        desc = desc_node.text.strip() if desc_node is not None and desc_node.text else ""

        episodes.append(
            PodcastEpisode(
                title=title,
                audio_url=audio_url,
                duration=duration,
                pub_date=pub_date,
                description=desc,
            )
        )

    return PodcastShow(
        title=show_title,
        description=show_desc,
        image_url=image_url,
        episodes=episodes,
    )


async def fetch_and_parse_podcast(
    session: aiohttp.ClientSession, url: str
) -> Optional[PodcastShow]:
    """Fetch RSS XML from URL and parse into a PodcastShow instance with bounded read & 5m LRU cache."""
    now = time.monotonic()
    cached = _PODCAST_CACHE.get(url)
    if cached is not None:
        show_cached, ts = cached
        if now - ts < _PODCAST_CACHE_TTL:
            _PODCAST_CACHE.move_to_end(url)
            return show_cached
        _PODCAST_CACHE.pop(url, None)

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) MusicBot/5.0 PodcastParser",
        "Accept": "application/rss+xml, application/xml, text/xml, */*",
    }
    timeout = aiohttp.ClientTimeout(total=15.0)
    MAX_FEED_BYTES = 10 * 1024 * 1024  # 10MB limit
    try:
        async with session.get(url, headers=headers, timeout=timeout) as resp:
            if resp.status != 200:
                logger.warning("Podcast fetch returned HTTP %d for %s", resp.status, url)
                return None
            if resp.content_length and resp.content_length > MAX_FEED_BYTES:
                logger.warning("Podcast feed %s exceeds size limit (%d bytes)", url, resp.content_length)
                return None
            content = getattr(resp, "content", None)
            if content is not None and hasattr(content, "read"):
                xml_bytes = await content.read(MAX_FEED_BYTES + 1)
            else:
                xml_bytes = await resp.read()
            if len(xml_bytes) > MAX_FEED_BYTES:
                logger.warning("Podcast feed %s body exceeded size limit (%d bytes)", url, len(xml_bytes))
                return None
            show = await asyncio.to_thread(parse_podcast_xml, xml_bytes)
            if show is not None:
                if len(_PODCAST_CACHE) >= _PODCAST_CACHE_MAX:
                    _PODCAST_CACHE.popitem(last=False)
                _PODCAST_CACHE[url] = (show, time.monotonic())
            return show
    except Exception as exc:
        logger.error("Podcast fetch exception for %s: %s", url, exc)
        return None

