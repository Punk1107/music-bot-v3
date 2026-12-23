# -*- coding: utf-8 -*-
"""
storage/archival.py — Voice Recording (6.1), GFS Database Backups (6.7),
Portable Encrypted .mbotpkg Bundles (6.9), and Dead-Link Queue Auto-Healer (6.10).

Zero third-party APIs or external crypto/storage dependencies.
"""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import logging
import os
import re
import subprocess
import time
import unicodedata
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from models.track import Track

logger = logging.getLogger(__name__)


# ── 6.1 Multi-Track Voice Session Recorder ───────────────────────────────────

@dataclass
class RecordingSession:
    guild_id: int
    format_ext: str = "flac"
    started_at: float = field(default_factory=time.monotonic)
    active: bool = True
    # Per-SSRC time-aligned PCM buffers (48kHz stereo 16-bit LE)
    ssrc_buffers: Dict[int, bytearray] = field(default_factory=dict)
    ssrc_offsets: Dict[int, float] = field(default_factory=dict)
    max_bytes_per_ssrc: int = 64 * 1024 * 1024  # 64 MiB cap (~5.5 min stereo 48kHz PCM)

    def ingest_packet(self, ssrc: int, pcm_bytes: bytes, now: Optional[float] = None) -> None:
        if not self.active or not pcm_bytes:
            return
        t = now if now is not None else time.monotonic()
        if ssrc not in self.ssrc_buffers:
            if len(self.ssrc_buffers) >= 16:
                return
            self.ssrc_buffers[ssrc] = bytearray()
            self.ssrc_offsets[ssrc] = max(0.0, t - self.started_at)
        buf = self.ssrc_buffers[ssrc]
        remaining = self.max_bytes_per_ssrc - len(buf)
        if remaining <= 0:
            return
        buf.extend(pcm_bytes[:remaining])


