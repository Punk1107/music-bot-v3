# -*- coding: utf-8 -*-
"""
utils/embeds.py — Discord embed factories for Music Bot V3.

V3 additions:
  - now_playing_embed: includes Unicode progress bar + elapsed/remaining time
  - favorites_embed: list user's saved favorites
  - dj_status_embed: shows active DJ role for a guild
  - auto_playlist_embed: notification when auto-playlist kicks in
  - All embeds use dynamic accent color from track thumbnail
"""

from __future__ import annotations

import math
from typing import Optional, TYPE_CHECKING

import discord

from utils.formatters import (
    format_duration, format_views, make_progress_bar,
    make_knob_progress_bar, truncate, number_emoji
)
from core.i18n import t

if TYPE_CHECKING:
    from core.player import GuildPlayer
    from models.track import Track


# ── Basic embeds ──────────────────────────────────────────────────────────────

def error_embed(title: str, description: str = "") -> discord.Embed:
    return discord.Embed(
        title       = f"✖  {title}",
        description = description,
        color       = 0xFF4757,
    )


def success_embed(title: str, description: str = "") -> discord.Embed:
    return discord.Embed(
        title       = f"✔  {title}",
        description = description,
        color       = 0x2ED573,
    )


def info_embed(title: str, description: str = "") -> discord.Embed:
    return discord.Embed(
        title       = f"ℹ  {title}",
        description = description,
        color       = 0x70A1FF,
    )


def warning_embed(title: str, description: str = "") -> discord.Embed:
    return discord.Embed(
        title       = f"⚠  {title}",
        description = description,
        color       = 0xFFD32A,
    )


# ── Track-added embed ─────────────────────────────────────────────────────────

def track_added_embed(
    track:      "Track",
    position:   int,
    color:      int = 0x5865F2,
    requester:  Optional[discord.abc.User] = None,
    eta_secs:   Optional[int] = None,
    locale:     str = "en",
    is_next:    bool = False,
) -> discord.Embed:
    """
    Track-added card with 3-column inline fields. Supports i18n & playnext indicator.
    """
    if is_next:
        title_text = f"⏭️  {t('queue.playnext_added', locale, title='', pos=position).replace('**', '').replace('()', '').strip()}"
        desc_text = f"**[{truncate(track.title, 80)}]({track.url})**" if track.url else f"**{truncate(track.title, 80)}**"
    else:
        title_text = f"🎵  {t('embed.added_to_queue', locale)}"
        desc_text = f"**[{truncate(track.title, 80)}]({track.url})**" if track.url else f"**{truncate(track.title, 80)}**"

    embed = discord.Embed(
        title       = title_text,
        description = desc_text,
        color       = color,
    )

    embed.add_field(name=t("embed.duration", locale),  value=f"{track.duration_str}",                  inline=True)
    embed.add_field(name=t("embed.position", locale),  value=f"#{position}",                            inline=True)
    embed.add_field(name=t("embed.uploader", locale),  value=truncate(track.uploader or "Unknown", 35), inline=True)

    if eta_secs is not None and eta_secs > 0:
        embed.add_field(
            name=t("embed.starts_in", locale),
            value=format_duration(eta_secs),
            inline=False,
        )

    if requester:
        req_label = t("embed.requested_by", locale)
        embed.set_footer(
            text     = f"{req_label} {requester.display_name}",
            icon_url = requester.display_avatar.url,
        )
    if track.thumbnail:
        embed.set_thumbnail(url=track.thumbnail)
    return embed


def playlist_added_embed(
    count: int,
    color: int = 0x5865F2,
    shuffled: bool = False,
    locale: str = "en",
) -> discord.Embed:
    shuffle_tag = " • 🔀 Shuffled" if shuffled else ""
    desc = f"{t('queue.playlist_added_count', locale, count=count)}{shuffle_tag}"
    embed = discord.Embed(
        description = desc,
        color       = color,
    )
    embed.set_author(name=f"📋  {t('embed.playlist_added', locale)}")
    return embed


# ── Now Playing (V3: progress bar + timer) ────────────────────────────────────

