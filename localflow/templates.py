# -*- coding: utf-8 -*-
"""
localflow/templates.py — Feature 8.20: Built-In Zero-Setup Automation Template Gallery.

Provides 6 ready-to-deploy 100% offline LocalFlow blueprints:
  1. auto_night_curfew       — Auto-Night-Mode Curfew (Cron + MorphDSP + Volume)
  2. smart_bpm_energy        — Smart BPM Energy Matcher (OnBPMRange + IF + MorphDSP)
  3. vip_entry_theme         — VIP Entry Theme (OnUserJoinVoice + TokenBucket + Soundboard)
  4. anti_afk_archiver       — Anti-AFK Queue Archiver (OnChannelEmpty + SandboxedFile)
  5. network_self_healer     — Network Self-Healer (OnGatewayLatencySpike + EmitSignal)
  6. friday_sunset_synthwave — Friday Sunset Synthwave Lounge (NOAA SolarTrigger + StartRadio)
"""

from __future__ import annotations

from typing import Dict, List

from localflow.models import FlowEdge, FlowNode, WorkflowBlueprint


def build_builtin_templates(guild_id: int = 0) -> Dict[str, WorkflowBlueprint]:
    return {
        "auto_night_curfew": WorkflowBlueprint(
            flow_id="tpl_auto_night_curfew",
            guild_id=guild_id,
            name="Auto-Night-Mode Curfew",
            nodes=[
                FlowNode(id="trig", type="CronTrigger", name="23:00 Daily", params={"cron": "0 23 * * *"}, x=60, y=100),
                FlowNode(id="dsp", type="MusicAction", name="Enable Night Mode", params={"action": "MorphDSP", "nightmode": "soft"}, x=280, y=100),
                FlowNode(id="vol", type="MusicAction", name="Cap Volume 45%", params={"action": "SetVolume", "volume": 0.45}, x=500, y=100),
            ],
            edges=[
                FlowEdge(source="trig", target="dsp"),
                FlowEdge(source="dsp", target="vol"),
            ],
        ),
        "smart_bpm_energy": WorkflowBlueprint(
            flow_id="tpl_smart_bpm_energy",
            guild_id=guild_id,
            name="Smart BPM Energy Matcher",
            nodes=[
                FlowNode(id="trig", type="OnBPMRange", name="On BPM Telemetry", x=60, y=120),
                FlowNode(id="chk", type="IF", name="BPM > 130?", params={"condition": "$json.bpm > 130"}, x=260, y=120),
                FlowNode(id="high", type="EmitSignal", name="Party Vibe", params={"topic": "guild.vibe.party"}, x=480, y=60),
                FlowNode(id="chill", type="EmitSignal", name="Chill Vibe", params={"topic": "guild.vibe.chill"}, x=480, y=180),
            ],
            edges=[
                FlowEdge(source="trig", target="chk"),
                FlowEdge(source="chk", source_pin="true", target="high"),
                FlowEdge(source="chk", source_pin="false", target="chill"),
            ],
            test_fixtures=[{"name": "high_bpm", "input": {"bpm": 140}}],
        ),
        "vip_entry_theme": WorkflowBlueprint(
            flow_id="tpl_vip_entry_theme",
            guild_id=guild_id,
            name="VIP Entry Theme",
            nodes=[
                FlowNode(id="trig", type="OnUserJoinVoice", name="User Joined VC", x=60, y=100),
                FlowNode(id="rl", type="TokenBucket", name="Anti-Spam Bucket", params={"key": "vip_jingle", "cost": 1}, x=260, y=100),
                FlowNode(id="sfx", type="MusicAction", name="Play Fanfare", params={"action": "PlaySoundboardOverlay", "sfx": "fanfare"}, x=480, y=100),
            ],
            edges=[
                FlowEdge(source="trig", target="rl"),
                FlowEdge(source="rl", source_pin="true", target="sfx"),
            ],
        ),
        "anti_afk_archiver": WorkflowBlueprint(
            flow_id="tpl_anti_afk_archiver",
            guild_id=guild_id,
            name="Anti-AFK Queue Archiver",
            nodes=[
                FlowNode(id="trig", type="OnChannelEmpty", name="Voice Channel Empty", x=60, y=100),
                FlowNode(id="save", type="SandboxedFile", name="Archive Queue JSON", params={"op": "write", "filename": "afk_queue.json"}, x=300, y=100),
            ],
            edges=[FlowEdge(source="trig", target="save")],
        ),
        "network_self_healer": WorkflowBlueprint(
            flow_id="tpl_network_self_healer",
            guild_id=guild_id,
            name="Network Self-Healer",
            nodes=[
                FlowNode(id="trig", type="OnGatewayLatencySpike", name="WS Spike > 250ms", x=60, y=100),
                FlowNode(id="sig", type="EmitSignal", name="Emit Throttle Signal", params={"topic": "audio.bitrate.throttle"}, x=300, y=100),
            ],
            edges=[FlowEdge(source="trig", target="sig")],
        ),
        "friday_sunset_synthwave": WorkflowBlueprint(
            flow_id="tpl_friday_sunset_synthwave",
            guild_id=guild_id,
            name="Friday Sunset Synthwave Lounge",
            nodes=[
                FlowNode(id="trig", type="SolarTrigger", name="NOAA Sunset", params={"lat": 13.7563, "lon": 100.5018, "event": "sunset"}, x=60, y=100),
                FlowNode(id="rad", type="MusicAction", name="Start Synthwave Radio", params={"action": "StartRadio", "station": "synthwave"}, x=300, y=100),
            ],
            edges=[FlowEdge(source="trig", target="rad")],
        ),
    }


def list_template_summaries() -> List[dict]:
    tpls = build_builtin_templates(0)
    return [
        {"key": k, "flow_id": bp.flow_id, "name": bp.name, "nodes": len(bp.nodes), "edges": len(bp.edges)}
        for k, bp in tpls.items()
    ]