class VoiceSessionRecorder:
    """
    Feature 6.1: Per-SSRC multi-track voice recorder exporting time-aligned
    FLAC/MP3 archives to `data/recordings/<guild_id>/`.
    """

    def __init__(self, recordings_dir: Path = Path("data/recordings")) -> None:
        self.recordings_dir = Path(recordings_dir)
        self.recordings_dir.mkdir(parents=True, exist_ok=True)
        self._sessions: Dict[int, RecordingSession] = {}

    def start(self, guild_id: int, format_ext: str = "flac") -> RecordingSession:
        fmt = "mp3" if str(format_ext).lower() == "mp3" else "flac"
        session = RecordingSession(guild_id=guild_id, format_ext=fmt)
        self._sessions[guild_id] = session
        return session

    def get(self, guild_id: int) -> Optional[RecordingSession]:
        return self._sessions.get(guild_id)

    def stop_and_export(self, guild_id: int) -> dict:
        session = self._sessions.pop(guild_id, None)
        if session is None:
            return {"success": False, "error": "No active recording session."}
        session.active = False

        out_dir = self.recordings_dir / str(guild_id)
        out_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        exported_files: List[str] = []

        for ssrc, buf in session.ssrc_buffers.items():
            if not buf:
                continue
            raw_path = out_dir / f"rec_{ts}_ssrc_{ssrc}.pcm"
            target_path = out_dir / f"rec_{ts}_ssrc_{ssrc}.{session.format_ext}"
            with open(raw_path, "wb") as rf:
                rf.write(buf)
            try:
                codec = "flac" if session.format_ext == "flac" else "libmp3lame"
                proc = subprocess.run(
                    [
                        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                        "-f", "s16le", "-ar", "48000", "-ac", "2",
                        "-i", str(raw_path),
                        "-c:a", codec,
                        str(target_path),
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=15,
                    check=False,
                )
                if proc.returncode == 0 and target_path.exists():
                    raw_path.unlink(missing_ok=True)
                    exported_files.append(str(target_path))
                else:
                    exported_files.append(str(raw_path))
            except Exception:
                exported_files.append(str(raw_path))

        manifest = {
            "guild_id": guild_id,
            "format": session.format_ext,
            "duration_sec": round(time.monotonic() - session.started_at, 2),
            "ssrc_count": len(session.ssrc_buffers),
            "ssrc_offsets": session.ssrc_offsets,
            "files": exported_files,
        }
        manifest_path = out_dir / f"rec_{ts}_manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        return {"success": True, "manifest": str(manifest_path), **manifest}


# ── 6.7 Automated Offline Database Backup & Point-in-Time Rollback ───────────

class BackupManager:
    """
    Feature 6.7: SHA-256 checksummed snapshots in `data/backups/` with
    30-day GFS (Grandfather-Father-Son) retention & point-in-time rollback.
    """

    def __init__(self, backup_dir: Path = Path("data/backups")) -> None:
        self.backup_dir = Path(backup_dir)
        self.backup_dir.mkdir(parents=True, exist_ok=True)

    def create_snapshot(self, payload: dict, label: str = "auto") -> dict:
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        safe_label = re.sub(r"[^a-zA-Z0-9_-]+", "_", label)[:24] or "auto"
        name = f"snapshot_{ts}_{safe_label}.json"
        raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, indent=2).encode("utf-8")
        checksum = hashlib.sha256(raw).hexdigest()

        wrapper = {
            "version": 1,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "sha256": checksum,
            "payload": payload,
        }
        path = self.backup_dir / name
        path.write_text(json.dumps(wrapper, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"name": name, "path": str(path), "sha256": checksum, "bytes": path.stat().st_size}

    def list_snapshots(self) -> List[dict]:
        snaps: List[dict] = []
        for p in sorted(self.backup_dir.glob("snapshot_*.json"), reverse=True):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                snaps.append({
                    "name": p.name,
                    "created_at": data.get("created_at", ""),
                    "sha256": data.get("sha256", ""),
                    "bytes": p.stat().st_size,
                })
            except Exception:
                continue
        return snaps

    def verify_and_load_snapshot(self, name: str) -> Tuple[bool, Optional[dict], str]:
        """Verify SHA-256 integrity before point-in-time rollback."""
        path = self.backup_dir / Path(name).name
        if not path.exists():
            return False, None, f"Snapshot '{name}' not found."
        try:
            wrapper = json.loads(path.read_text(encoding="utf-8"))
            payload = wrapper.get("payload")
            expected = wrapper.get("sha256", "")
            raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, indent=2).encode("utf-8")
            actual = hashlib.sha256(raw).hexdigest()
            if actual != expected:
                return False, None, "SHA-256 checksum mismatch (snapshot corrupted)."
            return True, payload, "OK"
        except Exception as exc:
            return False, None, str(exc)

    def apply_gfs_retention(self, daily_keep: int = 7, weekly_keep: int = 4, monthly_keep: int = 1) -> int:
        """
        Apply 30-day Grandfather-Father-Son retention:
          - Keep newest `daily_keep` daily snapshots
          - Keep 1 per ISO week for `weekly_keep` weeks
          - Keep 1 per month for `monthly_keep` months
        Returns number of pruned snapshots.
        """
        files = sorted(self.backup_dir.glob("snapshot_*.json"), reverse=True)
        keep: set[Path] = set(files[:daily_keep])
        seen_weeks: set[Tuple[int, int]] = set()
        seen_months: set[Tuple[int, int]] = set()

        for p in files[daily_keep:]:
            mtime = datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.utc)
            wk = (mtime.isocalendar().year, mtime.isocalendar().week)
            mo = (mtime.year, mtime.month)
            if len(seen_weeks) < weekly_keep and wk not in seen_weeks:
                seen_weeks.add(wk)
                keep.add(p)
            elif len(seen_months) < monthly_keep and mo not in seen_months:
                seen_months.add(mo)
                keep.add(p)

        pruned = 0
        for p in files:
            if p not in keep:
                p.unlink(missing_ok=True)
                pruned += 1
        return pruned


# ── 6.9 Portable Encrypted Server Bundle (.mbotpkg) ──────────────────────────

def _derive_mbotpkg_keys(passphrase: str, salt: bytes) -> Tuple[bytes, bytes]:
    """Derive independent 32-byte encryption and 32-byte HMAC keys via PBKDF2-HMAC-SHA256."""
    dk = hashlib.pbkdf2_hmac("sha256", passphrase.encode("utf-8"), salt, 100_000, dklen=64)
    return dk[:32], dk[32:]


def _xor_keystream_raw(data: bytes, enc_key: bytes) -> bytes:
    """Counter-mode SHA-256 keystream cipher using a 32-byte encryption key (vectorized 32-byte big-int XOR)."""
    n_total = len(data)
    if n_total == 0:
        return b""
    out = bytearray(n_total)
    sha256 = hashlib.sha256
    from_bytes = int.from_bytes
    block_idx = 0
    pos = 0
    while pos < n_total:
        ks = sha256(enc_key + block_idx.to_bytes(4, "big")).digest()
        chunk = data[pos : pos + 32]
        clen = len(chunk)
        xored = from_bytes(chunk, "big") ^ from_bytes(ks[:clen], "big")
        out[pos : pos + clen] = xored.to_bytes(clen, "big")
        pos += clen
        block_idx += 1
    return bytes(out)