def now_playing_embed(
    player:   "GuildPlayer",
    color:    int = 0x5865F2,
    bot_user: Optional[discord.ClientUser] = None,
    paused:   bool = False,
    theme:    str  = "classic",
    locale:   str  = "en",
) -> discord.Embed:
    """
    Themed now-playing embed (F27) with i18n localization support.
    """
    track = player.now_playing
    if not track:
        return info_embed(t("error.not_playing", locale), t("queue.empty", locale))

    # ── Shared data ───────────────────────────────────────────────────────────
    fraction = player.progress_fraction()
    elapsed  = format_duration(player.elapsed_seconds)
    total    = format_duration(track.duration) if track.duration else "?"
    bar_url  = (track.url or "") if theme == "classic" else ""
    bar_line = make_knob_progress_bar(fraction, elapsed, total, paused=paused, url=bar_url, width=32)
    dur_val  = format_duration(track.duration) if track.duration else "?"
    view_val = format_views(track.view_count)  if track.view_count else "—"
    q_size   = len(player)
    q_val    = f"{q_size} {t('embed.in_queue', locale)}"
    req_val  = (
        "🎭 Mystery DJ"
        if getattr(player, "mystery_dj", False)
        else (f"@{track.requested_by_name}" if track.requested_by_name else "—")
    )
    loop_val = t(f"loop.mode_{player.loop_mode.value.lower()}", locale)
    vol_val  = f"{int(player.volume * 100)}%"
    footer_icon = bot_user.display_avatar.url if bot_user else None

    # ── Speed / Pitch indicators (A+ features) ────────────────────────────────
    extras = []
    if hasattr(player, "playback_speed") and abs(player.playback_speed - 1.0) > 0.01:
        extras.append(f"⚡ {player.playback_speed}x")
    if hasattr(player, "pitch_semitones") and player.pitch_semitones != 0:
        sign = "+" if player.pitch_semitones > 0 else ""
        extras.append(f"🎵 {sign}{player.pitch_semitones}st")

    # ── CLASSIC ───────────────────────────────────────────────────────────────
    # ── Gen 6.0 Feature 5.6: Custom Embed Theme Designer overrides ────────────
    custom_theme = getattr(player, "custom_embed_theme", None)
    if isinstance(custom_theme, dict):
        accent_hex = custom_theme.get("accent_hex")
        if isinstance(accent_hex, str) and accent_hex.startswith("#") and len(accent_hex) == 7:
            try:
                color = int(accent_hex[1:], 16)
            except ValueError:
                pass
        if custom_theme.get("layout") in ("classic", "spotify", "minimal", "glass"):
            theme = custom_theme["layout"]

    # ── Gen 6.0 Feature 5.1: Optional Unicode micro-waveform (never replaces 32-seg bar)
    wf_peaks = getattr(track, "waveform_peaks", None)
    wf_str = ""
    if isinstance(wf_peaks, list) and wf_peaks:
        show_wf = True if not isinstance(custom_theme, dict) else bool(custom_theme.get("show_waveform", True))
        if show_wf:
            from dashboard.audio_visuals import render_unicode_waveform
            wf_str = render_unicode_waveform(wf_peaks, progress=fraction, width=24)

    if theme == "classic":
        embed = discord.Embed(
            title       = f"🎵  {truncate(track.title, 80)}",
            url         = track.url or None,
            description = f"🔵  {truncate(track.uploader or 'Unknown', 40)}",
            color       = color,
        )
        embed.add_field(name=t("embed.duration", locale),      value=dur_val,  inline=True)
        embed.add_field(name=t("embed.views", locale),         value=view_val, inline=True)
        embed.add_field(name=t("embed.in_queue", locale),      value=q_val,    inline=True)
        embed.add_field(name=t("embed.requested_by", locale),  value=req_val,  inline=True)
        embed.add_field(name=t("btn.loop", locale),            value=loop_val, inline=True)
        embed.add_field(name=t("embed.volume", locale),        value=vol_val, inline=True)
        embed.add_field(name=t("embed.progress", locale),      value=bar_line, inline=False)
        if wf_str:
            embed.add_field(name="🌊 Waveform", value=f"`{wf_str}`", inline=False)
        if player.effects:
            eff_str = " · ".join(e.display_name() for e in player.effects[:4])
            embed.add_field(name=t("embed.effects", locale), value=eff_str, inline=False)
        if extras:
            embed.add_field(name=t("embed.enhancements", locale), value="  ".join(extras), inline=False)
        footer_txt = (
            custom_theme.get("footer_text")
            if isinstance(custom_theme, dict) and custom_theme.get("footer_text")
            else t("now_playing.footer", locale)
        )
        embed.set_footer(text=footer_txt, icon_url=footer_icon)
        show_thumb = True if not isinstance(custom_theme, dict) else bool(custom_theme.get("show_thumbnail", True))
        if track.thumbnail and show_thumb:
            embed.set_thumbnail(url=track.thumbnail)

    # ── SPOTIFY ───────────────────────────────────────────────────────────────
    elif theme == "spotify":
        from models.enums import EmbedTheme
        sp_color = EmbedTheme.SPOTIFY.accent_color()
        status   = t("now_playing.paused", locale) if paused else t("now_playing.playing", locale)
        embed = discord.Embed(
            title       = truncate(track.title, 80),
            url         = track.url or None,
            description = (
                f"**{truncate(track.uploader or 'Unknown', 40)}**\n\n"
                f"```{bar_line}```\n"
                f"{status}  •  {dur_val}  •  {vol_val} vol"
            ),
            color       = sp_color,
        )
        embed.add_field(name="🔁", value=loop_val, inline=True)
        embed.add_field(name="📋", value=q_val,    inline=True)
        if extras:
            embed.add_field(name="🎚", value="  ".join(extras), inline=True)
        embed.set_footer(text=f"{t('embed.requested_by', locale)} {req_val}  •  Music Bot V3", icon_url=footer_icon)
        if track.thumbnail:
            embed.set_image(url=track.thumbnail)  # large artwork for Spotify feel

    # ── MINIMAL ───────────────────────────────────────────────────────────────
    elif theme == "minimal":
        from models.enums import EmbedTheme
        mn_color = EmbedTheme.MINIMAL.accent_color()
        status   = "⏸" if paused else "▶"
        extra_str = f"  {' '.join(extras)}" if extras else ""
        embed = discord.Embed(
            description = (
                f"{status}  **{truncate(track.title, 70)}**\n"
                f"*{truncate(track.uploader or 'Unknown', 40)}*\n\n"
                f"`{bar_line}`{extra_str}"
            ),
            color       = mn_color,
        )
        embed.set_footer(text=f"{req_val}  •  {loop_val}  •  {vol_val}", icon_url=footer_icon)

    # ── GLASS ─────────────────────────────────────────────────────────────────
    elif theme == "glass":
        from models.enums import EmbedTheme
        gl_color = EmbedTheme.GLASS.accent_color()
        status   = t("now_playing.paused", locale) if paused else t("now_playing.playing", locale)
        embed = discord.Embed(
            title       = f"♪  {truncate(track.title, 75)}",
            url         = track.url or None,
            description = (
                f"*{truncate(track.uploader or 'Unknown', 40)}*\n\n"
                f"```{bar_line}```"
            ),
            color       = gl_color,
        )
        embed.add_field(name="⏱",  value=dur_val,  inline=True)
        embed.add_field(name="🔁", value=loop_val, inline=True)
        embed.add_field(name="🔊", value=vol_val,  inline=True)
        if extras:
            embed.add_field(name="🎚 Enhanced", value="  ".join(extras), inline=False)
        embed.set_footer(
            text     = f"{status}  •  Req: {req_val}",
            icon_url = footer_icon,
        )
        if track.thumbnail:
            embed.set_thumbnail(url=track.thumbnail)

    else:
        # Fallback to classic
        return now_playing_embed(player, color, bot_user, paused, theme="classic", locale=locale)

    return embed






