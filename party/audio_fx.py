# -*- coding: utf-8 -*-
"""
party/audio_fx.py — Local Soundboard PCM Overlays, Icecast HTTP Broadcast & YIN Karaoke Scorer
(Gen 6.0 Domain 3: Features 3.3, 3.5, 3.6).

Zero audio sample files, zero external CDNs, zero third-party APIs.
"""

from __future__ import annotations

import array
import asyncio
import math
import random
import functools
import struct
import threading
from collections import deque
from typing import Optional, Sequence

try:
    import numpy as _np  # type: ignore[import-not-found]
except ImportError:
    _np = None  # type: ignore[assignment]

PCM_SAMPLE_RATE = 48000
PCM_CHANNELS = 2
PCM_FRAME_BYTES = 3840  # 20 ms at 48 kHz, 16-bit stereo


# ── 3.3 Live Crowd Soundboard Overlays (Pure-Math Synthesized SFX) ────────────

SOUNDBOARD_PRESETS: tuple[str, ...] = (
    "airhorn",
    "applause",
    "drumroll",
    "ding",
    "bassdrop",
    "scratch",
)


def synthesize_sfx_pcm(sfx_name: str, sample_rate: int = PCM_SAMPLE_RATE) -> bytes:
    """
    Synthesize 16-bit stereo PCM bytes for crowd soundboard overlays purely via math
    (zero external audio files). Cached per preset + sample rate.
    """
    return _synthesize_sfx_pcm_cached(sfx_name.lower().strip(), int(sample_rate))


