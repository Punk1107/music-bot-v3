# -*- coding: utf-8 -*-
"""
cogs/analytics_cog.py — Tier Analytics Dashboard for Music Bot V3.

Commands (/analytics group):
  /analytics heatmap  — Day-of-week x hour heatmap of listening activity
  /analytics genre    — Genre distribution inferred from metadata (no AI)
  /analytics peak     — Top peak listening hours with bar chart
  /analytics top      — Top Artists / Top Channels leaderboard
  /analytics streak   — Listening streak tracker (7/15/30 days)
"""

from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import TYPE_CHECKING, Optional

import discord
from discord import app_commands
from discord.ext import commands

if TYPE_CHECKING:
    from main import MusicBot

logger = logging.getLogger(__name__)


# ── Render helpers ─────────────────────────────────────────────────────────────

def _bar(value: int, max_val: int, width: int = 10) -> str:
    """Render a Unicode block progress bar."""
    if max_val == 0:
        return "░" * width
    filled = round((value / max_val) * width)
    return "█" * filled + "░" * (width - filled)


def _heat_cell(value: int, max_val: int) -> str:
    """Map a play count to a heat emoji."""
    if max_val == 0 or value == 0:
        return "⬛"
    ratio = value / max_val
    if ratio >= 0.75:
        return "🟥"
    if ratio >= 0.50:
        return "🟧"
    if ratio >= 0.25:
        return "🟨"
    return "🟩"


def _medal(n: int) -> str:
    medals = ["🥇", "🥈", "🥉"]
    return medals[n] if n < 3 else f"`#{n + 1}`"


def _hour_fmt(h: int) -> str:
    return f"{h:02d}:00"


def _guild_name(interaction: discord.Interaction) -> str:
    return interaction.guild.name if interaction.guild else "Server"


# ── Analytics Cog ──────────────────────────────────────────────────────────────