# ── Search results ────────────────────────────────────────────────────────────

def search_results_embed(
    query:   str,
    tracks:  list["Track"],
    color:   int = 0x5865F2,
) -> discord.Embed:
    lines = []
    for i, track in enumerate(tracks[:10], 1):
        lines.append(
            f"{number_emoji(i)}  **{truncate(track.title, 55)}**\n"
            f"    ↳ `{track.duration_str}`  ·  {truncate(track.uploader or '?', 30)}"
        )
    embed = discord.Embed(
        description = (
            f"*{truncate(query, 60)}*\n\n"
            + "\n\n".join(lines)
        ),
        color       = color,
    )
    embed.set_author(name="🔍  SEARCH RESULTS")
    return embed


# ── Queue embed ───────────────────────────────────────────────────────────────

def queue_embed(
    player:   "GuildPlayer",
    page:     int = 1,
    per_page: int = 10,
    color:    int = 0x5865F2,
    locale:   str = "en",
) -> discord.Embed:
    queue       = player.queue
    total       = len(queue)
    total_pages = max(1, math.ceil(total / per_page))
    page        = max(1, min(page, total_pages))
    start       = (page - 1) * per_page
    items       = queue[start:start + per_page]

    total_dur     = sum(t.duration for t in queue if t.duration)
    total_dur_str = format_duration(total_dur) if total_dur else "?"

    _div  = "─" * 32
    lines = []

    # ── Now-playing banner ────────────────────────────────────────────────────
    if player.now_playing:
        elapsed  = format_duration(player.elapsed_seconds)
        total_t  = format_duration(player.now_playing.duration)
        mini_bar = make_progress_bar(player.progress_fraction(), player.now_playing.url, width=14)
        np_label = t("now_playing.playing", locale)
        lines.append(
            f"**{np_label}**\n"
            f"[{truncate(player.now_playing.title, 55)}]({player.now_playing.url})\n"
            f"`{elapsed}` {mini_bar} `{total_t}`\n"
            f"{_div}"
        )

    # ── Queue items ───────────────────────────────────────────────────────────
    if items:
        now_prof = getattr(player.now_playing, "audio_profile", None) if player.now_playing else None
        now_cam = getattr(now_prof, "camelot_key", None) if now_prof else None
        is_mystery = bool(getattr(player, "mystery_dj", False))
        for i, track in enumerate(items, start + 1):
            req = (
                " · *🎭 Mystery DJ*"
                if is_mystery
                else (f" · *{track.requested_by_name}*" if track.requested_by_name else "")
            )
            fav = " ❤️" if track.is_favorite else ""
            cam_tag = ""
            tr_prof = getattr(track, "audio_profile", None)
            tr_cam = getattr(tr_prof, "camelot_key", None) if tr_prof else None
            if tr_cam:
                if now_cam:
                    from intelligence.spectral import camelot_distance
                    compat = "✓" if camelot_distance(now_cam, tr_cam) <= 1 else ""
                    cam_tag = f" `🔑{tr_cam}{compat}`"
                else:
                    cam_tag = f" `🔑{tr_cam}`"
            lines.append(
                f"`{i:>2}.` [{truncate(track.title, 50)}]({track.url})  `{track.duration_str}`{cam_tag}{req}{fav}"
            )
    else:
        lines.append(f"*{t('queue.empty', locale)}*")

    in_q_label = t("embed.in_queue", locale)
    embed = discord.Embed(
        title       = f"📋  Queue  —  {total} {in_q_label}  ·  {total_dur_str}",
        description = "\n".join(lines),
        color       = color,
    )
    loop_mode_str = t(f"loop.mode_{player.loop_mode.value.lower()}", locale)
    embed.set_footer(
        text=f"Page {page}/{total_pages}  ·  🔁 {loop_mode_str}  ·  🔊 {int(player.volume * 100)}%"
    )
    return embed


