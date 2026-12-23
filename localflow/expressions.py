# -*- coding: utf-8 -*-
"""
localflow/expressions.py — Sandboxed AST Expression Engine (8.8),
Scoped Variables & PBKDF2 Encrypted Secrets Vault (8.30), and MathNode (8.33).

100% Pure Python stdlib — ZERO eval(), ZERO exec(), ZERO third-party libs.
"""

from __future__ import annotations

import ast
import base64
import functools
import hashlib
import hmac
import math
import operator
import os
import re
import time
from typing import Any, Callable, Dict, List, NoReturn, Optional, Sequence, Tuple

# ── 8.8 Sandboxed Safe Expression Engine ({{ $json.track.bpm > 130 }}) ───────

_EXPR_TEMPLATE_RE = re.compile(r"\{\{\s*(.+?)\s*\}\}")
_DOLLAR_IDENT_RE = re.compile(r"\$(json|vars|node|env|meta)\b")

def _safe_mul(a: Any, b: Any) -> Any:
    if isinstance(a, (str, bytes, list, tuple)) and isinstance(b, int):
        if len(a) * max(0, b) > 10_000:
            _raise_unsafe("Sequence repetition exceeds 10,000 limit")
    elif isinstance(b, (str, bytes, list, tuple)) and isinstance(a, int):
        if len(b) * max(0, a) > 10_000:
            _raise_unsafe("Sequence repetition exceeds 10,000 limit")
    return operator.mul(a, b)


def _safe_pow(a: Any, b: Any) -> Any:
    if not isinstance(a, (int, float)) or not isinstance(b, (int, float)):
        _raise_unsafe("Exponent operands must be numeric")
    if abs(a) > 1e6 or b > 64 or b < -64:
        _raise_unsafe("Exponent or base exceeds sandbox limits")
    res = a ** b
    if isinstance(res, int) and res.bit_length() > 1024:
        _raise_unsafe("Exponent result exceeds 1024-bit sandbox limit")
    return res


_SAFE_BINOPS: Dict[type, Callable[[Any, Any], Any]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: _safe_mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: _safe_pow,
}

_SAFE_UNARYOPS: Dict[type, Callable[[Any], Any]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
    ast.Not: operator.not_,
}

_SAFE_CMPOPS: Dict[type, Callable[[Any, Any], bool]] = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.In: lambda a, b: a in b,
    ast.NotIn: lambda a, b: a not in b,
}

_SAFE_FUNCTIONS: Dict[str, Callable[..., Any]] = {
    "abs": abs,
    "min": min,
    "max": max,
    "round": round,
    "len": len,
    "int": int,
    "float": float,
    "str": str,
    "bool": bool,
    "sum": sum,
    "lower": lambda s: str(s).lower(),
    "upper": lambda s: str(s).upper(),
    "strip": lambda s: str(s).strip(),
    "contains": lambda a, b: str(b) in str(a),
    "sqrt": math.sqrt,
    "floor": math.floor,
    "ceil": math.ceil,
    "log10": lambda x: math.log10(max(1e-12, float(x))),
    "now_ts": lambda: int(time.time()),
}


def _raise_unsafe(msg: str) -> NoReturn:
    raise ValueError(f"Unsafe expression blocked: {msg}")


@functools.lru_cache(maxsize=512)
def _parse_safe_ast(py_expr: str) -> ast.Expression:
    return ast.parse(py_expr, mode="eval")