class AnalyticsCog(commands.Cog, name="Analytics"):
    """Tier Analytics — deep listening statistics for your server."""

    def __init__(self, bot: "MusicBot") -> None:
        self.bot = bot

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.guild_id is None:
            if not interaction.response.is_done():
                await interaction.response.send_message(
                    "❌ This command can only be used in a server.", ephemeral=True
                )
            else:
                await interaction.followup.send(
                    "❌ This command can only be used in a server.", ephemeral=True
                )
            return False
        return True

    analytics = app_commands.Group(
        name        = "analytics",
        description = "📊 Tier Analytics — listening insights for your server",
        guild_only  = True,
    )

    # ── /analytics heatmap ────────────────────────────────────────────────────

    @analytics.command(
        name        = "heatmap",
        description = "🌡️ Heatmap of listening activity by day-of-week and hour",
    )
    @app_commands.describe(days="Look-back window in days (default: 30)")
    async def analytics_heatmap(
        self,
        interaction: discord.Interaction,
        days: int = 30,
    ) -> None:
        await interaction.response.defer()
        if not interaction.guild_id:
            await interaction.followup.send("This command can only be used in a server.", ephemeral=True)
            return

        days = max(1, min(days, 365))
        heatmap = await self.bot.db.get_analytics_heatmap(interaction.guild_id, days)

        # Find global max for scaling
        all_vals = [v for row in heatmap.values() for v in row]
        max_val  = max(all_vals) if all_vals else 1

        # Hour markers every 6 hours
        hour_header = "     " + "".join(
            f"`{h:02d}`" if h % 6 == 0 else "    "
            for h in range(24)
        )

        lines: list[str] = []
        days_order = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
        for day in days_order:
            row_data = heatmap[day]
            cells    = "".join(_heat_cell(v, max_val) for v in row_data)
            total    = sum(row_data)
            lines.append(f"`{day}` {cells} `{total:>3}`")

        legend = "⬛ None  🟩 Low  🟨 Mid  🟧 High  🟥 Peak"

        embed = discord.Embed(
            title       = "🌡️  Listening Heatmap",
            description = (
                f"Activity over the last **{days} days** · each cell = 1 hour\n\n"
                + hour_header + "\n"
                + "\n".join(lines)
                + f"\n\n{legend}"
            ),
            color = 0xFF6B6B,
        )
        embed.set_footer(text=f"📊 Tier Analytics · {_guild_name(interaction)}")
        await interaction.followup.send(embed=embed)

    # ── /analytics genre ──────────────────────────────────────────────────────

    @analytics.command(
        name        = "genre",
        description = "🎼 Genre distribution inferred from track metadata",
    )
    @app_commands.describe(days="Look-back window in days (default: 30)")
    async def analytics_genre(
        self,
        interaction: discord.Interaction,
        days: int = 30,
    ) -> None:
        await interaction.response.defer()
        if not interaction.guild_id:
            await interaction.followup.send("This command can only be used in a server.", ephemeral=True)
            return

        days   = max(1, min(days, 365))
        genres = await self.bot.db.get_analytics_genre(interaction.guild_id, days)

        if not genres:
            embed = discord.Embed(
                title       = "🎼 Genre Statistics",
                description = "No play history found. Start listening to see genre stats!",
                color       = 0x95A5A6,
            )
            await interaction.followup.send(embed=embed)
            return

        total   = sum(g["count"] for g in genres)
        max_cnt = genres[0]["count"] if genres else 1

        _EMOJI: dict[str, str] = {
            "Lo-fi":     "☕", "Hip-Hop":  "🎤", "Pop":       "🌟",
            "Rock":      "🎸", "EDM":      "⚡", "Jazz":      "🎷",
            "Classical": "🎻", "R&B":      "💜", "Country":   "🤠",
            "Anime":     "✨", "Gaming":   "🎮", "Other":     "🎵",
        }

        lines: list[str] = []
        for i, g in enumerate(genres[:12]):
            emoji = _EMOJI.get(g["genre"], "🎵")
            pct   = (g["count"] / total * 100) if total else 0
            bar   = _bar(g["count"], max_cnt, width=12)
            medal = _medal(i)
            lines.append(
                f"{medal} {emoji} **{g['genre']}**\n"
                f"    `{bar}` {g['count']} plays ({pct:.1f}%)"
            )

        embed = discord.Embed(
            title       = "🎼  Genre Statistics",
            description = (
                f"Analysed **{total}** plays over **{days} days**\n"
                "*(Inferred from title & uploader metadata)*\n\n"
                + "\n".join(lines)
            ),
            color = 0xA29BFE,
        )
        embed.set_footer(text=f"📊 Tier Analytics · {_guild_name(interaction)}")
        await interaction.followup.send(embed=embed)

    # ── /analytics peak ───────────────────────────────────────────────────────

    @analytics.command(
        name        = "peak",
        description = "⏰ Peak listening hours — when your server is most active",
    )
    @app_commands.describe(days="Look-back window in days (default: 30)")
    async def analytics_peak(
        self,
        interaction: discord.Interaction,
        days: int = 30,
    ) -> None:
        await interaction.response.defer()
        if not interaction.guild_id:
            await interaction.followup.send("This command can only be used in a server.", ephemeral=True)
            return

        days  = max(1, min(days, 365))
        hours = await self.bot.db.get_analytics_peak_hours(interaction.guild_id, days)

        if not hours:
            embed = discord.Embed(
                title       = "⏰ Peak Listening Hours",
                description = "No play history found yet!",
                color       = 0x95A5A6,
            )
            await interaction.followup.send(embed=embed)
            return

        max_plays = hours[0]["plays"] if hours else 1
        total     = sum(h["plays"] for h in hours)

        # Top 3 highlights
        top_section: list[str] = []
        for i, h in enumerate(hours[:3]):
            end_hour = (h["hour"] + 1) % 24
            medal    = _medal(i)
            pct      = h["plays"] / total * 100 if total else 0
            top_section.append(
                f"{medal} **{_hour_fmt(h['hour'])} – {_hour_fmt(end_hour)}**  "
                f"`{h['plays']} plays` ({pct:.1f}%)"
            )

        # Full 24h chart, 2 columns
        by_hour = {h["hour"]: h["plays"] for h in hours}
        chart_lines: list[str] = []
        for h in range(0, 24, 2):
            lp = by_hour.get(h, 0)
            rp = by_hour.get(h + 1, 0)
            chart_lines.append(
                f"`{h:02d}h` `{_bar(lp, max_plays, 8)}` `{lp:>3}`  "
                f"`{h+1:02d}h` `{_bar(rp, max_plays, 8)}` `{rp:>3}`"
            )

        embed = discord.Embed(
            title       = "⏰  Peak Listening Hours",
            description = (
                f"**{total}** total plays · last **{days} days**\n\n"
                "**🏆 Top Peak Times**\n"
                + "\n".join(top_section)
                + "\n\n**📊 Hourly Breakdown**\n"
                + "\n".join(chart_lines)
            ),
            color = 0xFD79A8,
        )
        embed.set_footer(text=f"📊 Tier Analytics · {_guild_name(interaction)}")
        await interaction.followup.send(embed=embed)

    # ── /analytics top ────────────────────────────────────────────────────────

    @analytics.command(
        name        = "top",
        description = "🎤 Top Artists and Top Channels leaderboard",
    )
    @app_commands.describe(
        days  = "Look-back window in days (default: 30)",
        limit = "Number of entries to show (default: 10, max: 15)",
    )
    async def analytics_top(
        self,
        interaction: discord.Interaction,
        days:  int = 30,
        limit: int = 10,
    ) -> None:
        await interaction.response.defer()
        if not interaction.guild_id:
            await interaction.followup.send("This command can only be used in a server.", ephemeral=True)
            return

        days  = max(1, min(days, 365))
        limit = max(1, min(limit, 15))
        data  = await self.bot.db.get_analytics_top_entities(
            interaction.guild_id, days, limit
        )

        artists  = data.get("artists",  [])
        channels = data.get("channels", [])

        if not artists:
            embed = discord.Embed(
                title       = "🎤 Top Artists",
                description = "No play history found yet. Start listening!",
                color       = 0x95A5A6,
            )
            await interaction.followup.send(embed=embed)
            return

        max_plays = artists[0]["plays"] if artists else 1

        art_lines: list[str] = []
        for i, a in enumerate(artists):
            bar      = _bar(a["plays"], max_plays, width=10)
            minutes  = a.get("minutes", 0)
            time_str = f"{minutes}min" if minutes < 60 else f"{minutes // 60}h {minutes % 60}min"
            art_lines.append(
                f"{_medal(i)} **{discord.utils.escape_markdown(a['name'][:30])}**\n"
                f"    `{bar}` {a['plays']} plays · ⏱ {time_str}"
            )

        ch_lines: list[str] = []
        for i, c in enumerate(channels[:5]):
            ch_lines.append(
                f"{_medal(i)} **{discord.utils.escape_markdown(c['name'][:30])}** "
                f"— {c['plays']} plays"
            )

        art_text = "\n".join(art_lines) or "*No data*"
        if len(art_text) > 1024:
            trimmed: list[str] = []
            cur_len = 0
            for ln in art_lines:
                add_len = len(ln) + (1 if trimmed else 0)
                if cur_len + add_len > 1000:
                    break
                trimmed.append(ln)
                cur_len += add_len
            art_text = "\n".join(trimmed) + "\n*…truncated*"

        ch_text = "\n".join(ch_lines) or "*No data*"
        if len(ch_text) > 1024:
            ch_text = ch_text[:1020] + "…"

        embed = discord.Embed(
            title = "🎤  Top Artists & Channels",
            color = 0x6C5CE7,
        )
        embed.add_field(
            name   = f"🎵 Top Artists — last {days} days",
            value  = art_text,
            inline = False,
        )
        embed.add_field(
            name   = "📺 Top Channels (Top 5)",
            value  = ch_text,
            inline = False,
        )
        embed.set_footer(text=f"📊 Tier Analytics · {_guild_name(interaction)}")
        await interaction.followup.send(embed=embed)

    # ── /analytics streak ─────────────────────────────────────────────────────

    @analytics.command(
        name        = "streak",
        description = "🔥 Listening streak — consecutive active days tracker",
    )
    @app_commands.describe(user="Target user (default: server-wide)")
    async def analytics_streak(
        self,
        interaction: discord.Interaction,
        user: discord.Member | None = None,
    ) -> None:
        await interaction.response.defer()
        if not interaction.guild_id:
            await interaction.followup.send("This command can only be used in a server.", ephemeral=True)
            return

        uid  = user.id if user else None
        data = await self.bot.db.get_analytics_streak(interaction.guild_id, uid)

        current = data["current_streak"]
        longest = data["longest_streak"]
        total   = data["total_days"]
        dates   = data["active_dates"]

        def streak_icon(n: int) -> str:
            if n >= 30: return "🔥🔥🔥"
            if n >= 15: return "🔥🔥"
            if n >= 7:  return "🔥"
            if n >= 3:  return "✨"
            if n >= 1:  return "⚡"
            return "💤"

        # 5-week calendar grid
        today      = date.today()
        active_set = set(date.fromisoformat(d) for d in dates)
        # Start from Monday 4 weeks ago
        start = today - timedelta(days=today.weekday()) - timedelta(weeks=4)

        calendar_lines: list[str] = ["`  Mo Tu We Th Fr Sa Su`"]
        for week in range(5):
            row        = ""
            week_start = start + timedelta(weeks=week)
            for dow in range(7):
                day = week_start + timedelta(days=dow)
                if day > today:
                    row += "   "
                elif day in active_set:
                    row += " ✅"
                else:
                    row += " ◻️"
            week_label = week_start.strftime("%m/%d")
            calendar_lines.append(f"`{week_label}`{row}")

        milestones: list[str] = []
        for days_ms, label in [(7, "7-Day 🔥"), (15, "15-Day 🔥🔥"), (30, "30-Day 🔥🔥🔥")]:
            check = "✅" if longest >= days_ms else "⬜"
            milestones.append(f"{check} {label} Streak")

        title_suffix = f" — {user.display_name}" if user else ""
        embed = discord.Embed(
            title       = f"🔥  Listening Streak{title_suffix}",
            description = (
                f"{streak_icon(current)} **Current Streak: {current} day{'s' if current != 1 else ''}**\n"
                f"🏆 **Longest Streak: {longest} day{'s' if longest != 1 else ''}**\n"
                f"📅 **Total Active Days: {total}**\n\n"
                "**📆 Last 5 Weeks  (✅ = active)**\n"
                + "\n".join(calendar_lines)
                + "\n\n**🏅 Milestones**\n"
                + "\n".join(milestones)
            ),
            color = 0xFF7F50,
        )
        if user:
            embed.set_thumbnail(url=user.display_avatar.url)
        embed.set_footer(text=f"📊 Tier Analytics · {_guild_name(interaction)}")
        await interaction.followup.send(embed=embed)

    # ── Gen 6.0 Domain 2: Algorithmic Music Intelligence Subcommands ─────────

    @analytics.command(
        name="mixguide",
        description="🔑 2.4 Harmonic Camelot Key & BPM Mixing Advisor for current queue",
    )
    async def analytics_mixguide(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(thinking=True)
        player = self.bot.get_player(interaction.guild_id)
        if not player.now_playing:
            await interaction.followup.send("No track is currently playing.", ephemeral=True)
            return

        from intelligence.spectral import camelot_distance
        intel = getattr(self.bot, "intelligence", None)
        now = player.now_playing
        now_prof = getattr(now, "audio_profile", None)
        if now_prof is None and intel is not None:
            now_prof = await intel.profile_track(now, duration_sec=20)

        now_cam = now_prof.camelot_key if now_prof else "Unknown"
        now_key = now_prof.key_name if now_prof else "Unknown"
        now_bpm = (now_prof.bpm if now_prof else None) or getattr(now, "detected_bpm", None)
        bpm_txt = f"{now_bpm:.1f} BPM" if now_bpm else "—"

        lines = [
            f"**Now Playing:** {now.short_title}",
            f"**Key:** `{now_cam}` ({now_key}) · **Tempo:** `{bpm_txt}`\n",
        ]
        queue = player.queue[:10]
        if queue:
            lines.append("**Up Next Harmonic Compatibility (`d_Cam ≤ 1` = ✅):**")
            for idx, tr in enumerate(queue, 1):
                tp = getattr(tr, "audio_profile", None)
                if tp and tp.camelot_key:
                    dist = camelot_distance(now_cam, tp.camelot_key)
                    badge = "✅ Harmonic" if dist <= 1 else f"d={dist}"
                    tbpm = f"{tp.bpm:.0f} BPM" if tp.bpm else "—"
                    lines.append(f"`#{idx}` {tr.short_title[:38]} — `{tp.camelot_key}` · `{tbpm}` ({badge})")
                else:
                    lines.append(f"`#{idx}` {tr.short_title[:38]} — *pending profile*")
        else:
            lines.append("*Queue is empty — add tracks to inspect harmonic transitions.*")

        embed = discord.Embed(
            title="🔑 Harmonic Camelot Mixing Advisor",
            description="\n".join(lines),
            color=0x1ABC9C,
        )
        embed.set_footer(text="Gen 6.0 Feature 2.4 • Krumhansl-Schmuckler Chroma + Camelot Wheel")
        await interaction.followup.send(embed=embed)

    @analytics.command(
        name="chords",
        description="🎸 2.5 Real-Time Local Chord Detection via Viterbi HMM",
    )
    async def analytics_chords(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(thinking=True)
        player = self.bot.get_player(interaction.guild_id)
        if not player.now_playing:
            await interaction.followup.send("No track is currently playing.", ephemeral=True)
            return

        from intelligence.spectral import format_chord_progression
        intel = getattr(self.bot, "intelligence", None)
        now = player.now_playing
        prof = getattr(now, "audio_profile", None)
        if prof is None and intel is not None:
            prof = await intel.profile_track(now, duration_sec=25)

        if not prof or not prof.chords:
            await interaction.followup.send("Could not decode chord progression for this track.", ephemeral=True)
            return

        cur_chord = prof.chord_at(float(player.elapsed_seconds)) or prof.chords[0].chord
        prog = format_chord_progression(prof.chords, max_chords=12)
        embed = discord.Embed(
            title="🎸 Local Viterbi HMM Chord Progression",
            description=(
                f"**Track:** {now.short_title}\n"
                f"**Key:** `{prof.camelot_key}` ({prof.key_name})\n"
                f"**Active Chord:** **`{cur_chord}`**\n\n"
                f"**Progression:**\n`{prog}`"
            ),
            color=0x9B59B6,
        )
        embed.set_footer(text="Gen 6.0 Feature 2.5 • 500ms Chromagram + Log-Space Viterbi HMM")
        await interaction.followup.send(embed=embed)

    @analytics.command(
        name="drscore",
        description="📊 2.6 Dynamic Range (DR) Crest-Factor Audiophile Score (DR1–DR14+)",
    )
    async def analytics_drscore(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(thinking=True)
        player = self.bot.get_player(interaction.guild_id)
        if not player.now_playing:
            await interaction.followup.send("No track is currently playing.", ephemeral=True)
            return

        intel = getattr(self.bot, "intelligence", None)
        now = player.now_playing
        prof = getattr(now, "audio_profile", None)
        if prof is None and intel is not None:
            prof = await intel.profile_track(now, duration_sec=30)

        if not prof or prof.dr_score <= 0:
            await interaction.followup.send("Could not measure Dynamic Range for this track.", ephemeral=True)
            return

        color = 0x2ED573 if prof.dr_score >= 10 else (0xFFA502 if prof.dr_score >= 6 else 0xFF4757)
        embed = discord.Embed(
            title=f"📊 Dynamic Range Score: DR{prof.dr_score}",
            description=(
                f"**Track:** {now.short_title}\n"
                f"**Grade:** **`DR{prof.dr_score}`** — {prof.dr_label}\n"
                f"**Crest Factor (Top 20% 3s blocks):** `{prof.dr_db:.2f} dB`\n"
                f"**Acoustic Mood:** `{prof.mood.replace('_', ' ').title()}`"
            ),
            color=color,
        )
        embed.set_footer(text="Gen 6.0 Feature 2.6 • DR = 20·log10(x_peak,2 / x_RMS,20%)")
        await interaction.followup.send(embed=embed)

    @analytics.command(
        name="recommend",
        description="🧠 2.3 & 2.10 Offline Markov + ALS/SVD Group-Consensus Recommendations",
    )
    @app_commands.describe(
        count="Number of recommendations (1–10, default 5)",
        enqueue="Automatically add recommended tracks to the queue (default: False)",
    )
    async def analytics_recommend(
        self,
        interaction: discord.Interaction,
        count: int = 5,
        enqueue: bool = False,
    ) -> None:
        await interaction.response.defer(thinking=True)
        intel = getattr(self.bot, "intelligence", None)
        if intel is None:
            await interaction.followup.send("Intelligence engine not initialised.", ephemeral=True)
            return

        top_k = max(1, min(10, int(count)))
        st = intel.get_guild(interaction.guild_id)
        player = self.bot.get_player(interaction.guild_id)
        vc = interaction.guild.voice_client if interaction.guild else None
        vc_user_ids = [m.id for m in vc.channel.members if not m.bot] if (vc and vc.channel) else [interaction.user.id]

        exclude = {t.url for t in player.queue if t.url}
        if player.now_playing and player.now_playing.url:
            exclude.add(player.now_playing.url)

        # Combine 2.10 ALS/SVD VC Group Consensus + 2.3 Markov Co-Occurrence (offloaded from event loop)
        import asyncio
        picks = await asyncio.to_thread(st.als.recommend_for_vc_group, vc_user_ids, exclude=exclude, top_k=top_k)
        source_lbl = "ALS/SVD VC Group Consensus"
        if not picks and player.now_playing and player.now_playing.url:
            picks = await asyncio.to_thread(
                st.markov.predict_next,
                player.now_playing.url,
                prev_id=st._prev_track_key,
                exclude=exclude,
                top_k=top_k,
            )
            source_lbl = "Markov + Personalized PageRank"

        if not picks:
            await interaction.followup.send(
                "Not enough local listening history yet — play a few tracks first to train the local recommender!",
                ephemeral=True,
            )
            return

        from models.track import Track
        added = 0
        lines: list[str] = []
        to_enqueue: list[Track] = []
        for idx, (url, score, meta) in enumerate(picks, 1):
            title = str(meta.get("title") or url)
            lines.append(f"`{idx}.` [{title[:55]}]({url}) *(score `{score:.2f}`)*")
            if enqueue and url.startswith(("http://", "https://")):
                to_enqueue.append(
                    Track(
                        title=title,
                        url=url,
                        duration=int(meta.get("duration") or 0),
                        uploader=str(meta.get("uploader") or "Unknown"),
                        requested_by_id=interaction.user.id,
                        requested_by_name="Local AI",
                    )
                )

        if enqueue and to_enqueue:
            import inspect
            music_cog = self.bot.cogs.get("Music")
            if music_cog and inspect.iscoroutinefunction(getattr(music_cog, "check_enqueue_guards", None)):
                if not await music_cog.check_enqueue_guards(interaction, to_enqueue):
                    return
            vc = None
            if music_cog and inspect.iscoroutinefunction(getattr(music_cog, "_ensure_voice", None)):
                vc = await music_cog._ensure_voice(interaction)
                if not vc:
                    return
            for tr in to_enqueue:
                await player.enqueue(tr)
                added += 1
            if vc and getattr(vc, "channel", None) and hasattr(self.bot, "db") and hasattr(self.bot.db, "save_queue"):
                self.bot.track_task(self.bot.db.save_queue(interaction.guild_id, vc.channel.id, player.queue))
            if vc and not vc.is_playing() and not vc.is_paused() and music_cog:
                self.bot.track_task(music_cog._play_next(interaction.guild_id))

        footer_extra = f" • Enqueued {added} track(s)" if enqueue else ""
        embed = discord.Embed(
            title="🧠 Group-Consensus Offline Recommendations",
            description="\n".join(lines),
            color=0x5865F2,
        )
        embed.set_footer(text=f"Engine: {source_lbl} ({len(vc_user_ids)} VC listener(s)){footer_extra}")
        await interaction.followup.send(embed=embed)

    @analytics.command(
        name="dedupe",
        description="🧹 2.1 & 2.13 Remove cross-version & audio-fingerprint duplicates from queue",
    )
    async def analytics_dedupe(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        if isinstance(interaction.user, discord.Member) and not interaction.user.guild_permissions.administrator:
            cfg = await self.bot.db.get_server_config(interaction.guild_id)
            if getattr(cfg, "dj_role_id", None) and not any(r.id == cfg.dj_role_id for r in interaction.user.roles):
                await interaction.followup.send("❌ DJ role required to deduplicate the queue.", ephemeral=True)
                return
        from collections import deque
        from intelligence.queue_ai import deduplicate_queue

        player = self.bot.get_player(interaction.guild_id)
        async with player.queue_lock:
            kept, removed = deduplicate_queue(list(player._queue), now_playing=player.now_playing)
            if removed:
                player.undo_push("dedupe")
                player._queue = deque(kept)
                player._queue_dirty = True

        if removed:
            player.cancel_prefetch()
            vc = interaction.guild.voice_client if interaction.guild else None
            ch_id = vc.channel.id if (vc and vc.channel) else (player.last_channel_id or 0)
            if ch_id and hasattr(self.bot, "db") and hasattr(self.bot.db, "save_queue"):
                self.bot.track_task(self.bot.db.save_queue(interaction.guild_id, ch_id, player.queue))
            if hasattr(self.bot, "update_clean_board"):
                self.bot.track_task(self.bot.update_clean_board(interaction.guild_id))
            removed_list = "\n".join(f"• {t.short_title}" for t in removed[:8])
            desc = f"Removed **{len(removed)}** duplicate track(s):\n{removed_list}"
        else:
            desc = "Queue is already clean — no cross-version or fingerprint duplicates detected."
        embed = discord.Embed(title="🧹 Smart Queue Deduplicator", description=desc, color=0x2ED573)
        await interaction.followup.send(embed=embed, ephemeral=True)

    @analytics.command(
        name="intelligence",
        description="🤖 Inspect local ML model telemetry (Markov, ALS/SVD, Bandit, SGD Skip-Risk, Fuzzy)",
    )
    async def analytics_intelligence(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        intel = getattr(self.bot, "intelligence", None)
        if intel is None:
            await interaction.followup.send("Intelligence engine not initialised.", ephemeral=True)
            return

        st = intel.get_guild(interaction.guild_id)
        embed = discord.Embed(
            title="🤖 Local Machine Learning Telemetry",
            description="100% Local Offline Linear Algebra & Probability — Zero Cloud AI APIs",
            color=0x5865F2,
        )
        embed.add_field(name="🔗 Markov Graph (2.3)", value=f"`{st.markov.vocab_size}` tracks", inline=True)
        embed.add_field(name="🧮 ALS/SVD Matrix (2.10)", value=f"`{len(st.als._interactions)}` users · `{len(st.als._item_meta)}` items", inline=True)
        embed.add_field(name="🎰 Bandit Arms (2.11)", value=f"`{st.bandit.arm_count}` arms", inline=True)
        embed.add_field(name="📉 SGD Skip-Risk (2.14)", value=f"`{st.sgd_skip.samples_seen}` updates (thr=`{st.sgd_skip.skip_threshold:.2f}`)", inline=True)
        embed.add_field(name="🔎 Fuzzy Index (2.9)", value=f"`{st.fuzzy.size}` indexed titles", inline=True)
        embed.add_field(name="🎵 Cached Profiles", value=f"`{len(intel._profile_cache)}` tracks", inline=True)
        await interaction.followup.send(embed=embed, ephemeral=True)

    # ── Gen 6.0 Feature 3.7: Server Music Time Capsule ────────────────────────

    @analytics.command(
        name="timecapsule",
        description="⏳ 3.7 Recreate a nostalgic playlist from 'this week last year' (or custom date)",
    )
    @app_commands.describe(
        date="Optional anchor date YYYY-MM-DD (defaults to 1 year ago today)",
        enqueue="Add discovered Time Capsule tracks to the queue (default: False)",
    )
    async def analytics_timecapsule(
        self,
        interaction: discord.Interaction,
        date: Optional[str] = None,
        enqueue: bool = False,
    ) -> None:
        await interaction.response.defer(thinking=True)
        tracks, start_str, end_str = await self.bot.db.get_time_capsule_tracks(
            interaction.guild_id,
            target_date=date,
            window_days=7,
            limit=12,
        )
        if not tracks:
            await interaction.followup.send(
                f"⏳ No server history found between `{start_str}` and `{end_str}`.",
                ephemeral=True,
            )
            return

        added = 0
        if enqueue:
            import inspect
            music_cog = self.bot.cogs.get("Music")
            if music_cog and inspect.iscoroutinefunction(getattr(music_cog, "check_enqueue_guards", None)):
                if not await music_cog.check_enqueue_guards(interaction, tracks):
                    return
            vc = None
            if music_cog and inspect.iscoroutinefunction(getattr(music_cog, "_ensure_voice", None)):
                vc = await music_cog._ensure_voice(interaction)
                if not vc:
                    return
            player = self.bot.get_player(interaction.guild_id)
            for tr in tracks:
                tr.requested_by_id = interaction.user.id
                tr.requested_by_name = "Time Capsule"
                await player.enqueue(tr)
                added += 1
            if vc and getattr(vc, "channel", None) and hasattr(self.bot, "db") and hasattr(self.bot.db, "save_queue"):
                self.bot.track_task(self.bot.db.save_queue(interaction.guild_id, vc.channel.id, player.queue))
            if vc and not vc.is_playing() and not vc.is_paused() and music_cog:
                self.bot.track_task(music_cog._play_next(interaction.guild_id))

        lines = [f"`{i}.` [{tr.short_title}]({tr.url}) `{tr.duration_str}`" for i, tr in enumerate(tracks, 1)]
        embed = discord.Embed(
            title=f"⏳ Server Music Time Capsule ({start_str} → {end_str})",
            description="\n".join(lines),
            color=0xE67E22,
        )
        if added:
            embed.set_footer(text=f"Enqueued {added} nostalgic track(s)!")
        await interaction.followup.send(embed=embed)

    # ── Gen 6.0 Feature 3.8: Gamified Server Listening Badges & Leaderboards ──

    @analytics.command(
        name="badges",
        description="🏅 3.8 View earned SQL listening milestone badges & server leaderboard",
    )
    @app_commands.describe(user="Optional member to inspect (omit for server badge leaderboard)")
    async def analytics_badges(
        self,
        interaction: discord.Interaction,
        user: Optional[discord.Member] = None,
    ) -> None:
        await interaction.response.defer()
        if user:
            badges = await self.bot.db.get_user_badges(interaction.guild_id, user.id)
            desc = (
                "\n".join(f"**{b['name']}** — *{b['desc']}*" for b in badges)
                if badges else "No badges earned yet — keep listening to unlock Night Owl DJ, Bass Addict, Audiophile & Speed Demon!"
            )
            embed = discord.Embed(title=f"🏅 {user.display_name}'s Listening Badges", description=desc, color=0xF1C40F)
            await interaction.followup.send(embed=embed)
            return

        board = await self.bot.db.get_badge_leaderboard(interaction.guild_id, limit=10)
        if not board:
            await interaction.followup.send("No listening history recorded yet for badges.", ephemeral=True)
            return
        lines = []
        for idx, row in enumerate(board, 1):
            badge_icons = " ".join(b["name"].split()[0] for b in row["badges"]) or "—"
            lines.append(f"`#{idx}` <@{row['user_id']}> — `{row['badge_count']}` badges ({badge_icons}) · `{row['plays']}` plays")
        embed = discord.Embed(title="🏅 Server Listening Badges Leaderboard", description="\n".join(lines), color=0xF1C40F)
        await interaction.followup.send(embed=embed)

    @analytics.command(
        name="trending",
        description="📈 9.34/9.9/9.40 Half-Life Gravity Trending, Wilson Ranking & KL Taste-Drift",
    )
    async def analytics_trending(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        from core.math_engine import half_life_gravity_score, kl_divergence_taste_drift, wilson_score_lower_bound
        rows = await self.bot.db.get_history(interaction.guild_id, limit=50)
        if not rows:
            await interaction.followup.send("No play history yet for trending analysis.", ephemeral=True)
            return
        grouped: dict[str, list[float]] = {}
        recent_dist: dict[str, float] = {}
        base_dist: dict[str, float] = {}
        from models.track import Track
        for idx, r in enumerate(rows):
            title = "Unknown"
            uploader = "Unknown"
            raw_td = r.get("track_data")
            if raw_td:
                try:
                    tr = Track.from_json(raw_td)
                    title = tr.title or "Unknown"
                    uploader = tr.uploader or "Unknown"
                except Exception:
                    title = str(r.get("title") or "Unknown")
                    uploader = str(r.get("uploader") or "Unknown")
            else:
                title = str(r.get("title") or "Unknown")
                uploader = str(r.get("uploader") or "Unknown")
            age_days = idx * 0.35
            grouped.setdefault(title, []).append(age_days)
            base_dist[uploader] = base_dist.get(uploader, 0.0) + 1.0
            if idx < 15:
                recent_dist[uploader] = recent_dist.get(uploader, 0.0) + 1.0

        scored = sorted(
            [(title, half_life_gravity_score(ages, half_life_days=14.0), len(ages)) for title, ages in grouped.items()],
            key=lambda x: x[1],
            reverse=True,
        )[:10]
        kl = kl_divergence_taste_drift(recent_dist, base_dist)
        lines = [
            f"`#{i}` **{t[:52]}** — Gravity `{sc:.2f}` (Wilson `{wilson_score_lower_bound(cnt, len(rows)):.3f}`)"
            for i, (t, sc, cnt) in enumerate(scored, 1)
        ]
        embed = discord.Embed(
            title="📈 Server Trending (14-Day Half-Life Gravity)",
            description="\n".join(lines),
            color=0x00B4D8,
        )
        embed.set_footer(text=f"KL Taste-Drift D_KL(P || Q) = {kl:.4f} bits")
        await interaction.followup.send(embed=embed)


async def setup(bot: "MusicBot") -> None:
    await bot.add_cog(AnalyticsCog(bot))