# ── Favorites embeds (V3 NEW) ─────────────────────────────────────────────────

def favorites_list_embed(
    favorites: list[dict],
    user:      discord.User,
    page:      int = 1,
    per_page:  int = 10,
    color:     int = 0xFF69B4,
) -> discord.Embed:
    total       = len(favorites)
    total_pages = max(1, math.ceil(total / per_page))
    page        = max(1, min(page, total_pages))
    start       = (page - 1) * per_page
    items       = favorites[start:start + per_page]

    embed = discord.Embed(
        title = f"❤️ {user.display_name}'s Favorites ({total})",
        color = color,
    )
    if items:
        lines = []
        for i, fav in enumerate(items, start + 1):
            track = fav["track"]
            lines.append(
                f"`{i}.` **{truncate(fav['name'], 40)}** — [{truncate(track.title, 50)}]({track.url}) `{track.duration_str}`"
            )
        embed.description = "\n".join(lines)
    else:
        embed.description = "*No favorites yet. Use `/favorite add` to save a track!*"

    embed.set_footer(text=f"Page {page}/{total_pages}")
    embed.set_thumbnail(url=user.display_avatar.url)
    return embed


def favorite_added_embed(name: str, track: "Track", color: int = 0xFF69B4) -> discord.Embed:
    embed = discord.Embed(
        title       = "❤️ Added to Favorites",
        description = f"Saved **[{truncate(track.title, 60)}]({track.url})** as `{name}`",
        color       = color,
    )
    if track.thumbnail:
        embed.set_thumbnail(url=track.thumbnail)
    return embed


