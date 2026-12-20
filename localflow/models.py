# -*- coding: utf-8 -*-
"""
localflow/models.py — Graph Schema, Versioning, Pin-Data, Canvas Groups
& Portable Blueprint Export/Import for LocalFlow (Domain 8).

Features:
  - 8.1 / 8.2 Typed node/edge graph schema (event, track, array, number, boolean, json)
  - 8.19 Portable JSON Export/Import with deterministic SHA-256 checksums,
         semantic versioning & structural JSON diff viewer
  - 8.28 Canvas Sticky Notes & Collapsible Frame Groups
  - 8.29 Live Pin-Data & Mock Fixtures on nodes
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

PORT_TYPES: Tuple[str, ...] = ("event", "track", "array", "number", "boolean", "json")


@dataclass
class FlowNode:
    id: str
    type: str
    name: str = ""
    params: Dict[str, Any] = field(default_factory=dict)
    x: float = 0.0
    y: float = 0.0
    port_type: str = "json"
    # 8.16 Retry & Error handling
    max_retries: int = 0
    retry_base_ms: float = 100.0
    # 8.29 Live Pin-Data (overrides live output during authoring/testing)
    pinned_data: Optional[Any] = None
    # 8.36 Saga Compensation handler specification (optional node spec to run on rollback)
    compensate: Optional[Dict[str, Any]] = None
    # 8.28 Optional group frame id
    group_id: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "type": self.type,
            "name": self.name or self.id,
            "params": self.params,
            "x": self.x,
            "y": self.y,
            "port_type": self.port_type,
            "max_retries": self.max_retries,
            "retry_base_ms": self.retry_base_ms,
            "pinned_data": self.pinned_data,
            "compensate": self.compensate,
            "group_id": self.group_id,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "FlowNode":
        return cls(
            id=str(d["id"]),
            type=str(d["type"]),
            name=str(d.get("name") or d["id"]),
            params=dict(d.get("params") or {}),
            x=float(d.get("x", 0.0)),
            y=float(d.get("y", 0.0)),
            port_type=str(d.get("port_type") or "json"),
            max_retries=max(0, min(5, int(d.get("max_retries", 0)))),
            retry_base_ms=max(10.0, min(2000.0, float(d.get("retry_base_ms", 100.0)))),
            pinned_data=d.get("pinned_data"),
            compensate=d.get("compensate"),
            group_id=d.get("group_id"),
        )


@dataclass
class FlowEdge:
    source: str
    target: str
    source_pin: str = "out"  # e.g. "out", "true", "false", "error", "approved", "rejected", "timeout", "branch_0"
    target_pin: str = "in"

    def to_dict(self) -> dict:
        return {
            "source": self.source,
            "target": self.target,
            "source_pin": self.source_pin,
            "target_pin": self.target_pin,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "FlowEdge":
        return cls(
            source=str(d["source"]),
            target=str(d["target"]),
            source_pin=str(d.get("source_pin") or "out"),
            target_pin=str(d.get("target_pin") or "in"),
        )


@dataclass
class WorkflowBlueprint:
    flow_id: str
    guild_id: int
    name: str
    nodes: List[FlowNode] = field(default_factory=list)
    edges: List[FlowEdge] = field(default_factory=list)
    version: str = "1.0.0"
    enabled: bool = True
    priority: str = "NORMAL"  # CRITICAL | NORMAL | LOW (8.27)
    macro_name: Optional[str] = None  # 8.22 Declarative /schedule macro binding
    webhook_secret: str = ""  # 8.7 HMAC-SHA256 secret
    sticky_notes: List[Dict[str, Any]] = field(default_factory=list)  # 8.28
    groups: List[Dict[str, Any]] = field(default_factory=list)        # 8.28
    test_fixtures: List[Dict[str, Any]] = field(default_factory=list) # 8.40
    version_history: List[Dict[str, Any]] = field(default_factory=list)

    def node_map(self) -> Dict[str, FlowNode]:
        return {n.id: n for n in self.nodes}

    def bump_patch_version(self) -> str:
        parts = (self.version or "1.0.0").split(".")
        try:
            maj, mn, pat = int(parts[0]), int(parts[1]), int(parts[2])
        except Exception:
            maj, mn, pat = 1, 0, 0
        self.version = f"{maj}.{mn}.{pat + 1}"
        return self.version

    def to_dict(self) -> dict:
        return {
            "flow_id": self.flow_id,
            "guild_id": self.guild_id,
            "name": self.name,
            "version": self.version,
            "enabled": self.enabled,
            "priority": self.priority,
            "macro_name": self.macro_name,
            "webhook_secret": self.webhook_secret,
            "nodes": [n.to_dict() for n in self.nodes],
            "edges": [e.to_dict() for e in self.edges],
            "sticky_notes": self.sticky_notes,
            "groups": self.groups,
            "test_fixtures": self.test_fixtures,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "WorkflowBlueprint":
        return cls(
            flow_id=str(d["flow_id"]),
            guild_id=int(d.get("guild_id", 0)),
            name=str(d.get("name") or d["flow_id"]),
            nodes=[FlowNode.from_dict(n) for n in (d.get("nodes") or [])],
            edges=[FlowEdge.from_dict(e) for e in (d.get("edges") or [])],
            version=str(d.get("version") or "1.0.0"),
            enabled=bool(d.get("enabled", True)),
            priority=str(d.get("priority") or "NORMAL").upper(),
            macro_name=d.get("macro_name"),
            webhook_secret=str(d.get("webhook_secret") or ""),
            sticky_notes=list(d.get("sticky_notes") or []),
            groups=list(d.get("groups") or []),
            test_fixtures=list(d.get("test_fixtures") or []),
        )

    # ── 8.19 Portable JSON Export/Import with SHA-256 Checksum ────────────────

    def export_json(self) -> str:
        core = self.to_dict()
        # Exclude secret from portable export by default for safety
        core_clean = dict(core)
        core_clean["webhook_secret"] = ""
        canonical = json.dumps(core_clean, sort_keys=True, ensure_ascii=False).encode("utf-8")
        sha = hashlib.sha256(canonical).hexdigest()
        envelope = {"schema": "localflow.blueprint.v1", "sha256": sha, "blueprint": core_clean}
        return json.dumps(envelope, indent=2, ensure_ascii=False)

    @classmethod
    def import_json(cls, raw_json: str) -> Tuple[bool, Optional["WorkflowBlueprint"], str]:
        try:
            env = json.loads(raw_json)
            bp_dict = env.get("blueprint")
            expected_sha = env.get("sha256", "")
            canonical = json.dumps(bp_dict, sort_keys=True, ensure_ascii=False).encode("utf-8")
            actual_sha = hashlib.sha256(canonical).hexdigest()
            if actual_sha != expected_sha:
                return False, None, "SHA-256 checksum mismatch"
            return True, cls.from_dict(bp_dict), "OK"
        except Exception as exc:
            return False, None, str(exc)


def diff_workflows(old_bp: WorkflowBlueprint, new_bp: WorkflowBlueprint) -> dict:
    """Feature 8.19: Structural JSON diff between two workflow blueprint versions."""
    old_nodes = old_bp.node_map()
    new_nodes = new_bp.node_map()
    old_ids, new_ids = set(old_nodes), set(new_nodes)

    added_nodes = sorted(new_ids - old_ids)
    removed_nodes = sorted(old_ids - new_ids)
    modified_nodes = sorted(
        nid for nid in (old_ids & new_ids)
        if old_nodes[nid].to_dict() != new_nodes[nid].to_dict()
    )

    old_edges = {(e.source, e.source_pin, e.target, e.target_pin) for e in old_bp.edges}
    new_edges = {(e.source, e.source_pin, e.target, e.target_pin) for e in new_bp.edges}
    return {
        "old_version": old_bp.version,
        "new_version": new_bp.version,
        "added_nodes": added_nodes,
        "removed_nodes": removed_nodes,
        "modified_nodes": modified_nodes,
        "added_edges": len(new_edges - old_edges),
        "removed_edges": len(old_edges - new_edges),
    }


@dataclass
class NodeExecutionTrace:
    node_id: str
    node_type: str
    status: str  # queued | running | ok | error | skipped | compensated
    started_at: float = field(default_factory=time.time)
    duration_ms: float = 0.0
    input_data: Any = None
    output_data: Any = None
    active_pin: str = "out"
    error: Optional[str] = None
    simulated: bool = False


@dataclass
class RunRecord:
    run_id: str
    flow_id: str
    guild_id: int
    status: str  # ok | error | suspended | dry_run
    started_at: float
    duration_ms: float
    traces: List[NodeExecutionTrace] = field(default_factory=list)
    final_output: Any = None
    compensated_nodes: List[str] = field(default_factory=list)
    error: Optional[str] = None