def _xor_keystream(data: bytes, passphrase: str, salt: bytes) -> bytes:
    """Zero-dependency PBKDF2-HMAC-SHA256 + counter-mode SHA-256 keystream cipher."""
    master = hashlib.pbkdf2_hmac("sha256", passphrase.encode("utf-8"), salt, 100_000, dklen=32)
    return _xor_keystream_raw(data, master)


def export_mbotpkg(bundle_data: dict, passphrase: Optional[str] = None) -> bytes:
    """
    Feature 6.9: Pack guild configs, playlists, favorites, bookmarks, presets,
    and themes into a single authenticated ZIP/JSON `.mbotpkg` archive.
    Encrypted packages use Encrypt-then-MAC (HMAC-SHA256 over salt + ciphertext)
    without exposing plaintext SHA-256 in the manifest.
    """
    raw_json = json.dumps(bundle_data, sort_keys=True, ensure_ascii=False, indent=2).encode("utf-8")
    encrypted = bool(passphrase)
    salt = os.urandom(16) if encrypted else b""

    if encrypted and passphrase:
        try:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
            enc_key, _ = _derive_mbotpkg_keys(passphrase, salt)
            nonce = os.urandom(12)
            stored_bytes = AESGCM(enc_key).encrypt(nonce, raw_json, salt)
            manifest: Dict[str, Any] = {
                "format": "mbotpkg",
                "version": 3,
                "cipher": "aes-256-gcm",
                "encrypted": True,
                "salt_hex": salt.hex(),
                "nonce_hex": nonce.hex(),
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
        except ImportError:
            enc_key, mac_key = _derive_mbotpkg_keys(passphrase, salt)
            stored_bytes = _xor_keystream_raw(raw_json, enc_key)
            mac_hex = hmac.new(mac_key, salt + stored_bytes, hashlib.sha256).hexdigest()
            manifest = {
                "format": "mbotpkg",
                "version": 2,
                "encrypted": True,
                "salt_hex": salt.hex(),
                "hmac_sha256": mac_hex,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
    else:
        stored_bytes = raw_json
        manifest = {
            "format": "mbotpkg",
            "version": 2,
            "encrypted": False,
            "salt_hex": "",
            "payload_sha256": hashlib.sha256(raw_json).hexdigest(),
            "created_at": datetime.now(timezone.utc).isoformat(),
        }

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, indent=2))
        zf.writestr("payload.bin", stored_bytes)
    return buf.getvalue()


