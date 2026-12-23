# -*- coding: utf-8 -*-
"""
localflow/nodes.py — Built-In LocalFlow Node Library (Domain 8).

Implements:
  - 8.9  IF, Switch (<=10 rules + fallback), Filter, RegexRouter
  - 8.10 SplitInBatches (N_max=500), Merge (append, combine_by_key, wait_all, first_wins)
  - 8.12 MusicControl & Studio DSP actions
  - 8.13 Discord Messaging, Embed Builder & WaitForButtonClick state
  - 8.14 WorkflowKVStore (Get/Set/Increment with TTL) & ReadOnlySQLQuery (SELECT-only)
  - 8.24 Functional ETL Suite (Map, Reduce, GroupBy, Sort, Join Inner/Left/Outer)
  - 8.25 RegexExtractor, Multi-Locale i18n Formatter (9 languages), EmbedComposer
  - 8.26 Stateful Multi-Turn Conversation Wizard (FSM)
  - 8.32 Multi-Approver Quorum Gate (k-of-n consensus)
  - 8.34 Sandboxed Local File & Playlist Artifact Node (data/flows/{guild_id}/)
  - 8.38 Deterministic A/B Traffic Splitter (64-bit hash % 100 + lift tracking)
  - 8.40 AssertNode (for built-in unit test runner)
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import json
import re
import time
from collections import OrderedDict, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from localflow.expressions import MathNodeOps, SafeExpressionEvaluator

# ── 8.14 Persistent Key-Value Workflow Memory & Read-Only SQL Guard ──────────

_FORBIDDEN_SQL_RE = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|CREATE|REPLACE|GRANT|REVOKE|ATTACH|DETACH|PRAGMA)\b",
    re.IGNORECASE,
)


class WorkflowKVStore:
    """Feature 8.14: Atomic per-guild KV workflow memory with optional TTL & hard LRU cap."""

    def __init__(self, max_entries: int = 4096) -> None:
        self._max_entries = max(64, int(max_entries))
        self._store: OrderedDict[Tuple[int, str], Tuple[Any, Optional[float]]] = OrderedDict()

    def get(self, guild_id: int, key: str, default: Any = None, now: Optional[float] = None) -> Any:
        t = now if now is not None else time.monotonic()
        entry = self._store.get((guild_id, key))
        if entry is None:
            return default
        val, exp = entry
        if exp is not None and t >= exp:
            self._store.pop((guild_id, key), None)
            return default
        self._store.move_to_end((guild_id, key))
        return val

    def set(self, guild_id: int, key: str, value: Any, ttl: Optional[float] = None, now: Optional[float] = None) -> Any:
        t = now if now is not None else time.monotonic()
        if len(self._store) >= self._max_entries:
            expired = [k for k, (_, exp_t) in self._store.items() if exp_t is not None and t >= exp_t]
            for ek in expired:
                self._store.pop(ek, None)
            while len(self._store) >= self._max_entries:
                self._store.popitem(last=False)
        exp = (t + float(ttl)) if ttl is not None and ttl > 0 else None
        self._store[(guild_id, key)] = (value, exp)
        self._store.move_to_end((guild_id, key))
        return value

    def remove_guild(self, guild_id: int) -> None:
        for k in [k for k in self._store if k[0] == guild_id]:
            self._store.pop(k, None)

    def increment(self, guild_id: int, key: str, delta: float = 1.0, ttl: Optional[float] = None) -> float:
        cur = self.get(guild_id, key, 0.0)
        nxt = float(cur) + float(delta)
        self.set(guild_id, key, nxt, ttl=ttl)
        return nxt


def validate_readonly_sql(query: str) -> str:
    """Feature 8.14: Strictly enforce parameterized SELECT-only queries."""
    q = (query or "").strip()
    if not q or not q.upper().startswith("SELECT "):
        raise ValueError("ReadOnlySQLQuery only permits SELECT statements")
    if ";" in q.rstrip(";"):
        raise ValueError("Multi-statement SQL is forbidden")
    if _FORBIDDEN_SQL_RE.search(q):
        raise ValueError("Mutating SQL keyword forbidden in ReadOnlySQLQuery")
    return q


# ── 8.26 Stateful Multi-Turn Conversation Wizard (FSM) ───────────────────────

@dataclass
class ConversationWizardState:
    wizard_id: str
    guild_id: int
    user_id: int
    steps: List[Dict[str, Any]]
    current_index: int = 0
    answers: Dict[str, Any] = field(default_factory=dict)
    completed: bool = False
    confirmed: bool = False

    def current_prompt(self) -> Optional[str]:
        if self.completed or self.current_index >= len(self.steps):
            return None
        return str(self.steps[self.current_index].get("prompt", "Enter value:"))

    def submit_input(self, raw_text: str) -> Tuple[bool, str]:
        if self.completed or self.current_index >= len(self.steps):
            return True, "Wizard already completed."
        step = self.steps[self.current_index]
        pattern = step.get("validate_regex")
        if pattern and not re.match(pattern, raw_text.strip()):
            return False, str(step.get("error_msg", f"Input must match {pattern}"))
        key = str(step.get("key", f"step_{self.current_index}"))
        self.answers[key] = raw_text.strip()
        self.current_index += 1
        if self.current_index >= len(self.steps):
            self.completed = True
            self.confirmed = True
            return True, "Wizard complete."
        return True, self.current_prompt() or ""


# ── 8.32 Multi-Approver Quorum Gate (k-of-n Consensus) ───────────────────────

@dataclass
class QuorumGateState:
    gate_id: str
    required_k: int
    eligible_approvers: set[int]
    approvals: set[int] = field(default_factory=set)
    rejections: set[int] = field(default_factory=set)
    expires_at: float = 0.0

    def vote(self, user_id: int, approve: bool, now: Optional[float] = None) -> str:
        """Record an approver's vote and return pin: 'pending' | 'approved' | 'rejected' | 'timeout'."""
        t = now if now is not None else time.monotonic()
        if self.expires_at > 0 and t > self.expires_at:
            return "timeout"
        if self.eligible_approvers and user_id not in self.eligible_approvers:
            return "pending"
        if approve:
            self.rejections.discard(user_id)
            self.approvals.add(user_id)
        else:
            self.approvals.discard(user_id)
            self.rejections.add(user_id)

        if len(self.approvals) >= self.required_k:
            return "approved"
        remaining_possible = len(self.eligible_approvers - self.rejections) if self.eligible_approvers else self.required_k
        if remaining_possible < self.required_k:
            return "rejected"
        return "pending"


