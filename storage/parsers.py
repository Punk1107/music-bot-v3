# -*- coding: utf-8 -*-
"""
storage/parsers.py — Pure-Python Binary Audio Tag & CUE Sheet Parsers
for Gen 6.0 Domain 6 (Zero Third-Party Dependencies).

Features:
  - 6.5 Native ID3v2 / FLAC / Vorbis Binary Tag Parser (pure Python `struct`)
  - 6.6 Smart CUE Sheet (.cue) Index Parser (75-fps CD frame INDEX 01 MM:SS:FF)
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Union

from models.track import Track


@dataclass
class AudioTagMetadata:
    """Normalized metadata extracted natively from local audio files."""
    title: str = ""
    artist: str = ""
    album: str = ""
    track_number: str = ""
    year: str = ""
    duration_seconds: int = 0
    sample_rate: int = 0
    channels: int = 0
    format_name: str = "unknown"
    artwork_mime: Optional[str] = None
    artwork_bytes: Optional[bytes] = field(default=None, repr=False)
    raw_tags: Dict[str, str] = field(default_factory=dict)


def _decode_synchsafe(raw: bytes) -> int:
    """Decode a 4-byte ID3v2 synchsafe integer (7 bits per byte)."""
    if len(raw) < 4:
        return 0
    return ((raw[0] & 0x7F) << 21) | ((raw[1] & 0x7F) << 14) | ((raw[2] & 0x7F) << 7) | (raw[3] & 0x7F)


def _decode_id3_text(payload: bytes) -> str:
    """Decode an ID3v2 text frame payload respecting encoding byte (0..3)."""
    if not payload:
        return ""
    enc = payload[0]
    body = payload[1:]
    try:
        if enc == 0:
            return body.decode("latin-1", errors="ignore").rstrip("\x00").strip()
        if enc == 1:
            return body.decode("utf-16", errors="ignore").rstrip("\x00").strip()
        if enc == 2:
            return body.decode("utf-16-be", errors="ignore").rstrip("\x00").strip()
        return body.decode("utf-8", errors="ignore").rstrip("\x00").strip()
    except Exception:
        return body.decode("utf-8", errors="ignore").rstrip("\x00").strip()


def parse_id3v2_tags(source: Union[bytes, str, Path]) -> AudioTagMetadata:
    """
    Feature 6.5: Pure-Python struct parser for ID3v2.3 / ID3v2.4 headers,
    text frames (TIT2, TPE1, TALB, TRCK, TDRC/TYER), and APIC embedded artwork.
    Streams only the ID3 header/tag section from disk (never reads the full audio payload).
    """
    meta = AudioTagMetadata(format_name="mp3")
    if isinstance(source, (str, Path)):
        p = Path(source)
        if not p.exists():
            return meta
        with open(p, "rb") as f:
            hdr = f.read(10)
            if len(hdr) < 10 or hdr[:3] != b"ID3":
                return meta
            tag_size = _decode_synchsafe(hdr[6:10])
            # Cap header read at 16 MiB to prevent OOM on malformed files
            data = hdr + f.read(min(tag_size, 16 * 1024 * 1024))
    else:
        data = source

    if len(data) < 10 or data[:3] != b"ID3":
        return meta

    ver_major = data[3]
    flags = data[5]
    tag_size = _decode_synchsafe(data[6:10])
    pos = 10
    end = min(len(data), 10 + tag_size)

    # Skip optional ID3v2 extended header (flag bit 6 = 0x40)
    if (flags & 0x40) and pos + 4 <= end:
        ext_size = _decode_synchsafe(data[pos : pos + 4]) if ver_major >= 4 else struct.unpack(">I", data[pos : pos + 4])[0]
        pos += ext_size if ver_major >= 4 else (4 + ext_size)

    frame_map = {
        "TIT2": "title",
        "TPE1": "artist",
        "TALB": "album",
        "TRCK": "track_number",
        "TDRC": "year",
        "TYER": "year",
    }

    while pos + 10 <= end:
        frame_id_bytes = data[pos : pos + 4]
        if frame_id_bytes == b"\x00\x00\x00\x00":
            break
        try:
            frame_id = frame_id_bytes.decode("ascii")
        except UnicodeDecodeError:
            break

        size_bytes = data[pos + 4 : pos + 8]
        frame_size = _decode_synchsafe(size_bytes) if ver_major >= 4 else struct.unpack(">I", size_bytes)[0]
        if frame_size <= 0 or pos + 10 + frame_size > end:
            break

        payload = data[pos + 10 : pos + 10 + frame_size]
        pos += 10 + frame_size

        if frame_id in frame_map:
            text_val = _decode_id3_text(payload)
            meta.raw_tags[frame_id] = text_val
            setattr(meta, frame_map[frame_id], text_val)
        elif frame_id == "APIC" and len(payload) > 4:
            # APIC: [encoding:1][mime\0][pic_type:1][desc(0x00 or 0x0000)][image_data]
            enc = payload[0]
            mime_end = payload.find(b"\x00", 1)
            if mime_end != -1:
                meta.artwork_mime = payload[1:mime_end].decode("latin-1", errors="ignore")
                desc_start = mime_end + 2
                if enc in (1, 2):
                    # UTF-16 null terminator is 2-byte aligned b"\x00\x00"
                    idx = desc_start
                    desc_end = -1
                    while idx + 1 < len(payload):
                        if payload[idx] == 0 and payload[idx + 1] == 0:
                            desc_end = idx
                            break
                        idx += 2
                    if desc_end != -1 and desc_end + 2 < len(payload):
                        meta.artwork_bytes = payload[desc_end + 2 :]
                else:
                    desc_end = payload.find(b"\x00", desc_start)
                    if desc_end != -1 and desc_end + 1 < len(payload):
                        meta.artwork_bytes = payload[desc_end + 1 :]

    return meta


def parse_flac_tags(source: Union[bytes, str, Path]) -> AudioTagMetadata:
    """
    Feature 6.5: Pure-Python struct parser for FLAC metadata blocks:
      - Block 0 (STREAMINFO): sample_rate, channels, total_samples -> duration
      - Block 4 (VORBIS_COMMENT): TITLE, ARTIST, ALBUM, TRACKNUMBER, DATE
      - Block 6 (PICTURE): embedded album art MIME + bytes
    Streams only metadata blocks from disk (never reads full lossless audio frames).
    """
    meta = AudioTagMetadata(format_name="flac")
    if isinstance(source, (str, Path)):
        p = Path(source)
        if not p.exists():
            return meta
        chunks = bytearray()
        with open(p, "rb") as f:
            magic = f.read(4)
            if magic != b"fLaC":
                return meta
            chunks.extend(magic)
            max_meta = 16 * 1024 * 1024
            while len(chunks) < max_meta:
                bh = f.read(4)
                if len(bh) < 4:
                    break
                is_last = bool(bh[0] & 0x80)
                blen = (bh[1] << 16) | (bh[2] << 8) | bh[3]
                if blen > max_meta:
                    break
                bdata = f.read(blen)
                if len(bdata) < blen:
                    break
                chunks.extend(bh)
                chunks.extend(bdata)
                if is_last:
                    break
        data = bytes(chunks)
    else:
        data = source

    if len(data) < 8 or data[:4] != b"fLaC":
        return meta

    pos = 4
    total_len = len(data)

    while pos + 4 <= total_len:
        header = data[pos]
        is_last = bool(header & 0x80)
        block_type = header & 0x7F
        block_len = (data[pos + 1] << 16) | (data[pos + 2] << 8) | data[pos + 3]
        pos += 4
        if pos + block_len > total_len:
            break
        block = data[pos : pos + block_len]
        pos += block_len

        if block_type == 0 and len(block) >= 18:
            # STREAMINFO: bytes 10..17 hold 20-bit sample_rate, 3-bit channels-1, 5-bit bps-1, 36-bit total_samples
            val = struct.unpack(">Q", block[10:18])[0]
            sample_rate = (val >> 44) & 0xFFFFF
            channels = ((val >> 41) & 0x07) + 1
            total_samples = val & 0xFFFFFFFFF
            meta.sample_rate = sample_rate
            meta.channels = channels
            if sample_rate > 0 and total_samples > 0:
                meta.duration_seconds = int(round(total_samples / float(sample_rate)))

        elif block_type == 4 and len(block) >= 8:
            # VORBIS_COMMENT (little-endian lengths)
            cpos = 0
            vendor_len = struct.unpack("<I", block[cpos : cpos + 4])[0]
            cpos += 4 + vendor_len
            if cpos + 4 <= len(block):
                count = struct.unpack("<I", block[cpos : cpos + 4])[0]
                cpos += 4
                for _ in range(count):
                    if cpos + 4 > len(block):
                        break
                    clen = struct.unpack("<I", block[cpos : cpos + 4])[0]
                    cpos += 4
                    if cpos + clen > len(block):
                        break
                    comment = block[cpos : cpos + clen].decode("utf-8", errors="ignore")
                    cpos += clen
                    if "=" in comment:
                        k, v = comment.split("=", 1)
                        ku = k.strip().upper()
                        vv = v.strip()
                        meta.raw_tags[ku] = vv
                        if ku == "TITLE":
                            meta.title = vv
                        elif ku == "ARTIST":
                            meta.artist = vv
                        elif ku == "ALBUM":
                            meta.album = vv
                        elif ku == "TRACKNUMBER":
                            meta.track_number = vv
                        elif ku in ("DATE", "YEAR"):
                            meta.year = vv

        elif block_type == 6 and len(block) >= 32:
            # PICTURE block (big-endian)
            ppos = 4  # skip picture type
            mime_len = struct.unpack(">I", block[ppos : ppos + 4])[0]
            ppos += 4
            if ppos + mime_len + 4 <= len(block):
                meta.artwork_mime = block[ppos : ppos + mime_len].decode("latin-1", errors="ignore")
                ppos += mime_len
                desc_len = struct.unpack(">I", block[ppos : ppos + 4])[0]
                ppos += 4 + desc_len + 16  # skip w, h, depth, colors
                if ppos + 4 <= len(block):
                    img_len = struct.unpack(">I", block[ppos : ppos + 4])[0]
                    ppos += 4
                    if ppos + img_len <= len(block):
                        meta.artwork_bytes = block[ppos : ppos + img_len]

        if is_last:
            break

    return meta


def parse_audio_tags(path: Union[str, Path]) -> AudioTagMetadata:
    """Unified binary tag dispatcher for local FLAC / MP3 / WAV / OGG files."""
    p = Path(path)
    if not p.exists():
        return AudioTagMetadata(title=p.stem)
    with open(p, "rb") as f:
        head = f.read(4)
    if head == b"fLaC":
        meta = parse_flac_tags(p)
    elif head[:3] == b"ID3":
        meta = parse_id3v2_tags(p)
    else:
        meta = AudioTagMetadata(format_name=p.suffix.lstrip(".").lower() or "audio")
    if not meta.title:
        meta.title = p.stem
    return meta


# ── 6.6 Smart CUE Sheet (.cue) Index Parser ──────────────────────────────────

_CUE_FILE_RE = re.compile(r'FILE\s+"([^"]+)"', re.IGNORECASE)
_CUE_TITLE_RE = re.compile(r'TITLE\s+"([^"]+)"', re.IGNORECASE)
_CUE_PERFORMER_RE = re.compile(r'PERFORMER\s+"([^"]+)"', re.IGNORECASE)
_CUE_TRACK_RE = re.compile(r"TRACK\s+(\d+)\s+AUDIO", re.IGNORECASE)
_CUE_INDEX01_RE = re.compile(r"INDEX\s+01\s+(\d+):(\d{2}):(\d{2})", re.IGNORECASE)


@dataclass
class CueTrackEntry:
    track_number: int
    title: str
    performer: str
    audio_file: str
    start_seconds: float
    duration_seconds: int = 0


def parse_cue_sheet(
    cue_text: str,
    base_dir: Optional[Union[str, Path]] = None,
    total_duration: Optional[float] = None,
) -> List[CueTrackEntry]:
    """
    Feature 6.6: Parse 75-fps CD frame indices (INDEX 01 MM:SS:FF) from a .cue
    sheet into individual track entries with exact start_seconds & duration.
    """
    album_title = ""
    album_performer = ""
    current_file = ""
    entries: List[CueTrackEntry] = []
    cur: Optional[CueTrackEntry] = None

    for raw_line in cue_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        m_file = _CUE_FILE_RE.match(line)
        if m_file:
            raw_file = m_file.group(1)
            if base_dir is not None:
                # Prevent path traversal / absolute-path escape out of base_dir
                safe_name = Path(raw_file.replace("\\", "/")).name
                base_resolved = Path(base_dir).resolve()
                candidate = (base_resolved / safe_name).resolve()
                if candidate.is_relative_to(base_resolved) and safe_name:
                    current_file = str(candidate)
                else:
                    current_file = ""
            else:
                current_file = raw_file
            continue

        m_trk = _CUE_TRACK_RE.match(line)
        if m_trk:
            if cur is not None:
                entries.append(cur)
            cur = CueTrackEntry(
                track_number=int(m_trk.group(1)),
                title="",
                performer=album_performer,
                audio_file=current_file,
                start_seconds=0.0,
            )
            continue

        m_title = _CUE_TITLE_RE.match(line)
        if m_title:
            if cur is None:
                album_title = m_title.group(1)
            else:
                cur.title = m_title.group(1)
            continue

        m_perf = _CUE_PERFORMER_RE.match(line)
        if m_perf:
            if cur is None:
                album_performer = m_perf.group(1)
            else:
                cur.performer = m_perf.group(1)
            continue

        m_idx = _CUE_INDEX01_RE.match(line)
        if m_idx and cur is not None:
            mm, ss, ff = int(m_idx.group(1)), int(m_idx.group(2)), int(m_idx.group(3))
            # Standard Red Book CD audio: 75 frames per second
            cur.start_seconds = round(mm * 60.0 + ss + (ff / 75.0), 3)

    if cur is not None:
        entries.append(cur)

    # Compute per-track durations from adjacent INDEX 01 boundaries
    for i, entry in enumerate(entries):
        if not entry.title:
            entry.title = f"{album_title or 'Track'} #{entry.track_number:02d}"
        if i + 1 < len(entries) and entries[i + 1].audio_file == entry.audio_file:
            delta = max(0.0, entries[i + 1].start_seconds - entry.start_seconds)
            entry.duration_seconds = int(round(delta))
        elif total_duration is not None and total_duration > entry.start_seconds:
            entry.duration_seconds = int(round(total_duration - entry.start_seconds))

    return entries


def cue_entries_to_tracks(entries: List[CueTrackEntry]) -> List[Track]:
    """Convert parsed CUE entries into queue-ready Track objects."""
    tracks: List[Track] = []
    for e in entries:
        tracks.append(
            Track(
                title=f"{e.track_number:02d}. {e.title}",
                url=f"local://{e.audio_file}#t={e.start_seconds:.2f}",
                duration=e.duration_seconds,
                uploader=e.performer or "Local Album",
                stream_url_cache=e.audio_file,
            )
        )
    return tracks
