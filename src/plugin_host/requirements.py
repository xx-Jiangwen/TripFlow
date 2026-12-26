"""Built-in plugins that form part of TripFlow's core storage surface."""

from __future__ import annotations

# Keep this policy in the host so deployment defaults and stale per-user rows
# from older releases cannot disable core storage.
REQUIRED_PLUGIN_IDS = frozenset({"trip-workspace"})


def is_required_plugin(plugin_id: str) -> bool:
    return plugin_id in REQUIRED_PLUGIN_IDS