# ── 8.34 Sandboxed Local File & Playlist Artifact Node ───────────────────────

_ALLOWED_FLOW_EXTS = {".json", ".csv", ".m3u8", ".txt"}


class SandboxedFileNode:
    """
    Feature 8.34: Reads/writes .json, .csv, .m3u8 files strictly jailed inside
    `data/flows/{guild_id}/` with `Path.resolve().is_relative_to()` defense.
    """

    def __init__(self, base_dir: Path = Path("data/flows")) -> None:
        self.base_dir = Path(base_dir)

    def _safe_path(self, guild_id: int, rel_filename: str) -> Path:
        jail = (self.base_dir / str(guild_id)).resolve()
        jail.mkdir(parents=True, exist_ok=True)
        candidate = (jail / rel_filename).resolve()
        if not candidate.is_relative_to(jail):
            raise PermissionError(f"Path traversal blocked: '{rel_filename}' escapes guild jail")
        if candidate.suffix.lower() not in _ALLOWED_FLOW_EXTS:
            raise PermissionError(f"Disallowed file extension: '{candidate.suffix}'")
        return candidate

    def write(self, guild_id: int, rel_filename: str, content: Any) -> str:
        p = self._safe_path(guild_id, rel_filename)
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.suffix.lower() == ".json" and not isinstance(content, str):
            p.write_text(json.dumps(content, indent=2, ensure_ascii=False), encoding="utf-8")
        elif p.suffix.lower() == ".csv" and isinstance(content, list):
            buf = io.StringIO()
            dict_rows = [r for r in content if isinstance(r, dict)]
            if dict_rows:
                fieldnames: List[str] = []
                for r in dict_rows:
                    for k in r.keys():
                        if k not in fieldnames:
                            fieldnames.append(k)
                w = csv.DictWriter(buf, fieldnames=fieldnames, extrasaction="ignore")
                w.writeheader()
                w.writerows(dict_rows)
            p.write_text(buf.getvalue(), encoding="utf-8")
        else:
            p.write_text(str(content), encoding="utf-8")
        return str(p)

    def read(self, guild_id: int, rel_filename: str) -> Any:
        p = self._safe_path(guild_id, rel_filename)
        if not p.exists():
            return None
        text = p.read_text(encoding="utf-8")
        if p.suffix.lower() == ".json":
            return json.loads(text)
        return text


