# -*- coding: utf-8 -*-
"""
storage/__init__.py — Gen 6.0 Domain 6: Advanced Content, Recording & Local Media Storage Hub.

Consolidates:
  - 6.1 VoiceSessionRecorder (multi-track per-SSRC FLAC/MP3 recorder)
  - 6.2 LocalMediaLibrary (data/library/ lossless storage + chunked uploads)
  - 6.5 Native ID3v2 / FLAC / Vorbis Binary Tag Parser
  - 6.6 Smart CUE Sheet (.cue) 75-fps Index Parser
  - 6.7 BackupManager (SHA-256 GFS backups & point-in-time rollback)
  - 6.8 RabinKarpChunkStore (content-addressed rolling-hash deduplication)
  - 6.9 Portable Encrypted .mbotpkg Server Bundle export/import
  - 6.10 DeadLinkHealer (alternate source resolver for dead playlist URLs)
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from storage.archival import (
    BackupManager,
    DeadLinkHealer,
    VoiceSessionRecorder,
    export_mbotpkg,
    import_mbotpkg,
    score_replacement_candidate,
)
from storage.chunk_store import (
    LocalMediaLibrary,
    RabinKarpChunkStore,
    rabin_karp_chunk_boundaries,
)
from storage.parsers import (
    AudioTagMetadata,
    CueTrackEntry,
    cue_entries_to_tracks,
    parse_audio_tags,
    parse_cue_sheet,
    parse_flac_tags,
    parse_id3v2_tags,
)


class StorageHub:
    """Singleton attached to `bot.storage` coordinating all Domain 6 subsystems."""

    def __init__(self, bot: Optional[Any] = None, data_dir: Path = Path("data")) -> None:
        self.bot = bot
        self.data_dir = Path(data_dir)
        self.chunk_store = RabinKarpChunkStore(self.data_dir / "chunks")
        self.library = LocalMediaLibrary(self.data_dir / "library", chunk_store=self.chunk_store)
        self.recorder = VoiceSessionRecorder(self.data_dir / "recordings")
        self.backups = BackupManager(self.data_dir / "backups")
        self.healer = DeadLinkHealer(bot, library=self.library)


__all__ = [
    "StorageHub",
    "AudioTagMetadata",
    "CueTrackEntry",
    "VoiceSessionRecorder",
    "LocalMediaLibrary",
    "RabinKarpChunkStore",
    "BackupManager",
    "DeadLinkHealer",
    "parse_id3v2_tags",
    "parse_flac_tags",
    "parse_audio_tags",
    "parse_cue_sheet",
    "cue_entries_to_tracks",
    "rabin_karp_chunk_boundaries",
    "export_mbotpkg",
    "import_mbotpkg",
    "score_replacement_candidate",
]