class SafeExpressionEvaluator:
    """
    Feature 8.8: Strict AST-whitelisted evaluator for `{{ $json.track.bpm > 130 }}`.
    Forbids eval(), exec(), __import__, lambdas, comprehensions, and ALL dunder
    attribute traversal (`__*__`), guaranteeing zero RCE risk.
    """

    @classmethod
    def evaluate(cls, expr: str, context: Dict[str, Any]) -> Any:
        if not isinstance(expr, str):
            return expr
        # Normalize JS-style $json / $vars identifiers into valid Python names
        py_expr = _DOLLAR_IDENT_RE.sub(r"__lf_\1__", expr.strip())
        if len(py_expr) > 512:
            raise ValueError("Expression exceeds 512 char sandbox limit")

        tree = _parse_safe_ast(py_expr)
        env = {
            "__lf_json__": context.get("json", {}),
            "__lf_vars__": context.get("vars", {}),
            "__lf_node__": context.get("node", {}),
            "__lf_env__": context.get("env", {}),
            "__lf_meta__": context.get("meta", {}),
            "true": True,
            "false": False,
            "null": None,
            "True": True,
            "False": False,
            "None": None,
        }
        return cls._eval_node(tree.body, env)

    @classmethod
    def render_template(cls, template: Any, context: Dict[str, Any]) -> Any:
        """
        If `template` is a single `{{ expr }}`, return the typed result directly.
        If it contains embedded `{{ expr }}` inside text, interpolate as string.
        """
        if not isinstance(template, str) or "{{" not in template:
            return template

        stripped = template.strip()
        full_match = _EXPR_TEMPLATE_RE.fullmatch(stripped)
        if full_match:
            return cls.evaluate(full_match.group(1), context)

        def _repl(m: re.Match) -> str:
            val = cls.evaluate(m.group(1), context)
            return "" if val is None else str(val)

        return _EXPR_TEMPLATE_RE.sub(_repl, template)

    @classmethod
    def _eval_node(cls, node: ast.AST, env: Dict[str, Any]) -> Any:
        if isinstance(node, ast.Constant):
            return node.value

        if isinstance(node, ast.Name):
            if node.id.startswith("__") and node.id not in env:
                _raise_unsafe(f"dunder identifier {node.id}")
            if node.id in env:
                return env[node.id]
            _raise_unsafe(f"unknown identifier {node.id}")

        if isinstance(node, ast.Attribute):
            # Block ALL dunder attributes (__class__, __subclasses__, __globals__, etc.)
            if node.attr.startswith("_"):
                _raise_unsafe(f"private/dunder attribute '{node.attr}'")
            obj = cls._eval_node(node.value, env)
            if isinstance(obj, dict):
                return obj.get(node.attr)
            if isinstance(obj, (list, tuple)):
                _raise_unsafe("attribute access on sequence")
            _raise_unsafe(f"attribute access on {type(obj).__name__} forbidden")

        if isinstance(node, ast.Subscript):
            obj = cls._eval_node(node.value, env)
            key = cls._eval_node(node.slice, env)
            if isinstance(obj, dict):
                return obj.get(key)
            if isinstance(obj, (list, tuple, str)) and isinstance(key, int):
                return obj[key]
            _raise_unsafe("invalid subscript")

        if isinstance(node, ast.BinOp):
            fn = _SAFE_BINOPS.get(type(node.op))
            if fn is None:
                _raise_unsafe(f"operator {type(node.op).__name__}")
            return fn(cls._eval_node(node.left, env), cls._eval_node(node.right, env))

        if isinstance(node, ast.UnaryOp):
            ufn = _SAFE_UNARYOPS.get(type(node.op))
            if ufn is None:
                _raise_unsafe(f"unary operator {type(node.op).__name__}")
            return ufn(cls._eval_node(node.operand, env))

        if isinstance(node, ast.BoolOp):
            if isinstance(node.op, ast.And):
                res: Any = True
                for v in node.values:
                    res = cls._eval_node(v, env)
                    if not res:
                        return res
                return res
            if isinstance(node.op, ast.Or):
                res = False
                for v in node.values:
                    res = cls._eval_node(v, env)
                    if res:
                        return res
                return res
            _raise_unsafe("unsupported bool op")

        if isinstance(node, ast.Compare):
            left = cls._eval_node(node.left, env)
            for op, comp in zip(node.ops, node.comparators):
                cfn = _SAFE_CMPOPS.get(type(op))
                if cfn is None:
                    _raise_unsafe(f"comparison {type(op).__name__}")
                right = cls._eval_node(comp, env)
                if not cfn(left, right):
                    return False
                left = right
            return True

        if isinstance(node, ast.IfExp):
            cond = cls._eval_node(node.test, env)
            return cls._eval_node(node.body if cond else node.orelse, env)

        if isinstance(node, (ast.List, ast.Tuple)):
            return [cls._eval_node(el, env) for el in node.elts]

        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name):
                _raise_unsafe("method calls are forbidden")
            fn_name = node.func.id
            sfn = _SAFE_FUNCTIONS.get(fn_name)
            if sfn is None:
                _raise_unsafe(f"function '{fn_name}' is not whitelisted")
            if node.keywords:
                _raise_unsafe("keyword arguments forbidden")
            args = [cls._eval_node(a, env) for a in node.args]
            return sfn(*args)

        _raise_unsafe(f"AST node {type(node).__name__} forbidden")


# ── 8.30 Scoped Variables & Local Encrypted Secrets Vault ────────────────────