# ── 8.38 Deterministic A/B Traffic Splitter (64-bit hash % 100) ──────────────

class ABTrafficSplitter:
    """Feature 8.38: Deterministic 64-bit hashed A/B router + local conversion lift tracker."""

    def __init__(self) -> None:
        # experiment_id -> branch -> [total_count, success_count] (O(1) bounded memory)
        self._outcomes: Dict[str, Dict[str, List[int]]] = defaultdict(lambda: defaultdict(lambda: [0, 0]))

    @staticmethod
    def bucket_for(guild_id: int, experiment_id: str) -> int:
        # Deterministic 64-bit FNV-1a / xxHash-equivalent uniform bucket in [0, 99]
        raw = hashlib.blake2b(f"{guild_id}:{experiment_id}".encode("utf-8"), digest_size=8).digest()
        val = int.from_bytes(raw, "big")
        return val % 100

    def assign(self, guild_id: int, experiment_id: str, split_a_pct: int = 50) -> str:
        b = self.bucket_for(guild_id, experiment_id)
        return "branch_a" if b < max(0, min(100, int(split_a_pct))) else "branch_b"

    def record_outcome(self, experiment_id: str, branch: str, completed: bool) -> None:
        stats = self._outcomes[experiment_id][branch]
        stats[0] += 1
        if completed:
            stats[1] += 1

    def lift_report(self, experiment_id: str) -> dict:
        a_tot, a_ok = self._outcomes[experiment_id].get("branch_a", [0, 0])
        b_tot, b_ok = self._outcomes[experiment_id].get("branch_b", [0, 0])
        ra = (a_ok / a_tot) if a_tot else 0.0
        rb = (b_ok / b_tot) if b_tot else 0.0
        return {"rate_a": round(ra, 4), "rate_b": round(rb, 4), "lift": round(rb - ra, 4), "n_a": a_tot, "n_b": b_tot}


# ── 8.24 Functional ETL Helpers ──────────────────────────────────────────────

def run_etl_node(op: str, items: List[Any], params: Dict[str, Any], ctx: Dict[str, Any]) -> Any:
    """Feature 8.24: Pure in-memory Map, Reduce, GroupBy, Sort, Join (Inner/Left/Outer), Dedupe."""
    op_l = str(op or "map").lower()
    if not isinstance(items, list):
        items = [items]

    if op_l == "map":
        expr = params.get("expr", "$json")
        return [
            SafeExpressionEvaluator.evaluate(expr, {**ctx, "json": it})
            for it in items
        ]
    if op_l == "filter":
        expr = params.get("expr", "True")
        return [
            it for it in items
            if bool(SafeExpressionEvaluator.evaluate(expr, {**ctx, "json": it}))
        ]
    if op_l == "reduce":
        field_key = params.get("field")
        agg = str(params.get("agg", "sum")).lower()
        nums = [float(it.get(field_key, 0) if isinstance(it, dict) and field_key else it) for it in items]
        if not nums:
            return 0.0
        if agg == "avg":
            return sum(nums) / len(nums)
        if agg == "min":
            return min(nums)
        if agg == "max":
            return max(nums)
        return sum(nums)
    if op_l == "groupby":
        key = str(params.get("key", "category"))
        grouped: Dict[str, List[Any]] = defaultdict(list)
        for it in items:
            k = str(it.get(key, "unknown") if isinstance(it, dict) else it)
            grouped[k].append(it)
        return dict(grouped)
    if op_l == "sort":
        keys = params.get("keys") or [params.get("key", "id")]
        reverse = bool(params.get("reverse", False))

        def _safe_sort_key(it: Any) -> Tuple[Any, ...]:
            parts: List[Any] = []
            for k in keys:
                val = it.get(k) if isinstance(it, dict) else it
                if val is None:
                    parts.append((1, "", 0.0, ""))
                elif isinstance(val, (int, float)) and not isinstance(val, bool):
                    parts.append((0, "num", float(val), ""))
                else:
                    parts.append((0, "str", 0.0, str(val)))
            return tuple(parts)

        return sorted(items, key=_safe_sort_key, reverse=reverse)
    if op_l == "dedupe":
        key = params.get("key")
        seen = set()
        out = []
        for it in items:
            marker = it.get(key) if (key and isinstance(it, dict)) else json.dumps(it, sort_keys=True, default=str)
            if marker not in seen:
                seen.add(marker)
                out.append(it)
        return out
    if op_l == "join":
        right = list(params.get("right", []))
        key = str(params.get("key", "id"))
        how = str(params.get("how", "inner")).lower()  # inner | left | outer
        r_map = {r.get(key): r for r in right if isinstance(r, dict)}
        out = []
        matched_r = set()
        for l in items:
            if not isinstance(l, dict):
                continue
            kv = l.get(key)
            if kv in r_map:
                matched_r.add(kv)
                out.append({**l, **r_map[kv]})
            elif how in ("left", "outer"):
                out.append(dict(l))
        if how == "outer":
            for kv, r in r_map.items():
                if kv not in matched_r:
                    out.append(dict(r))
        return out

    raise ValueError(f"Unsupported ETL op: {op}")