@functools.lru_cache(maxsize=16)
def _synthesize_sfx_pcm_cached(key: str, sample_rate: int = PCM_SAMPLE_RATE) -> bytes:
    if _np is not None:
        if key == "ding":
            dur = 0.45
            n = int(sample_rate * dur)
            t = _np.arange(n, dtype=_np.float32) / float(sample_rate)
            env = _np.exp(-5.5 * t)
            v = env * (
                0.45 * _np.sin(2.0 * math.pi * 880.0 * t)
                + 0.30 * _np.sin(2.0 * math.pi * 1760.0 * t)
                + 0.15 * _np.sin(2.0 * math.pi * 2640.0 * t)
            )
            s = _np.clip(_np.rint(v * 20000.0), -32768, 32767).astype("<i2")
            return _np.repeat(s, 2).tobytes()
        if key == "airhorn":
            dur = 0.65
            n = int(sample_rate * dur)
            t = _np.arange(n, dtype=_np.float32) / float(sample_rate)
            env = _np.minimum(1.0, t / 0.02) * _np.where(t < 0.50, 1.0, _np.maximum(0.0, (dur - t) / 0.15))
            raw = _np.zeros(n, dtype=_np.float32)
            for f in (392.0, 493.88, 587.33, 783.99):
                raw += _np.sin(2.0 * math.pi * f * t) + 0.35 * _np.sin(4.0 * math.pi * f * t)
            v = _np.tanh((raw / 4.0) * 1.8) * env
            s = _np.clip(_np.rint(v * 18000.0), -32768, 32767).astype("<i2")
            return _np.repeat(s, 2).tobytes()
        if key == "bassdrop":
            dur = 0.85
            n = int(sample_rate * dur)
            t = _np.arange(n, dtype=_np.float32) / float(sample_rate)
            freq = 160.0 * _np.exp(-2.1 * t) + 32.0
            phase = _np.cumsum(2.0 * math.pi * freq / float(sample_rate))
            v = _np.sin(phase) * _np.exp(-1.8 * t)
            s = _np.clip(_np.rint(v * 22000.0), -32768, 32767).astype("<i2")
            return _np.repeat(s, 2).tobytes()
        if key == "drumroll":
            dur = 0.90
            n = int(sample_rate * dur)
            t = _np.arange(n, dtype=_np.float32) / float(sample_rate)
            rng_np = _np.random.default_rng(1337)
            hit_rate = 10.0 + 18.0 * t
            pulse = _np.maximum(0.0, _np.sin(math.pi * hit_rate * t)) ** 6
            noise = rng_np.uniform(-1.0, 1.0, size=n).astype(_np.float32)
            tone = _np.sin(2.0 * math.pi * 190.0 * t)
            v = pulse * (0.65 * noise + 0.35 * tone) * _np.minimum(1.0, t / 0.25 + 0.3)
            s = _np.clip(_np.rint(v * 18000.0), -32768, 32767).astype("<i2")
            return _np.repeat(s, 2).tobytes()
        if key == "scratch":
            dur = 0.40
            n = int(sample_rate * dur)
            t = _np.arange(n, dtype=_np.float32) / float(sample_rate)
            freq = 650.0 + 480.0 * _np.sin(2.0 * math.pi * 7.5 * t)
            phase = _np.cumsum(2.0 * math.pi * freq / float(sample_rate))
            env = _np.sin(math.pi * t / dur)
            v = _np.tanh(_np.sin(phase) * 2.2) * env
            s = _np.clip(_np.rint(v * 16000.0), -32768, 32767).astype("<i2")
            return _np.repeat(s, 2).tobytes()
        dur = 1.0
        n = int(sample_rate * dur)
        t = _np.arange(n, dtype=_np.float32) / float(sample_rate)
        rng_np = _np.random.default_rng(42)
        env = _np.sin(math.pi * t / dur) * (0.6 + 0.4 * _np.sin(2.0 * math.pi * 9.0 * t))
        stereo = rng_np.uniform(-1.0, 1.0, size=(n, 2)).astype(_np.float32) * (env[:, None] * 14000.0)
        return _np.clip(_np.rint(stereo), -32768, 32767).astype("<i2").tobytes()

    if key == "ding":
        dur = 0.45
        n = int(sample_rate * dur)
        buf = array.array("h", [0] * (n * 2))
        for i in range(n):
            t = i / float(sample_rate)
            env = math.exp(-5.5 * t)
            v = env * (0.45 * math.sin(2 * math.pi * 880 * t) + 0.30 * math.sin(2 * math.pi * 1760 * t) + 0.15 * math.sin(2 * math.pi * 2640 * t))
            s = max(-32768, min(32767, int(v * 20000)))
            buf[2 * i] = s
            buf[2 * i + 1] = s
        return buf.tobytes()

    if key == "airhorn":
        dur = 0.65
        n = int(sample_rate * dur)
        buf = array.array("h", [0] * (n * 2))
        freqs = (392.0, 493.88, 587.33, 783.99)
        for i in range(n):
            t = i / float(sample_rate)
            env = min(1.0, t / 0.02) * (1.0 if t < 0.50 else max(0.0, (dur - t) / 0.15))
            raw = sum(math.sin(2 * math.pi * f * t) + 0.35 * math.sin(4 * math.pi * f * t) for f in freqs) / len(freqs)
            v = math.tanh(raw * 1.8) * env
            s = max(-32768, min(32767, int(v * 18000)))
            buf[2 * i] = s
            buf[2 * i + 1] = s
        return buf.tobytes()

    if key == "bassdrop":
        dur = 0.85
        n = int(sample_rate * dur)
        buf = array.array("h", [0] * (n * 2))
        phase = 0.0
        for i in range(n):
            t = i / float(sample_rate)
            freq = 160.0 * math.exp(-2.1 * t) + 32.0
            phase += 2.0 * math.pi * freq / sample_rate
            env = math.exp(-1.8 * t)
            s = max(-32768, min(32767, int(math.sin(phase) * env * 22000)))
            buf[2 * i] = s
            buf[2 * i + 1] = s
        return buf.tobytes()

    if key == "drumroll":
        dur = 0.90
        n = int(sample_rate * dur)
        buf = array.array("h", [0] * (n * 2))
        rng = random.Random(1337)
        for i in range(n):
            t = i / float(sample_rate)
            hit_rate = 10.0 + 18.0 * t
            pulse = max(0.0, math.sin(math.pi * hit_rate * t)) ** 6
            noise = rng.uniform(-1.0, 1.0)
            tone = math.sin(2 * math.pi * 190.0 * t)
            v = pulse * (0.65 * noise + 0.35 * tone) * min(1.0, t / 0.25 + 0.3)
            s = max(-32768, min(32767, int(v * 18000)))
            buf[2 * i] = s
            buf[2 * i + 1] = s
        return buf.tobytes()

    if key == "scratch":
        dur = 0.40
        n = int(sample_rate * dur)
        buf = array.array("h", [0] * (n * 2))
        phase = 0.0
        for i in range(n):
            t = i / float(sample_rate)
            freq = 650.0 + 480.0 * math.sin(2 * math.pi * 7.5 * t)
            phase += 2.0 * math.pi * freq / sample_rate
            env = math.sin(math.pi * t / dur)
            s = max(-32768, min(32767, int(math.tanh(math.sin(phase) * 2.2) * env * 16000)))
            buf[2 * i] = s
            buf[2 * i + 1] = s
        return buf.tobytes()

    # Default: applause (crowd clap bursts)
    dur = 1.0
    n = int(sample_rate * dur)
    buf = array.array("h", [0] * (n * 2))
    rng = random.Random(42)
    for i in range(n):
        t = i / float(sample_rate)
        env = math.sin(math.pi * t / dur) * (0.6 + 0.4 * math.sin(2 * math.pi * 9.0 * t))
        l_val = max(-32768, min(32767, int(rng.uniform(-1.0, 1.0) * env * 14000)))
        r_val = max(-32768, min(32767, int(rng.uniform(-1.0, 1.0) * env * 14000)))
        buf[2 * i] = l_val
        buf[2 * i + 1] = r_val
    return buf.tobytes()