def favorite_removed_embed(name: str) -> discord.Embed:
    return success_embed("Removed from Favorites", f"Deleted favorite `{name}`.")


# ── DJ mode embeds (V3 NEW) ───────────────────────────────────────────────────

def dj_set_embed(role: discord.Role, locale: str = "en") -> discord.Embed:
    return discord.Embed(
        title       = "🎚️ DJ Role Set",
        description = t("admin.dj_set", locale, role=role.mention),
        color       = role.color.value or 0x5865F2,
    )


def dj_cleared_embed(locale: str = "en") -> discord.Embed:
    return success_embed("DJ Role Cleared", t("admin.dj_cleared", locale))


# ── Request channel embeds (V3 NEW) ───────────────────────────────────────────

def request_channel_set_embed(channel: discord.TextChannel, locale: str = "en") -> discord.Embed:
    return discord.Embed(
        title       = "📻 Request Channel Set",
        description = t("admin.request_channel_set", locale, channel=channel.mention),
        color       = 0x5865F2,
    )


# ── Auto-playlist embed (V3 NEW) ──────────────────────────────────────────────

def auto_playlist_embed(track_count: int, locale: str = "en") -> discord.Embed:
    return discord.Embed(
        title       = "🎼 Auto-Playlist",
        description = t("admin.auto_playlist", locale, count=track_count),
        color       = 0x9B59B6,
    )


# ── Smart Autoplay embed (Feature 1.4) ────────────────────────────────────────

def smart_autoplay_embed(next_track: "Track", seed_track: "Track", locale: str = "en") -> discord.Embed:
    """Notification shown when Smart Autoplay picks a related video."""
    up_next_text = t("autoplay.up_next", locale, title=discord.utils.escape_markdown(next_track.title[:60]))
    embed = discord.Embed(
        title       = "📻  Smart Autoplay",
        description = (
            f"[{discord.utils.escape_markdown(next_track.title[:70])}]({next_track.url})\n"
            f"*{up_next_text}*\n"
            f"*Seed:* {discord.utils.escape_markdown(seed_track.title[:60])}"
        ),
        color       = 0x1DB954,  # Spotify-green — signals a recommendation
    )
    if next_track.thumbnail:
        embed.set_thumbnail(url=next_track.thumbnail)
    embed.set_footer(text="Smart Autoplay  •  Related Videos  •  /autoplay off")
    return embed


autoplay_embed = smart_autoplay_embed



# ── Bot stats embed ───────────────────────────────────────────────────────────