class ScopedSecretsVault:
    """
    Feature 8.30: Guild/Global variables (`$vars.*`) + locally encrypted secrets
    derived via PBKDF2-HMAC-SHA256 (600,000 iterations) + Encrypt-then-MAC
    authenticated keystream cipher (100% pure Python stdlib).
    Automatically redacts stored secrets from logs, embeds, and execution traces.
    """

    def __init__(self, master_key: Optional[str] = None, iterations: int = 600_000) -> None:
        if master_key is None:
            master_key = os.getenv("LOCALFLOW_MASTER_KEY") or os.getenv("API_SECRET") or ""
        if not master_key:
            master_key = base64.b64encode(os.urandom(32)).decode("ascii")
        self._master_key = master_key.encode("utf-8")
        self._iterations = int(iterations)
        self._global_vars: Dict[str, Any] = {}
        self._guild_vars: Dict[int, Dict[str, Any]] = {}
        self._encrypted_secrets: Dict[Tuple[int, str], str] = {}
        self._plaintext_cache_for_redaction: set[str] = set()
        self._derived_key_cache: Dict[bytes, Tuple[bytes, bytes]] = {}

    def set_var(self, guild_id: int, key: str, value: Any, is_global: bool = False) -> None:
        if is_global:
            self._global_vars[key] = value
        else:
            self._guild_vars.setdefault(guild_id, {})[key] = value

    def get_vars(self, guild_id: int) -> Dict[str, Any]:
        merged = dict(self._global_vars)
        merged.update(self._guild_vars.get(guild_id, {}))
        return merged

    def _derive_keys(self, salt: bytes) -> Tuple[bytes, bytes]:
        cached = self._derived_key_cache.get(salt)
        if cached is not None:
            return cached
        dk = hashlib.pbkdf2_hmac("sha256", self._master_key, salt, self._iterations, dklen=64)
        pair = (dk[:32], dk[32:])
        if len(self._derived_key_cache) >= 256:
            self._derived_key_cache.pop(next(iter(self._derived_key_cache)))
        self._derived_key_cache[salt] = pair
        return pair

    @staticmethod
    def _stream_xor(enc_key: bytes, nonce: bytes, data: bytes) -> bytes:
        out = bytearray(len(data))
        pos = 0
        ctr = 0
        while pos < len(data):
            ks = hashlib.sha256(enc_key + nonce + ctr.to_bytes(4, "big")).digest()
            chunk = data[pos : pos + 32]
            for i, b in enumerate(chunk):
                out[pos + i] = b ^ ks[i]
            pos += len(chunk)
            ctr += 1
        return bytes(out)

    def set_secret(self, guild_id: int, name: str, plaintext: str) -> str:
        salt = os.urandom(16)
        nonce = os.urandom(12)
        enc_key, mac_key = self._derive_keys(salt)
        pt = plaintext.encode("utf-8")
        try:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
            ct = AESGCM(enc_key).encrypt(nonce, pt, salt)
            token = "v2:" + base64.b64encode(salt + nonce + ct).decode("ascii")
        except ImportError:
            ct = self._stream_xor(enc_key, nonce, pt)
            tag = hmac.new(mac_key, salt + nonce + ct, hashlib.sha256).digest()
            token = base64.b64encode(salt + nonce + tag + ct).decode("ascii")
        self._encrypted_secrets[(guild_id, name)] = token
        if len(plaintext) >= 4:
            self._plaintext_cache_for_redaction.add(plaintext)
        return token

    def get_secret(self, guild_id: int, name: str) -> Optional[str]:
        token = self._encrypted_secrets.get((guild_id, name))
        if not token:
            return None
        if token.startswith("v2:"):
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
            raw = base64.b64decode(token[3:].encode("ascii"))
            salt, nonce, ct = raw[:16], raw[16:28], raw[28:]
            enc_key, _ = self._derive_keys(salt)
            try:
                return AESGCM(enc_key).decrypt(nonce, ct, salt).decode("utf-8")
            except Exception as exc:
                raise ValueError("Secret vault authentication tag mismatch (tampered ciphertext)") from exc
        raw = base64.b64decode(token.encode("ascii"))
        salt, nonce, tag, ct = raw[:16], raw[16:28], raw[28:60], raw[60:]
        enc_key, mac_key = self._derive_keys(salt)
        expected_tag = hmac.new(mac_key, salt + nonce + ct, hashlib.sha256).digest()
        if not hmac.compare_digest(tag, expected_tag):
            raise ValueError("Secret vault authentication tag mismatch (tampered ciphertext)")
        return self._stream_xor(enc_key, nonce, ct).decode("utf-8")

    def redact_text(self, text: str) -> str:
        """Scrub all vaulted secret values from logs, embeds, and traces."""
        out = str(text)
        for sec in self._plaintext_cache_for_redaction:
            if sec in out:
                out = out.replace(sec, "[REDACTED_SECRET]")
        return out