def build_soundboard_amix_filter(sfx_name: str) -> str:
    """Return FFmpeg amix=inputs=2:duration=first:dropout_transition=0.2 overlay expression."""
    key = sfx_name.lower().strip()
    if key == "airhorn":
        src = "aevalsrc=0.25*sin(2*PI*392*t)+0.25*sin(2*PI*494*t)+0.25*sin(2*PI*587*t):d=0.6:s=48000:c=stereo"
    elif key == "bassdrop":
        src = "aevalsrc=0.4*sin(2*PI*(150*exp(-2*t)+35)*t)*exp(-2*t):d=0.8:s=48000:c=stereo"
    else:
        src = "aevalsrc=0.2*sin(2*PI*880*t)*exp(-5*t)+0.15*sin(2*PI*1760*t)*exp(-7*t):d=0.45:s=48000:c=stereo"
    return f"{src}[sfx];[0:a][sfx]amix=inputs=2:duration=first:dropout_transition=0.2[aout]"


class SoundboardOverlayQueue:
    """Per-guild queue of 20ms stereo PCM frames mixed additively onto active music playback."""

    def __init__(self) -> None:
        self._frames: deque[bytes] = deque(maxlen=200)  # up to 4 seconds queued

    def enqueue_sfx(self, sfx_name: str) -> int:
        """Synthesize SFX and enqueue its 20ms PCM frames. Returns frame count."""
        raw = synthesize_sfx_pcm(sfx_name)
        count = 0
        for off in range(0, len(raw), PCM_FRAME_BYTES):
            chunk = raw[off : off + PCM_FRAME_BYTES]
            if len(chunk) < PCM_FRAME_BYTES:
                chunk += b"\x00" * (PCM_FRAME_BYTES - len(chunk))
            self._frames.append(chunk)
            count += 1
        return count

    @property
    def pending_frames(self) -> int:
        return len(self._frames)

    def mix_into_frame(self, main_pcm: bytes) -> bytes:
        """Mix one 20ms soundboard frame additively into `main_pcm` with saturation guard."""
        try:
            sfx_chunk = self._frames.popleft()
        except IndexError:
            return main_pcm
        usable = min(len(main_pcm), len(sfx_chunk))
        usable = (usable // 2) * 2
        if usable < 2:
            return main_pcm
        a_main = array.array("h")
        a_sfx = array.array("h")
        a_main.frombytes(main_pcm[:usable])
        a_sfx.frombytes(sfx_chunk[:usable])
        for i in range(len(a_main)):
            mixed = a_main[i] + a_sfx[i]
            a_main[i] = 32767 if mixed > 32767 else (-32768 if mixed < -32768 else mixed)
        return a_main.tobytes() + (main_pcm[usable:] if usable < len(main_pcm) else b"")


# ── 3.5 Live Radio DJ Broadcast Studio (Chunked HTTP Icecast-Compatible) ──────

def make_streaming_wav_header(sample_rate: int = 48000, channels: int = 2, bits: int = 16) -> bytes:
    """Build a streaming RIFF/WAVE header (0xFFFFFFFF length) playable live in browsers & VLC."""
    byte_rate = sample_rate * channels * (bits // 8)
    block_align = channels * (bits // 8)
    return struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 0xFFFFFFFF, b"WAVE",
        b"fmt ", 16, 1, channels, sample_rate, byte_rate, block_align, bits,
        b"data", 0xFFFFFFFF,
    )


class GuildBroadcaster:
    """Per-guild local HTTP Icecast-compatible PCM broadcast fan-out hub."""

    def __init__(self, guild_id: int, station_name: str = "Music Bot V3 Live DJ") -> None:
        self.guild_id = guild_id
        self.station_name = station_name
        self.active: bool = False
        self._subscribers: set[asyncio.Queue[bytes]] = set()
        self._sub_lock = threading.Lock()
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    def start(self, station_name: Optional[str] = None, loop: Optional[asyncio.AbstractEventLoop] = None) -> None:
        if station_name:
            self.station_name = station_name
        self.active = True
        if loop is None:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None
        self._loop = loop

    def stop(self) -> None:
        self.active = False
        with self._sub_lock:
            subs = list(self._subscribers)
            self._subscribers.clear()
        for q in subs:
            try:
                if self._loop and self._loop.is_running():
                    self._loop.call_soon_threadsafe(self._enqueue_drop_oldest, q, b"")
                else:
                    self._enqueue_drop_oldest(q, b"")
            except Exception:
                pass

    def subscribe(self) -> asyncio.Queue[bytes]:
        q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=64)
        with self._sub_lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[bytes]) -> None:
        with self._sub_lock:
            self._subscribers.discard(q)

    @property
    def listener_count(self) -> int:
        with self._sub_lock:
            return len(self._subscribers)

    def push_pcm(self, pcm_bytes: bytes) -> None:
        """Thread-safe non-blocking PCM push from discord.py audio player thread."""
        if not self.active or not pcm_bytes:
            return
        with self._sub_lock:
            if not self._subscribers:
                return
            subs = list(self._subscribers)
        loop = self._loop
        try:
            if loop and loop.is_running():
                loop.call_soon_threadsafe(self._fanout_chunk, subs, pcm_bytes)
            elif loop is None:
                self._fanout_chunk(subs, pcm_bytes)
        except Exception:
            pass

    @classmethod
    def _fanout_chunk(cls, subs: list[asyncio.Queue[bytes]], chunk: bytes) -> None:
        for q in subs:
            cls._enqueue_drop_oldest(q, chunk)

    @staticmethod
    def _enqueue_drop_oldest(q: asyncio.Queue[bytes], chunk: bytes) -> None:
        if q.full():
            try:
                q.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            q.put_nowait(chunk)
        except asyncio.QueueFull:
            pass


