# 🎵 Music Bot Gen 6.0

> **Zero-Third-Party Enterprise Discord Music & Audio Automation Ecosystem** — 168 Gen 6.0 Capabilities across 9 Domains: Next-Gen Local FFmpeg Psychoacoustic DSP, Offline Algorithmic Music Intelligence & Local ML, Party Gamification & Glicko-2 Tournaments, Enterprise Governance & Multi-Zone Audio, 100% Offline PWA Web Dashboard v3 (WebGL + CQT + LUFS), Local Media Storage & `.mbotpkg` Archival, High-Availability Self-Healing Runtime, **LocalFlow** (Offline n8n-Class Visual Node Automation Engine), and an Applied Mathematical Optimization Core — backed by **924 Automated Tests (100% Pass Rate)**, **0 Static Analysis Errors**, and **9-Language Localization**.

[![Python](https://img.shields.io/badge/Python-3.12%2B-blue?logo=python&logoColor=white)](https://python.org)
[![discord.py](https://img.shields.io/badge/discord.py-2.7.1%2B-5865F2?logo=discord&logoColor=white)](https://github.com/Rapptz/discord.py)
[![Tests](https://img.shields.io/badge/Tests-924%20Passed%20(100%25)-success?logo=pytest&logoColor=white)](tests/)
[![Locales](https://img.shields.io/badge/i18n-9%20Languages%20(317%20Keys)-orange?logo=translate&logoColor=white)](locales/)
[![Audio](https://img.shields.io/badge/Audio-Pure%20FFmpeg%20%2B%20Local%20DSP-red?logo=ffmpeg&logoColor=white)](dsp/)
[![Database](https://img.shields.io/badge/Database-MySQL%208.0%2B%20%2B%20SQLite%20WAL-4479A1?logo=mysql&logoColor=white)](core/database.py)
[![Automation](https://img.shields.io/badge/LocalFlow-Offline%20DAG%20Engine-8A2BE2)](localflow/)
[![Docker](https://img.shields.io/badge/Docker-Ready-2496ED?logo=docker&logoColor=white)](Dockerfile)
[![License](https://img.shields.io/badge/License-MIT-green.svg)](https://opensource.org/licenses/MIT)

---

## 🚀 The Generational Leap: Gen 1.0 ➔ Gen 6.0

Music Bot Gen 6.0 evolves the Gen 5.0 foundation into a completely self-contained, zero-cloud-AI, zero-CDN audio intelligence and automation platform:

| Architecture Domain | Gen 1.0–3.0 | Gen 4.0 | Gen 5.0 | **Gen 6.0 (Current)** |
|---|---|---|---|---|
| **Audio Sources & Storage** | YouTube + Spotify | + SoundCloud & Bandcamp | + 24/7 Web Radio + Podcast RSS | **+ Local Lossless Media Library (`POST /api/v1/storage/upload`), Multi-Track Voice Recorder, `.cue`/ID3v2/FLAC/Vorbis Parsers, Rabin-Karp Chunk Deduplication, Dead-Link Auto-Healer** |
| **Audio DSP Engine** | Volume + 18 FX | + 4-Band EQ + EBU R128 | + Vocal Mid-Side, Spatial, Remaster, Gapless | **+ 19 Psychoacoustic FFmpeg DSP Engines (`dsp/`): Beatmatch Tempo Blending, Smart Voice Ducking, Nightmode Compander, 7.1 HRIR Surround, 10-Band Parametric EQ, Lo-Fi Tape/Vinyl, Chebyshev Bass Exciter, Binaural Beats, De-Esser, True-Peak Limiter & More** |
| **Music Intelligence & ML** | None / History | YouTube Radio Autoplay | + 1h TTL Autoplay Cache | **+ 14 Local ML Engines (`intelligence/`): Constellation Audio Fingerprinting, Mood/Energy Mahalanobis Clustering, Markov + PageRank, Camelot Key & BPM Advisor, Viterbi HMM Chord Detection, DR Score, Foote Novelty Segmentation, SVD/ALS Collaborative Filtering, Thompson Sampling/UCB1** |
| **Social & Party Modes** | None | Voice Democracy | + Blind Music Quiz | **+ 12 Party/Social Systems (`party/`): Pass-the-Aux FSM, Tournament Brackets & Glicko-2 Ratings, Soundboard `amix` Overlays, Quadratic & Schulze Condorcet Voting, LAN Icecast DJ Broadcast, Browser Karaoke YIN Pitch Scorer, Time Capsule, Badges, Hype Meter, Mystery DJ** |
| **Governance & Multi-Zone** | Basic DJ Role | Voice Voting | Clean Board + Scheduler | **+ 11 Enterprise Governance Systems (`governance/`): Multi-Zone Audio Mirroring, Curfews & Quiet Hours, 64-Bit Bitwise RBAC, Merkle Hash-Chained Audit Log, Smart Follow-Me Migration, Aho-Corasick Regex Blacklist, Metered Egress Quotas, WDRR Fair Airtime, `/djset panic`, Stage Auto-Speaker** |
| **Web Dashboard** | `/health` / REST | Offline Player v1 | Offline v2 + Canvas Spectrum | **Offline PWA v3 (`dashboard/`): Service Worker (`sw.js`) + `ETag`/`304`, Peak Waveform Seekbar, 3D WebGL Shaders, Multi-Guild Tabs, Dual-Deck DJ Mixer, Theme Designer, CQT Musical Spectrum, Catmull-Rom Automation Curves, `Ctrl+K` Palette, Broadcast LUFS & Lissajous Goniometer** |
| **Workflow Automation** | None | None | Cron Scheduler | **LocalFlow (`localflow/`): 40-Feature Offline n8n-Class Visual DAG Engine (Kahn Topological Sort, Canvas/SVG Editor, Sandboxed AST Expressions, HMAC-SHA256 Webhooks, NOAA Solar Triggers, Saga Compensation & DLQ, AES-GCM Secrets Vault)** |
| **Math & Performance Core** | Basic LRU | 10 Watchdogs | MySQL Pool + 11 Watchdogs | **40-Feature Applied Math Core (`core/math_engine.py`) + 12-Feature HA Runtime (`core/ha_runtime.py`): Kalman Latency Filter, Anti-Windup PID, W-TinyLFU + Count-Min Sketch, Bloom/Cuckoo/HLL, Welford/CUSUM, Shared-Memory IPC, AIMD Bitrate Steering, Double-Buffered FFmpeg Handover, Graceful Drain** |
| **Automated Testing** | ~200 tests | 679 tests | 863 tests | **924 Automated Tests (22 suites, 100% pass) + 0 Pyrefly Warnings/Errors + 0 Flake8 Errors** |

---

## ✨ Gen 6.0 — 9-Domain Capability Overview (168 Features)

| Domain | Module(s) | Count | Key Capabilities |
|:---:|---|:---:|---|
| **1. Psychoacoustic DSP** | [`dsp/`](dsp/) | 19 | Beatmatch tempo blending, voice-activity DJ ducking, nightmode compander, 7.1 HRIR surround, 10-band parametric EQ, physical Lo-Fi tape/vinyl modeling, Chebyshev bass exciter, binaural beats, de-esser, Bauer crossfeed, true-peak limiter, acoustic environments, formant shifting, de-hum, sidechain, loudness contour, phase correlation, rumble filter, A/B compare, and denoiser. |
| **2. Local Music AI & ML** | [`intelligence/`](intelligence/) | 14 | Perceptual spectrogram fingerprinting & deduplication, 3D acoustic mood/energy clustering, Markov + PageRank recommendations, Camelot harmonic mixing advisor, Viterbi HMM chord detection, Dynamic Range (DR) crest-factor grading, Foote checkerboard structure segmentation, 2-Opt DJ Flow sort, Damerau-Levenshtein + TF-IDF typo resolver, SVD/ALS collaborative filtering, and Thompson Sampling/UCB1 autoplay. |
| **3. Party & Gamification** | [`party/`](party/), [`quiz/`](quiz/), [`radio/`](radio/) | 12 | Pass-the-Aux turn FSM, Blind Music Quiz 2.0 (steal mode, trick filters, single-elimination brackets), Glicko-2 skill ratings, live crowd soundboard overlays, Quadratic & Schulze Condorcet ranked-choice voting, LAN HTTP Icecast DJ broadcast (`/stream/{id}`), Web Audio YIN karaoke pitch scorer (`/karaoke`), Time Capsule, listening badges, Crowd Hype Meter, and Mystery DJ blind queue mode. |
| **4. Governance & Multi-Zone** | [`governance/`](governance/) | 11 | Multi-zone simultaneous channel audio mirroring, time-based curfews & quiet hours, 64-bit bitwise RBAC matrix, immutable SHA-256 Merkle hash-chained security audit log, hysteresis-guarded Smart Follow-Me migration, Aho-Corasick O(n) blacklist, metered egress quotas, WDRR fair airtime policing, `<50ms` emergency panic killswitch with snapshot restore, and Stage Channel auto-speaker/topic manager. |
| **5. Offline Web Dashboard v3** | [`dashboard/`](dashboard/) | 10 | Interactive 128-bin peak waveform seekbar (+ Discord Unicode micro-waveforms), installable offline-first PWA (`sw.js`, `manifest.json`, `ETag`/`304`), 60 FPS 3D WebGL visualizers, multiplexed multi-guild tab manager, equal-power dual-deck DJ mixer, WYSIWYG embed theme designer, Constant-Q Transform (CQT) musical spectrum, Catmull-Rom spline automation curves, `Ctrl+K` fuzzy command palette (WCAG AA), and ITU-R BS.1770 LUFS + Lissajous stereo goniometer. |
| **6. Recording & Local Storage** | [`storage/`](storage/) | 10 | Multi-track voice session recorder, chunked lossless media library uploader (`POST /api/v1/storage/upload`), 15s checkpoint long-form podcast/audiobook resume, automatic FFmpeg silence-based chapter detection, pure-Python ID3v2/FLAC/Vorbis binary tag parser, 75-fps `.cue` sheet splitter, SHA-256 GFS automated backups with `.meta.json` sidecars, Rabin-Karp variable-chunk deduplication store, `.mbotpkg` portable server export/import bundles, and dead-link queue auto-healer. |
| **7. HA & Self-Healing Runtime** | [`core/ha_runtime.py`](core/ha_runtime.py), [`core/cluster.py`](core/cluster.py), [`core/nlu.py`](core/nlu.py) | 12 | Zero-copy `SharedMemory`/`mmap` IPC audio cache, AIMD adaptive voice bitrate steering, active-active multi-worker MySQL `SKIP LOCKED` cluster scheduler, live cog hot-reload, power-of-2 zero-GC ring buffers, `EPHEMERAL_MODE` diskless ramdisk mode, RFC 3550 UDP jitter buffer tuning, local authenticated playback webhooks, 9-language Unicode-aware offline Regex NLU, contextual query entity resolver, double-buffered predictive FFmpeg handover, and graceful rolling drain (`/djset drain`). |
| **8. LocalFlow Automation** | [`localflow/`](localflow/), [`dashboard/static/js/localflow_editor.js`](dashboard/static/js/localflow_editor.js) | 40 | Full offline n8n-class visual DAG workflow orchestrator: Kahn topological sort + cycle guard, `requestAnimationFrame` Canvas/SVG node editor, live WS execution token pulses, zero-polling Discord/acoustic/cron/NOAA solar/HMAC-SHA256 webhook triggers, sandboxed AST expression evaluator (`{{ $json.track.bpm > 130 }}`), IF/Switch/Batch/Merge/CEP window/idempotency/token-bucket nodes, Saga compensator + DLQ, AES-GCM `ScopedSecretsVault`, and 1-click workflow templates. |
| **9. Math Optimization Core** | [`core/math_engine.py`](core/math_engine.py), [`core/math_signal.py`](core/math_signal.py), [`core/math_structures.py`](core/math_structures.py), [`core/math_optimization.py`](core/math_optimization.py) | 40 | Pure-Python mathematical engine accelerating Domains 1–8: 1D/2D Kalman latency/drift filter, anti-windup PID controller, W-TinyLFU + 4-bit Count-Min Sketch, Bloom & Cuckoo filters, HyperLogLog cardinality, Welford online variance, CUSUM & MAD Z-score drift detection, Shannon/Gini-Simpson queue diversity, Wilson/Bayesian ranking, Consistent Hashing ring, Simulated Annealing + 2-Opt DJ Flow, Kahan compensated summation, and more. |

---

## 📁 Project Architecture

The Gen 6.0 codebase is modularly organized into **33 cogs** (14 standard + 19 feature packages), **25 core services**, **6 dedicated Gen 6.0 subsystem packages**, **22 automated test suites**, and **9 localized string catalogues**:

```text
music-bot-v3/
├── main.py                     # Bot entrypoint, 33 cogs loader, 12 background watchdogs
├── config.py                   # Centralized environment & runtime configuration (.env)
├── webserver.py                # aiohttp REST API v1, WebSockets, LAN Icecast /stream/{id}, /karaoke
├── Dockerfile & docker-compose # Production container builds (Python 3.12-slim + FFmpeg + Node.js)
├── render.yaml                 # One-click Render.com web service blueprint
│
├── dsp/                        # Gen 6.0 Domain 1: Psychoacoustic & Local FFmpeg DSP (5 modules)
│   ├── cog.py                  # /dsp group (22 subcommands: beatmatch, eq10, lofi, surround, ...)
│   ├── filters.py              # FFmpeg filtergraph synthesis (compander, biquads, Chebyshev, binaural)
│   ├── math_ops.py             # Autocorrelation BPM, smoothstep, biquad coefficients, phase correlation
│   ├── pcm_engine.py           # Zero-latency local PCM processor & NumPy-accelerated math
│   └── voice_ducker.py         # Exponential attack/release DJ auto-talkover gain envelope
│
├── intelligence/               # Gen 6.0 Domain 2: Algorithmic Music Intelligence & Local ML (3 modules)
│   ├── spectral.py             # Constellation fingerprinting, Chroma LUT, Viterbi chords, DR score, Foote novelty
│   ├── queue_ai.py             # Mahalanobis mood clustering, 2-Opt DJ Flow, fuzzy typo index
│   └── recommender.py          # Markov + PageRank, Truncated SVD/ALS, Thompson Sampling / UCB1 bandit
│
├── party/                      # Gen 6.0 Domain 3: Voice Gamification & Party Modes (3 modules)
│   ├── audio_fx.py             # NumPy-vectorized soundboard synthesizer, LAN Icecast broadcaster, YIN pitch scorer
│   ├── modes.py                # Pass-the-Aux FSM, Crowd Hype Meter, Mystery DJ blind queue
│   └── voting.py               # Quadratic voting engine, Schulze Condorcet beatpath, Glicko-2 ratings
│
├── governance/                 # Gen 6.0 Domain 4: Enterprise Governance & Multi-Zone (3 modules)
│   ├── policies.py             # Curfew/quiet-hours rules, Aho-Corasick O(n) blacklist, WDRR airtime, egress quotas
│   ├── rbac_audit.py           # 64-bit bitwise RBAC matrix & SHA-256 Merkle hash-chained audit log
│   └── voice_ops.py            # Multi-zone audio mirroring, Smart Follow-Me migration, Panic killswitch, Stage manager
│
├── storage/                    # Gen 6.0 Domain 6: Recording, Media Library & Archival (3 modules)
│   ├── archival.py             # GFS backups + .meta.json sidecars, .mbotpkg bundle export/import, dead-link healer
│   ├── chunk_store.py          # Rabin-Karp rolling-hash variable-chunk deduplicated store
│   └── parsers.py              # Pure-Python ID3v2/FLAC/Vorbis tag parser, 75-fps .cue parser, multi-track recorder
│
├── localflow/                  # Gen 6.0 Domain 8: Offline Visual DAG Automation Engine (6 modules)
│   ├── engine.py               # Kahn topological sort DAG executor, asyncio.TaskGroup, Saga compensator, DLQ
│   ├── expressions.py          # Sandboxed AST expression evaluator & AES-GCM ScopedSecretsVault
│   ├── models.py               # Workflow, Node, Edge, ExecutionTrace & DLQ models
│   ├── nodes.py                # IF, Switch, Filter, Batch, Merge, DSP, Queue, Discord & DB nodes
│   ├── templates.py            # Built-in 1-click LocalFlow workflow templates
│   └── triggers.py             # EventBus, Cron/NOAA solar triggers, LRU TokenBucket/CEP/Idempotency guards
│
├── dashboard/                  # Gen 6.0 Domain 5: Offline PWA Web Dashboard v3 (7 Python + static assets)
│   ├── audio_visuals.py        # 128-bin peak waveforms, CQT spectrum, Catmull-Rom curves, LUFS/Lissajous
│   ├── cog.py                  # /dashboard command
│   ├── pwa.py                  # Offline manifest.json, Service Worker (sw.js), inline SVG icon
│   ├── routes.py               # REST API v1 + LocalFlow + Storage routes with ETag / 304 Not Modified
│   ├── service.py              # Multi-guild state aggregation, theme/automation persistence, preset CRUD
│   ├── templates.py            # Self-contained offline HTML/CSS/JS loader
│   ├── websocket.py            # Multiplexed /ws/dashboard state + LocalFlow execution pulse broadcaster
│   └── static/                 # Offline CSS + Vanilla JS (app.js, equalizer.js, visualizer.js, visuals_v3.js, studio_v3.js, localflow_editor.js)
│
├── cogs/                       # 14 Standard Discord Slash Cogs
│   ├── music.py                # /play, /playnext, /playfile, /search, /pause, /resume, /skip, /stop, /nowplaying, /grab
│   ├── queue_cog.py            # /queue, /shuffle, /voteskip, /voteshuffle, /voteclear, /undo, /jump, /begin, /commit, /rollback
│   ├── effects.py              # /volume, /effects, /effects_list, /effects_clear, /quality
│   ├── playback_cog.py         # /speed, /pitch, /crossfade, /silencetrim, /replaygain, /gapless, /chimes, /playbackinfo
│   ├── favorites.py            # /favorite add, list, play, remove
│   ├── bookmark_cog.py         # /bookmark save, load, list, delete
│   ├── presets_cog.py          # /preset load, save, list, delete
│   ├── theme_cog.py            # /theme, /themeinfo (Classic, Spotify, Minimal, Glass)
│   ├── sleep_timer_cog.py      # /sleep, /sleepstatus
│   ├── language_cog.py         # /language, /languageinfo (9 languages)
│   ├── analytics_cog.py        # /analytics + mixguide, chords, drscore, recommend, dedupe, intelligence, timecapsule, badges, trending
│   ├── health_cog.py           # /health, /cacheinfo
│   ├── info.py                 # /history, /stats, /botstats, /help
│   └── admin.py                # /djset (role, rbac, audit, blacklist, panic, multizone, followme, quota, stage, record, backup, exportpkg, importpkg, drain, hotreload), /requestchannel, /autoresume
│
├── Feature Packages (18 isolated cogs)
│   ├── autoplay/               # Smart Autoplay (OrderedDict LRU + inflight coalescing + Thompson Sampling)
│   ├── chapters/               # Video chapters parser + FFmpeg silence segmentation + dropdown jump
│   ├── equalizer/              # 4-Band Studio EQ (/equalizer, /eq)
│   ├── loop_ab/                # Loop A-B segment repeat (/loopab, /loopab_off)
│   ├── loudnorm/               # EBU R128 loudness normalization (/loudnorm)
│   ├── lyrics/                 # Synced WebVTT/SRT lyrics (/lyrics)
│   ├── pan/                    # Pan & stereo soundstage widening (/pan, /stereowide)
│   ├── playlist/               # Relational Multi-Playlist manager (/playlist)
│   ├── podcast/                # Native RSS XML podcast engine with inflight coalescing (/podcast)
│   ├── quiz/                   # Blind Music Quiz 2.0 + Tournament + Glicko-2 + Party commands (/quiz)
│   ├── radio/                  # 24/7 Curated Web Radio + Watchdog + LAN DJ Broadcast (/radio)
│   ├── remaster/               # Clarity & sub-harmonic remaster (/remaster, /clarity)
│   ├── scheduler/              # Music Alarms, Curfews & LocalFlow CLI triggers (/schedule)
│   ├── seek/                   # Hot-reload seeking (/seek, /forward, /rewind, /replay)
│   ├── sources/                # MultiSourceRouter (YouTube, Spotify, SoundCloud, Bandcamp) + /scsearch
│   ├── spatial/                # Spatial 3D & binaural virtualizer (/spatial)
│   └── vocal/                  # Mid-Side vocal remover & acapella isolator (/vocal)
│
├── core/                       # 25 Core Audio, Database, Math, HA & Stability Services
│   ├── audio.py                # AudioEffectsProcessor (unified Studio + Gen 6.0 FFmpeg pipeline)
│   ├── audio_backend.py        # FFmpegBackend play/stop abstractions
│   ├── circuit_breaker.py      # 3-state circuit breaker with Expected exception protection
│   ├── cluster.py              # Active-active MySQL SKIP LOCKED worker leases & heartbeats
│   ├── database.py             # Async MySQL 8.0+ pool (aiomysql) + deadlock retry + SQLite WAL dual-write
│   ├── fast_json.py            # High-speed JSON wrapper (orjson fast path + stdlib fallback)
│   ├── ffmpeg_pool.py          # Pre-warmed FFmpeg process pool + predictive handover
│   ├── gateway_monitor.py      # Kalman-filtered Gateway latency monitor (A–F grades & jitter)
│   ├── ha_runtime.py           # SharedMemory IPC cache, AIMD bitrate, ring buffers, RFC 3550 jitter, drain
│   ├── i18n.py                 # 9-Language localization engine (317 keys, 100% parity)
│   ├── lru_cache.py            # W-TinyLFU / LRU caches with automatic memory pressure eviction
│   ├── math_engine.py          # MathOptimizationHub facade (40 applied math primitives)
│   ├── math_optimization.py    # Simulated Annealing, 2-Opt, Consistent Hashing, Wilson/Bayesian ranking
│   ├── math_signal.py          # Kalman filter, anti-windup PID, Welford, CUSUM/MAD, Kahan summation
│   ├── math_structures.py      # Count-Min Sketch, Bloom/Cuckoo filters, HyperLogLog, Shannon/Gini entropy
│   ├── media_cache.py          # Background thumbnail prewarming & metadata TTL cache
│   ├── metrics.py              # Online Welford runtime metrics collector
│   ├── nlu.py                  # 9-language Unicode-aware Regex NLU + contextual entity resolver
│   ├── player.py               # GuildPlayer — fair-share/WDRR queue, locks, undo stack, DSP state
│   ├── self_test.py            # Startup self-test suite
│   ├── spotify.py              # Parallel Spotify track/album/playlist resolver
│   ├── stability.py            # 3-tier Exception taxonomy, DeadTaskWatchdog, MemoryLeakDetector
│   ├── startup_validator.py    # Pre-login environment, FFmpeg, Opus, DAVE & DB validator
│   ├── validator.py            # 7-stage URL and query safety validator
│   └── youtube.py              # yt-dlp wrapper with dedicated bounded ThreadPoolExecutor & O(1) LRU
│
├── locales/                    # 9 Languages × 317 keys (100% parity): de, en, es, fr, ja, ko, ru, th, zh_cn
├── models/                     # Enums, Track, and ServerConfig dataclasses
├── tests/                      # 22 Test suites, 924 Automated Tests (100% pass rate)
└── utils/                      # Embeds (32-segment progress bar), CleanBoardControlView, Views, ColorThief
```

---

## 🖼 Discord UI Experience

### 1. Now Playing Embed & 32-Segment Progress Bar

```text
🎵  Awesome Song Title — Example Artist Official MV         [thumbnail]
🔵  Example Channel

⏱ Duration        👁 Views          📋 In Queue
3:31               1.3M              0 tracks

👤 Requested by    🔁 Loop           🔊 Volume
@Username          Loop: Off         100%

▶️ Progress
▶️ [──────●](url)────────────────────── [0:58/3:31] 🔉

──────────────────────────────────────────────────────────
[bot avatar]  Music Bot Gen 6.0  •  Now Playing
```

- **Two-Tone 32-Segment Progress Bar:** Auto-refreshes every **7 seconds**, with dynamic dominant-color extraction from cover art (`ColorThief`) and optional Unicode peak micro-waveforms (`▂▃▅▆▇██▇▆▅▃`).
- **Dual-Row Interactive Controls (`MusicControlView`):** 10 instant buttons for Pause/Resume, Skip, Loop Mode, Shuffle, Stop (non-destructive), `-15s`/`+15s` seek, `-10%`/`+10%` volume, and Favorite.
- **Clean Board Channel Mode (`CleanBoardControlView`):** Single-message pinned player board with serialized update locks (`_board_lock`) and automatic query cleanup.
- **Mystery DJ & Hype Meter:** Optionally masks requester identity until reveal (`/quiz mysterydj`) and dynamically shifts embed accents as crowd hype climbs (`/quiz hype`).

---

## 🎧 Multi-Source Audio Engine & VPS Anti-Bot Hardening

```mermaid
graph LR
    User["/play / /radio / /podcast / Upload"] --> Router["MultiSourceRouter"]
    Router -->|YouTube URL / Search| YTDLP["YouTube Engine (yt-dlp + Dedicated Pool)"]
    Router -->|Spotify Track / Album / Playlist| Spotify["Spotify Parallel Resolver"]
    Router -->|SoundCloud / Bandcamp| Native["Native Extractors"]
    Router -->|24/7 Web Radio| Radio["Radio Engine & Stall Watchdog"]
    Router -->|Podcast RSS XML| Podcast["Podcast RSS Parser (Inflight Coalesced)"]
    Router -->|Local Lossless Library| Storage["Local Storage + .cue / ID3v2 / FLAC"]
    Spotify --> YTDLP
    YTDLP --> DSP["Gen 6.0 Studio & Psychoacoustic DSP Pipeline"]
    Native --> DSP
    Radio --> DSP
    Podcast --> DSP
    Storage --> DSP
    DSP --> IPC["SharedMemory IPC / Double-Buffered Handover"]
    IPC --> Discord["Discord Voice (DAVE E2EE + Multi-Zone Mirror)"]
```

### 🛡️ Cloud / VPS Anti-Bot & Voice Resilience

- **Base64 Cookie Injection (`YTDL_COOKIES_B64`) & Cookie File (`YTDL_COOKIE_FILE`):** Pass Netscape `cookies.txt` via file or environment variable (ideal for Render, Docker, and cloud panels).
- **PO-Token (`YTDL_PO_TOKEN`) & Optional Proxy (`YTDL_PROXY`):** Bypass YouTube 429 / bot checks on datacenter IPs.
- **Safe Player Clients & Transient Auto-Retry:** Automatically strips tracking params (`?si=...`), filters incompatible `ANDROID_VR`/`VISIONOS` clients, and retries transient YouTube errors cleanly.
- **DAVE E2EE Pinned Stability:** Pins `davey==0.1.4` for `discord.py>=2.7.1` to prevent silent voice drops during DAVE E2EE transitions.

---

## 🌐 Native Offline Web Dashboard v3 (PWA) & LocalFlow Visual Editor

Served directly from the bot's internal `aiohttp` server (`WEB_HOST:WEB_PORT`, default `http://localhost:8080`) with **zero external CDNs**:

- **Installable Offline PWA:** Self-hosted [`/manifest.json`](dashboard/pwa.py), [`/sw.js`](dashboard/pwa.py), and [`/icon.svg`](dashboard/pwa.py) with `ETag` + `If-None-Match` (`304 Not Modified`) caching.
- **Audio Visuals & Mastering Suite:** 128-bin Peak Waveform Seekbar, 60 FPS 3D WebGL Shaders, Constant-Q Transform (CQT) musical spectrum, ITU-R BS.1770 LUFS loudness meter, and Lissajous stereo phase goniometer.
- **Studio Tools:** Equal-power Dual-Deck DJ Mixer, Catmull-Rom spline automation curve editor, WYSIWYG Embed Theme Designer, and `Ctrl+K` / `Cmd+K` Fuzzy Command Palette (WCAG AA).
- **LocalFlow Visual Node Editor:** Drag-and-drop HTML5 Canvas/SVG workflow builder (`requestAnimationFrame` + viewport-clamped grid) with live WebSocket execution token pulses, sandboxed `{{ $json.* }}` expressions, HMAC-SHA256 webhooks, and 1-click templates.

### 📡 Key REST API & Streaming Endpoints

All `/api/v1/*` endpoints support Bearer token authentication via `API_SECRET` (`Authorization: Bearer <token>` or `?token=<secret>`).

| Method | Endpoint | Description |
|:---:|---|---|
| `GET` | `/`, `/dashboard`, `/manifest.json`, `/sw.js`, `/icon.svg` | Offline PWA Dashboard v3 UI & assets (`ETag`/`304`) |
| `GET` | `/health`, `/status`, `/ready` | Health, full status snapshot & Kubernetes/Docker readiness probes |
| `WS` | `/ws/dashboard`, `/ws/stats` | Multiplexed multi-guild state, LocalFlow pulses & telemetry streams |
| `GET` | `/stream/{id}`, `/karaoke` | LAN HTTP Icecast DJ Broadcast stream & browser YIN Karaoke Pitch Scorer |
| `GET` | `/api/v1/guild/{id}/state`, `/lyrics`, `/waveform`, `/telemetry` | Playback state, synced lyrics, 128-bin waveform & LUFS/CQT telemetry |
| `POST` | `/api/v1/guild/{id}/pause`, `/resume`, `/skip`, `/volume`, `/seek`, `/loop`, `/effects`, `/equalizer` | Full remote playback & DSP control |
| `POST/GET` | `/api/v1/guild/{id}/theme`, `/automation`, `/presets` | Visual embed theme, Catmull-Rom curves & preset CRUD |
| `POST/DELETE` | `/api/v1/guild/{id}/queue/add`, `/move`, `/{index}`, `/clear`, `/shuffle` | Atomic queue mutations |
| `POST/GET` | `/api/v1/storage/upload`, `/api/v1/storage/library` | Chunked lossless media library upload & browser |
| `POST` | `/api/v1/guild/{id}/trigger` | Local authenticated webhook trigger (Home Assistant / Stream Deck) |
| `GET/POST` | `/api/v1/flow/templates`, `/{id}/list`, `/{id}/save`, `/{id}/run`, `/{flow_id}/hook`, `/{flow_id}/profile`, `/{flow_id}/verify` | LocalFlow DAG management, HMAC-SHA256 webhook trigger & graph verification |

---

## 🎛 Slash Command Reference (100/100 Discord Command Cap Compliant)

All Gen 6.0 capabilities are cleanly organized under grouped slash commands to stay strictly within Discord's 100 root command limit:

### 1. 🎵 Core Playback & Multi-Source

- `/play`, `/playnext`, `/playfile`, `/search`, `/scsearch`, `/pause`, `/resume`, `/skip`, `/stop`, `/nowplaying`, `/join`, `/leave`, `/grab`
- `/radio play|station|custom|list|broadcast` · `/podcast` · `/autoplay` · `/chapters` · `/lyrics`

### 2. 📋 Queue, Fairness, Seeking & Bookmarks

- `/queue` (FIFO / Fair-Share / WDRR / Mood / DJ Flow), `/shuffle`, `/clear`, `/loop`, `/remove`, `/move`, `/jump`, `/undo`, `/qsearch`, `/qhistory`, `/queuelock`, `/queueperm`, `/duplicates`, `/qexport`, `/qimport`, `/qimport_file`, `/begin`, `/commit`, `/rollback`
- `/voteskip`, `/voteshuffle`, `/voteclear` · `/seek`, `/forward`, `/rewind`, `/replay`, `/loopab`, `/loopab_off`
- `/bookmark save|load|list|delete` · `/playlist create|add|remove|play|share|list|delete` · `/favorite add|list|play|remove`

### 3. 🎛 Studio DSP & Gen 6.0 Psychoacoustics

- **Classic Studio DSP:** `/volume`, `/effects`, `/effects_list`, `/effects_clear`, `/quality`, `/equalizer` (`/eq`), `/loudnorm`, `/pan`, `/stereowide`, `/speed`, `/pitch`, `/crossfade`, `/silencetrim`, `/replaygain`, `/gapless`, `/chimes`, `/vocal`, `/spatial`, `/remaster`, `/clarity`, `/playbackinfo`
- **Gen 6.0 Psychoacoustic DSP (`/dsp` group):**
  `/dsp beatmatch` · `/dsp ducking` · `/dsp nightmode` · `/dsp surround` · `/dsp eq10` · `/dsp lofi` · `/dsp bassexciter` · `/dsp binaural` · `/dsp deesser` · `/dsp crossfeed` · `/dsp truepeak` · `/dsp environment` · `/dsp formant` · `/dsp dehum` · `/dsp sidechain` · `/dsp loudnesscontour` · `/dsp phasecheck` · `/dsp rumble` · `/dsp denoise` · `/dsp compare` · `/dsp status` · `/dsp reset`

### 4. 🧠 Music Intelligence, Analytics & Time Capsule (`/analytics`)

- `/analytics mixguide` (Camelot & BPM) · `/analytics chords` (Viterbi HMM) · `/analytics drscore` (Dynamic Range) · `/analytics recommend` (SVD/ALS group consensus) · `/analytics dedupe` (audio fingerprint check) · `/analytics intelligence` · `/analytics timecapsule` · `/analytics badges` · `/analytics trending`

### 5. 🎉 Party Modes, Tournaments & Voting (`/quiz`)

- `/quiz start` · `/quiz leaderboard` · `/quiz tournament` (brackets + steal mode + trick FX) · `/quiz rating` (Glicko-2) · `/quiz aux` (Pass-the-Aux) · `/quiz soundboard` · `/quiz vote` (Quadratic / Schulze ranked) · `/quiz hype` · `/quiz mysterydj` · `/quiz karaoke`

### 6. ⏰ Scheduler, Curfews & LocalFlow (`/schedule`)

- `/schedule add|list|remove` · `/schedule curfew` (quiet hours & volume caps) · `/schedule flow_list` · `/schedule flow_template` · `/schedule flow_test` · `/schedule flow_verify` · `/schedule flow_dlq` · `/schedule macro`

### 7. 🛡 Enterprise Governance, Storage & HA Operations (`/djset` & Admin)

- `/djset role|clear` · `/djset rbac` (64-bit capability matrix) · `/djset audit` (Merkle-verified log) · `/djset blacklist` (Aho-Corasick) · `/djset panic` (instant killswitch + snapshot) · `/djset multizone` · `/djset followme` · `/djset quota` · `/djset stage` · `/djset record` · `/djset backup` · `/djset exportpkg` · `/djset importpkg` · `/djset drain` (graceful rolling upgrade) · `/djset hotreload`
- `/requestchannel set|clean_mode|clear` · `/autoresume` · `/preset` · `/theme` · `/sleep` · `/language` · `/dashboard` · `/health` · `/cacheinfo` · `/history` · `/stats` · `/botstats` · `/help`

---

## 🌍 Universal 9-Language Localization (i18n) & Offline NLU

Music Bot Gen 6.0 maintains **100% translation parity across 9 global languages** (**317 keys** each) alongside an offline 9-language Unicode-aware Regex NLU engine (`core/nlu.py`):

| Flag | Language | Locale Code | Keys | Parity |
|:---:|---|:---:|:---:|:---:|
| 🇺🇸 | **English** (Default) | `en` | 317 | 100% |
| 🇹🇭 | **Thai** | `th` | 317 | 100% |
| 🇨🇳 | **Chinese (Simplified)** | `zh_cn` | 317 | 100% |
| 🇯🇵 | **Japanese** | `ja` | 317 | 100% |
| 🇰🇷 | **Korean** | `ko` | 317 | 100% |
| 🇪🇸 | **Spanish** | `es` | 317 | 100% |
| 🇷🇺 | **Russian** | `ru` | 317 | 100% |
| 🇫🇷 | **French** | `fr` | 317 | 100% |
| 🇩🇪 | **German** | `de` | 317 | 100% |

---

## ⚙️ Installation & Deployment

### Prerequisites

- **Python 3.12+** (tested on Python 3.12 Docker & Python 3.14 Windows)
- **FFmpeg 6.0+** on `PATH`
- **Node.js or Deno** (JS runtime for `yt-dlp` YouTube signature solving)
- **MySQL 8.0+** (recommended for production) — automatically falls back to **SQLite WAL** if MySQL is unreachable

### Method 1: Local Setup

```bash
# 1. Clone and create virtual environment
git clone https://github.com/Punk1107/music-bot-v3.git
cd music-bot-v3
python -m venv venv
source venv/bin/activate       # Windows: venv\Scripts\activate

# 2. Install dependencies
pip install -r requirements.txt

# 3. Configure environment
cp .env.example .env
# Fill in DISCORD_TOKEN and APP_ID (and optional DB_*, API_SECRET, YTDL_COOKIES_B64)

# 4. Launch Music Bot Gen 6.0
python main.py
```

### Method 2: Docker & Docker Compose

```bash
cp .env.example .env
docker compose up -d --build
docker compose logs -f
```

### Method 3: Cloud / Render.com Blueprint

Use the included [`render.yaml`](render.yaml) blueprint, set `DISCORD_TOKEN`, `APP_ID`, and optionally `YTDL_COOKIES_B64` (Base64-encoded `cookies.txt`) or `EPHEMERAL_MODE=true` for diskless containers.

### Key Gen 6.0 Environment Variables

| Variable | Default | Description |
|---|---|---|
| `DISCORD_TOKEN` / `APP_ID` | *(required)* | Discord Bot Token & Application ID |
| `DB_MIGRATION_MODE` | `mysql` | `mysql`, `dual_write`, or `sqlite_fallback` (auto-falls back if MySQL is unreachable) |
| `YTDL_COOKIE_FILE` / `YTDL_COOKIES_B64` | `cookies.txt` / *(empty)* | YouTube cookies via local file or Base64 env var |
| `YTDL_PO_TOKEN` / `YTDL_PROXY` | *(empty)* | Optional PO-Token & proxy for VPS anti-bot resilience |
| `EPHEMERAL_MODE` | `false` | Diskless ramdisk mode (mounts caches & SQLite `:memory:` in RAM) |
| `DB_BACKUP_ENABLED` | `false` | Enable automated daily SHA-256 checksummed GFS snapshots |
| `API_SECRET` | *(empty)* | Bearer token protecting Dashboard v3 REST/WebSocket & LocalFlow APIs |

---

## 🛡️ Enterprise Stability, 12 Watchdogs & 924-Test Suite

### 12 Background Loop Watchdogs (`main.py`)

| Loop | Interval | Purpose |
|---|:---:|---|
| `_idle_check` | 30 s | Auto-disconnects empty channels (5s disconnect timeout guard) & prunes idle players |
| `_queue_save` | 5 min | Persists server queues to MySQL / SQLite WAL |
| `_np_refresh` | 7 s | Smoothly refreshes the 32-segment progress bar & Now Playing embed |
| `_scheduled_playback` | 30 s | Executes due alarms & LocalFlow cron triggers with distributed `locked_by` leases |
| `_cache_prune` | 30 min | Evicts expired yt-dlp, search, autoplay, lyrics, chapter & media caches |
| `_analytics_prune` | 24 h | Enforces 90-day analytics retention & maintains MySQL history partitions |
| `_daily_backup` | 24 h | Runs SHA-256 GFS snapshots with `.meta.json` sidecar manifests |
| `_session_heartbeat` | 60 s | Persists playback checkpoints (queue, volume, loop, effects, position) |
| `_memory_pressure` | 60 s | Tracks process RSS & triggers tiered LRU eviction / GC on pressure |
| `_metrics_snapshot` | 5 min | Records Welford online telemetry, Kalman latency & throughput metrics |
| `_memory_leak_detect` | 30 min | Monitors allocation & thread drift via CUSUM / MAD anomaly detection |
| `_dead_task_watchdog` | 60 s | Detects and automatically restarts any crashed background loop |

### Automated Verification Suite

```bash
# Run all 924 automated tests across 22 suites
python -m pytest -q

# Static analysis & fatal syntax checks
python -m flake8 --select=E9,F63,F7,F82 --exclude=.git,__pycache__,venv,.venv,tests .
```

- **Pytest:** **924 passed, 0 failed** (unit, integration, Hypothesis property tests, concurrency stress, Studio/Gen 6.0 DSP, LocalFlow DAG, Governance RBAC/Merkle, Storage, Math Core, and 9-language i18n parity).
- **Pyrefly Static Type Check:** **0 errors, 0 warnings**.
- **Flake8 Fatal Checks:** **0 errors**.

---

## 📄 License & Attribution

Distributed under the **MIT License**.

Built with ❤️ by the community. Powered by [discord.py](https://github.com/Rapptz/discord.py), [yt-dlp](https://github.com/yt-dlp/yt-dlp), [FFmpeg](https://ffmpeg.org/), and [aiohttp](https://docs.aiohttp.org/).