def stats_embed(
    guild_id:     int,
    user_stats:   Optional[dict],
    user:         discord.abc.User,
    history_rows: list[dict],
    color:        int = 0x5865F2,
) -> discord.Embed:
    embed = discord.Embed(
        title = f"📊 Stats for {user.display_name}",
        color = color,
    )
    if user_stats:
        t   = user_stats.get("total_tracks_requested", 0)
        lt  = format_duration(user_stats.get("total_listening_time", 0))
        embed.add_field(name="🎵 Tracks Requested", value=str(t), inline=True)
        embed.add_field(name="⏱ Listening Time",   value=lt,     inline=True)
    else:
        embed.description = "*No listening data yet. Start playing some music!*"

    if history_rows:
        lines = []
        for row in history_rows[:5]:
            try:
                from models.track import Track as T
                t = T.from_json(row["track_data"])
                lines.append(f"• [{truncate(t.title, 50)}]({t.url})")
            except Exception:
                pass
        if lines:
            embed.add_field(name="🕐 Recent History", value="\n".join(lines), inline=False)

    embed.set_thumbnail(url=user.display_avatar.url)
    return embed


# ── Voice Voting embeds (Feature 1 & Feature 3.3) ──────────────────────────────

def vote_action_embed(
    action_type: str,     # "skip", "clear", "shuffle"
    details:     str,
    votes:       set[int],
    threshold:   int,
    voters:      list[str],
    color:       int = 0xF39C12,
    locale:      str = "en",
) -> discord.Embed:
    """Live interactive vote progress embed with ASCII progress bar."""
    filled   = round((len(votes) / max(1, threshold)) * 10)
    filled   = min(filled, 10)
    bar      = "█" * filled + "░" * (10 - filled)
    pct      = int(len(votes) / max(1, threshold) * 100)

    title_map = {
        "skip": t("vote.skip_title", locale),
        "clear": t("vote.clear_title", locale),
        "shuffle": t("vote.shuffle_title", locale),
    }
    title = title_map.get(action_type, t(f"vote.{action_type}_title", locale))

    lines = []
    if details:
        lines.append(details)
        lines.append("")

    votes_text = t("vote.votes_needed", locale, votes=len(votes), threshold=threshold, action=action_type.capitalize())
    lines.extend([
        f"**{votes_text}**",
        f"`{bar}` {pct}%",
        "",
    ])

    if voters:
        voter_lines = [f"✅ {name}" for name in voters[:10]]
        remaining   = threshold - len(voters)
        for _ in range(min(remaining, 5)):
            voter_lines.append("⬜ *Waiting...*")
        lines.append("**Votes:**\n" + "\n".join(voter_lines))

    embed = discord.Embed(
        title       = title,
        description = "\n".join(lines),
        color       = color,
    )
    embed.set_footer(text="Click button to vote • Expires in 60s")
    return embed


def vote_skip_embed(
    track_title: str,
    votes:       set[int],
    threshold:   int,
    voters:      list[str],   # display names of voters
    color:       int = 0xF39C12,
    locale:      str = "en",
) -> discord.Embed:
    """Live vote-skip progress embed with ASCII progress bar."""
    details = f"**Track:** {truncate(track_title, 60)}"
    return vote_action_embed("skip", details, votes, threshold, voters, color=color, locale=locale)


def vote_clear_embed(
    queue_size:  int = 0,
    votes:       Optional[set[int]] = None,
    threshold:   int = 1,
    voters:      Optional[list[str]] = None,
    color:       int = 0xE74C3C,
    locale:      str = "en",
) -> discord.Embed:
    """Live vote-clear progress embed."""
    votes = votes or set()
    voters = voters or []
    details = f"**Queue Size:** {queue_size} tracks"
    return vote_action_embed("clear", details, votes, threshold, voters, color=color, locale=locale)


def vote_shuffle_embed(
    queue_size:  int = 0,
    votes:       Optional[set[int]] = None,
    threshold:   int = 1,
    voters:      Optional[list[str]] = None,
    color:       int = 0x3498DB,
    locale:      str = "en",
) -> discord.Embed:
    """Live vote-shuffle progress embed."""
    votes = votes or set()
    voters = voters or []
    details = f"**Queue Size:** {queue_size} tracks"
    return vote_action_embed("shuffle", details, votes, threshold, voters, color=color, locale=locale)


# ── Queue History embed (Tier-S Feature 4) ────────────────────────────────────────────

