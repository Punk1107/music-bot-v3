# -*- coding: utf-8 -*-
"""
core/nlu.py — Regex-based Natural Language Understanding for Music Bot V3.

V3 BREAKING CHANGE: Completely replaced the OpenAI/Anthropic LLM pipeline
with a lightweight, zero-dependency regex intent engine.

Supports both English and Thai patterns.
No external API calls. No third-party AI dependencies.

Intent map:
  PLAY    → เล่น/play/หยุดแล้วเปิด ← followed by a query
  PAUSE   → หยุด/pause/พัก
  RESUME  → ต่อ/resume/เล่นต่อ
  SKIP    → ข้าม/skip/next/ต่อไป
  STOP    → หยุดเลย/stop/ออก/disconnect
  VOLUME  → เสียง/ดังขึ้น/เบาลง/volume/louder/quieter
  QUEUE   → คิว/queue/รายการ/list
  LOOP    → วนซ้ำ/loop/repeat
  SHUFFLE → สุ่ม/shuffle/random
  UNKNOWN → no match
"""

from __future__ import annotations

import re
import logging
from dataclasses import dataclass, field
from typing import Any, Optional

from models.enums import NLUIntent

logger = logging.getLogger(__name__)


# ─────────────────────── Intent patterns ─────────────────────────────────────

# Word boundaries that work for Latin (\w), Cyrillic, Thai (\u0E00-\u0E7F, Mn marks),
# and CJK/Japanese/Korean scripts across all 9 supported languages offline (Feature 7.9).
_WB_L = r"(?<![\w\u0E00-\u0E7F])"
_WB_R = r"(?![\w\u0E00-\u0E7F])"

_INTENT_PATTERNS: list[tuple[NLUIntent, re.Pattern]] = [
    # ── PLAY (en, th, zh_cn, ja, ko, es, ru, fr, de)
    (NLUIntent.PLAY,    re.compile(
        rf"{_WB_L}(?:(?:play|reproducir|pon|jouer|joue|spielen|spiele|включи|поставь|сыграй)\s+|"
        rf"(?:เล่น(?!ต่อ)|เปิดเพลง|ขอฟัง|เปิด|播放|再生|재생|틀어줘)\s*)(?P<query>.+)",
        re.I | re.UNICODE,
    )),

    # ── PAUSE (9 languages)
    (NLUIntent.PAUSE,   re.compile(
        rf"{_WB_L}(pause|หยุดชั่วคราว|หยุด|พัก|stop\s+playing|暂停|一時停止|일시정지|pausar|пауза|pausieren){_WB_R}",
        re.I | re.UNICODE,
    )),

    # ── RESUME (9 languages)
    (NLUIntent.RESUME,  re.compile(
        rf"{_WB_L}(resume|เล่นต่อ|ต่อเลย|ต่อ|unpause|继续|再開|재개|reanudar|продолжить|reprendre|fortsetzen){_WB_R}",
        re.I | re.UNICODE,
    )),

    # ── SKIP (9 languages)
    (NLUIntent.SKIP,    re.compile(
        rf"{_WB_L}(skip|next|ข้ามไป|ข้ามเพลง|ข้าม|เพลงต่อไป|ต่อไป|跳过|下一首|スキップ|次へ|건너뛰기|다음|saltar|siguiente|пропустить|дальше|passer|suivant|überspringen|weiter){_WB_R}",
        re.I | re.UNICODE,
    )),

    # ── STOP (9 languages)
    (NLUIntent.STOP,    re.compile(
        rf"{_WB_L}(stop|หยุดเลย|หยุดหมด|ออก|disconnect|ปิดบอท|ปิด|停止|정지|detener|parar|стоп|остановить|arrêter|stoppen){_WB_R}",
        re.I | re.UNICODE,
    )),

    # ── VOLUME (9 languages)
    (NLUIntent.VOLUME,  re.compile(
        rf"{_WB_L}(volume|vol|เสียง|ดังขึ้น|louder|เบาลง|quieter|ลดเสียง|เพิ่มเสียง|音量|볼륨|volumen|громкость|lautstärke){_WB_R}",
        re.I | re.UNICODE,
    )),

    # ── QUEUE (9 languages)
    (NLUIntent.QUEUE,   re.compile(
        rf"{_WB_L}(queue|คิว|รายการเพลง|รายการ|list|ดูคิว|队列|再生リスト|キュー|대기열|cola|очередь|file\s+d['’]attente|warteschlange){_WB_R}",
        re.I | re.UNICODE,
    )),

    # ── LOOP (9 languages)
    (NLUIntent.LOOP,    re.compile(
        rf"{_WB_L}(loop|repeat|วนซ้ำ|วนเพลง|วน|ซ้ำ|循环|ループ|반복|repetir|повтор|répéter|boucle|wiederholen){_WB_R}",
        re.I | re.UNICODE,
    )),

    # ── SHUFFLE (9 languages)
    (NLUIntent.SHUFFLE, re.compile(
        rf"{_WB_L}(shuffle|random|สุ่มเพลง|สุ่มคิว|สุ่ม|随机|シャッフル|셔플|aleatorio|mezclar|перемешать|aléatoire|mischen|zufällig){_WB_R}",
        re.I | re.UNICODE,
    )),
]

