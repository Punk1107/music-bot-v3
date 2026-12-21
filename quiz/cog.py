# -*- coding: utf-8 -*-
"""quiz/cog.py — Discord Slash Commands for Blind Music Quiz & Leaderboard."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Optional

import discord
from discord import app_commands
from discord.ext import commands

import config
from core.i18n import get_locale, t
from quiz.engine import QuizSession
from quiz.glicko2 import (
    Glicko2Registry,
    QuizTournamentBracket,
    TRICK_AUDIO_FILTERS,
)
from quiz.views import QuizQuestionView
from utils.embeds import error_embed, info_embed, success_embed

if TYPE_CHECKING:
    from main import MusicBot

logger = logging.getLogger(__name__)


class QuizCog(commands.Cog, name="Quiz"):
    """Interactive Blind Music Quiz minigame powered by MySQL B-Tree sampling."""

    def __init__(self, bot: "MusicBot") -> None:
        self.bot = bot
        self._active_sessions: dict[int, QuizSession] = {}
        self._start_locks: dict[int, asyncio.Lock] = {}
        self._glicko: dict[int, Glicko2Registry] = {}
        self._tournaments: dict[int, QuizTournamentBracket] = {}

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

    def _get_glicko(self, guild_id: int) -> Glicko2Registry:
        if guild_id not in self._glicko:
            self._glicko[guild_id] = Glicko2Registry()
        return self._glicko[guild_id]

    quiz_group = app_commands.Group(name="quiz", description="Interactive Blind Music Quiz game")

    @quiz_group.command(name="start", description="Start an interactive blind music quiz session")
    @app_commands.describe(
        rounds="Number of quiz rounds (1-10, default: 5)",
        source="Catalog source for random song selection (history, favorites, playlist)",
    )
    @app_commands.choices(source=[
        app_commands.Choice(name="📜 Server Play History (Instant B-Tree Index)", value="history"),
        app_commands.Choice(name="❤️ User Favorites", value="favorites"),
        app_commands.Choice(name="📁 User Playlists", value="playlist"),
    ])
    async def start(
        self,
        interaction: discord.Interaction,
        rounds: int = 5,
        source: str = "history",
    ) -> None:
        await interaction.response.defer()
        guild_id = interaction.guild_id
        if not guild_id:
            return

        locale = await get_locale(guild_id, self.bot.db)
        start_lock = self._start_locks.setdefault(guild_id, asyncio.Lock())
        async with start_lock:
            if guild_id in self._active_sessions and self._active_sessions[guild_id].is_active:
                await interaction.followup.send(
                    embed=error_embed("Quiz in Progress", "A music quiz is already active in this server! Finish it first."),
                    ephemeral=True,
                )
                return

            member = interaction.user
            if not isinstance(member, discord.Member) or not member.voice or not member.voice.channel:
                await interaction.followup.send(
                    embed=error_embed(t("title.not_in_voice", locale), t("error.not_in_voice", locale)),
                    ephemeral=True,
                )
                return

            channel = member.voice.channel
            guild = interaction.guild
            vc = guild.voice_client if guild else None

            if not vc:
                try:
                    vc = await channel.connect(self_deaf=True)
                except Exception as e:
                    await interaction.followup.send(
                        embed=error_embed("Voice Connection Failed", str(e)), ephemeral=True
                    )
                    return
            elif vc.channel and vc.channel != channel:
                await interaction.followup.send(
                    embed=error_embed(t("title.wrong_channel", locale), t("error.wrong_channel", locale, channel=getattr(vc.channel, "name", "voice"))),
                    ephemeral=True,
                )
                return

            # Initialize session atomically inside start_lock
            session = QuizSession(
                bot=self.bot,
                guild_id=guild_id,
                channel=interaction.channel,  # type: ignore
                total_rounds=rounds,
                source=source,
            )
            self._active_sessions[guild_id] = session
            session.is_active = True

        start_embed = discord.Embed(
            title="🎮 Blind Music Quiz Starting!",
            description=(
                f"**Rounds:** `{session.total_rounds}`\n"
                f"**Source:** `{source.capitalize()}`\n\n"
                "Listen closely to the audio snippet and select the correct title from the 4 buttons, "
                "or type your guess directly in this channel!\n\n"
                "🎯 *First correct answer receives bonus points!*"
            ),
            color=0x5865F2,
        )
        start_embed.set_footer(text="Powered by MySQL 8.0+ B-Tree Sampling • Music Bot Gen 5.0")
        await interaction.followup.send(embed=start_embed)

        # Run game loop as background task
        self.bot.track_task(self._run_quiz_game(session, vc, locale))

    async def _run_quiz_game(self, session: QuizSession, vc: discord.VoiceClient, locale: str) -> None:
        guild_id = session.guild_id
        try:
            for round_num in range(1, session.total_rounds + 1):
                round_data = await session.prepare_round()
                if not round_data:
                    await session.channel.send(
                        embed=error_embed("Quiz Ended", t("quiz.empty_source", locale))
                    )
                    break

                track = round_data["track"]
                options = round_data["options"]
                correct_idx = round_data["correct_index"]

                # Resolve audio URL
                stream_url = None
                try:
                    if getattr(track, "stream_url_cache", None) and getattr(track, "stream_url_expires", None) is None:
                        stream_url = track.stream_url_cache
                    else:
                        router = getattr(self.bot, "sources_router", None)
                        if router and hasattr(router, "is_supported") and router.is_supported(track.url):
                            stream_url = await router.get_stream_url(track)
                        else:
                            stream_url = await self.bot.youtube.get_stream_url(track.url, track)
                except Exception:
                    stream_url = None

                if not stream_url:
                    session.round_active = False
                    continue

                # Refresh live VoiceClient and verify still connected before spawning FFmpeg
                guild_now = self.bot.get_guild(guild_id)
                live_vc = guild_now.voice_client if guild_now else vc
                if not live_vc or not live_vc.is_connected():
                    session.round_active = False
                    break
                vc = live_vc

                # Play snippet for 20 seconds (bump _play_seq first so MusicCog._after_track ignores vc.stop())
                if hasattr(self.bot, "get_player"):
                    _p = self.bot.get_player(guild_id)
                    if _p is not None:
                        _p._play_seq = getattr(_p, "_play_seq", 0) + 1
                        _p.now_playing = None
                        if getattr(_p, "is_radio_mode", False):
                            _p.is_radio_mode = False
                            rw = getattr(self.bot, "radio_watchdog", None)
                            if rw:
                                rw.unregister(guild_id)
                        if hasattr(_p, "cancel_prefetch"):
                            _p.cancel_prefetch()
                if vc.is_playing() or vc.is_paused():
                    vc.stop()

                ffmpeg_opts = self.bot.audio_processor.build_ffmpeg_options(
                    volume=0.8,
                    http_headers=getattr(track, "http_headers", None),
                )
                source = discord.FFmpegPCMAudio(stream_url, **ffmpeg_opts)
                try:
                    vc.play(source)
                except Exception:
                    try:
                        source.cleanup()
                    except Exception:
                        pass
                    session.round_active = False
                    break

                # Send Question View
                view = QuizQuestionView(session, options)
                q_embed = discord.Embed(
                    title=f"🎵 Round {round_num} of {session.total_rounds}: Guess the Song!",
                    description="Listen to the snippet! Click the correct button or type your guess in chat.\n⏳ You have **20 seconds**!",
                    color=0x1DB954,
                )
                q_msg = await session.channel.send(embed=q_embed, view=view)

                # Listen for chat guesses concurrently
                def check_msg(m: discord.Message) -> bool:
                    return m.channel.id == session.channel.id and not m.author.bot

                running_loop = asyncio.get_running_loop()
                end_time = running_loop.time() + 20.0
                while running_loop.time() < end_time and session.round_active:
                    timeout = max(0.5, end_time - running_loop.time())
                    try:
                        msg = await self.bot.wait_for("message", check=check_msg, timeout=timeout)
                        if session.register_text_guess(msg.author, msg.content):
                            await session.channel.send(
                                f"🎯 **{msg.author.display_name}** guessed it correctly in chat: **{track.title}**! (+15 pts)"
                            )
                            break
                    except asyncio.TimeoutError:
                        break

                session.round_active = False
                for child in view.children:
                    if hasattr(child, "disabled"):
                        child.disabled = True  # type: ignore[attr-defined]
                view.stop()
                try:
                    await q_msg.edit(view=view)
                except Exception:
                    pass
                if vc.is_playing() or vc.is_paused():
                    vc.stop()

                # Announce round conclusion
                correct_title = options[correct_idx]
                r_embed = discord.Embed(
                    title=f"🔔 Round {round_num} Concluded!",
                    description=f"The song was: **{correct_title}**\n[Listen to Track]({track.url})",
                    color=0xF1C40F,
                )
                if track.thumbnail:
                    r_embed.set_thumbnail(url=track.thumbnail)

                if session.scores:
                    top_players = sorted(session.scores.items(), key=lambda x: x[1], reverse=True)[:5]
                    standings = "\n".join(
                        f"`{i+1}.` {session.user_names.get(uid, f'User {uid}')} — **{pts} pts**"
                        for i, (uid, pts) in enumerate(top_players)
                    )
                    r_embed.add_field(name="🏆 Current Standings", value=standings, inline=False)

                await session.channel.send(embed=r_embed)
                await asyncio.sleep(3.0)

            # Final Game Results & MySQL Leaderboard Recording
            final_embed = discord.Embed(
                title="🏁 Music Quiz Finished!",
                color=0x2ED573,
            )
            if session.scores:
                sorted_scores = sorted(session.scores.items(), key=lambda x: x[1], reverse=True)
                winner_id, winner_pts = sorted_scores[0]
                winner_name = session.user_names.get(winner_id, f"User {winner_id}")
                final_embed.description = f"🥇 Winner: **{winner_name}** with **{winner_pts} points**!\n\nAll scores have been recorded to the server Leaderboard."

                # Record scores into MySQL database
                for uid, pts in session.scores.items():
                    is_winner = (uid == winner_id)
                    await self.bot.db.record_quiz_score(guild_id, uid, pts, won=is_winner)

                # Gen 6.0 Feature 3.9: Update Glicko-2 skill ratings for multi-player matches
                if len(sorted_scores) >= 2:
                    glicko = self._get_glicko(guild_id)
                    for idx_a in range(len(sorted_scores)):
                        uid_a, pts_a = sorted_scores[idx_a]
                        for idx_b in range(idx_a + 1, len(sorted_scores)):
                            uid_b, pts_b = sorted_scores[idx_b]
                            glicko.record_match(uid_a, uid_b, draw=(pts_a == pts_b))
            else:
                final_embed.description = "No points were scored this session. Try again soon!"

            await session.channel.send(embed=final_embed)

        except Exception as exc:
            logger.error("Quiz session error: %s", exc)
        finally:
            session.round_active = False
            session.is_active = False
            self._active_sessions.pop(guild_id, None)
            try:
                g_end = self.bot.get_guild(guild_id)
                end_vc = g_end.voice_client if g_end else vc
                if end_vc and (end_vc.is_playing() or end_vc.is_paused()):
                    end_vc.stop()
            except Exception:
                pass

    @quiz_group.command(name="leaderboard", description="Display the guild's Music Quiz Leaderboard")
    @app_commands.describe(limit="Number of top players to display (default: 10)")
    async def leaderboard(self, interaction: discord.Interaction, limit: int = 10) -> None:
        await interaction.response.defer()
        guild_id = interaction.guild_id
        if not guild_id:
            return

        rows = await self.bot.db.get_quiz_leaderboard(guild_id, limit=max(1, min(25, limit)))
        if not rows:
            embed = info_embed(
                "Quiz Leaderboard",
                "No quiz scores recorded yet in this server! Start a game with `/quiz start`."
            )
            await interaction.followup.send(embed=embed)
            return

        lines = []
        medals = ["🥇", "🥈", "🥉"]
        for idx, row in enumerate(rows):
            rank = medals[idx] if idx < 3 else f"`{idx+1}.`"
            user_id = row["user_id"]
            member = interaction.guild.get_member(user_id) if interaction.guild else None
            name = member.display_name if member else f"User {user_id}"
            lines.append(
                f"{rank} **{name}** — `{row['score']} pts` (Won: `{row['games_won']}`, Correct: `{row['correct_answers']}`)"
            )

        embed = discord.Embed(
            title="🏆 Music Quiz Hall of Fame",
            description="\n".join(lines),
            color=0xF1C40F,
        )
        embed.set_footer(text="MySQL 8.0+ Persistent Leaderboard • Music Bot Gen 5.0")
        await interaction.followup.send(embed=embed)

    # ── Gen 6.0 Feature 3.2: Blind Music Quiz 2.0 Tournament Engine ──────────

    @quiz_group.command(name="tournament", description="3.2 Start or view a Blind Music Quiz 2.0 single-elimination bracket")
    @app_commands.describe(
        trick="Trick audio filter for bracket rounds (normal, reverse, nightcore15, bandpass)",
        action="start (seed active VC listeners) or status",
    )
    @app_commands.choices(
        trick=[
            app_commands.Choice(name="Normal Audio", value="normal"),
            app_commands.Choice(name="🔄 Reverse PCM (areverse)", value="reverse"),
            app_commands.Choice(name="⚡ 1.5x Nightcore", value="nightcore15"),
            app_commands.Choice(name="📻 Radio Bandpass", value="bandpass"),
        ],
        action=[
            app_commands.Choice(name="Start New Bracket", value="start"),
            app_commands.Choice(name="View Current Bracket", value="status"),
        ],
    )
    async def quiz_tournament(
        self,
        interaction: discord.Interaction,
        action: str = "start",
        trick: str = "normal",
    ) -> None:
        await interaction.response.defer()
        gid = interaction.guild_id
        if not gid:
            return
        if action == "status":
            br = self._tournaments.get(gid)
            if not br:
                await interaction.followup.send(embed=info_embed("Tournament", "No active tournament. Use `/quiz tournament start`."), ephemeral=True)
                return
        else:
            member = interaction.user
            vc = interaction.guild.voice_client if interaction.guild else None
            ch = (vc.channel if vc and vc.channel else (member.voice.channel if isinstance(member, discord.Member) and member.voice else None))
            players = [m.id for m in ch.members if not m.bot] if ch else [interaction.user.id]
            br = QuizTournamentBracket(players, trick_mode=trick)
            self._tournaments[gid] = br

        lines = [
            f"**Players:** `{len(br.players)}` · **Byes:** `{br.byes}` (`2^⌈log₂ P⌉ − P`)",
            f"**Round:** `{br.round_num}` · **Trick Filter:** `{br.trick_mode}` (`{TRICK_AUDIO_FILTERS[br.trick_mode] or 'none'}`)",
            f"**Steal Mode:** `3.0s secondary buzzer enabled`\n",
        ]
        for m in br.matches:
            if m.round_num != br.round_num:
                continue
            opp = f"<@{m.player_b}>" if m.player_b else "*BYE*"
            win_str = f" → 🏆 <@{m.winner}>" if m.winner else ""
            lines.append(f"`M{m.match_id}` <@{m.player_a}> vs {opp}{win_str}")
        if br.champion:
            lines.append(f"\n🏆 **Champion:** <@{br.champion}>")
        await interaction.followup.send(
            embed=discord.Embed(title="🏆 Blind Music Quiz 2.0 Tournament", description="\n".join(lines), color=0xF1C40F)
        )

    # ── Gen 6.0 Feature 3.9: Glicko-2 Skill Rating Engine ────────────────────

    @quiz_group.command(name="rating", description="3.9 View Glicko-2 skill rating (μ, φ, σ) & rated leaderboard")
    @app_commands.describe(user="Optional player to inspect")
    async def quiz_rating(self, interaction: discord.Interaction, user: Optional[discord.Member] = None) -> None:
        await interaction.response.defer(ephemeral=True)
        gid = interaction.guild_id
        if not gid:
            return
        reg = self._get_glicko(gid)
        if user:
            p = reg.peek(user.id)
            desc = (
                f"**Player:** {user.mention}\n"
                f"**Rating (μ):** `{p.rating:.1f}` ± `{p.rd:.1f}` (RD φ)\n"
                f"**Volatility (σ):** `{p.volatility:.4f}`\n"
                f"**Record:** `{p.wins}W / {max(0, p.games_played - p.wins)}L`"
            )
            await interaction.followup.send(embed=info_embed("📈 Glicko-2 Skill Profile", desc), ephemeral=True)
            return
        top = reg.leaderboard(limit=10)
        if not top:
            await interaction.followup.send(embed=info_embed("📈 Glicko-2 Ratings", "No rated quiz matches played yet."), ephemeral=True)
            return
        lines = [
            f"`#{i}` <@{p.user_id}> — **`{p.rating:.0f}`** `±{p.rd:.0f}` (σ=`{p.volatility:.3f}`, {p.wins}W/{p.games_played}G)"
            for i, p in enumerate(top, 1)
        ]
        await interaction.followup.send(embed=info_embed("📈 Glicko-2 Quiz Leaderboard", "\n".join(lines)), ephemeral=True)

    # ── Gen 6.0 Feature 3.1: "Pass the Aux" Party Turn Rotation ──────────────

    async def _check_party_permissions(
        self,
        interaction: discord.Interaction,
        *,
        allow_aux_holder: bool = False,
        aux_holder_id: Optional[int] = None,
    ) -> bool:
        """Require caller in bot's voice channel and either DJ/Admin or current Aux holder."""
        member = interaction.user
        if not isinstance(member, discord.Member):
            return True
        if member.guild_permissions.administrator:
            return True
        vc = interaction.guild.voice_client if interaction.guild else None
        if vc and vc.channel:
            user_voice = getattr(member, "voice", None)
            if not user_voice or user_voice.channel != vc.channel:
                await interaction.followup.send(
                    embed=error_embed("Wrong Channel", f"Join **{getattr(vc.channel, 'name', 'voice')}** first."),
                    ephemeral=True,
                )
                return False
        if allow_aux_holder and aux_holder_id is not None and member.id == aux_holder_id:
            return True
        if hasattr(self.bot, "db") and self.bot.db and interaction.guild_id:
            try:
                cfg = await self.bot.db.get_server_config(interaction.guild_id)
                if getattr(cfg, "dj_role_id", None):
                    if not any(r.id == cfg.dj_role_id for r in member.roles):
                        await interaction.followup.send(
                            embed=error_embed("DJ Required", "DJ role or Administrator permission required."),
                            ephemeral=True,
                        )
                        return False
            except Exception:
                pass
        return True

    @quiz_group.command(name="aux", description="3.1 Pass the Aux circular party turn rotation FSM")
    @app_commands.choices(action=[
        app_commands.Choice(name="▶️ Start Aux Rotation", value="start"),
        app_commands.Choice(name="⏭️ Pass Aux Token", value="pass"),
        app_commands.Choice(name="📋 Status", value="status"),
        app_commands.Choice(name="⏹️ Stop Aux Mode", value="stop"),
    ])
    async def quiz_aux(self, interaction: discord.Interaction, action: str = "status") -> None:
        await interaction.response.defer()
        party = getattr(self.bot, "party", None)
        if party is None or not interaction.guild_id:
            await interaction.followup.send(embed=error_embed("Unavailable", "PartyHub not initialized."), ephemeral=True)
            return
        pst = party.get_guild(interaction.guild_id)
        if action in ("start", "pass", "stop"):
            if not await self._check_party_permissions(
                interaction,
                allow_aux_holder=(action == "pass"),
                aux_holder_id=pst.aux.current_holder(),
            ):
                return
        if action == "start":
            vc = interaction.guild.voice_client if interaction.guild else None
            member = interaction.user
            ch = (vc.channel if vc and vc.channel else (member.voice.channel if isinstance(member, discord.Member) and member.voice else None))
            listeners = [m.id for m in ch.members if not m.bot] if ch else []
            if not listeners:
                listeners = [interaction.user.id]
            holder = pst.aux.start(listeners)
            await interaction.followup.send(
                embed=success_embed("🎧 Pass the Aux Started", f"Aux Token granted to <@{holder}>! ({len(listeners)} listener(s) in ring)")
            )
        elif action == "pass":
            nxt = pst.aux.advance_turn()
            if nxt:
                await interaction.followup.send(embed=success_embed("🎧 Aux Passed", f"Aux Token handed off to <@{nxt}>!"))
            else:
                await interaction.followup.send(embed=info_embed("Pass the Aux", "Aux mode is not active."), ephemeral=True)
        elif action == "stop":
            pst.aux.stop()
            await interaction.followup.send(embed=success_embed("🎧 Pass the Aux Stopped", "Everyone can queue freely again."))
        else:
            if not pst.aux.is_active:
                await interaction.followup.send(embed=info_embed("🎧 Pass the Aux", "Aux Mode is currently **OFF**."), ephemeral=True)
                return
            ring = " ➔ ".join(f"<@{u}>" for u in pst.aux.order())
            await interaction.followup.send(
                embed=info_embed("🎧 Pass the Aux Status", f"**Current Holder:** <@{pst.aux.current_holder()}>\n**Order:** {ring}")
            )

    # ── Gen 6.0 Feature 3.3: Live Crowd Soundboard Overlays ──────────────────

    @quiz_group.command(name="soundboard", description="3.3 Inject a live synthesized crowd SFX overlay without interrupting music")
    @app_commands.choices(sfx=[
        app_commands.Choice(name="📯 Airhorn", value="airhorn"),
        app_commands.Choice(name="👏 Applause", value="applause"),
        app_commands.Choice(name="🥁 Drumroll", value="drumroll"),
        app_commands.Choice(name="🔔 Ding", value="ding"),
        app_commands.Choice(name="💥 Bass Drop", value="bassdrop"),
        app_commands.Choice(name="💿 Vinyl Scratch", value="scratch"),
    ])
    async def quiz_soundboard(self, interaction: discord.Interaction, sfx: str) -> None:
        await interaction.response.defer(ephemeral=True)
        party = getattr(self.bot, "party", None)
        if party is None or not interaction.guild_id:
            await interaction.followup.send(embed=error_embed("Unavailable", "PartyHub not initialized."), ephemeral=True)
            return
        pst = party.get_guild(interaction.guild_id)
        frames = await asyncio.to_thread(pst.soundboard.enqueue_sfx, sfx)
        player = self.bot.get_player(interaction.guild_id)
        pst.hype.record_event("soundboard", track_title=(player.now_playing.title if player.now_playing else None))
        await interaction.followup.send(
            embed=success_embed("🔊 Live Soundboard Overlay", f"Injected **`{sfx}`** (`{frames * 20} ms` PCM overlay mixed live)."),
            ephemeral=True,
        )

    # ── Gen 6.0 Features 3.4 (Quadratic) & 3.10 (Schulze Ranked-Choice) ──────

    @quiz_group.command(name="vote", description="3.4 Quadratic Voting & 3.10 Schulze Beatpath Ranked-Choice Consensus")
    @app_commands.describe(
        mode="quadratic (Σv² ≤ B) or ranked (Schulze Beatpath Condorcet)",
        options="Comma-separated options to start a new poll (e.g. 'Rock,Lo-Fi,EDM')",
        choice="Option # (1-based) for quadratic OR comma-separated rank order (e.g. '2,1,3') for ranked",
        votes="Number of quadratic votes to allocate (cost = votes²)",
    )
    @app_commands.choices(mode=[
        app_commands.Choice(name="⚖️ Quadratic Voting (Σv² ≤ 16)", value="quadratic"),
        app_commands.Choice(name="🗳️ Schulze Ranked-Choice (Beatpath)", value="ranked"),
    ])
    async def quiz_vote(
        self,
        interaction: discord.Interaction,
        mode: str = "quadratic",
        options: Optional[str] = None,
        choice: Optional[str] = None,
        votes: int = 1,
    ) -> None:
        await interaction.response.defer()
        party = getattr(self.bot, "party", None)
        if party is None or not interaction.guild_id:
            return
        from party.voting import QuadraticVotingPoll, SchulzePoll

        pst = party.get_guild(interaction.guild_id)
        if mode == "quadratic":
            if options:
                opts = [o.strip() for o in options.split(",") if o.strip()][:10]
                if len(opts) < 2:
                    await interaction.followup.send(embed=error_embed("Need ≥2 Options", "Provide comma-separated options."), ephemeral=True)
                    return
                pst.quadratic_poll = QuadraticVotingPoll(opts, budget=16)
                listing = "\n".join(f"`{i}.` {o}" for i, o in enumerate(opts, 1))
                await interaction.followup.send(
                    embed=info_embed("⚖️ Quadratic Voting Poll Started (Budget B=16)", f"{listing}\n\nVote with `/quiz vote mode:quadratic choice:<#> votes:<v>` (cost = `v²`).")
                )
                return
            poll = pst.quadratic_poll
            if not poll:
                await interaction.followup.send(embed=info_embed("Quadratic Poll", "No active poll. Start one with `options:`."), ephemeral=True)
                return
            if choice:
                try:
                    idx = int(choice.strip()) - 1
                except ValueError:
                    await interaction.followup.send(embed=error_embed("Invalid Option", "Use 1-based option number."), ephemeral=True)
                    return
                ok, msg = poll.cast_vote(interaction.user.id, idx, votes)
                if not ok:
                    await interaction.followup.send(embed=error_embed("Budget Exceeded", msg), ephemeral=True)
                    return
            tally = "\n".join(f"`#{i+1}` **{lbl}** — `{v}` votes" for i, (_, lbl, v) in enumerate(poll.tally()))
            await interaction.followup.send(embed=info_embed("⚖️ Quadratic Voting Standings", tally))
        else:
            if options:
                opts = [o.strip() for o in options.split(",") if o.strip()][:10]
                if len(opts) < 2:
                    await interaction.followup.send(embed=error_embed("Need ≥2 Options", "Provide comma-separated options."), ephemeral=True)
                    return
                pst.schulze_poll = SchulzePoll(opts)
                listing = "\n".join(f"`{i}.` {o}" for i, o in enumerate(opts, 1))
                await interaction.followup.send(
                    embed=info_embed("🗳️ Schulze Condorcet Ranked-Choice Poll", f"{listing}\n\nSubmit ranked order with `/quiz vote mode:ranked choice:2,1,3`.")
                )
                return
            spoll = pst.schulze_poll
            if not spoll:
                await interaction.followup.send(embed=info_embed("Schulze Poll", "No active ranked poll. Start one with `options:`."), ephemeral=True)
                return
            if choice:
                try:
                    ranks = [int(x.strip()) - 1 for x in choice.split(",") if x.strip()]
                except ValueError:
                    await interaction.followup.send(embed=error_embed("Invalid Ballot", "Use comma-separated numbers like `2,1,3`."), ephemeral=True)
                    return
                ok, msg = spoll.submit_ballot(interaction.user.id, ranks)
                if not ok:
                    await interaction.followup.send(embed=error_embed("Invalid Ballot", msg), ephemeral=True)
                    return
            res = "\n".join(f"`#{i+1}` **{lbl}** (`{wins}` beatpath wins)" for i, (_, lbl, wins) in enumerate(spoll.results()))
            await interaction.followup.send(embed=info_embed("🗳️ Schulze Beatpath Consensus Ranking", res))

    # ── Gen 6.0 Feature 3.11: Live Crowd Hype Meter ──────────────────────────

    @quiz_group.command(name="hype", description="3.11 Inspect Live Crowd Hype Meter H(t) & Certified Server Bangers")
    async def quiz_hype(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        party = getattr(self.bot, "party", None)
        if party is None or not interaction.guild_id:
            return
        hype = party.get_guild(interaction.guild_id).hype
        score = hype.current_score()
        filled = int(round((score / 100.0) * 16))
        bar = f"`[{'█' * filled}{'░' * (16 - filled)}]`"
        bangers = "\n".join(f"• {b}" for b in hype.certified_bangers[-5:]) or "*None yet — push H(t) > 85!*"
        embed = discord.Embed(
            title="🔥 Live Crowd Hype Meter",
            description=(
                f"**Hype Score H(t):** `{score:.1f} / 100` {bar}\n"
                f"**Vibe Tier:** {hype.tier_label()}\n"
                f"**Zero-Skip Streak:** `{hype.zero_skip_streak}`\n\n"
                f"**🏆 Certified Server Bangers:**\n{bangers}"
            ),
            color=hype.embed_glow_color(),
        )
        await interaction.followup.send(embed=embed)

    # ── Gen 6.0 Feature 3.12: Anonymous "Mystery DJ" Blind Queue Mode ────────

    @quiz_group.command(name="mysterydj", description="3.12 Toggle Anonymous Mystery DJ blind queue mode (masks requesters)")
    @app_commands.describe(enabled="Enable or disable Mystery DJ mode (blank to toggle)")
    async def quiz_mysterydj(self, interaction: discord.Interaction, enabled: Optional[bool] = None) -> None:
        await interaction.response.defer()
        if not interaction.guild_id:
            return
        if not await self._check_party_permissions(interaction):
            return
        player = self.bot.get_player(interaction.guild_id)
        player.mystery_dj = (not player.mystery_dj) if enabled is None else enabled
        party = getattr(self.bot, "party", None)
        if party is not None:
            m_state = party.get_guild(interaction.guild_id).mystery
            m_state.reset()
            m_state.enabled = player.mystery_dj
        state = "**ENABLED** 🎭 (requesters hidden until tracks finish)" if player.mystery_dj else "**DISABLED** (requesters visible)"
        await interaction.followup.send(embed=success_embed("🎭 Mystery DJ Mode", f"Anonymous Blind Queue Mode is now {state}."))

    # ── Gen 6.0 Feature 3.6: Offline Karaoke Sing-Along Pitch Scorer ─────────

    @quiz_group.command(name="karaoke", description="3.6 Open the local Offline Browser Web Audio YIN Karaoke Pitch Scorer")
    async def quiz_karaoke(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        host = getattr(config, "WEB_HOST", "127.0.0.1")
        if host == "0.0.0.0":
            host = "localhost"
        port = getattr(config, "WEB_PORT", 8080)
        url = f"http://{host}:{port}/karaoke"
        await interaction.followup.send(
            embed=info_embed(
                "🎤 Offline Karaoke YIN Pitch Scorer",
                f"Open your local browser pitch tracker:\n**{url}**\n\n"
                f"Runs 100% locally via Web Audio API YIN Difference Function `d'_t(τ)` & Gaussian cent scoring — zero audio uploaded.",
            ),
            ephemeral=True,
        )

    async def cog_unload(self) -> None:
        for sess in self._active_sessions.values():
            sess.is_active = False
            sess.round_active = False
        self._active_sessions.clear()
        self._start_locks.clear()


async def setup(bot: "MusicBot") -> None:
    await bot.add_cog(QuizCog(bot))