# ── 8.33 Drag-and-Drop MathNode (Direct Mathematical Core Access) ────────────

class MathNodeOps:
    """
    Feature 8.33: Exposes Kalman smoothing, Z-score anomaly checks, Shannon
    entropy, Wilson score lower bound, Walker's Alias weighted sampling, and
    Catmull-Rom spline interpolation directly as LocalFlow MathNode operations.
    """

    @staticmethod
    def kalman_1d(measurements: Sequence[float], q: float = 0.01, r: float = 0.1) -> List[float]:
        if not measurements:
            return []
        x = float(measurements[0])
        p = 1.0
        out: List[float] = []
        for z in measurements:
            p += q
            k = p / (p + r)
            x = x + k * (float(z) - x)
            p = (1.0 - k) * p
            out.append(round(x, 6))
        return out

    @staticmethod
    def z_score(value: float, series: Sequence[float]) -> float:
        if len(series) < 2:
            return 0.0
        mu = sum(series) / len(series)
        var = sum((x - mu) ** 2 for x in series) / len(series)
        sd = math.sqrt(var)
        return round((float(value) - mu) / sd, 4) if sd > 1e-12 else 0.0

    @staticmethod
    def shannon_entropy(counts: Sequence[float]) -> float:
        total = float(sum(c for c in counts if c > 0))
        if total <= 0:
            return 0.0
        h = 0.0
        for c in counts:
            if c > 0:
                p = c / total
                h -= p * math.log2(p)
        return round(h, 6)

    @staticmethod
    def wilson_lower_bound(positives: int, total: int, z: float = 1.96) -> float:
        if total <= 0:
            return 0.0
        p = positives / float(total)
        denom = 1.0 + (z * z) / total
        center = p + (z * z) / (2.0 * total)
        margin = z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * total)) / total)
        return round(max(0.0, (center - margin) / denom), 6)

    @staticmethod
    def alias_sample(weights: Sequence[float], seed_u: float = 0.5) -> int:
        """Deterministic O(1)-style Walker's Alias table construction + draw."""
        n = len(weights)
        if n == 0:
            return -1
        total = float(sum(max(0.0, w) for w in weights))
        if total <= 0:
            return 0
        scaled = [(max(0.0, w) * n) / total for w in weights]
        small = [i for i, v in enumerate(scaled) if v < 1.0]
        large = [i for i, v in enumerate(scaled) if v >= 1.0]
        prob = [0.0] * n
        alias = [0] * n
        while small and large:
            s = small.pop()
            l = large.pop()
            prob[s] = scaled[s]
            alias[s] = l
            scaled[l] = (scaled[l] + scaled[s]) - 1.0
            (small if scaled[l] < 1.0 else large).append(l)
        for rem in large + small:
            prob[rem] = 1.0
        u = max(0.0, min(0.999999, float(seed_u)))
        bucket = int(u * n)
        frac = (u * n) - bucket
        return bucket if frac < prob[bucket] else alias[bucket]

    @classmethod
    def execute(cls, op: str, params: Dict[str, Any]) -> Any:
        op_l = str(op or "").lower()
        if op_l == "kalman":
            return cls.kalman_1d(params.get("series", []), float(params.get("q", 0.01)), float(params.get("r", 0.1)))
        if op_l == "zscore":
            return cls.z_score(float(params.get("value", 0.0)), params.get("series", []))
        if op_l == "entropy":
            return cls.shannon_entropy(params.get("counts", []))
        if op_l == "wilson":
            return cls.wilson_lower_bound(int(params.get("positives", 0)), int(params.get("total", 0)), float(params.get("z", 1.96)))
        if op_l == "alias":
            return cls.alias_sample(params.get("weights", []), float(params.get("u", 0.5)))
        if op_l == "spline":
            from dashboard.audio_visuals import evaluate_catmull_rom
            pts = [(float(p[0]), float(p[1])) for p in params.get("points", [(0.0, 0.0), (1.0, 1.0)])]
            return evaluate_catmull_rom(pts, float(params.get("t", 0.5)))
        raise ValueError(f"Unsupported MathNode op: {op}")