def import_mbotpkg(pkg_bytes: bytes, passphrase: Optional[str] = None) -> Tuple[bool, Optional[dict], str]:
    """Verify HMAC-SHA256 / SHA-256 integrity, optionally decrypt, and unpack a `.mbotpkg` bundle (ZIP-bomb safe)."""
    max_uncompressed = 20 * 1024 * 1024  # 20 MiB cap
    try:
        with zipfile.ZipFile(io.BytesIO(pkg_bytes), "r") as zf:
            m_info = zf.getinfo("manifest.json")
            p_info = zf.getinfo("payload.bin")
            if m_info.file_size > 1024 * 1024 or p_info.file_size > max_uncompressed:
                return False, None, "Archive entry exceeds maximum safe size limit."
            with zf.open(m_info, "r") as mf:
                m_raw = mf.read(1024 * 1024 + 1)
                if len(m_raw) > 1024 * 1024:
                    return False, None, "Manifest exceeds maximum safe size."
            with zf.open(p_info, "r") as pf:
                stored = pf.read(max_uncompressed + 1)
                if len(stored) > max_uncompressed:
                    return False, None, "Payload exceeds maximum safe size."
            manifest = json.loads(m_raw.decode("utf-8"))
    except Exception as exc:
        return False, None, f"Invalid .mbotpkg archive: {exc}"

    if not isinstance(manifest, dict) or manifest.get("format") != "mbotpkg":
        return False, None, "Unrecognized package format."

    if manifest.get("encrypted"):
        if not passphrase:
            return False, None, "Passphrase required for encrypted .mbotpkg."
        try:
            salt = bytes.fromhex(str(manifest.get("salt_hex", "")))
        except ValueError as exc:
            return False, None, f"Invalid encryption salt: {exc}"
        ver = int(manifest.get("version", 1))
        if ver >= 3 and manifest.get("cipher") == "aes-256-gcm" and manifest.get("nonce_hex"):
            try:
                from cryptography.hazmat.primitives.ciphers.aead import AESGCM
                enc_key, _ = _derive_mbotpkg_keys(passphrase, salt)
                nonce = bytes.fromhex(str(manifest.get("nonce_hex", "")))
                raw_json = AESGCM(enc_key).decrypt(nonce, stored, salt)
            except Exception:
                return False, None, "AES-GCM authentication failed (wrong passphrase or tampered archive)."
        elif ver >= 2 and manifest.get("hmac_sha256"):
            enc_key, mac_key = _derive_mbotpkg_keys(passphrase, salt)
            expected_mac = str(manifest.get("hmac_sha256") or "")
            actual_mac = hmac.new(mac_key, salt + stored, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(actual_mac, expected_mac):
                return False, None, "HMAC verification failed (wrong passphrase or tampered archive)."
            raw_json = _xor_keystream_raw(stored, enc_key)
        else:
            # Backward compatibility for v1 encrypted archives
            raw_json = _xor_keystream(stored, passphrase, salt)
            actual_sha = hashlib.sha256(raw_json).hexdigest()
            expected_sha = str(manifest.get("payload_sha256") or "")
            if not expected_sha or not hmac.compare_digest(actual_sha, expected_sha):
                return False, None, "SHA-256 verification failed (wrong passphrase or corrupted archive)."
    else:
        raw_json = stored
        actual_sha = hashlib.sha256(raw_json).hexdigest()
        expected_sha = str(manifest.get("payload_sha256") or "")
        if not expected_sha or not hmac.compare_digest(actual_sha, expected_sha):
            return False, None, "SHA-256 verification failed (corrupted archive)."

    try:
        return True, json.loads(raw_json.decode("utf-8")), "OK"
    except Exception as exc:
        return False, None, f"Payload JSON decode error: {exc}"


# ── 6.10 Dead-Link Queue Auto-Healer & Alternate Source Resolver ─────────────

_NOISE_TOKENS_RE = re.compile(
    r"\b(official|video|audio|lyrics|lyric|mv|hd|4k|remastered|visualizer|live)\b",
    re.IGNORECASE,
)


def _canonical_tokens(title: str) -> set[str]:
    cleaned = _NOISE_TOKENS_RE.sub(" ", title or "")
    # Preserve Unicode letters, digits, and combining marks (e.g. Thai vowels/tone marks)
    kept_chars = []
    for ch in cleaned.lower():
        cat = unicodedata.category(ch)
        if cat[0] in ("L", "N", "M"):
            kept_chars.append(ch)
        else:
            kept_chars.append(" ")
    return {tok for tok in "".join(kept_chars).split() if len(tok) >= 2}


def score_replacement_candidate(original: Track, candidate: Track) -> float:
    """
    Score a replacement candidate in [0.0, 1.0] combining:
      - 65% normalized title Jaccard similarity
      - 35% duration proximity (1 - |Δd| / max(d1, d2))
    """
    t1 = _canonical_tokens(original.title)
    t2 = _canonical_tokens(candidate.title)
    if not t1 or not t2:
        title_sim = 0.0
    else:
        title_sim = len(t1 & t2) / float(len(t1 | t2))

    d1 = max(0, int(original.duration or 0))
    d2 = max(0, int(candidate.duration or 0))
    if d1 > 0 and d2 > 0:
        dur_ratio = abs(d1 - d2) / float(max(d1, d2))
        dur_sim = max(0.0, 1.0 - (dur_ratio / 0.25))  # tolerant up to 25% diff
    else:
        dur_sim = 0.6  # neutral when duration unknown

    return round(0.65 * title_sim + 0.35 * dur_sim, 4)


class DeadLinkHealer:
    """
    Feature 6.10: Automatically heals dead/404/takedown playlist or bookmark tracks
    by resolving the highest-scoring replacement across local library & native extractors.
    """

    def __init__(self, bot: Any, library: Optional[Any] = None) -> None:
        self.bot = bot
        self.library = library

    async def find_replacement(self, dead_track: Track, min_score: float = 0.45) -> Optional[Track]:
        candidates: List[Track] = []

        # 1. Local Media Library first (zero-network, instant)
        if self.library is not None:
            try:
                candidates.extend(self.library.resolve_tracks(dead_track.title))
            except Exception:
                pass

        # 2. Native YouTube search fallback
        yt = getattr(self.bot, "youtube", None)
        if yt is not None and hasattr(yt, "search"):
            try:
                res = await yt.search(dead_track.title, max_results=5)
                if isinstance(res, list):
                    candidates.extend(res)
            except Exception:
                pass

        # 3. Native SoundCloud fallback via sources_router
        router = getattr(self.bot, "sources_router", None)
        if router is not None and hasattr(router, "resolve"):
            try:
                res = await router.resolve(f"scsearch:{dead_track.title}", max_tracks=3)
                if isinstance(res, list):
                    candidates.extend(res)
            except Exception:
                pass

        best_track: Optional[Track] = None
        best_score = min_score
        for cand in candidates:
            if cand.url == dead_track.url:
                continue
            sc = score_replacement_candidate(dead_track, cand)
            if sc >= best_score:
                best_score = sc
                best_track = cand

        return best_track