def history_embed(
    rows:    list[dict],
    guild_id: int,
    page:    int = 1,
    per_page: int = 10,
    color:   int = 0x9B59B6,
) -> discord.Embed:
    """Paginated play-history embed."""
    from models.track import Track as T
    total       = len(rows)
    total_pages = max(1, math.ceil(total / per_page))
    page        = max(1, min(page, total_pages))
    start       = (page - 1) * per_page
    items       = rows[start:start + per_page]

    lines = []
    for i, row in enumerate(items, start + 1):
        try:
            t    = T.from_json(row["track_data"])
            when = row.get("played_at", "")[:16]  # trim to YYYY-MM-DD HH:MM
            flag = "⏭" if row.get("skipped") else ("✅" if row.get("completed") else "▶️")
            lines.append(
                f"`{i:>2}.` {flag} [{truncate(t.title, 48)}]({t.url}) `{t.duration_str}`\n"
                f"      └ `{when}`"
            )
        except Exception:
            pass

    embed = discord.Embed(
        title       = "🕐  Play History",
        description = "\n".join(lines) if lines else "*No history yet.*",
        color       = color,
    )
    embed.set_footer(text=f"Page {page}/{total_pages} · Total {total} tracks")
    return embed


# ── Queue Bookmark embeds (Tier-S Feature 5) ────────────────────────────────────────

def bookmark_list_embed(
    bookmarks: list[dict],
    user:      discord.User,
    color:     int = 0x1ABC9C,
) -> discord.Embed:
    embed = discord.Embed(
        title = f"📋  {user.display_name}'s Bookmarks ({len(bookmarks)})",
        color = color,
    )
    if bookmarks:
        lines = []
        for bm in bookmarks[:20]:
            when = str(bm.get("created_at", ""))[:10]
            lines.append(
                f"🔖 **{truncate(bm['name'], 40)}** — {bm['count']} tracks  `{when}`"
            )
        embed.description = "\n".join(lines)
    else:
        embed.description = "*No bookmarks yet. Use `/bookmark save <name>` to snapshot the queue!*"
    embed.set_footer(text="Max 20 bookmarks per user")
    return embed


def bookmark_saved_embed(name: str, count: int, color: int = 0x1ABC9C, locale: str = "en") -> discord.Embed:
    return discord.Embed(
        title       = f"📋  {t('bookmark.title', locale)}",
        description = t("bookmark.saved", locale, name=name, count=count),
        color       = color,
    )


def bookmark_loaded_embed(name: str, count: int, mode: str, color: int = 0x1ABC9C, locale: str = "en") -> discord.Embed:
    action = t("bookmark.mode_replaced", locale) if mode == "replace" else t("bookmark.mode_appended", locale)
    return discord.Embed(
        title       = f"📋  {t('bookmark.title', locale)}",
        description = t("bookmark.loaded", locale, count=count, name=name, mode=action),
        color       = color,
    )


# ── Queue search embed (Tier-S Feature 7) ───────────────────────────────────────────

def queue_search_embed(
    query:   str,
    results: list[tuple[int, "Track"]],  # (1-based position, Track)
    color:   int = 0x5865F2,
) -> discord.Embed:
    """Embed showing queue search results with position numbers."""
    lines = []
    for pos, track in results[:15]:
        lines.append(
            f"`#{pos:>3}` [{truncate(track.title, 50)}]({track.url}) `{track.duration_str}`"
        )
    embed = discord.Embed(
        title       = f"🔍  Queue Search: `{truncate(query, 40)}`",
        description = "\n".join(lines) if lines else "*No matching tracks found in queue.*",
        color       = color,
    )
    embed.set_footer(text=f"{len(results)} result(s) found")
    return embed


# ── Queue Admin embeds (Features 2, 3, 6) ──────────────────────────────────────────────

def queue_lock_embed(locked: bool, locale: str = "en") -> discord.Embed:
    if locked:
        return discord.Embed(
            title       = "🔒  Queue Locked",
            description = t("queue.lock_locked", locale),
            color       = 0xFF4757,
        )
    return discord.Embed(
        title       = "🔓  Queue Unlocked",
        description = t("queue.lock_unlocked", locale),
        color       = 0x2ED573,
    )


