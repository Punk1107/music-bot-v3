# -*- coding: utf-8 -*-
"""
dashboard/websocket.py — Local WebSocket manager for real-time dashboard updates.

Handles bi-directional communication:
  - Pushes playback state, elapsed time, and queue changes in real-time
  - Receives player control actions from web clients
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import TYPE_CHECKING, Any, Optional

from aiohttp import web

if TYPE_CHECKING:
    from dashboard.service import DashboardService

logger = logging.getLogger(__name__)


def _safe_int(val: Any, default: int) -> int:
    try:
        return int(val) if val is not None else default
    except (ValueError, TypeError):
        return default


def _safe_float(val: Any, default: float) -> float:
    import math
    try:
        if val is None:
            return default
        f = float(val)
        return f if math.isfinite(f) else default
    except (ValueError, TypeError):
        return default


class DashboardWebSocketManager:
    """Manages WebSocket connections and message routing for the local dashboard."""

    MAX_WS_CLIENTS = 128

    def __init__(self, service: "DashboardService") -> None:
        self.service = service
        self._clients: set[web.WebSocketResponse] = set()
        self._client_guilds: dict[web.WebSocketResponse, Optional[int]] = {}
        self._push_task: Optional[asyncio.Task] = None

        # Register listener on service so state changes are broadcast automatically
        self.service.register_listener(self.broadcast_guild_state)

    async def start(self) -> None:
        """Start the periodic progress sync task."""
        if not self._push_task or self._push_task.done():
            self._push_task = asyncio.create_task(self._sync_loop())

    async def stop(self) -> None:
        """Close all connections and stop the sync task."""
        if self._push_task:
            self._push_task.cancel()
            try:
                await self._push_task
            except (asyncio.CancelledError, Exception):
                pass
            self._push_task = None

        for ws in list(self._clients):
            try:
                await ws.close()
            except Exception:
                pass
        self._clients.clear()
        self._client_guilds.clear()

    async def handle_connection(self, request: web.Request) -> web.WebSocketResponse:
        """Handle incoming WebSocket connection from web dashboard."""
        if len(self._clients) >= self.MAX_WS_CLIENTS:
            raise web.HTTPServiceUnavailable(text="Too many WebSocket connections")
        ws = web.WebSocketResponse(heartbeat=25.0, max_msg_size=65536)
        await ws.prepare(request)

        self._clients.add(ws)
        self._client_guilds[ws] = None
        logger.debug("Dashboard WS client connected (%d total)", len(self._clients))

        try:
            # Send initial payload: all guilds + server info
            guilds = self.service.get_all_guilds()
            init_msg: dict[str, Any] = {
                "type": "init",
                "guilds": guilds,
            }

            # If client passed ?guild_id in URL, select it immediately
            requested_gid = request.rel_url.query.get("guild_id")
            if requested_gid:
                try:
                    gid_int = int(requested_gid)
                    self._client_guilds[ws] = gid_int
                    init_msg["selected_guild"] = self.service.get_guild_state(gid_int)
                except ValueError:
                    pass
            elif guilds:
                # Default to first guild with active player, or first guild
                active_gid = None
                for g in guilds:
                    if g["active"]:
                        active_gid = int(g["id"])
                        break
                first_gid = active_gid or int(guilds[0]["id"])
                self._client_guilds[ws] = first_gid
                init_msg["selected_guild"] = self.service.get_guild_state(first_gid)

            await ws.send_json(init_msg)

            # Listen for client messages
            async for msg in ws:
                if msg.type == web.WSMsgType.TEXT:
                    try:
                        data = json.loads(msg.data)
                        if not isinstance(data, dict):
                            await ws.send_json({"type": "error", "message": "JSON payload must be an object"})
                            continue
                        await self._handle_client_message(ws, data)
                    except json.JSONDecodeError:
                        await ws.send_json({"type": "error", "message": "Invalid JSON"})
                    except Exception as exc:
                        logger.error("Error processing dashboard WS message: %s", exc)
                        await ws.send_json({"type": "error", "message": str(exc)})
                elif msg.type == web.WSMsgType.ERROR:
                    logger.debug("Dashboard WS connection error: %s", ws.exception())
        finally:
            self._clients.discard(ws)
            self._client_guilds.pop(ws, None)
            logger.debug("Dashboard WS client disconnected (%d remaining)", len(self._clients))

        return ws

    async def _handle_client_message(
        self, ws: web.WebSocketResponse, data: dict
    ) -> None:
        """Dispatch actions received from client."""
        action = data.get("action") or data.get("type")
        guild_id_raw = data.get("guild_id") or self._client_guilds.get(ws)

        if not action:
            return

        # ── Guild Selection / 5.4 Multi-Guild Multiplexed Tab Switcher ────────
        if action in ("select_guild", "subscribe", "switch_guild"):
            try:
                gid = int(data.get("guild_id", 0))
                self._client_guilds[ws] = gid
                state = self.service.get_guild_state(gid)
                await ws.send_json({
                    "type": "guild_state",
                    "data": state,
                    "guilds": self.service.get_all_guilds(),
                })
            except (ValueError, TypeError):
                await ws.send_json({"type": "error", "message": "Invalid guild_id"})
            return

        if action == "list_guilds":
            await ws.send_json({"type": "guilds_list", "guilds": self.service.get_all_guilds()})
            return

        if not guild_id_raw:
            await ws.send_json({"type": "error", "message": "No guild selected"})
            return

        try:
            guild_id = int(guild_id_raw)
        except (ValueError, TypeError):
            await ws.send_json({"type": "error", "message": "Invalid guild_id"})
            return

        # ── Player Actions ────────────────────────────────────────────────────
        result = None
        if action == "pause":
            result = await self.service.pause_or_resume(guild_id, "pause")
        elif action == "resume":
            result = await self.service.pause_or_resume(guild_id, "resume")
        elif action in ("toggle_pause", "play_pause"):
            result = await self.service.pause_or_resume(guild_id, None)
        elif action == "skip":
            result = await self.service.skip(guild_id)
        elif action == "volume":
            raw_vol = data.get("volume")
            if raw_vol is None:
                raw_vol = data.get("value", 100)
            vol = _safe_float(raw_vol, 100.0)
            result = await self.service.set_volume(guild_id, vol)
        elif action == "seek":
            raw_pos = data.get("position")
            if raw_pos is None:
                raw_pos = data.get("seconds", 0)
            pos = _safe_int(raw_pos, 0)
            result = await self.service.seek(guild_id, pos)
        elif action == "move_queue":
            raw_from = data.get("from_index")
            if raw_from is None:
                raw_from = data.get("from", 0)
            raw_to = data.get("to_index")
            if raw_to is None:
                raw_to = data.get("to", 0)
            from_idx = _safe_int(raw_from, -1)
            to_idx = _safe_int(raw_to, -1)
            result = await self.service.move_queue(guild_id, from_idx, to_idx)
        elif action == "remove_queue":
            idx = _safe_int(data.get("index"), -1)
            result = await self.service.remove_from_queue(guild_id, idx)
        elif action == "clear_queue":
            result = await self.service.clear_queue(guild_id)
        elif action == "shuffle_queue":
            result = await self.service.shuffle_queue(guild_id)
        elif action == "loop":
            mode = str(data.get("mode") or "off")
            result = await self.service.set_loop_mode(guild_id, mode)
        elif action in ("toggle_effect", "effect"):
            effect = str(data.get("effect") or "")
            result = await self.service.toggle_effect(guild_id, effect)
        elif action in ("set_equalizer", "equalizer"):
            bands = data.get("bands")
            preset = data.get("preset")
            result = await self.service.set_equalizer(guild_id, bands=bands, preset=preset)
        elif action == "get_presets":
            result = await self.service.get_guild_presets(guild_id)
            await ws.send_json({"type": "presets_list", "guild_id": str(guild_id), "data": result})
            return
        elif action == "save_preset":
            name = str(data.get("name") or "").strip()
            settings = data.get("settings")
            result = await self.service.save_guild_preset(guild_id, name=name, settings=settings)
        elif action == "load_preset":
            name = str(data.get("name") or "").strip()
            result = await self.service.load_guild_preset(guild_id, name=name)
        elif action == "delete_preset":
            name = str(data.get("name") or "").strip()
            result = await self.service.delete_guild_preset(guild_id, name=name)
        elif action in ("get_lyrics", "lyrics"):
            result = await self.service.get_lyrics(guild_id)
            await ws.send_json({"type": "lyrics", "guild_id": str(guild_id), "data": result})
            return
        elif action == "add_to_queue":
            query = str(data.get("query") or "")
            play_next = bool(data.get("play_next", False))
            result = await self.service.add_to_queue(guild_id, query, play_next=play_next)
        elif action == "play_next":
            query = str(data.get("query") or "")
            result = await self.service.add_to_queue(guild_id, query, play_next=True)
        elif action == "search":
            query = str(data.get("query") or "")
            limit = max(1, min(25, _safe_int(data.get("limit"), 5)))
            results = await self.service.search_tracks(query, limit=limit)
            await ws.send_json({"type": "search_results", "query": query, "results": results})
            return
        elif action == "get_waveform":
            wf = await self.service.get_waveform(guild_id)
            await ws.send_json({"type": "waveform", "guild_id": str(guild_id), "data": wf})
            return
        elif action == "get_telemetry":
            tel = self.service.get_telemetry(guild_id)
            await ws.send_json({"type": "telemetry", "guild_id": str(guild_id), "data": tel})
            return
        elif action == "save_theme":
            theme_data = data.get("theme")
            result = await self.service.save_embed_theme(
                guild_id, theme_data if isinstance(theme_data, dict) else {}
            )
        elif action == "save_automation":
            auto_data = data.get("automation")
            result = await self.service.save_automation(
                guild_id, auto_data if isinstance(auto_data, dict) else {}
            )
        else:
            await ws.send_json({"type": "error", "message": f"Unknown action: {action}"})
            return

        if result:
            await ws.send_json({"type": "action_result", "action": action, "result": result})

    async def broadcast_guild_state(self, guild_id: int, state: dict) -> None:
        """Broadcast state update to all clients viewing this guild or in broad view."""
        targets = [
            ws for ws in list(self._clients)
            if self._client_guilds.get(ws) in (None, guild_id)
        ]
        if not targets:
            return
        from core.fast_json import dumps_str as _fast_dumps
        msg = {
            "type": "guild_state",
            "guild_id": str(guild_id),
            "data": state,
        }
        payload = _fast_dumps(msg)
        dead: set[web.WebSocketResponse] = set()

        async def _send_one(ws: web.WebSocketResponse) -> None:
            try:
                if isinstance(ws, web.WebSocketResponse):
                    await asyncio.wait_for(ws.send_str(payload), timeout=2.0)
                else:
                    await asyncio.wait_for(ws.send_json(msg), timeout=2.0)
            except Exception:
                dead.add(ws)

        await asyncio.gather(*(_send_one(ws) for ws in targets))

        if dead:
            self._clients -= dead
            for ws in dead:
                self._client_guilds.pop(ws, None)
                try:
                    await ws.close()
                except Exception:
                    pass

    async def _sync_loop(self) -> None:
        """Periodic loop (every 3s) pushing elapsed progress to active sessions."""
        while True:
            try:
                await asyncio.sleep(3.0)
                if not self._clients:
                    continue

                # Collect unique active subscribed guild IDs
                active_gids = {gid for gid in list(self._client_guilds.values()) if gid}
                coros = []
                for gid in active_gids:
                    state = self.service.get_guild_state(gid)
                    # Only broadcast if track is playing
                    if state.get("is_playing"):
                        coros.append(self.broadcast_guild_state(gid, state))
                if coros:
                    await asyncio.gather(*coros, return_exceptions=True)
            except asyncio.CancelledError:
                return
            except Exception as exc:
                logger.debug("Dashboard WS sync loop transient error: %s", exc)
