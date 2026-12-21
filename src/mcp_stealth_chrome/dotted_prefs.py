"""Dotted paths in a browser's preference JSON, shared by chrome_prompts and brave_lean."""
from __future__ import annotations

from typing import Any

# Both sentinels are dicts because a marker file stores ABSENT as JSON and compares it by value.
ABSENT = {"__absent__": True}
BLOCKED = {"__blocked__": True}  # never stored: a parent that is not settings


def get_path(data: dict, dotted: str) -> Any:
    """The value at a dotted path, ABSENT when it is not there, or BLOCKED when a parent on
    the way holds something other than settings (a string, a number, a list)."""
    node: Any = data
    for part in dotted.split("."):
        if not isinstance(node, dict):
            return BLOCKED
        if part not in node:
            return ABSENT
        node = node[part]
    return node


def set_path(data: dict, dotted: str, value: Any) -> None:
    """Set (or with ABSENT remove) a dotted path. Callers check get_path first: a parent that
    is not a dict is never replaced, and removing builds no parents."""
    parts = dotted.split(".")
    node = data
    for part in parts[:-1]:
        child = node.get(part)
        if child is None and value != ABSENT:
            child = node[part] = {}
        if not isinstance(child, dict):
            return
        node = child
    if value == ABSENT:
        node.pop(parts[-1], None)
    else:
        node[parts[-1]] = value


def mac_keys(node: dict, found: set, prefix: str = "") -> None:
    """Add every preference key listed under protection.macs (nested by path) to found."""
    for key, value in node.items():
        if key.endswith("_encrypted_hash"):
            continue
        if isinstance(value, dict):
            mac_keys(value, found, f"{prefix}{key}.")
        else:
            found.add(f"{prefix}{key}")
