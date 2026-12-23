# -*- coding: utf-8 -*-
"""
core/fast_json.py — High-speed JSON helpers backed by `orjson` with stdlib fallback.

Provides drop-in `dumps_str`, `dumps_bytes`, and `loads` functions used across
REST responses, WebSocket broadcasts, Track serialization, DB persistence,
LocalFlow traces, and Storage backups.
"""

from __future__ import annotations

import json
from typing import Any, Callable, Optional

try:
    import orjson as _orjson  # type: ignore[import-not-found]
    HAS_ORJSON: bool = True
except ImportError:
    _orjson = None  # type: ignore[assignment]
    HAS_ORJSON = False


def dumps_bytes(
    obj: Any,
    *,
    default: Optional[Callable[[Any], Any]] = None,
    sort_keys: bool = False,
) -> bytes:
    """Serialize `obj` to compact UTF-8 JSON bytes."""
    if _orjson is not None:
        opts = _orjson.OPT_NON_STR_KEYS
        if sort_keys:
            opts |= _orjson.OPT_SORT_KEYS
        try:
            return _orjson.dumps(obj, default=default, option=opts)
        except (TypeError, ValueError):
            pass
    return json.dumps(
        obj,
        default=default,
        sort_keys=sort_keys,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")


def dumps_str(
    obj: Any,
    *,
    default: Optional[Callable[[Any], Any]] = None,
    sort_keys: bool = False,
) -> str:
    """Serialize `obj` to a compact JSON string."""
    if _orjson is not None:
        opts = _orjson.OPT_NON_STR_KEYS
        if sort_keys:
            opts |= _orjson.OPT_SORT_KEYS
        try:
            return _orjson.dumps(obj, default=default, option=opts).decode("utf-8")
        except (TypeError, ValueError):
            pass
    return json.dumps(
        obj,
        default=default,
        sort_keys=sort_keys,
        ensure_ascii=False,
        separators=(",", ":"),
    )


def loads(data: bytes | bytearray | memoryview | str) -> Any:
    """Deserialize JSON bytes or string."""
    if _orjson is not None:
        return _orjson.loads(data)
    if isinstance(data, (bytes, bytearray, memoryview)):
        return json.loads(bytes(data).decode("utf-8"))
    return json.loads(data)


__all__ = ["HAS_ORJSON", "dumps_bytes", "dumps_str", "loads"]
