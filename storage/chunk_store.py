# -*- coding: utf-8 -*-
"""
storage/chunk_store.py — Content-Addressed Deduplicated Chunk Store (6.8)
and High-Fidelity Local Media Library (6.2) for Gen 6.0 Domain 6.

Feature 6.8 (Rabin-Karp Polynomial Rolling Hash):
  H(b₁…b_k) = (Σ_{i=1}^k b_i · p^(k−i)) mod 2⁶⁴
  Boundary condition: (H(w) mod M) == 0, clamped to [min_chunk, max_chunk].
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from models.track import Track
from storage.parsers import parse_audio_tags, parse_cue_sheet, cue_entries_to_tracks

logger = logging.getLogger(__name__)

_MASK64 = (1 << 64) - 1
_SAFE_NAME_RE = re.compile(r"[^a-zA-Z0-9._\- ]+")
_ALLOWED_MEDIA_EXTS = {".flac", ".alac", ".wav", ".mp3", ".ogg", ".m4a", ".opus", ".cue"}


def rabin_karp_chunk_boundaries(
    data: bytes,
    window: int = 48,
    modulus_bits: int = 12,
    min_chunk: int = 1024,
    max_chunk: int = 65536,
    base_p: int = 257,
) -> List[Tuple[int, int]]:
    """
    Feature 6.8: Compute variable-size chunk boundaries (start, end) using a
    64-bit Rabin-Karp polynomial rolling hash:
      H(b₁…b_k) = (Σ_{i=1}^k b_i · p^(k−i)) mod 2⁶⁴
      Cut when (H & ((1 << modulus_bits) - 1)) == 0.
    """
    n = len(data)
    if n == 0:
        return []
    if n <= min_chunk:
        return [(0, n)]

    mod_mask = (1 << modulus_bits) - 1
    p_pow = pow(base_p, window - 1, 1 << 64)

    boundaries: List[Tuple[int, int]] = []
    start = 0

    while start < n:
        remaining = n - start
        if remaining <= min_chunk:
            boundaries.append((start, n))
            break

        # Seed rolling hash at start + min_chunk - window
        win_start = start + max(0, min_chunk - window)
        h = 0
        for i in range(win_start, min(n, win_start + window)):
            h = ((h * base_p) + data[i]) & _MASK64

        cut = min(n, start + max_chunk)
        pos = win_start + window
        limit = min(n, start + max_chunk)

        while pos < limit:
            if (h & mod_mask) == 0:
                cut = pos
                break
            out_byte = data[pos - window]
            in_byte = data[pos]
            h = (((h - (out_byte * p_pow)) & _MASK64) * base_p + in_byte) & _MASK64
            pos += 1

        boundaries.append((start, cut))
        start = cut

    return boundaries


@dataclass
class ChunkStoreResult:
    object_id: str
    total_bytes: int
    unique_chunks: int
    total_chunks: int
    reused_chunks: int
    dedup_ratio: float


class RabinKarpChunkStore:
    """
    Feature 6.8: Content-addressed deduplicated chunk store backed by
    `data/chunks/` (SHA-256 chunk files + JSON manifests).
    """

    def __init__(self, root_dir: Path = Path("data/chunks")) -> None:
        self.root = Path(root_dir)
        self.blobs_dir = self.root / "blobs"
        self.manifests_dir = self.root / "manifests"
        self.blobs_dir.mkdir(parents=True, exist_ok=True)
        self.manifests_dir.mkdir(parents=True, exist_ok=True)

    def store_bytes(
        self,
        object_id: str,
        data: bytes,
        modulus_bits: int = 12,
        min_chunk: int = 1024,
        max_chunk: int = 65536,
    ) -> ChunkStoreResult:
        """Split `data` with Rabin-Karp rolling hash and store deduplicated SHA-256 chunks."""
        bounds = rabin_karp_chunk_boundaries(
            data, modulus_bits=modulus_bits, min_chunk=min_chunk, max_chunk=max_chunk
        )
        chunk_hashes: List[str] = []
        reused = 0
        seen_new: set[str] = set()

        for s, e in bounds:
            chunk = data[s:e]
            digest = hashlib.sha256(chunk).hexdigest()
            chunk_hashes.append(digest)
            blob_path = self.blobs_dir / digest
            if blob_path.exists() or digest in seen_new:
                reused += 1
            else:
                blob_path.write_bytes(chunk)
                seen_new.add(digest)

        safe_id = _SAFE_NAME_RE.sub("_", Path(object_id).name).replace("..", "_").strip(". ") or hashlib.sha256(data).hexdigest()[:16]
        manifest = {
            "object_id": safe_id,
            "total_bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "chunks": chunk_hashes,
        }
        (self.manifests_dir / f"{safe_id}.json").write_text(
            json.dumps(manifest, indent=2), encoding="utf-8"
        )

        total_chunks = len(chunk_hashes)
        unique_chunks = len(set(chunk_hashes))
        ratio = round(reused / total_chunks, 4) if total_chunks > 0 else 0.0
        return ChunkStoreResult(
            object_id=safe_id,
            total_bytes=len(data),
            unique_chunks=unique_chunks,
            total_chunks=total_chunks,
            reused_chunks=reused,
            dedup_ratio=ratio,
        )

    def reassemble(self, object_id: str) -> Optional[bytes]:
        """Losslessly reassemble an object from its content-addressed SHA-256 chunks with integrity check."""
        safe_id = _SAFE_NAME_RE.sub("_", Path(object_id).name).replace("..", "_").strip(". ")
        if not safe_id:
            return None
        mpath = (self.manifests_dir / f"{safe_id}.json").resolve()
        if not mpath.is_relative_to(self.manifests_dir.resolve()) or not mpath.exists():
            return None
        manifest = json.loads(mpath.read_text(encoding="utf-8"))
        blobs_root = self.blobs_dir.resolve()
        out = bytearray()
        for digest in manifest.get("chunks", []):
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                return None
            bpath = (blobs_root / digest).resolve()
            if not bpath.is_relative_to(blobs_root) or not bpath.exists():
                return None
            out.extend(bpath.read_bytes())
        expected_sha = manifest.get("sha256")
        if expected_sha and hashlib.sha256(out).hexdigest() != expected_sha:
            return None
        return bytes(out)


class LocalMediaLibrary:
    """
    Feature 6.2: High-fidelity lossless local media storage in `data/library/`
    integrated with binary tag parsing (6.5), CUE sheets (6.6), and deduplication (6.8).
    """

    def __init__(
        self,
        library_dir: Path = Path("data/library"),
        chunk_store: Optional[RabinKarpChunkStore] = None,
    ) -> None:
        self.library_dir = Path(library_dir)
        self.library_dir.mkdir(parents=True, exist_ok=True)
        self.chunk_store = chunk_store or RabinKarpChunkStore(self.library_dir.parent / "chunks")
        # Cache parsed tags by (filename, mtime_ns, size_bytes) to avoid re-reading disk on every list_items()
        self._meta_cache: Dict[tuple[str, int, int], dict] = {}

    @staticmethod
    def sanitize_filename(name: str) -> str:
        clean = Path(name).name
        clean = _SAFE_NAME_RE.sub("_", clean).strip("._ ")
        return clean or "upload.flac"

    def save_uploaded_bytes(self, filename: str, data: bytes) -> dict:
        """Persist an uploaded lossless audio/CUE file, extract tags, and index chunks."""
        safe = self.sanitize_filename(filename)
        ext = Path(safe).suffix.lower()
        if ext not in _ALLOWED_MEDIA_EXTS:
            return {"success": False, "error": f"Unsupported media format '{ext}'"}

        dest = self.library_dir / safe
        dest.write_bytes(data)

        dedup = self.chunk_store.store_bytes(safe, data)
        meta_dict: Dict[str, object] = {}
        if ext == ".cue":
            entries = parse_cue_sheet(data.decode("utf-8", errors="ignore"), base_dir=self.library_dir)
            meta_dict = {"cue_tracks": len(entries)}
        else:
            tags = parse_audio_tags(dest)
            meta_dict = {
                "title": tags.title,
                "artist": tags.artist,
                "album": tags.album,
                "duration": tags.duration_seconds,
                "format": tags.format_name,
            }

        return {
            "success": True,
            "filename": safe,
            "path": str(dest),
            "bytes": len(data),
            "dedup_ratio": dedup.dedup_ratio,
            "metadata": meta_dict,
        }

    def save_uploaded_file(self, filename: str, tmp_path: str, total_bytes: int) -> dict:
        """Move a streamed temp file into `data/library/` atomically without loading huge files into RAM."""
        import os
        safe = self.sanitize_filename(filename)
        ext = Path(safe).suffix.lower()
        if ext not in _ALLOWED_MEDIA_EXTS:
            return {"success": False, "error": f"Unsupported media format '{ext}'"}

        dest = self.library_dir / safe
        os.replace(tmp_path, dest)

        # Only run in-RAM Rabin-Karp chunk indexing for files <= 32 MiB to bound peak memory
        dedup_ratio = 1.0
        if total_bytes <= 32 * 1024 * 1024:
            dedup = self.chunk_store.store_bytes(safe, dest.read_bytes())
            dedup_ratio = dedup.dedup_ratio

        meta_dict: Dict[str, object] = {}
        if ext == ".cue":
            entries = parse_cue_sheet(dest.read_text(encoding="utf-8", errors="ignore"), base_dir=self.library_dir)
            meta_dict = {"cue_tracks": len(entries)}
        else:
            tags = parse_audio_tags(dest)
            meta_dict = {
                "title": tags.title,
                "artist": tags.artist,
                "album": tags.album,
                "duration": tags.duration_seconds,
                "format": tags.format_name,
            }

        return {
            "success": True,
            "filename": safe,
            "path": str(dest),
            "bytes": total_bytes,
            "dedup_ratio": dedup_ratio,
            "metadata": meta_dict,
        }

    def list_items(self) -> List[dict]:
        """List all media & CUE files stored in `data/library/` (mtime-cached tag metadata)."""
        items: List[dict] = []
        if not self.library_dir.exists():
            return items
        seen_keys: set[tuple[str, int, int]] = set()
        for p in sorted(self.library_dir.iterdir()):
            if p.is_file() and p.suffix.lower() in _ALLOWED_MEDIA_EXTS:
                st = p.stat()
                ckey = (p.name, st.st_mtime_ns, st.st_size)
                seen_keys.add(ckey)
                cached = self._meta_cache.get(ckey)
                if cached is None:
                    tags = parse_audio_tags(p) if p.suffix.lower() != ".cue" else None
                    cached = {
                        "filename": p.name,
                        "size_bytes": st.st_size,
                        "ext": p.suffix.lower(),
                        "title": tags.title if tags else p.stem,
                        "artist": tags.artist if tags else "",
                        "duration": tags.duration_seconds if tags else 0,
                    }
                    self._meta_cache[ckey] = cached
                items.append(dict(cached))
        if len(self._meta_cache) > len(seen_keys) + 64:
            for stale_k in [k for k in self._meta_cache if k not in seen_keys]:
                self._meta_cache.pop(stale_k, None)
        return items

    def resolve_tracks(self, filename_or_query: str) -> List[Track]:
        """Resolve a local library file (or .cue album) into queue-ready Track(s)."""
        q = (filename_or_query or "").lower().strip()
        if not q:
            return []
        target = self.library_dir / self.sanitize_filename(filename_or_query)
        if not target.exists():
            for p in self.library_dir.iterdir():
                if p.is_file() and q in p.name.lower():
                    target = p
                    break
        if not target.exists():
            return []

        if target.suffix.lower() == ".cue":
            entries = parse_cue_sheet(
                target.read_text(encoding="utf-8", errors="ignore"),
                base_dir=self.library_dir,
            )
            return cue_entries_to_tracks(entries)

        tags = parse_audio_tags(target)
        return [
            Track(
                title=tags.title or target.stem,
                url=f"local://{target.resolve()}",
                duration=tags.duration_seconds,
                uploader=tags.artist or "Local Library",
                stream_url_cache=str(target.resolve()),
            )
        ]
