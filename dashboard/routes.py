# -*- coding: utf-8 -*-
"""
dashboard/routes.py — REST API and Web routes for the Local Web Dashboard.

Provides endpoints for:
  - Interactive Web Player: /pause, /resume, /skip, /volume, /seek
  - Drag-and-Drop Queue: /queue/move, /queue/{index}
  - WebSocket: /ws/dashboard
  - Web UI: / and /dashboard
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import math
from pathlib import Path
from typing import TYPE_CHECKING

from aiohttp import BodyPartReader, web

import config
from dashboard.templates import render_dashboard_html

if TYPE_CHECKING:
    from dashboard.service import DashboardService
    from dashboard.websocket import DashboardWebSocketManager

logger = logging.getLogger(__name__)


class DashboardRouter:
    """Registers and handles HTTP and WebSocket routes for the local dashboard."""

    def __init__(
        self,
        service: "DashboardService",
        ws_manager: "DashboardWebSocketManager",
    ) -> None:
        self.service = service
        self.ws_manager = ws_manager

    def _check_auth(self, request: web.Request) -> bool:
        """Check Bearer token or URL token query param if API_SECRET is configured."""
        if not config.API_SECRET:
            return True

        # Header check (constant-time comparison)
        auth = request.headers.get("Authorization", "")
        if auth and hmac.compare_digest(auth, f"Bearer {config.API_SECRET}"):
            return True

        # Query param check (?token=... or ?secret=...)
        token = request.rel_url.query.get("token") or request.rel_url.query.get("secret")
        if token and hmac.compare_digest(token, config.API_SECRET):
            return True

        return False

    def _require_auth(self, request: web.Request) -> None:
        if not self._check_auth(request):
            raise web.HTTPUnauthorized(
                text=json.dumps({"error": "unauthorized"}),
                content_type="application/json",
            )

    def _parse_guild_id(self, request: web.Request) -> int:
        try:
            return int(request.match_info["id"])
        except (KeyError, ValueError):
            raise web.HTTPBadRequest(
                text=json.dumps({"error": "invalid_guild_id"}),
                content_type="application/json",
            )

    async def _parse_json_body(self, request: web.Request) -> dict:
        try:
            if request.can_read_body:
                data = await request.json()
                return data if isinstance(data, dict) else {}
            return {}
        except Exception:
            return {}

    # ── Web UI Handlers ───────────────────────────────────────────────────────

    async def handle_dashboard_page(self, request: web.Request) -> web.Response:
        """Serve the self-contained offline Vanilla HTML/CSS/JS dashboard with ETag/304 & Cache-Control.
        Never exposes API_SECRET to unauthenticated requests."""
        import hashlib
        page_secret = config.API_SECRET if (config.API_SECRET and self._check_auth(request)) else ""
        html = render_dashboard_html(port=config.WEB_PORT, api_secret=page_secret)
        etag = f'"{hashlib.sha256(html.encode("utf-8")).hexdigest()[:16]}"'
        cache_ctrl = "private, no-store" if page_secret else "no-cache"
        if request.headers.get("If-None-Match") == etag:
            return web.Response(status=304, headers={"ETag": etag, "Cache-Control": cache_ctrl})
        return web.Response(
            text=html,
            content_type="text/html",
            headers={"ETag": etag, "Cache-Control": cache_ctrl},
        )

    async def handle_ws(self, request: web.Request) -> web.WebSocketResponse:
        """Handle dashboard WebSocket connection."""
        if not self._check_auth(request):
            raise web.HTTPUnauthorized(
                text=json.dumps({"error": "unauthorized"}),
                content_type="application/json",
            )
        return await self.ws_manager.handle_connection(request)

    # ── Guild & State Endpoints ───────────────────────────────────────────────

    async def api_get_guilds(self, request: web.Request) -> web.Response:
        self._require_auth(request)
        guilds = self.service.get_all_guilds()
        return web.json_response({"guilds": guilds, "total": len(guilds)})

    async def api_get_guild_state(self, request: web.Request) -> web.Response:
        self._require_auth(request)
        gid = self._parse_guild_id(request)
        state = self.service.get_guild_state(gid)
        return web.json_response(state)

    # ── Interactive Player Endpoints ──────────────────────────────────────────

    async def api_pause(self, request: web.Request) -> web.Response:
        self._require_auth(request)
        gid = self._parse_guild_id(request)
        body = await self._parse_json_body(request)
        action = body.get("action", "pause")
        res = await self.service.pause_or_resume(gid, action=action)
        status = 200 if res.get("success") else 400
        return web.json_response(res, status=status)

    async def api_resume(self, request: web.Request) -> web.Response:
        self._require_auth(request)
        gid = self._parse_guild_id(request)
        res = await self.service.pause_or_resume(gid, action="resume")
        status = 200 if res.get("success") else 400
        return web.json_response(res, status=status)

    async def api_skip(self, request: web.Request) -> web.Response:
        self._require_auth(request)
        gid = self._parse_guild_id(request)
        res = await self.service.skip(gid)
        status = 200 if res.get("success") else 400
        return web.json_response(res, status=status)

    async def api_volume(self, request: web.Request) -> web.Response:
        self._require_auth(request)
        gid = self._parse_guild_id(request)
        body = await self._parse_json_body(request)
        vol_raw = body.get("volume")
        if vol_raw is None:
            vol_raw = request.rel_url.query.get("volume", "100")
        try:
            vol = float(vol_raw)
            if math.isnan(vol) or math.isinf(vol):
                raise ValueError("Volume must be a finite number")
        except (ValueError, TypeError):
            raise web.HTTPBadRequest(
                text=json.dumps({"error": "invalid_volume"}),
                content_type="application/json",
            )
        res = await self.service.set_volume(gid, vol)
        return web.json_response(res)

    async def api_seek(self, request: web.Request) -> web.Response:
        self._require_auth(request)
        gid = self._parse_guild_id(request)
        body = await self._parse_json_body(request)
        pos_raw = body.get("position", body.get("seconds"))
        if pos_raw is None:
            pos_raw = request.rel_url.query.get("position", request.rel_url.query.get("seconds"))
        try:
            if pos_raw is None:
                raise ValueError("Missing position")
            pos_flt = float(pos_raw)
            if math.isnan(pos_flt) or math.isinf(pos_flt):
                raise ValueError("Position must be a finite number")
            pos = max(0, int(pos_flt))
        except (ValueError, TypeError):
            raise web.HTTPBadRequest(
                text=json.dumps({"error": "invalid_position"}),
                content_type="application/json",
            )
        res = await self.service.seek(gid, pos)
        status = 200 if res.get("success") else 400
        return web.json_response(res, status=status)

    # ── Queue Endpoints ───────────────────────────────────────────────────────

    async def api_queue_move(self, request: web.Request) -> web.Response:
        self._require_auth(request)
        gid = self._parse_guild_id(request)
        body = await self._parse_json_body(request)
        raw_from = body.get("from_index")
        if raw_from is None:
            raw_from = body.get("from", -1)
        raw_to = body.get("to_index")
        if raw_to is None:
            raw_to = body.get("to", -1)
        try:
            from_idx = int(raw_from)
            to_idx = int(raw_to)
        except (ValueError, TypeError):
            raise web.HTTPBadRequest(
                text=json.dumps({"error": "invalid_indices"}),
                content_type="application/json",
            )
        res = await self.service.move_queue(gid, from_idx, to_idx)
        status = 200 if res.get("success") else 400
        return web.json_response(res, status=status)

    async def api_queue_remove(self, request: web.Request) -> web.Response:
        self._require_auth(request)
        gid = self._parse_guild_id(request)
        try:
            idx = int(request.match_info["index"])
        except (KeyError, ValueError):
            raise web.HTTPBadRequest(
                text=json.dumps({"error": "invalid_index"}),
                content_type="application/json",
            )
        res = await self.service.remove_from_queue(gid, idx)
        status = 200 if res.get("success") else 400
        return web.json_response(res, status=status)

    async def api_queue_clear(self, request: web.Request) -> web.Response:
        self._require_auth(request)
        gid = self._parse_guild_id(request)
        res = await self.service.clear_queue(gid)
        return web.json_response(res)

    async def api_queue_shuffle(self, request: web.Request) -> web.Response:
        self._require_auth(request)
        gid = self._parse_guild_id(request)
        res = await self.service.shuffle_queue(gid)
        status = 200 if res.get("success") else 400
        return web.json_response(res, status=status)

    async def api_loop(self, request: web.Request) -> web.Response:
        self._require_auth(request)
        gid = self._parse_guild_id(request)
        body = await self._parse_json_body(request)
        mode = body.get("mode") or request.rel_url.query.get("mode", "off")
        res = await self.service.set_loop_mode(gid, str(mode))
        status = 200 if res.get("success") else 400
        return web.json_response(res, status=status)

    async def api_effects(self, request: web.Request) -> web.Response:
        self._require_auth(request)
        gid = self._parse_guild_id(request)
        body = await self._parse_json_body(request)
        effect = body.get("effect") or request.rel_url.query.get("effect", "")
        res = await self.service.toggle_effect(gid, str(effect))
        status = 200 if res.get("success") else 400
        return web.json_response(res, status=status)

    async def api_search(self, request: web.Request) -> web.Response:
        self._require_auth(request)
        q = request.rel_url.query.get("q", "").strip()
        limit_raw = request.rel_url.query.get("limit", "5")
        try:
            limit = max(1, min(25, int(limit_raw)))
        except (ValueError, TypeError):
            limit = 5
        results = await self.service.search_tracks(q, limit=limit)
        return web.json_response({"results": results, "count": len(results)})

    async def api_queue_add(self, request: web.Request) -> web.Response:
        self._require_auth(request)
        gid = self._parse_guild_id(request)
        body = await self._parse_json_body(request)
        query = str(body.get("query") or "").strip()
        play_next = bool(body.get("play_next", False))
        res = await self.service.add_to_queue(gid, query, play_next=play_next)
        status = 200 if res.get("success") else 400
        return web.json_response(res, status=status)

    async def api_lyrics(self, request: web.Request) -> web.Response:
        self._require_auth(request)
        gid = self._parse_guild_id(request)
        res = await self.service.get_lyrics(gid)
        status = 200 if res.get("success") else 404
        return web.json_response(res, status=status)

    async def api_equalizer(self, request: web.Request) -> web.Response:
        self._require_auth(request)
        gid = self._parse_guild_id(request)
        body = await self._parse_json_body(request)
        bands = body.get("bands")
        preset = body.get("preset")
        res = await self.service.set_equalizer(gid, bands=bands, preset=preset)
        status = 200 if res.get("success") else 400
        return web.json_response(res, status=status)

    async def api_get_presets(self, request: web.Request) -> web.Response:
        self._require_auth(request)
        gid = self._parse_guild_id(request)
        res = await self.service.get_guild_presets(gid)
        return web.json_response(res)

    async def api_save_preset(self, request: web.Request) -> web.Response:
        self._require_auth(request)
        gid = self._parse_guild_id(request)
        body = await self._parse_json_body(request)
        name = str(body.get("name") or "").strip()
        settings = body.get("settings")
        res = await self.service.save_guild_preset(gid, name=name, settings=settings)
        status = 200 if res.get("success") else 400
        return web.json_response(res, status=status)

    async def api_load_preset(self, request: web.Request) -> web.Response:
        self._require_auth(request)
        gid = self._parse_guild_id(request)
        body = await self._parse_json_body(request)
        name = str(body.get("name") or "").strip()
        res = await self.service.load_guild_preset(gid, name=name)
        status = 200 if res.get("success") else 400
        return web.json_response(res, status=status)

    async def api_delete_preset(self, request: web.Request) -> web.Response:
        self._require_auth(request)
        gid = self._parse_guild_id(request)
        name = request.match_info.get("name", "").strip()
        res = await self.service.delete_guild_preset(gid, name=name)
        status = 200 if res.get("success") else 400
        return web.json_response(res, status=status)

    # ── Gen 6.0 Domain 5: PWA & Studio v3 Handlers ───────────────────────────

    async def handle_manifest(self, request: web.Request) -> web.Response:
        """Feature 5.2: Self-hosted PWA manifest.json with ETag/304."""
        import hashlib
        from dashboard.pwa import PWA_MANIFEST_JSON
        etag = f'"{hashlib.sha256(PWA_MANIFEST_JSON.encode("utf-8")).hexdigest()[:16]}"'
        headers = {"Cache-Control": "public, max-age=3600", "ETag": etag}
        if request.headers.get("If-None-Match") == etag:
            return web.Response(status=304, headers=headers)
        return web.Response(text=PWA_MANIFEST_JSON, content_type="application/manifest+json", headers=headers)

    async def handle_service_worker(self, request: web.Request) -> web.Response:
        """Feature 5.2: Self-hosted offline-first Service Worker sw.js with ETag/304."""
        import hashlib
        from dashboard.pwa import PWA_SERVICE_WORKER_JS
        etag = f'"{hashlib.sha256(PWA_SERVICE_WORKER_JS.encode("utf-8")).hexdigest()[:16]}"'
        headers = {"Service-Worker-Allowed": "/", "Cache-Control": "no-cache", "ETag": etag}
        if request.headers.get("If-None-Match") == etag:
            return web.Response(status=304, headers=headers)
        return web.Response(text=PWA_SERVICE_WORKER_JS, content_type="application/javascript", headers=headers)

    async def handle_pwa_icon(self, request: web.Request) -> web.Response:
        """Feature 5.2: Self-hosted vector SVG app icon with ETag/304."""
        import hashlib
        from dashboard.pwa import PWA_ICON_SVG
        etag = f'"{hashlib.sha256(PWA_ICON_SVG.encode("utf-8")).hexdigest()[:16]}"'
        headers = {"Cache-Control": "public, max-age=86400", "ETag": etag}
        if request.headers.get("If-None-Match") == etag:
            return web.Response(status=304, headers=headers)
        return web.Response(text=PWA_ICON_SVG, content_type="image/svg+xml", headers=headers)

    async def api_waveform(self, request: web.Request) -> web.Response:
        """Feature 5.1: 128-bin peak waveform & Unicode micro-waveform."""
        self._require_auth(request)
        gid = self._parse_guild_id(request)
        res = await self.service.get_waveform(gid, bins=128)
        return web.json_response(res)

    async def api_telemetry(self, request: web.Request) -> web.Response:
        """Features 5.7 & 5.10: CQT musical spectrum + Broadcast LUFS + Lissajous XY."""
        self._require_auth(request)
        gid = self._parse_guild_id(request)
        res = self.service.get_telemetry(gid)
        return web.json_response(res)

    async def api_get_theme(self, request: web.Request) -> web.Response:
        """Feature 5.6: Read custom Embed Theme Designer settings."""
        self._require_auth(request)
        gid = self._parse_guild_id(request)
        res = await self.service.get_embed_theme(gid)
        return web.json_response(res)

    async def api_save_theme(self, request: web.Request) -> web.Response:
        """Feature 5.6: Save custom Embed Theme Designer settings to MySQL server_configs."""
        self._require_auth(request)
        gid = self._parse_guild_id(request)
        body = await self._parse_json_body(request)
        res = await self.service.save_embed_theme(gid, body)
        return web.json_response(res)

    async def api_get_automation(self, request: web.Request) -> web.Response:
        """Feature 5.8: Get guild Catmull-Rom spline automation curves."""
        self._require_auth(request)
        gid = self._parse_guild_id(request)
        return web.json_response(self.service.get_automation(gid))

    async def api_save_automation(self, request: web.Request) -> web.Response:
        """Feature 5.8: Save guild Catmull-Rom spline automation curves."""
        self._require_auth(request)
        gid = self._parse_guild_id(request)
        body = await self._parse_json_body(request)
        res = await self.service.save_automation(gid, body)
        return web.json_response(res)

    # ── Gen 6.0 Feature 6.2: Chunked Local Media Upload & Library ────────────

    def _get_storage_hub(self):
        from storage import StorageHub
        hub = getattr(self.service.bot, "storage", None)
        if isinstance(hub, StorageHub):
            return hub
        hub = StorageHub(self.service.bot)
        self.service.bot.storage = hub
        return hub

    async def api_storage_upload(self, request: web.Request) -> web.Response:
        """Feature 6.2: Chunked HTTP streaming upload into data/library/ (FLAC/ALAC/WAV/MP3/CUE)."""
        import os
        import tempfile

        self._require_auth(request)
        hub = self._get_storage_hub()
        filename = request.headers.get("X-Filename") or request.rel_url.query.get("filename") or ""
        max_bytes = 250 * 1024 * 1024  # 250 MiB safety cap
        total_written = 0

        tmp_fd, tmp_path = tempfile.mkstemp(prefix="mbot_upload_", suffix=".tmp", dir=str(hub.library.library_dir))
        flush_buf = bytearray()
        flush_limit = 512 * 1024  # 512 KiB write buffer
        try:
            with os.fdopen(tmp_fd, "wb") as tmp_f:
                ctype = (request.content_type or "").lower()
                if ctype.startswith("multipart/"):
                    reader = await request.multipart()
                    field = await reader.next()
                    while field is not None:
                        if isinstance(field, BodyPartReader) and field.filename:
                            filename = field.filename
                            while True:
                                chunk = await field.read_chunk(65536)
                                if not chunk:
                                    break
                                total_written += len(chunk)
                                if total_written > max_bytes:
                                    return web.json_response({"success": False, "error": "file_too_large"}, status=413)
                                flush_buf.extend(chunk)
                                if len(flush_buf) >= flush_limit:
                                    await asyncio.to_thread(tmp_f.write, bytes(flush_buf))
                                    flush_buf.clear()
                            break
                        field = await reader.next()
                else:
                    async for chunk in request.content.iter_chunked(65536):
                        total_written += len(chunk)
                        if total_written > max_bytes:
                            return web.json_response({"success": False, "error": "file_too_large"}, status=413)
                        flush_buf.extend(chunk)
                        if len(flush_buf) >= flush_limit:
                            await asyncio.to_thread(tmp_f.write, bytes(flush_buf))
                            flush_buf.clear()
                if flush_buf:
                    await asyncio.to_thread(tmp_f.write, bytes(flush_buf))
                    flush_buf.clear()

            if not filename or total_written == 0:
                return web.json_response({"success": False, "error": "missing_filename_or_data"}, status=400)

            res = await asyncio.to_thread(hub.library.save_uploaded_file, filename, tmp_path, total_written)
            status = 200 if res.get("success") else 400
            return web.json_response(res, status=status)
        finally:
            try:
                if os.path.exists(tmp_path):
                    os.unlink(tmp_path)
            except OSError:
                pass

    async def api_storage_library(self, request: web.Request) -> web.Response:
        """Feature 6.2: List lossless media files stored in data/library/."""
        self._require_auth(request)
        hub = self._get_storage_hub()
        items = await asyncio.to_thread(hub.library.list_items)
        return web.json_response({"success": True, "items": items, "total": len(items)})

    async def api_webhook_trigger(self, request: web.Request) -> web.Response:
        """
        Feature 7.8: Event-Triggered Local Playback Webhooks for Home Assistant,
        Stream Deck, and local scripts (`POST /api/v1/guild/{id}/trigger`).
        """
        self._require_auth(request)
        gid = self._parse_guild_id(request)
        body = await self._parse_json_body(request)
        action = str(body.get("action") or "").strip().lower()

        if action == "pause":
            res = await self.service.pause_or_resume(gid, action="pause")
        elif action == "resume":
            res = await self.service.pause_or_resume(gid, action="resume")
        elif action == "toggle":
            res = await self.service.pause_or_resume(gid, action=None)
        elif action == "skip":
            res = await self.service.skip(gid)
        elif action == "volume":
            try:
                vol = float(body.get("volume", 100))
                if math.isnan(vol) or math.isinf(vol):
                    raise ValueError("Volume must be finite")
            except (ValueError, TypeError):
                return web.json_response({"success": False, "error": "invalid_volume"}, status=400)
            res = await self.service.set_volume(gid, vol)
        elif action == "play":
            q = str(body.get("query") or "").strip()
            res = await self.service.add_to_queue(gid, q, play_next=bool(body.get("play_next", False)))
        elif action == "effect":
            res = await self.service.toggle_effect(gid, str(body.get("effect") or ""))
        elif action == "preset":
            res = await self.service.load_guild_preset(gid, str(body.get("name") or ""))
        elif action == "drain_status":
            ha = getattr(self.service.bot, "ha", None)
            res = {"success": True, **(ha.drain.status() if ha else {"draining": False})}
        else:
            return web.json_response({"success": False, "error": f"unsupported_trigger_action:{action}"}, status=400)

        status = 200 if res.get("success", True) else 400
        return web.json_response({"trigger": action, **res}, status=status)

    # ── Gen 6.0 Domain 8: LocalFlow REST & HMAC-SHA256 Webhook Endpoints ─────

    def _get_localflow_hub(self):
        from localflow import LocalFlowHub
        hub = getattr(self.service.bot, "localflow", None)
        if isinstance(hub, LocalFlowHub):
            return hub
        hub = LocalFlowHub(self.service.bot)
        self.service.bot.localflow = hub
        return hub

    async def api_flow_templates(self, request: web.Request) -> web.Response:
        """Feature 8.20: List built-in zero-setup LocalFlow templates."""
        self._require_auth(request)
        from localflow import list_template_summaries
        return web.json_response({"success": True, "templates": list_template_summaries()})

    async def api_flow_list(self, request: web.Request) -> web.Response:
        self._require_auth(request)
        gid = self._parse_guild_id(request)
        hub = self._get_localflow_hub()
        flows = [bp.to_dict() for bp in hub.list_workflows(gid)]
        return web.json_response({"success": True, "flows": flows, "total": len(flows)})

    async def api_flow_save(self, request: web.Request) -> web.Response:
        self._require_auth(request)
        gid = self._parse_guild_id(request)
        body = await self._parse_json_body(request)
        from localflow import WorkflowBlueprint, topological_sort_kahn
        body["guild_id"] = gid
        try:
            bp = WorkflowBlueprint.from_dict(body)
            topological_sort_kahn(bp)  # 8.1 validate DAG acyclicity on save
            hub = self._get_localflow_hub()
            saved = hub.save_workflow(bp)
        except Exception as exc:
            return web.json_response({"success": False, "error": str(exc)}, status=400)
        return web.json_response({"success": True, "flow": saved.to_dict()})

    async def api_flow_run(self, request: web.Request) -> web.Response:
        self._require_auth(request)
        gid = self._parse_guild_id(request)
        body = await self._parse_json_body(request)
        flow_id = str(body.get("flow_id") or "")
        hub = self._get_localflow_hub()
        bp = hub.get_workflow(gid, flow_id)
        if bp is None:
            return web.json_response({"success": False, "error": "flow_not_found"}, status=404)
        try:
            rec = await hub.engine.execute(
                bp,
                body.get("payload", {}),
                dry_run=bool(body.get("dry_run", False)),
                start_from_node=body.get("start_from_node"),
            )
        except (ValueError, RecursionError) as exc:
            return web.json_response({"success": False, "error": str(exc)}, status=400)
        return web.json_response({
            "success": rec.status in ("ok", "dry_run"),
            "run_id": rec.run_id,
            "status": rec.status,
            "duration_ms": rec.duration_ms,
            "final_output": rec.final_output,
            "compensated_nodes": rec.compensated_nodes,
            "error": rec.error,
        })

    async def api_flow_webhook(self, request: web.Request) -> web.Response:
        """Feature 8.7: Incoming HMAC-SHA256 verified LocalFlow webhook endpoint."""
        from localflow import verify_hmac_webhook
        flow_id = request.match_info.get("flow_id", "")
        hub = self._get_localflow_hub()
        bp = hub.get_workflow_by_id(flow_id)
        if bp is None:
            return web.json_response({"success": False, "error": "flow_not_found"}, status=404)
        raw_body = await request.read()
        sig = request.headers.get("X-LocalFlow-Signature", "") or request.headers.get("X-Hub-Signature-256", "")
        if bp.webhook_secret:
            if not verify_hmac_webhook(bp.webhook_secret, raw_body, sig):
                return web.json_response({"success": False, "error": "invalid_hmac_signature"}, status=401)
        else:
            # Require Bearer/API_SECRET authentication when workflow has no per-flow HMAC secret
            self._require_auth(request)
        try:
            payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
        except Exception:
            payload = {"raw": raw_body.decode("utf-8", errors="ignore")}
        try:
            rec = await hub.engine.execute(bp, payload)
        except (ValueError, RecursionError) as exc:
            return web.json_response({"success": False, "error": str(exc)}, status=400)
        return web.json_response({"success": rec.status == "ok", "run_id": rec.run_id, "output": rec.final_output})

    async def api_flow_profile(self, request: web.Request) -> web.Response:
        """Feature 8.37: Live P² heatmap + offline SVG execution flamegraph."""
        self._require_auth(request)
        flow_id = request.match_info.get("flow_id", "")
        hub = self._get_localflow_hub()
        heatmap = hub.engine.profiler.heatmap(flow_id)
        runs = hub.engine.get_run_history(flow_id=flow_id, limit=1)
        from localflow import NodeExecutionTrace
        svg = ""
        if runs:
            traces = [
                NodeExecutionTrace(
                    node_id=t["node_id"],
                    node_type=t["node_type"],
                    status=t["status"],
                    duration_ms=float(t.get("duration_ms", 0.0)),
                )
                for t in runs[0].get("traces", [])
            ]
            svg = hub.engine.profiler.render_flamegraph_svg(traces)
        return web.json_response({"success": True, "flow_id": flow_id, "heatmap": heatmap, "flamegraph_svg": svg})

    async def api_flow_verify(self, request: web.Request) -> web.Response:
        """Feature 8.40: Built-in workflow unit test runner endpoint."""
        self._require_auth(request)
        flow_id = request.match_info.get("flow_id", "")
        hub = self._get_localflow_hub()
        bp = hub.get_workflow_by_id(flow_id)
        if bp is None:
            return web.json_response({"success": False, "error": "flow_not_found"}, status=404)
        report = await hub.engine.verify_workflow(bp)
        return web.json_response({"success": report["all_passed"], **report})

    # ── Router Registration ───────────────────────────────────────────────────

    def register_routes(self, app: web.Application) -> None:
        """Register all dashboard routes with an aiohttp Application."""
        # Static files
        static_dir = Path(__file__).parent / "static"
        if static_dir.exists():
            app.router.add_static("/static", path=str(static_dir), name="dashboard_static")

        # Pages, PWA & WebSocket
        app.router.add_get("/", self.handle_dashboard_page)
        app.router.add_get("/dashboard", self.handle_dashboard_page)
        app.router.add_get("/manifest.json", self.handle_manifest)
        app.router.add_get("/sw.js", self.handle_service_worker)
        app.router.add_get("/icon.svg", self.handle_pwa_icon)
        app.router.add_get("/ws/dashboard", self.handle_ws)

        # Dashboard REST API
        app.router.add_get("/api/v1/dashboard/guilds", self.api_get_guilds)
        app.router.add_get("/api/v1/dashboard/search", self.api_search)
        app.router.add_get("/api/v1/guild/{id}/state", self.api_get_guild_state)
        app.router.add_get("/api/v1/guild/{id}/lyrics", self.api_lyrics)
        app.router.add_get("/api/v1/guild/{id}/waveform", self.api_waveform)
        app.router.add_get("/api/v1/guild/{id}/telemetry", self.api_telemetry)
        app.router.add_get("/api/v1/guild/{id}/theme", self.api_get_theme)
        app.router.add_post("/api/v1/guild/{id}/theme", self.api_save_theme)
        app.router.add_get("/api/v1/guild/{id}/automation", self.api_get_automation)
        app.router.add_post("/api/v1/guild/{id}/automation", self.api_save_automation)

        # Equalizer & Presets
        app.router.add_post("/api/v1/guild/{id}/equalizer", self.api_equalizer)
        app.router.add_get("/api/v1/guild/{id}/presets", self.api_get_presets)
        app.router.add_post("/api/v1/guild/{id}/presets/save", self.api_save_preset)
        app.router.add_post("/api/v1/guild/{id}/presets/load", self.api_load_preset)
        app.router.add_delete("/api/v1/guild/{id}/presets/{name}", self.api_delete_preset)

        # Player Controls
        app.router.add_post("/api/v1/guild/{id}/pause", self.api_pause)
        app.router.add_post("/api/v1/guild/{id}/resume", self.api_resume)
        app.router.add_post("/api/v1/guild/{id}/skip", self.api_skip)
        app.router.add_post("/api/v1/guild/{id}/volume", self.api_volume)
        app.router.add_post("/api/v1/guild/{id}/seek", self.api_seek)
        app.router.add_post("/api/v1/guild/{id}/loop", self.api_loop)
        app.router.add_post("/api/v1/guild/{id}/effects", self.api_effects)

        # Queue Management
        app.router.add_post("/api/v1/guild/{id}/queue/add", self.api_queue_add)
        app.router.add_post("/api/v1/guild/{id}/queue/move", self.api_queue_move)
        app.router.add_delete("/api/v1/guild/{id}/queue/{index}", self.api_queue_remove)
        app.router.add_post("/api/v1/guild/{id}/queue/clear", self.api_queue_clear)
        app.router.add_post("/api/v1/guild/{id}/queue/shuffle", self.api_queue_shuffle)

        # Gen 6.0 Feature 6.2: High-Fidelity Local Media Storage & Chunked Uploader
        app.router.add_post("/api/v1/storage/upload", self.api_storage_upload)
        app.router.add_get("/api/v1/storage/library", self.api_storage_library)

        # Gen 6.0 Feature 7.8: Event-Triggered Local Playback Webhooks
        app.router.add_post("/api/v1/guild/{id}/trigger", self.api_webhook_trigger)

        # Gen 6.0 Domain 8: LocalFlow Visual Automation Engine API & HMAC Webhooks
        app.router.add_get("/api/v1/flow/templates", self.api_flow_templates)
        app.router.add_get("/api/v1/flow/{id}/list", self.api_flow_list)
        app.router.add_post("/api/v1/flow/{id}/save", self.api_flow_save)
        app.router.add_post("/api/v1/flow/{id}/run", self.api_flow_run)
        app.router.add_post("/api/v1/flow/{flow_id}/hook", self.api_flow_webhook)
        app.router.add_get("/api/v1/flow/{flow_id}/profile", self.api_flow_profile)
        app.router.add_post("/api/v1/flow/{flow_id}/verify", self.api_flow_verify)
