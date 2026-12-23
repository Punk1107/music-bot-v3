# -*- coding: utf-8 -*-
"""
localflow/__init__.py — LocalFlowHub Singleton (Gen 6.0 Domain 8).

Zero-Third-Party Visual Node-Based Automation Engine (Offline n8n Alternative).
Coordinates workflow storage, event bus, triggers, KV memory, secrets vault,
CEP windows, idempotency guard, signal bus, macros, DLQ, and DAG engine.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from localflow.engine import LocalFlowEngine, P2Quantile, PriorityFlowQueue, WorkflowProfiler, topological_sort_kahn
from localflow.expressions import MathNodeOps, SafeExpressionEvaluator, ScopedSecretsVault
from localflow.models import FlowEdge, FlowNode, NodeExecutionTrace, RunRecord, WorkflowBlueprint, diff_workflows
from localflow.nodes import (
    ABTrafficSplitter,
    ConversationWizardState,
    QuorumGateState,
    SandboxedFileNode,
    WorkflowKVStore,
    run_etl_node,
    validate_readonly_sql,
)
from localflow.templates import build_builtin_templates, list_template_summaries
from localflow.triggers import (
    CEPWindowAggregator,
    CronEvaluator,
    DISCORD_EVENT_TRIGGERS,
    IdempotencyGuard,
    LocalEventBus,
    SignalBus,
    TELEMETRY_EVENT_TRIGGERS,
    TokenBucketLimiter,
    compute_noaa_solar_times,
    sign_hmac_webhook,
    verify_hmac_webhook,
)


class LocalFlowHub:
    """Singleton attached to `bot.localflow` managing all guild workflows & automation state."""

    def __init__(self, bot: Optional[Any] = None, data_dir: Path = Path("data/flows")) -> None:
        self.bot = bot
        self.data_dir = Path(data_dir)
        self.event_bus = LocalEventBus()
        self.signals = SignalBus()
        self.rate_limiter = TokenBucketLimiter()
        self.cep = CEPWindowAggregator()
        self.idempotency = IdempotencyGuard()
        self.kv = WorkflowKVStore()
        self.vault = ScopedSecretsVault()
        self.file_node = SandboxedFileNode(self.data_dir)
        self.ab_splitter = ABTrafficSplitter()
        self.engine = LocalFlowEngine(self)

        # guild_id -> {flow_id: WorkflowBlueprint}
        self._workflows: Dict[int, Dict[str, WorkflowBlueprint]] = {}
        # flow_id -> guild_id quick index (for webhooks & profiles)
        self._flow_index: Dict[str, int] = {}

    def save_workflow(self, bp: WorkflowBlueprint) -> WorkflowBlueprint:
        existing_owner = self._flow_index.get(bp.flow_id)
        if existing_owner is not None and existing_owner != bp.guild_id:
            raise ValueError(f"flow_id '{bp.flow_id}' is already owned by another guild")
        gmap = self._workflows.setdefault(bp.guild_id, {})
        if bp.flow_id in gmap:
            prev = gmap[bp.flow_id]
            bp.version_history = list(prev.version_history[-9:]) + [{"version": prev.version, "nodes": len(prev.nodes)}]
            bp.bump_patch_version()
        gmap[bp.flow_id] = bp
        self._flow_index[bp.flow_id] = bp.guild_id
        return bp

    def get_workflow(self, guild_id: int, flow_id: str) -> Optional[WorkflowBlueprint]:
        return self._workflows.get(guild_id, {}).get(flow_id)

    def get_workflow_by_id(self, flow_id: str) -> Optional[WorkflowBlueprint]:
        gid = self._flow_index.get(flow_id)
        return self.get_workflow(gid, flow_id) if gid is not None else None

    def list_workflows(self, guild_id: int) -> List[WorkflowBlueprint]:
        return list(self._workflows.get(guild_id, {}).values())

    def install_template(self, guild_id: int, template_key: str) -> Optional[WorkflowBlueprint]:
        tpls = build_builtin_templates(guild_id)
        bp = tpls.get(template_key)
        if bp is None:
            return None
        bp.flow_id = f"{template_key}_{guild_id}"
        return self.save_workflow(bp)

    def get_macro_workflow(self, guild_id: int, macro_name: str) -> Optional[WorkflowBlueprint]:
        target = macro_name.strip().lower()
        for bp in self.list_workflows(guild_id):
            if (bp.macro_name or "").strip().lower() == target or bp.name.strip().lower() == target:
                return bp
        return None

    def remove_guild(self, guild_id: int) -> None:
        """Drop per-guild workflows, flow index entries, engine counters, and KV memory when leaving a server."""
        removed = self._workflows.pop(guild_id, None) or {}
        for fid in removed:
            self._flow_index.pop(fid, None)
            self.engine._consecutive_failures.pop(fid, None)
        self.engine._guild_active.pop(guild_id, None)
        self.kv.remove_guild(guild_id)


__all__ = [
    "LocalFlowHub",
    "LocalFlowEngine",
    "FlowNode",
    "FlowEdge",
    "WorkflowBlueprint",
    "NodeExecutionTrace",
    "RunRecord",
    "SafeExpressionEvaluator",
    "ScopedSecretsVault",
    "MathNodeOps",
    "LocalEventBus",
    "SignalBus",
    "CronEvaluator",
    "compute_noaa_solar_times",
    "sign_hmac_webhook",
    "verify_hmac_webhook",
    "TokenBucketLimiter",
    "CEPWindowAggregator",
    "IdempotencyGuard",
    "WorkflowKVStore",
    "validate_readonly_sql",
    "ConversationWizardState",
    "QuorumGateState",
    "SandboxedFileNode",
    "ABTrafficSplitter",
    "P2Quantile",
    "PriorityFlowQueue",
    "WorkflowProfiler",
    "topological_sort_kahn",
    "diff_workflows",
    "run_etl_node",
    "build_builtin_templates",
    "list_template_summaries",
    "DISCORD_EVENT_TRIGGERS",
    "TELEMETRY_EVENT_TRIGGERS",
]