def queue_permission_embed(level: str, locale: str = "en") -> discord.Embed:
    labels = {
        "everyone": "🌐 Everyone",
        "verified": "✅ Verified members",
        "dj":       "🎧 DJ role only",
        "admin":    "🔒 Admins only",
    }
    return discord.Embed(
        title       = "📝  Queue Permission Updated",
        description = t("queue.perm_updated", locale, level=labels.get(level, level)),
        color       = 0x5865F2,
    )


def duplicate_mode_embed(mode: str, locale: str = "en") -> discord.Embed:
    labels = {
        "allow": "✅ Allow — duplicates are added normally",
        "warn":  "⚠️ Warn — notified, but still added",
        "block": "🚫 Block — duplicates are rejected",
        "front": "⏫ Front — existing duplicate moved to front",
    }
    return discord.Embed(
        title       = "🔄  Duplicate Mode Updated",
        description = t("queue.duplicate_mode", locale, mode=labels.get(mode, mode)),
        color       = 0x5865F2,
    )


def request_channel_board_embed(
    player: Optional["GuildPlayer"] = None,
    locale: str = "en",
    color: int = 0x5865F2,
) -> discord.Embed:
    """Single-Message Clean Player Channel Board Embed (Phase 5)."""
    if not player or not player.now_playing:
        board_title = t("board.title", locale)
        if board_title == "board.title":
            board_title = "🎵 Music Request Board"
        embed = discord.Embed(
            title=board_title,
            description=t("board.empty_desc", locale),
            color=0x2B2D31,
        )
        embed.add_field(name="📋 Queue", value="*Empty*", inline=True)
        embed.add_field(name="🔊 Volume", value="100%", inline=True)
        embed.add_field(name="🔁 Loop", value="Off", inline=True)
        embed.set_footer(text="Single-Message Clean Player Mode · Powered by Music Bot V3 & MySQL")
        return embed

    track = player.now_playing
    try:
        fraction = float(player.progress_fraction())
    except (TypeError, ValueError):
        fraction = 0.0
    elapsed_val = getattr(player, "elapsed_seconds", 0)
    try:
        elapsed = format_duration(int(elapsed_val))
    except (TypeError, ValueError):
        elapsed = "0:00"
    total    = format_duration(track.duration) if getattr(track, "duration", 0) else "?"
    paused   = bool(getattr(player, "is_paused", False) or getattr(player, "paused_at", None) is not None)
    bar_line = make_knob_progress_bar(fraction, elapsed, total, paused=paused, url=getattr(track, "url", "") or "")

    embed = discord.Embed(
        title=f"🎵 {truncate(track.title, 80)}",
        url=track.url or None,
        description=f"**Artist:** {truncate(track.uploader or 'Unknown', 40)}\n{bar_line}",
        color=color,
    )
    if track.thumbnail:
        embed.set_thumbnail(url=track.thumbnail)

    is_mystery = bool(getattr(player, "mystery_dj", False))
    req_str = (
        "🎭 Mystery DJ"
        if is_mystery
        else (f"@{track.requested_by_name}" if track.requested_by_name else "—")
    )
    embed.add_field(name="👤 Requested By", value=req_str, inline=True)
    embed.add_field(name="🔊 Volume", value=f"{int(player.volume * 100)}%", inline=True)
    embed.add_field(name="🔁 Loop", value=str(player.loop_mode.value).capitalize(), inline=True)

    # Up next preview (first 3 tracks)
    q_tracks = list(player.queue)[:3]
    if q_tracks:
        up_next_lines = [f"`{i+1}.` [{truncate(t.title, 40)}]({t.url})" for i, t in enumerate(q_tracks)]
        total_q = len(player.queue)
        more = f"\n*...and {total_q - len(q_tracks)} more in queue*" if total_q > 3 else ""
        up_next_val = "\n".join(up_next_lines) + more
        if len(up_next_val) > 1024:
            up_next_val = up_next_val[:1021] + "..."
        embed.add_field(name=f"📋 Up Next ({total_q})", value=up_next_val, inline=False)
    else:
        embed.add_field(name="📋 Up Next", value="*Queue is empty*", inline=False)

    embed.set_footer(text="Type any song title or URL below to queue. Messages are automatically cleaned.")
    return embed

