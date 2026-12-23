# -*- coding: utf-8 -*-
"""
dashboard/templates.py — Template loader and bundle renderer for the Next-Gen Web Dashboard 2.0.

Loads dashboard/templates/index.html and inlines dashboard/static/ assets for 100% self-contained
offline execution while allowing clean, modular file separation.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

# Multi-slot cache keyed by (port, api_secret) -> (html, mtimes, last_stat_ts)
_TEMPLATE_CACHE: dict[tuple[int, str], tuple[str, tuple[int, ...], float]] = {}
_STAT_COOLDOWN_SEC = 5.0


def render_dashboard_html(port: int = 8080, api_secret: str = "") -> str:
    """
    Render dashboard HTML.
    Loads templates/index.html and inlines static CSS and JS for 100% self-contained offline delivery.
    Uses a multi-slot cache keyed by (port, api_secret) with a 5s mtime-stat cooldown.
    """
    base_dir = Path(__file__).parent
    index_path = base_dir / "templates" / "index.html"
    css_path = base_dir / "static" / "css" / "dashboard.css"
    vis_path = base_dir / "static" / "js" / "visualizer.js"
    eq_path = base_dir / "static" / "js" / "equalizer.js"
    app_path = base_dir / "static" / "js" / "app.js"
    v3_vis_path = base_dir / "static" / "js" / "visuals_v3.js"
    v3_studio_path = base_dir / "static" / "js" / "studio_v3.js"
    lf_path = base_dir / "static" / "js" / "localflow_editor.js"

    slot_key = (int(port), str(api_secret))
    now = time.monotonic()
    cached = _TEMPLATE_CACHE.get(slot_key)
    if cached is not None and (now - cached[2]) < _STAT_COOLDOWN_SEC:
        return cached[0]

    asset_paths = (index_path, css_path, vis_path, eq_path, app_path, v3_vis_path, v3_studio_path, lf_path)
    mtimes = tuple(p.stat().st_mtime_ns if p.exists() else 0 for p in asset_paths)
    if cached is not None and cached[1] == mtimes:
        _TEMPLATE_CACHE[slot_key] = (cached[0], mtimes, now)
        return cached[0]

    html = index_path.read_text(encoding="utf-8")
    css = css_path.read_text(encoding="utf-8") if css_path.exists() else ""
    vis_js = vis_path.read_text(encoding="utf-8") if vis_path.exists() else ""
    eq_js = eq_path.read_text(encoding="utf-8") if eq_path.exists() else ""
    app_js = app_path.read_text(encoding="utf-8") if app_path.exists() else ""
    v3_vis_js = v3_vis_path.read_text(encoding="utf-8") if v3_vis_path.exists() else ""
    v3_studio_js = v3_studio_path.read_text(encoding="utf-8") if v3_studio_path.exists() else ""
    lf_js = lf_path.read_text(encoding="utf-8") if lf_path.exists() else ""

    # Replace configuration placeholders (JSON-escaped to prevent script-breakout XSS)
    safe_secret = json.dumps(str(api_secret)).replace("</", "<\\/")
    html = (
        html.replace("{{PORT}}", str(int(port)))
        .replace('"{{API_SECRET}}"', safe_secret)
        .replace("{{API_SECRET}}", safe_secret.strip('"'))
    )

    # Inline CSS & JS for complete self-contained offline compliance
    if css:
        html = html.replace(
            '<link rel="stylesheet" href="../static/css/dashboard.css">',
            f"<style>\n{css}\n</style>",
        ).replace(
            '<link rel="stylesheet" href="/static/css/dashboard.css">',
            f"<style>\n{css}\n</style>",
        )
    if vis_js or eq_js or app_js or v3_vis_js or v3_studio_js or lf_js:
        bundle_js = f"\n<script>\n{vis_js}\n{eq_js}\n{app_js}\n{v3_vis_js}\n{v3_studio_js}\n{lf_js}\n</script>\n"
        for src_tag in (
            '<script src="../static/js/visualizer.js"></script>',
            '<script src="/static/js/visualizer.js"></script>',
            '<script src="../static/js/equalizer.js"></script>',
            '<script src="/static/js/equalizer.js"></script>',
            '<script src="../static/js/visuals_v3.js"></script>',
            '<script src="/static/js/visuals_v3.js"></script>',
            '<script src="../static/js/studio_v3.js"></script>',
            '<script src="/static/js/studio_v3.js"></script>',
            '<script src="../static/js/localflow_editor.js"></script>',
            '<script src="/static/js/localflow_editor.js"></script>',
        ):
            html = html.replace(src_tag, "")
        html = html.replace('<script src="../static/js/app.js"></script>', bundle_js)
        html = html.replace('<script src="/static/js/app.js"></script>', bundle_js)

    if len(_TEMPLATE_CACHE) >= 16:
        _TEMPLATE_CACHE.pop(next(iter(_TEMPLATE_CACHE)), None)
    _TEMPLATE_CACHE[slot_key] = (html, mtimes, now)
    return html
