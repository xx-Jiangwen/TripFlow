"""Per-category memory context digest (compression slice 3)."""

from __future__ import annotations

from typing import Any

from src.memory.rules import canonical_key, human_value


def _updated_key(item: Any) -> str:
    value = getattr(item, "updated_at", None)
    return value.isoformat() if hasattr(value, "isoformat") else str(value or "")


def render_memory_context(items: list[Any]) -> tuple[str, int]:
    """Render the memory body text and its token estimate.

    A category with more than five active items becomes one canonical-key
    digest line; unknown keys keep their own human-readable line.
    """
    from src.agent.transcript import estimate_tokens

    groups: dict[str, list[Any]] = {}
    order: list[str] = []
    for item in items:
        category = str(getattr(item, "category", "") or "")
        if category not in groups:
            groups[category] = []
            order.append(category)
        groups[category].append(item)

    lines: list[str] = []
    for category in order:
        rows = sorted(
            groups[category],
            key=lambda item: (_updated_key(item), str(getattr(item, "id", ""))),
            reverse=True,
        )
        known: list[tuple[Any, str]] = []
        unknown: list[Any] = []
        for item in rows:
            key = canonical_key(category, getattr(item, "value", None))
            if key is None:
                unknown.append(item)
            else:
                known.append((item, key))
        if len(rows) > 5 and known:
            lines.append(
                f"- [{category}] " + "；".join(key for _, key in known)
            )
        else:
            for item, _ in known:
                lines.append(
                    f"- [{category}] {human_value(category, getattr(item, 'value', None))}"
                )
        for item in unknown:
            lines.append(
                f"- [{category}] {human_value(category, getattr(item, 'value', None))}"
            )
    text = "\n".join(lines)
    return text, estimate_tokens(text)