# Volume adjustment patterns
_VOLUME_NUMBER_RE = re.compile(r"(?<!\d)(\d{1,3})(?!\d)")
_VOLUME_UP_RE     = re.compile(rf"{_WB_L}(ดังขึ้น|louder|เพิ่มเสียง|volume\s+up|vol\s+up){_WB_R}", re.I | re.UNICODE)
_VOLUME_DOWN_RE   = re.compile(rf"{_WB_L}(เบาลง|quieter|ลดเสียง|volume\s+down|vol\s+down){_WB_R}", re.I | re.UNICODE)


@dataclass
class NLUResult:
    """Result of a single NLU parse."""
    intent:     NLUIntent
    query:      Optional[str] = None    # For PLAY intent: extracted search query
    volume:     Optional[int] = None    # For VOLUME intent: explicit level (0-200)
    volume_dir: Optional[str] = None    # "up" | "down" | None (for relative change)
    confidence: float          = 1.0    # Always 1.0 for regex — deterministic
    raw_text:   str            = ""


class RegexNLU:
    """
    Lightweight, zero-dependency intent classifier using compiled regex patterns.

    Designed as a drop-in replacement for the LLM-based NLU pipeline from V2.
    No network calls, no external dependencies, sub-millisecond latency.
    """

    def parse(self, text: str) -> NLUResult:
        """
        Parse *text* and return an NLUResult.

        Always returns a result — UNKNOWN intent if no pattern matches.
        """
        if not text or not text.strip():
            return NLUResult(intent=NLUIntent.UNKNOWN, raw_text=text)

        text = text.strip()

        for intent, pattern in _INTENT_PATTERNS:
            m = pattern.search(text)
            if m:
                result = NLUResult(intent=intent, raw_text=text)

                if intent == NLUIntent.PLAY:
                    query = m.group("query").strip() if m.lastgroup == "query" and m.group("query") else None
                    if not query:
                        # fallback: everything after the trigger word
                        query = text[m.end():].strip() or None
                    result.query = query if query else None

                elif intent == NLUIntent.VOLUME:
                    # Try to extract a specific number (0-200)
                    num_match = _VOLUME_NUMBER_RE.search(text)
                    if num_match:
                        result.volume = min(200, max(0, int(num_match.group(1))))
                    elif _VOLUME_UP_RE.search(text):
                        result.volume_dir = "up"
                    elif _VOLUME_DOWN_RE.search(text):
                        result.volume_dir = "down"

                logger.debug(
                    "NLU: '%s' → %s (query=%r, vol=%s, dir=%s)",
                    text[:60], intent.value, result.query, result.volume, result.volume_dir,
                )
                return result

        return NLUResult(intent=NLUIntent.UNKNOWN, raw_text=text)

    def is_music_query(self, text: str) -> bool:
        """
        Heuristic: is this bare text likely a song/artist search query?
        Used for the request channel feature — if user types something that
        doesn't look like a command, treat it as a /play query.
        """
        if not text or len(text.strip()) < 2:
            return False
        # Reject if it starts with / (it's a slash command)
        if text.strip().startswith("/"):
            return False
        # Accept if it looks like a URL
        if text.strip().startswith(("http://", "https://")):
            return True
        # Accept if it's reasonably short (< 200 chars) and has no bot prefix
        stripped = text.strip()
        return len(stripped) <= 200

    def autocorrect_query(
        self,
        query: str,
        fuzzy_index: Optional[Any] = None,
        *,
        min_score: float = 0.68,
    ) -> tuple[str, Optional[str], float]:
        """
        Feature 2.9: Local offline typo autocorrection via 3-gram TF-IDF + Damerau-Levenshtein.
        Returns (resolved_query, matched_doc_id_or_None, confidence_score).
        """
        if not query or not fuzzy_index or query.strip().startswith(("http://", "https://")):
            return query, None, 0.0
        query_fn = getattr(fuzzy_index, "query", None)
        if not callable(query_fn):
            return query, None, 0.0
        matches: Any = query_fn(query, top_k=1, min_score=min_score)
        if matches and isinstance(matches, (list, tuple)) and len(matches[0]) >= 3:
            doc_id, title, score = matches[0][0], matches[0][1], matches[0][2]
            return str(title), str(doc_id), float(score)
        return query, None, 0.0