# ── 3.6 Offline Karaoke Sing-Along Pitch Scorer (YIN Difference Function) ─────

def yin_detect_pitch(
    samples: Sequence[float],
    sample_rate: float = 8000.0,
    f_min: float = 70.0,
    f_max: float = 1000.0,
    threshold: float = 0.15,
) -> Optional[float]:
    """
    YIN Fundamental Frequency Estimator using Cumulative Mean Normalized Difference d'_t(τ):
        d_t(τ) = Σ_{j=0}^{W-1} (x[j] - x[j + τ])²
        d'_t(τ) = d_t(τ) / ((1/τ) · Σ_{j=1}^τ d_t(j))
    """
    n = len(samples)
    tau_min = max(2, int(sample_rate / f_max))
    tau_max = min(n // 2, int(sample_rate / f_min))
    if tau_max <= tau_min or n < tau_max * 2:
        return None

    w = n - tau_max
    diff = [0.0] * (tau_max + 1)
    for tau in range(1, tau_max + 1):
        acc = 0.0
        for j in range(w):
            d = samples[j] - samples[j + tau]
            acc += d * d
        diff[tau] = acc

    # Cumulative mean normalized difference function d'_t(τ)
    cmnd = [1.0] * (tau_max + 1)
    running_sum = 0.0
    for tau in range(1, tau_max + 1):
        running_sum += diff[tau]
        cmnd[tau] = (diff[tau] * tau / running_sum) if running_sum > 1e-12 else 1.0

    # Absolute threshold dip search
    best_tau = -1
    for tau in range(tau_min, tau_max):
        if cmnd[tau] < threshold:
            while tau + 1 < tau_max and cmnd[tau + 1] < cmnd[tau]:
                tau += 1
            best_tau = tau
            break

    if best_tau == -1:
        best_tau = min(range(tau_min, tau_max + 1), key=lambda t: cmnd[t])
        if cmnd[best_tau] > 0.45:
            return None

    # Parabolic interpolation around best_tau
    refined = float(best_tau)
    if tau_min < best_tau < tau_max:
        s0, s1, s2 = cmnd[best_tau - 1], cmnd[best_tau], cmnd[best_tau + 1]
        denom = s0 - 2.0 * s1 + s2
        if abs(denom) > 1e-12:
            refined = best_tau + max(-0.5, min(0.5, 0.5 * (s0 - s2) / denom))

    return round(sample_rate / refined, 2) if refined > 0 else None


def score_karaoke_pitch(
    f_mic: float,
    f_ref: float,
    sigma_cents: float = 35.0,
) -> tuple[float, float]:
    """
    Score vocal pitch accuracy in musical cents with Gaussian tolerance:
        Δ_cents = 1200 · log2(f_mic / f_ref)
        score   = 100 · exp(-Δ_cents² / (2·σ_c²))
    Returns (delta_cents, accuracy_percent).
    """
    if not (math.isfinite(f_mic) and math.isfinite(f_ref)) or f_mic <= 0.0 or f_ref <= 0.0:
        return (0.0, 0.0)
    # Fold octaves so singing an octave above/below reference still scores fairly
    ratio = f_mic / f_ref
    if not math.isfinite(ratio) or ratio <= 0.0:
        return (0.0, 0.0)
    while ratio > 1.5:
        ratio *= 0.5
    while ratio < 0.67:
        ratio *= 2.0
    delta_cents = 1200.0 * math.log2(ratio)
    score = 100.0 * math.exp(-(delta_cents * delta_cents) / (2.0 * sigma_cents * sigma_cents))
    return (round(delta_cents, 2), round(score, 2))


# Self-contained offline Browser Web Audio API Karaoke Pitch Scorer HTML (zero external CDNs)
KARAOKE_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>🎤 Offline Karaoke YIN Pitch Scorer</title>
<style>
  body{background:#0d1117;color:#e6edf3;font-family:system-ui,sans-serif;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0}
  .card{background:#161b22;border:1px solid #30363d;border-radius:16px;padding:2rem;max-width:480px;width:92%;text-align:center}
  h1{margin:0 0 .5rem;font-size:1.5rem} .sub{color:#8b949e;font-size:.9rem;margin-bottom:1.2rem}
  .big{font-size:3rem;font-weight:700;color:#58a6ff;margin:.5rem 0}
  .meter{background:#21262d;border-radius:99px;height:14px;overflow:hidden;margin:1rem 0}
  .bar{height:100%;width:0%;background:linear-gradient(90deg,#f85149,#f0a500,#3fb950);transition:width .1s}
  button,select{background:#5865f2;color:#fff;border:none;border-radius:8px;padding:.7rem 1.2rem;font-size:1rem;cursor:pointer;margin:.3rem}
  select{background:#21262d;border:1px solid #30363d}
</style>
</head>
<body>
<div class="card">
  <h1>🎤 Offline Karaoke Pitch Scorer</h1>
  <div class="sub">100% Local Browser Web Audio API · YIN Difference Function d'<sub>t</sub>(&tau;)</div>
  <label>Reference Note:
    <select id="ref">
      <option value="261.63">C4 (261.6 Hz)</option>
      <option value="293.66">D4 (293.7 Hz)</option>
      <option value="329.63">E4 (329.6 Hz)</option>
      <option value="392.00">G4 (392.0 Hz)</option>
      <option value="440.00" selected>A4 (440.0 Hz)</option>
    </select>
  </label>
  <div class="big" id="score">0%</div>
  <div id="freq">Mic: — Hz · Δ: — cents</div>
  <div class="meter"><div class="bar" id="bar"></div></div>
  <button id="btn">🎙️ Start Mic Pitch Tracking</button>
</div>
<script>
function yinPitch(buf, sr){
  const tauMin=Math.floor(sr/1000), tauMax=Math.min(Math.floor(buf.length/2), Math.floor(sr/70));
  const w=buf.length-tauMax, diff=new Float32Array(tauMax+1), cmnd=new Float32Array(tauMax+1);
  let sum=0; cmnd[0]=1;
  for(let t=1;t<=tauMax;t++){
    let acc=0; for(let j=0;j<w;j++){const d=buf[j]-buf[j+t]; acc+=d*d;}
    diff[t]=acc; sum+=acc; cmnd[t]=sum>1e-9?(acc*t/sum):1;
  }
  let best=-1;
  for(let t=tauMin;t<tauMax;t++){if(cmnd[t]<0.15){while(t+1<tauMax&&cmnd[t+1]<cmnd[t])t++; best=t; break;}}
  return best>0?(sr/best):0;
}
let activeTimer=null, activeCtx=null, activeStream=null;
function stopKaraoke(){
  if(activeTimer){clearInterval(activeTimer);activeTimer=null;}
  if(activeCtx){activeCtx.close().catch(()=>{});activeCtx=null;}
  if(activeStream){activeStream.getTracks().forEach(t=>t.stop());activeStream=null;}
  document.getElementById('btn').textContent='🎙️ Start Mic Pitch Tracking';
}
document.getElementById('btn').onclick=async()=>{
  if(activeTimer){stopKaraoke();return;}
  try{
    activeStream=await navigator.mediaDevices.getUserMedia({audio:true});
    activeCtx=new (window.AudioContext||window.webkitAudioContext)();
    const src=activeCtx.createMediaStreamSource(activeStream), an=activeCtx.createAnalyser();
    an.fftSize=2048; src.connect(an);
    const buf=new Float32Array(an.fftSize);
    document.getElementById('btn').textContent='⏹️ Stop Mic Pitch Tracking';
    activeTimer=setInterval(()=>{
      if(!activeCtx)return;
      an.getFloatTimeDomainData(buf);
      const f=yinPitch(buf,activeCtx.sampleRate), fRef=parseFloat(document.getElementById('ref').value);
      if(f>0){
        let r=f/fRef; while(r>1.5)r*=0.5; while(r<0.67)r*=2;
        const cents=1200*Math.log2(r), sc=100*Math.exp(-(cents*cents)/(2*35*35));
        document.getElementById('score').textContent=sc.toFixed(0)+'%';
        document.getElementById('freq').textContent=`Mic: ${f.toFixed(1)} Hz · Δ: ${cents.toFixed(1)} cents`;
        document.getElementById('bar').style.width=sc.toFixed(1)+'%';
      }
    },80);
  }catch(e){stopKaraoke();}
};
</script>
</body>
</html>"""


__all__ = [
    "GuildBroadcaster",
    "KARAOKE_HTML",
    "SOUNDBOARD_PRESETS",
    "SoundboardOverlayQueue",
    "build_soundboard_amix_filter",
    "make_streaming_wav_header",
    "score_karaoke_pitch",
    "synthesize_sfx_pcm",
    "yin_detect_pitch",
]