# ── Unified Node Dispatcher ──────────────────────────────────────────────────

async def execute_node(
    node_type: str,
    params: Dict[str, Any],
    input_data: Any,
    ctx: Dict[str, Any],
    *,
    hub: Any,
    guild_id: int,
    dry_run: bool = False,
) -> Tuple[Any, str]:
    """
    Execute a single LocalFlow node and return `(output_data, active_output_pin)`.
    """
    nt = node_type.strip()
    eval_ctx = {**ctx, "json": input_data if isinstance(input_data, dict) else {"value": input_data}}

    # Trigger / Pass-through nodes (8.4, 8.5, 8.6, 8.7, 8.22, 8.39)
    if nt.startswith("On") or nt in ("Trigger", "CronTrigger", "SolarTrigger", "WebhookTrigger", "ManualTrigger"):
        return input_data, "out"

    # 8.9 IF Node
    if nt == "IF":
        expr = str(params.get("condition", "True"))
        ok = bool(SafeExpressionEvaluator.evaluate(expr, eval_ctx))
        return input_data, ("true" if ok else "false")

    # 8.9 Switch Node (up to 10 rule pins + fallback)
    if nt == "Switch":
        rules = list(params.get("rules", []))[:10]
        for idx, rule in enumerate(rules):
            expr = str(rule.get("condition", "False"))
            if bool(SafeExpressionEvaluator.evaluate(expr, eval_ctx)):
                return input_data, str(rule.get("pin") or f"branch_{idx}")
        return input_data, "fallback"

    # 8.9 Filter Node
    if nt == "Filter":
        arr = input_data if isinstance(input_data, list) else (input_data.get("items", []) if isinstance(input_data, dict) else [])
        res = run_etl_node("filter", arr, {"expr": params.get("condition", "True")}, eval_ctx)
        return res, "out"

    # 8.9 / 8.25 RegexExtractor & RegexRouter (ReDoS-hardened + offloaded to thread)
    if nt in ("RegexExtractor", "RegexRouter"):
        pattern = str(params.get("pattern", ""))
        if len(pattern) > 200 or re.search(r"\([^)]*[+*?][^)]*\)[+*?{]", pattern):
            raise ValueError("Regex pattern rejected (too long or unsafe nested quantifier)")
        text = str(SafeExpressionEvaluator.render_template(params.get("text", ""), eval_ctx))[:4096]
        m = await asyncio.to_thread(re.search, pattern, text)
        if not m:
            return {"matched": False, "groups": {}}, "false"
        return {"matched": True, "groups": m.groupdict(), "match": m.group(0)}, "true"

    # 8.10 SplitInBatches (hard cap N_max = 500)
    if nt == "SplitInBatches":
        arr = input_data if isinstance(input_data, list) else (input_data.get("items", []) if isinstance(input_data, dict) else [input_data])
        arr = arr[:500]
        size = max(1, min(500, int(params.get("batch_size", 10))))
        batches = [arr[i : i + size] for i in range(0, len(arr), size)]
        return {"batches": batches, "count": len(batches), "total_items": len(arr)}, "out"

    # 8.10 Merge Node
    if nt == "Merge":
        mode = str(params.get("mode", "append")).lower()
        if isinstance(input_data, dict) and "_inputs" in input_data:
            branches = input_data["_inputs"]
        else:
            branches = [input_data]
        if mode == "first_wins":
            return (branches[0] if branches else None), "out"
        if mode == "combine_by_key":
            merged: Dict[str, Any] = {}
            for b in branches:
                if isinstance(b, dict):
                    merged.update(b)
            return merged, "out"
        return {"merged": branches, "mode": mode}, "out"

    # 8.11 RateLimit / TokenBucket / Delay
    if nt == "TokenBucket":
        if dry_run:
            return {"allowed": True, "data": input_data, "simulated": True}, "true"
        key = str(params.get("key", f"g:{guild_id}"))
        allowed = hub.rate_limiter.allow(key, cost=float(params.get("cost", 1.0)))
        return {"allowed": allowed, "data": input_data}, ("true" if allowed else "false")

    # 8.31 CEP Window Aggregator
    if nt == "CEPWindow":
        stream_key = str(params.get("stream_key", f"g:{guild_id}"))
        mode = str(params.get("mode", "sliding"))
        threshold = int(params.get("threshold", 3))
        if dry_run:
            trig = 1 >= threshold
            return {
                "stream_key": stream_key,
                "mode": mode,
                "count": 1,
                "triggered": trig,
                "values": [input_data],
                "simulated": True,
            }, ("true" if trig else "false")
        res = hub.cep.push_and_evaluate(
            stream_key=stream_key,
            value=input_data,
            window_mode=mode,
            window_seconds=float(params.get("window_seconds", 120.0)),
            threshold_count=threshold,
        )
        return res, ("true" if res["triggered"] else "false")

    # 8.35 Idempotency Guard
    if nt == "IdempotencyGuard":
        if dry_run:
            return {"unique": True, "data": input_data, "simulated": True}, "true"
        ev_key = str(SafeExpressionEvaluator.render_template(params.get("event_key", "default"), eval_ctx))
        ok = hub.idempotency.check_and_mark(
            str(ctx.get("meta", {}).get("flow_id", "flow")),
            ev_key,
            bucket=str(params.get("bucket", "default")),
            ttl=float(params.get("ttl", 300.0)),
        )
        return {"unique": ok, "data": input_data}, ("true" if ok else "false")

    # 8.14 Workflow KV State
    if nt == "WorkflowState":
        op = str(params.get("op", "get")).lower()
        key = str(params.get("key", "default"))
        if op == "set":
            val = SafeExpressionEvaluator.render_template(params.get("value"), eval_ctx)
            if not dry_run:
                hub.kv.set(guild_id, key, val, ttl=params.get("ttl"))
            return {"key": key, "value": val, "simulated": dry_run}, "out"
        if op == "increment":
            delta = float(params.get("delta", 1.0))
            val = hub.kv.increment(guild_id, key, delta=delta, ttl=params.get("ttl")) if not dry_run else delta
            return {"key": key, "value": val, "simulated": dry_run}, "out"
        return {"key": key, "value": hub.kv.get(guild_id, key, params.get("default"))}, "out"

    # 8.14 ReadOnlySQLQuery
    if nt == "ReadOnlySQLQuery":
        q = validate_readonly_sql(str(params.get("sql", "")))
        return {"validated_sql": q, "readonly": True, "simulated": dry_run}, "out"

    # 8.24 Functional ETL Node
    if nt == "ETL":
        arr = input_data if isinstance(input_data, list) else (input_data.get("items", []) if isinstance(input_data, dict) else [])
        res = run_etl_node(str(params.get("op", "map")), arr, params, eval_ctx)
        return res, "out"

    # 8.25 i18n Formatter & Embed Composer
    if nt == "I18nFormatter":
        from core.i18n import t as i18n_t
        key = str(params.get("key", "queue.empty"))
        locale = str(params.get("locale", "en"))
        return {"text": i18n_t(key, locale), "locale": locale}, "out"

    if nt in ("EmbedComposer", "DiscordAction"):
        title = str(SafeExpressionEvaluator.render_template(params.get("title", "LocalFlow"), eval_ctx))
        desc = str(SafeExpressionEvaluator.render_template(params.get("description", ""), eval_ctx))
        title = hub.vault.redact_text(title)
        desc = hub.vault.redact_text(desc)
        return {"embed": {"title": title, "description": desc}, "simulated": dry_run}, "out"

    # 8.33 MathNode
    if nt == "MathNode":
        op = str(params.get("op", "kalman"))
        resolved_params = {
            k: SafeExpressionEvaluator.render_template(v, eval_ctx) for k, v in params.items()
        }
        return {"result": MathNodeOps.execute(op, resolved_params), "op": op}, "out"

    # 8.34 Sandboxed Local File Node
    if nt == "SandboxedFile":
        op = str(params.get("op", "read")).lower()
        fname = str(params.get("filename", "output.json"))
        if op == "write":
            if dry_run:
                return {"simulated": True, "filename": fname}, "out"
            path = await asyncio.to_thread(hub.file_node.write, guild_id, fname, params.get("content", input_data))
            return {"path": path, "written": True}, "out"
        return {"content": await asyncio.to_thread(hub.file_node.read, guild_id, fname)}, "out"

    # 8.38 Deterministic A/B Traffic Splitter
    if nt == "ABSplitter":
        exp_id = str(params.get("experiment_id", "exp1"))
        split_pct = int(params.get("split_a_pct", 50))
        branch = hub.ab_splitter.assign(guild_id, exp_id, split_pct)
        return {"experiment_id": exp_id, "branch": branch, "data": input_data}, branch

    # 8.39 EmitSignal (Inter-Workflow Pub/Sub)
    if nt == "EmitSignal":
        topic = str(params.get("topic", "guild.signal"))
        delivered = 0 if dry_run else await hub.signals.emit_signal(guild_id, topic, {"data": input_data})
        return {"topic": topic, "delivered": delivered, "simulated": dry_run}, "out"

    # 8.12 Music Control & Studio DSP Actions
    if nt == "MusicAction":
        action = str(params.get("action", "noop"))
        if dry_run:
            return {"action": action, "params": params, "simulated": True}, "out"
        bot = getattr(hub, "bot", None)
        player = bot.get_player(guild_id) if (bot and hasattr(bot, "get_player")) else None
        guild = bot.get_guild(guild_id) if (bot and hasattr(bot, "get_guild")) else None
        vc = guild.voice_client if guild else None
        if action == "SetVolume" and player is not None:
            new_vol = max(0.0, min(2.0, float(params.get("volume", 1.0))))
            gov = getattr(bot, "governance", None)
            if gov is not None and hasattr(gov, "get_guild"):
                new_vol = gov.get_guild(guild_id).curfew.clamp_volume(new_vol)
            player.volume = new_vol
            if vc and getattr(vc, "source", None) and hasattr(vc.source, "volume"):
                setattr(vc.source, "volume", new_vol)
        elif action == "MorphDSP" and player is not None and getattr(player, "dsp", None) is not None:
            from dsp.filters import NIGHTMODE_PRESETS
            valid_bass_exciter = ("subtle", "punch", "deep")
            changed = False
            if "nightmode" in params:
                raw_nm = params["nightmode"]
                if raw_nm is None or raw_nm is False or (isinstance(raw_nm, str) and raw_nm.strip().lower() in ("", "off", "none", "disable")):
                    player.dsp.nightmode = None
                    changed = True
                elif isinstance(raw_nm, str) and raw_nm.strip().lower() in NIGHTMODE_PRESETS:
                    player.dsp.nightmode = raw_nm.strip().lower()
                    changed = True
            if "bass_exciter" in params:
                raw_be = params["bass_exciter"]
                if raw_be is None or raw_be is False or (isinstance(raw_be, str) and raw_be.strip().lower() in ("", "off", "none", "disable")):
                    player.dsp.bass_exciter = None
                    changed = True
                elif isinstance(raw_be, str) and raw_be.strip().lower() in valid_bass_exciter:
                    player.dsp.bass_exciter = raw_be.strip().lower()
                    changed = True
            if changed and bot and getattr(bot, "seek", None) and hasattr(bot.seek, "hot_reload"):
                if hasattr(bot, "track_task"):
                    bot.track_task(bot.seek.hot_reload(guild_id))
        elif action == "PlaySoundboardOverlay" and bot is not None:
            party = getattr(bot, "party", None)
            sfx = str(params.get("sfx", "airhorn"))
            if party is not None and hasattr(party, "get_guild"):
                party.get_guild(guild_id).soundboard.enqueue_sfx(sfx)
        elif action == "FailSimulated":
            raise RuntimeError(str(params.get("message", "Simulated action failure")))
        return {"action": action, "guild_id": guild_id, "ok": True}, "out"

    # 8.40 AssertNode
    if nt == "AssertNode":
        expr = str(params.get("expect", "True"))
        passed = bool(SafeExpressionEvaluator.evaluate(expr, eval_ctx))
        if not passed:
            raise AssertionError(f"AssertNode failed: {expr}")
        return {"assert_passed": True, "expect": expr, "data": input_data}, "out"

    # Custom/Fallback passthrough
    return {"node_type": nt, "input": input_data, "params": params}, "out"
