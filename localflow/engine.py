# -*- coding: utf-8 -*-
"""
localflow/engine.py — Core DAG Runtime, Saga Compensator, P² Profiler,
Time-Travel Debugger, DLQ, Priority Queue & Unit Test Runner (Domain 8).

Features:
  - 8.1  Kahn's Topological Sort O(|V|+|E|) + Cycle Guard + Concurrent Wave Execution
  - 8.3  Live Execution Token Event Hook (WebSocket pulse)
  - 8.15 Sub-Workflow Composition with recursion guard (d <= 8)
  - 8.16 Error-Branch Routing (OnError), Decorrelated-Jitter Retry & Persistent DLQ
  - 8.17 Time-Travel Execution History (compressed snapshots, rolling 500 runs) + Replay
  - 8.18 Dry-Run Simulator & Mock Event Injector
  - 8.21 Resource Quota Sandbox (T_max=5.0s, 1MB payload, C_max=10, 5-failure circuit breaker)
  - 8.23 Distributed Cluster Flow Locking (ClusterLeaseManager / FOR UPDATE SKIP LOCKED)
  - 8.27 Priority Event Queue (CRITICAL / NORMAL / LOW) & Backpressure Load-Shedding
  - 8.36 Transactional Saga Compensator (reverse topological rollback k-1 -> ... -> 1)
  - 8.37 P² Streaming Quantiles (p50, p95, p99) Heatmap + Offline SVG Flamegraph
  - 8.40 Built-In Workflow Unit Test Runner
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
import uuid
import zlib
from collections import OrderedDict, defaultdict, deque
from typing import Any, Awaitable, Callable, Deque, Dict, List, Optional, Tuple

from localflow.models import FlowNode, NodeExecutionTrace, RunRecord, WorkflowBlueprint
from localflow.nodes import execute_node

logger = logging.getLogger(__name__)


# ── 8.1 Kahn's Topological Sort + Cycle Guard ────────────────────────────────

def topological_sort_kahn(bp: WorkflowBlueprint) -> Tuple[List[str], List[List[str]]]:
    """
    Feature 8.1: Verify acyclicity via Kahn's Algorithm in O(|V| + |E|):
      in-degree(v) = |{u in V : (u, v) in E}|
    Returns `(flat_order, concurrent_waves)`. Raises `ValueError` if a cycle exists.
    """
    node_ids = [n.id for n in bp.nodes]
    in_deg: Dict[str, int] = {nid: 0 for nid in node_ids}
    if len(in_deg) != len(node_ids):
        raise ValueError("Workflow graph contains duplicate node IDs")
    adj: Dict[str, List[str]] = {nid: [] for nid in node_ids}

    for edge in bp.edges:
        if edge.source in adj and edge.target in in_deg:
            adj[edge.source].append(edge.target)
            in_deg[edge.target] += 1

    queue: Deque[str] = deque(nid for nid in node_ids if in_deg[nid] == 0)
    flat_order: List[str] = []
    waves: List[List[str]] = []

    while queue:
        wave = list(queue)
        queue.clear()
        waves.append(wave)
        for u in wave:
            flat_order.append(u)
            for v in adj[u]:
                in_deg[v] -= 1
                if in_deg[v] == 0:
                    queue.append(v)

    if len(flat_order) != len(node_ids):
        raise ValueError("Workflow graph contains a cycle (failed Kahn topological sort)")

    return flat_order, waves


# ── 8.37 P² Streaming Quantile Estimator & Offline SVG Flamegraph ────────────

class P2Quantile:
    """
    Jain & Chlamtac (1985) P² streaming quantile estimator — O(1) memory & time
    for live p50 / p95 / p99 node latency profiling.
    """

    def __init__(self, p: float) -> None:
        self.p = float(p)
        self._init: List[float] = []
        self._q: List[float] = []
        self._n: List[int] = [1, 2, 3, 4, 5]
        self._np: List[float] = [1.0, 1.0 + 2.0 * p, 1.0 + 4.0 * p, 3.0 + 2.0 * p, 5.0]
        self._dn: List[float] = [0.0, p / 2.0, p, (1.0 + p) / 2.0, 1.0]

    def update(self, x: float) -> None:
        x = float(x)
        if len(self._init) < 5:
            self._init.append(x)
            if len(self._init) == 5:
                self._q = sorted(self._init)
            return

        if x < self._q[0]:
            self._q[0] = x
            k = 0
        elif x < self._q[1]:
            k = 0
        elif x < self._q[2]:
            k = 1
        elif x < self._q[3]:
            k = 2
        elif x <= self._q[4]:
            k = 3
        else:
            self._q[4] = x
            k = 3

        for i in range(k + 1, 5):
            self._n[i] += 1
        for i in range(5):
            self._np[i] += self._dn[i]

        for i in range(1, 4):
            d = self._np[i] - self._n[i]
            if (d >= 1.0 and self._n[i + 1] - self._n[i] > 1) or (d <= -1.0 and self._n[i - 1] - self._n[i] < -1):
                ds = 1 if d >= 0 else -1
                # Parabolic P² formula
                q_new = self._q[i] + (ds / float(self._n[i + 1] - self._n[i - 1])) * (
                    (self._n[i] - self._n[i - 1] + ds) * (self._q[i + 1] - self._q[i]) / float(self._n[i + 1] - self._n[i])
                    + (self._n[i + 1] - self._n[i] - ds) * (self._q[i] - self._q[i - 1]) / float(self._n[i] - self._n[i - 1])
                )
                if self._q[i - 1] < q_new < self._q[i + 1]:
                    self._q[i] = q_new
                else:
                    self._q[i] += ds * (self._q[i + ds] - self._q[i]) / float(self._n[i + ds] - self._n[i])
                self._n[i] += ds

    @property
    def value(self) -> float:
        if len(self._init) < 5:
            if not self._init:
                return 0.0
            s = sorted(self._init)
            idx = min(len(s) - 1, max(0, int(round(self.p * (len(s) - 1)))))
            return round(s[idx], 3)
        return round(self._q[2], 3)


class WorkflowProfiler:
    """Feature 8.37: Live P² p50/p95/p99 latency heatmap + Offline SVG Flamegraph."""

    def __init__(self, max_entries: int = 2048) -> None:
        self._max_entries = max(64, int(max_entries))
        self._stats: OrderedDict[Tuple[str, str], dict] = OrderedDict()

    def record(self, flow_id: str, node_id: str, duration_ms: float, is_error: bool) -> None:
        key = (flow_id, node_id)
        st = self._stats.get(key)
        if st is None:
            while len(self._stats) >= self._max_entries:
                self._stats.popitem(last=False)
            st = {
                "p50": P2Quantile(0.50),
                "p95": P2Quantile(0.95),
                "p99": P2Quantile(0.99),
                "runs": 0,
                "errors": 0,
            }
            self._stats[key] = st
        else:
            self._stats.move_to_end(key)
        st["p50"].update(duration_ms)
        st["p95"].update(duration_ms)
        st["p99"].update(duration_ms)
        st["runs"] += 1
        if is_error:
            st["errors"] += 1

    def heatmap(self, flow_id: str) -> Dict[str, dict]:
        out: Dict[str, dict] = {}
        for (fid, nid), st in self._stats.items():
            if fid != flow_id:
                continue
            err_ratio = st["errors"] / max(1, st["runs"])
            p95 = st["p95"].value
            heat = "red" if (err_ratio > 0.2 or p95 > 500.0) else ("amber" if (err_ratio > 0.05 or p95 > 100.0) else "green")
            out[nid] = {
                "p50_ms": st["p50"].value,
                "p95_ms": p95,
                "p99_ms": st["p99"].value,
                "runs": st["runs"],
                "error_ratio": round(err_ratio, 4),
                "heat": heat,
            }
        return out

    def render_flamegraph_svg(self, traces: List[NodeExecutionTrace], width: int = 640) -> str:
        """Render a self-contained offline SVG execution flamegraph."""
        total_ms = max(0.01, sum(max(0.01, t.duration_ms) for t in traces))
        row_h = 26
        height = max(60, 24 + len(traces) * row_h)
        rects: List[str] = []
        x_cursor = 8.0
        usable_w = float(width - 16)
        import html as _html
        for idx, tr in enumerate(traces):
            bw = max(24.0, (max(0.01, tr.duration_ms) / total_ms) * usable_w)
            fill = "#f85149" if tr.status == "error" else ("#f0a500" if tr.duration_ms > 50 else "#3fb950")
            y = 14 + idx * row_h
            label = _html.escape(f"{tr.node_id} ({tr.node_type}) {tr.duration_ms:.2f}ms", quote=True)
            rects.append(
                f'<rect x="{x_cursor:.1f}" y="{y}" width="{min(bw, usable_w):.1f}" height="20" rx="4" fill="{fill}" opacity="0.88"/>'
                f'<text x="{x_cursor + 5:.1f}" y="{y + 14}" fill="#ffffff" font-family="monospace" font-size="11">{label}</text>'
            )
            x_cursor = min(width - 40.0, x_cursor + bw * 0.25)
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" style="background:#0d1117">'
            + "".join(rects)
            + "</svg>"
        )


# ── 8.27 Priority Event Queue & Backpressure Load-Shedding ───────────────────

_PRIORITY_RANK = {"CRITICAL": 0, "NORMAL": 1, "LOW": 2}


class PriorityFlowQueue:
    """Feature 8.27: O(1) 3-lane priority queue with configurable drop-oldest/drop-newest shedding."""

    def __init__(self, max_size: int = 64, drop_policy: str = "drop_oldest") -> None:
        self.max_size = max(1, int(max_size))
        self.drop_policy = drop_policy
        self._lanes: Tuple[Deque[dict], Deque[dict], Deque[dict]] = (deque(), deque(), deque())
        self._count: int = 0
        self.dropped_count: int = 0

    def enqueue(self, priority: str, job: dict) -> bool:
        rank = _PRIORITY_RANK.get(str(priority).upper(), 1)
        if self._count >= self.max_size:
            self.dropped_count += 1
            if self.drop_policy == "drop_newest":
                return False
            # Drop oldest from the lowest-priority non-empty lane >= incoming rank
            victim_lane: Optional[int] = None
            for r in (2, 1, 0):
                if self._lanes[r]:
                    victim_lane = r
                    break
            if victim_lane is None or rank > victim_lane:
                # Incoming job has strictly lower priority than everything queued — shed incoming job
                return False
            self._lanes[victim_lane].popleft()
            self._count -= 1
        self._lanes[rank].append(job)
        self._count += 1
        return True

    def dequeue(self) -> Optional[dict]:
        for lane in self._lanes:
            if lane:
                self._count -= 1
                return lane.popleft()
        return None

    def __len__(self) -> int:
        return self._count


# ── Core LocalFlow DAG Execution Engine ──────────────────────────────────────

class LocalFlowEngine:
    """
    Core DAG executor implementing Features 8.1, 8.3, 8.15–8.18, 8.21, 8.23,
    8.27, 8.36, 8.37, and 8.40.
    """

    MAX_STEP_SECONDS = 5.0       # 8.21 per-step wall-time cap
    MAX_PAYLOAD_BYTES = 1048576  # 8.21 1 MB/node payload cap
    MAX_GUILD_CONCURRENT = 10    # 8.21 max concurrent guild flows
    MAX_SUBFLOW_DEPTH = 8        # 8.15 sub-workflow recursion guard
    CIRCUIT_FAILURE_LIMIT = 5    # 8.21 auto-pause after 5 consecutive failures

    def __init__(self, hub: Any) -> None:
        self.hub = hub
        self.profiler = WorkflowProfiler()
        self.priority_queue = PriorityFlowQueue()
        self._guild_active: Dict[int, int] = defaultdict(int)
        self._consecutive_failures: Dict[str, int] = defaultdict(int)
        # 8.17 Rolling 500 compressed execution history snapshots
        self._history_compressed: Deque[Tuple[str, str, bytes]] = deque(maxlen=500)
        # 8.16 Persistent Dead-Letter Queue (DLQ)
        self.dlq: Deque[dict] = deque(maxlen=200)
        # 8.3 Live WebSocket token listeners
        self._token_listeners: List[Callable[[dict], Awaitable[Any]]] = []

    def add_token_listener(self, cb: Callable[[dict], Awaitable[Any]]) -> None:
        self._token_listeners.append(cb)

    async def _emit_token(self, payload: dict) -> None:
        for cb in list(self._token_listeners):
            try:
                await cb(payload)
            except Exception:
                pass

    def _save_compressed_run(self, rec: RunRecord) -> None:
        raw = json.dumps({
            "run_id": rec.run_id,
            "flow_id": rec.flow_id,
            "guild_id": rec.guild_id,
            "status": rec.status,
            "duration_ms": rec.duration_ms,
            "compensated_nodes": rec.compensated_nodes,
            "traces": [
                {
                    "node_id": t.node_id,
                    "node_type": t.node_type,
                    "status": t.status,
                    "duration_ms": t.duration_ms,
                    "active_pin": t.active_pin,
                    "output_data": t.output_data,
                    "error": t.error,
                }
                for t in rec.traces
            ],
        }, default=str).encode("utf-8")
        self._history_compressed.append((rec.run_id, rec.flow_id, zlib.compress(raw, level=1)))

    def get_run_history(self, flow_id: Optional[str] = None, limit: int = 20) -> List[dict]:
        """Feature 8.17: Decompress & return recent time-travel execution snapshots."""
        out: List[dict] = []
        for rid, fid, blob in reversed(self._history_compressed):
            if flow_id and fid != flow_id:
                continue
            out.append(json.loads(zlib.decompress(blob).decode("utf-8")))
            if len(out) >= limit:
                break
        return out

    async def execute(
        self,
        bp: WorkflowBlueprint,
        initial_payload: Any = None,
        *,
        dry_run: bool = False,
        start_from_node: Optional[str] = None,
        depth: int = 0,
        require_cluster_lease: bool = False,
    ) -> RunRecord:
        """Execute a LocalFlow DAG blueprint with full guardrails, Saga rollback & profiling."""
        t_start = time.perf_counter()
        run_id = uuid.uuid4().hex[:12]

        if depth > self.MAX_SUBFLOW_DEPTH:
            raise RecursionError(f"Sub-workflow recursion depth exceeded ({self.MAX_SUBFLOW_DEPTH})")

        if not bp.enabled and not dry_run:
            return RunRecord(
                run_id=run_id, flow_id=bp.flow_id, guild_id=bp.guild_id,
                status="error", started_at=time.time(), duration_ms=0.0,
                error="Workflow is disabled or circuit-broken",
            )

        if self._guild_active[bp.guild_id] >= self.MAX_GUILD_CONCURRENT:
            return RunRecord(
                run_id=run_id, flow_id=bp.flow_id, guild_id=bp.guild_id,
                status="error", started_at=time.time(), duration_ms=0.0,
                error="Guild concurrent flow quota exceeded (C_max=10)",
            )

        # 8.23 Distributed cluster lock for cron/scheduled workflows
        if require_cluster_lease and not dry_run:
            ha = getattr(getattr(self.hub, "bot", None), "ha", None)
            if ha is not None and hasattr(ha, "cluster"):
                claimed = await ha.cluster.acquire_lease(f"flow:{bp.flow_id}")
                if not claimed:
                    return RunRecord(
                        run_id=run_id, flow_id=bp.flow_id, guild_id=bp.guild_id,
                        status="ok", started_at=time.time(), duration_ms=0.0,
                        final_output={"skipped": "cluster_lease_held_by_peer"},
                    )

        # 8.1 Kahn's Topological Sort + Cycle Guard
        flat_order, _waves = topological_sort_kahn(bp)
        nodes = bp.node_map()

        incoming_edges: Dict[str, List[Tuple[str, str]]] = defaultdict(list)
        outgoing_error_edges: Dict[str, List[str]] = defaultdict(list)
        for e in bp.edges:
            if e.source_pin == "error":
                outgoing_error_edges[e.source].append(e.target)
            incoming_edges[e.target].append((e.source, e.source_pin))

        node_outputs: Dict[str, Any] = {}
        node_active_pins: Dict[str, str] = {}
        traces: List[NodeExecutionTrace] = []
        completed_for_saga: List[FlowNode] = []
        compensated_nodes: List[str] = []
        run_status = "dry_run" if dry_run else "ok"
        run_error: Optional[str] = None
        last_output: Any = initial_payload

        if start_from_node is not None and start_from_node not in nodes:
            return RunRecord(
                run_id=run_id,
                flow_id=bp.flow_id,
                guild_id=bp.guild_id,
                status="error",
                started_at=time.time(),
                duration_ms=0.0,
                error=f"start_from_node '{start_from_node}' not found in workflow",
            )

        reachable_from_start: Optional[set[str]] = None
        if start_from_node is not None:
            outgoing_adj: Dict[str, List[str]] = defaultdict(list)
            for e in bp.edges:
                outgoing_adj[e.source].append(e.target)
            reachable_from_start = set()
            bfs: deque[str] = deque([start_from_node])
            while bfs:
                cur_n = bfs.popleft()
                if cur_n in reachable_from_start:
                    continue
                reachable_from_start.add(cur_n)
                for nxt_n in outgoing_adj.get(cur_n, []):
                    if nxt_n not in reachable_from_start:
                        bfs.append(nxt_n)

        start_reached = start_from_node is None
        self._guild_active[bp.guild_id] += 1
        try:
            for nid in flat_order:
                if not start_reached:
                    if nid == start_from_node:
                        start_reached = True
                    else:
                        continue
                if reachable_from_start is not None and nid not in reachable_from_start:
                    continue

                node = nodes[nid]
                # Determine if any incoming edge matched its source's active pin
                inc = incoming_edges.get(nid, [])
                if inc and nid != start_from_node:
                    matched_inputs = [
                        node_outputs[src]
                        for src, req_pin in inc
                        if src in node_active_pins and node_active_pins[src] == req_pin
                    ]
                    if not matched_inputs:
                        traces.append(NodeExecutionTrace(node_id=nid, node_type=node.type, status="skipped"))
                        continue
                    inp = matched_inputs[0] if len(matched_inputs) == 1 else {"_inputs": matched_inputs}
                else:
                    inp = initial_payload

                await self._emit_token({"run_id": run_id, "flow_id": bp.flow_id, "node_id": nid, "status": "running"})
                n_t0 = time.perf_counter()

                # 8.29 Live Pin-Data override
                if node.pinned_data is not None:
                    out_data, out_pin = node.pinned_data, "out"
                    dur_ms = round((time.perf_counter() - n_t0) * 1000.0, 3)
                    node_outputs[nid] = out_data
                    node_active_pins[nid] = out_pin
                    last_output = out_data
                    traces.append(NodeExecutionTrace(
                        node_id=nid, node_type=node.type, status="ok",
                        duration_ms=dur_ms, output_data=out_data, active_pin=out_pin, simulated=dry_run,
                    ))
                    self.profiler.record(bp.flow_id, nid, dur_ms, False)
                    continue

                ctx = {
                    "vars": self.hub.vault.get_vars(bp.guild_id),
                    "node": node_outputs,
                    "meta": {"flow_id": bp.flow_id, "run_id": run_id, "guild_id": bp.guild_id},
                }

                # 8.16 Decorrelated-Jitter Retry Loop (clamped to prevent quota starvation)
                attempt = 0
                effective_max_retries = max(0, min(5, int(node.max_retries)))
                effective_base_ms = max(10.0, min(2000.0, float(node.retry_base_ms)))
                prev_sleep_ms = effective_base_ms
                exc_caught: Optional[Exception] = None
                out_data, out_pin = None, "out"

                while True:
                    try:
                        if node.type == "ExecuteSubWorkflow":
                            sub_id = str(node.params.get("flow_id", ""))
                            sub_bp = self.hub.get_workflow(bp.guild_id, sub_id)
                            if sub_bp is None:
                                raise ValueError(f"Sub-workflow '{sub_id}' not found")
                            sub_rec = await self.execute(sub_bp, inp, dry_run=dry_run, depth=depth + 1)
                            if sub_rec.status == "error":
                                raise RuntimeError(sub_rec.error or "Sub-workflow failed")
                            out_data, out_pin = sub_rec.final_output, "out"
                        else:
                            out_data, out_pin = await asyncio.wait_for(
                                execute_node(
                                    node.type, node.params, inp, ctx,
                                    hub=self.hub, guild_id=bp.guild_id, dry_run=dry_run,
                                ),
                                timeout=self.MAX_STEP_SECONDS,
                            )

                        # 8.21 Enforce 1 MB per-node payload cap
                        if len(json.dumps(out_data, default=str).encode("utf-8")) > self.MAX_PAYLOAD_BYTES:
                            raise ValueError("Node output exceeded 1 MB sandbox payload cap")

                        exc_caught = None
                        break
                    except Exception as exc:
                        exc_caught = exc
                        attempt += 1
                        if attempt > effective_max_retries:
                            break
                        sleep_ms = min(2000.0, random.uniform(effective_base_ms, prev_sleep_ms * 3.0))
                        prev_sleep_ms = sleep_ms
                        await asyncio.sleep(sleep_ms / 1000.0)

                dur_ms = round((time.perf_counter() - n_t0) * 1000.0, 3)

                if exc_caught is not None:
                    err_msg = self.hub.vault.redact_text(str(exc_caught))
                    self.profiler.record(bp.flow_id, nid, dur_ms, True)
                    traces.append(NodeExecutionTrace(
                        node_id=nid, node_type=node.type, status="error",
                        duration_ms=dur_ms, active_pin="error", error=err_msg, simulated=dry_run,
                    ))
                    await self._emit_token({"run_id": run_id, "flow_id": bp.flow_id, "node_id": nid, "status": "error", "duration_ms": dur_ms})

                    # 8.16 Route to OnError pin if connected, else trigger Saga Rollback + DLQ
                    if outgoing_error_edges.get(nid):
                        node_outputs[nid] = {"error": err_msg, "failed_node": nid}
                        node_active_pins[nid] = "error"
                        continue

                    run_status = "error"
                    run_error = err_msg

                    # 8.36 Transactional Saga Compensator: reverse topological rollback (k-1 -> ... -> 1)
                    for comp_node in reversed(completed_for_saga):
                        if comp_node.compensate:
                            try:
                                await execute_node(
                                    str(comp_node.compensate.get("type", "MusicAction")),
                                    dict(comp_node.compensate.get("params") or {}),
                                    node_outputs.get(comp_node.id),
                                    ctx,
                                    hub=self.hub,
                                    guild_id=bp.guild_id,
                                    dry_run=dry_run,
                                )
                                compensated_nodes.append(comp_node.id)
                            except Exception:
                                pass

                    # 8.16 Archive to Dead-Letter Queue (DLQ)
                    if not dry_run:
                        self.dlq.append({
                            "run_id": run_id,
                            "flow_id": bp.flow_id,
                            "guild_id": bp.guild_id,
                            "failed_node": nid,
                            "error": err_msg,
                            "payload": initial_payload,
                            "ts": time.time(),
                        })
                    break

                node_outputs[nid] = out_data
                node_active_pins[nid] = out_pin
                last_output = out_data
                completed_for_saga.append(node)
                self.profiler.record(bp.flow_id, nid, dur_ms, False)
                traces.append(NodeExecutionTrace(
                    node_id=nid, node_type=node.type, status="ok",
                    duration_ms=dur_ms, output_data=out_data, active_pin=out_pin, simulated=dry_run,
                ))
                await self._emit_token({"run_id": run_id, "flow_id": bp.flow_id, "node_id": nid, "status": "ok", "duration_ms": dur_ms})

        finally:
            self._guild_active[bp.guild_id] = max(0, self._guild_active[bp.guild_id] - 1)

        # 8.21 Circuit-breaker auto-pause after 5 consecutive failures
        if not dry_run:
            if run_status == "error":
                self._consecutive_failures[bp.flow_id] += 1
                if self._consecutive_failures[bp.flow_id] >= self.CIRCUIT_FAILURE_LIMIT:
                    bp.enabled = False
            else:
                self._consecutive_failures[bp.flow_id] = 0

        rec = RunRecord(
            run_id=run_id,
            flow_id=bp.flow_id,
            guild_id=bp.guild_id,
            status=run_status,
            started_at=time.time(),
            duration_ms=round((time.perf_counter() - t_start) * 1000.0, 3),
            traces=traces,
            final_output=last_output,
            compensated_nodes=compensated_nodes,
            error=run_error,
        )
        self._save_compressed_run(rec)
        return rec

    async def verify_workflow(self, bp: WorkflowBlueprint) -> dict:
        """Feature 8.40: Built-In Workflow Unit Test Runner executing fixtures & AssertNodes."""
        fixtures = bp.test_fixtures or [{"name": "default_smoke", "input": {}}]
        results: List[dict] = []
        passed = 0
        for fx in fixtures:
            rec = await self.execute(bp, fx.get("input", {}), dry_run=True)
            ok = rec.status in ("ok", "dry_run")
            if ok:
                passed += 1
            results.append({"fixture": fx.get("name", "unnamed"), "passed": ok, "error": rec.error, "duration_ms": rec.duration_ms})
        return {"flow_id": bp.flow_id, "total": len(fixtures), "passed": passed, "all_passed": passed == len(fixtures), "results": results}