# ── Singleton — NLUPipeline alias for backward compat ────────────────────────

class NLUPipeline(RegexNLU):
    """
    Alias for backward compatibility with V2 code that references NLUPipeline.
    Internally delegates to RegexNLU — no external API calls.
    """
    pass


# ── Gen 6.0 Feature 7.10: Contextual Song Query Entity Resolver (FSM) ────────

_ENTITY_YEAR_RE = re.compile(r"(?:[\(\[]\s*((?:19|20)\d{2})\s*[\)\]]|\b((?:19|20)\d{2})\b)")
_ENTITY_VERSION_RE = re.compile(
    r"[\(\[]?\b(live|acoustic|remix|nightcore|sped\s*up|slowed(?:\s*\+\s*reverb)?|"
    r"instrumental|karaoke|remastered|cover|extended|radio\s*edit|unplugged)\b[\)\]]?",
    re.I,
)
_ENTITY_DASH_RE = re.compile(r"\s+[-–—]\s+")
_ENTITY_BY_RE = re.compile(r"\s+by\s+", re.I)


@dataclass
class SongQueryEntity:
    """Structured music query entities extracted offline via deterministic FSM."""
    artist: Optional[str] = None
    title: str = ""
    version_tag: Optional[str] = None
    year: Optional[int] = None


def extract_song_entities(raw_query: str) -> SongQueryEntity:
    """
    Feature 7.10: Deterministic finite-state tokenizer extracting
    (artist, title, version_tag, year) locally with zero external NLP APIs.
    """
    text = (raw_query or "").strip()
    if not text:
        return SongQueryEntity()

    year: Optional[int] = None
    m_yr = _ENTITY_YEAR_RE.search(text)
    if m_yr:
        yr_str = m_yr.group(1) or m_yr.group(2)
        year = int(yr_str)
        text = (text[: m_yr.start()] + " " + text[m_yr.end() :]).strip()

    version_tag: Optional[str] = None
    m_ver = _ENTITY_VERSION_RE.search(text)
    if m_ver:
        version_tag = m_ver.group(1).strip().lower()
        text = (text[: m_ver.start()] + " " + text[m_ver.end() :]).strip()

    # Clean empty brackets left behind
    text = re.sub(r"[\(\[]\s*[\)\]]", "", text).strip()
    text = re.sub(r"\s{2,}", " ", text)

    artist: Optional[str] = None
    title = text
    if _ENTITY_DASH_RE.search(text):
        parts = _ENTITY_DASH_RE.split(text, maxsplit=1)
        artist = parts[0].strip() or None
        title = parts[1].strip()
    elif _ENTITY_BY_RE.search(text):
        parts = _ENTITY_BY_RE.split(text, maxsplit=1)
        title = parts[0].strip()
        artist = parts[1].strip() or None

    return SongQueryEntity(
        artist=artist,
        title=title,
        version_tag=version_tag,
        year=year,
    )
