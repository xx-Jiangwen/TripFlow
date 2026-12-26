from __future__ import annotations

import pytest

from src.trips.ordering import (
    FIXED_FLIGHT_MARKER,
    is_fixed_flight,
    preserve_fixed_flight_marker,
)


@pytest.mark.parametrize("notes", [
    "confirmed:flight",
    "用户备注 · confirmed:flight",
    "CONFIRMED:FLIGHT",
    "source=confirmed:flight，靠窗",
])
def test_fixed_flight_marker_accepts_exact_bounded_token(notes):
    assert is_fixed_flight({"notes": notes})


@pytest.mark.parametrize("notes", [
    None,
    "",
    "notconfirmed:flight",
    "xconfirmed:flight",
    "confirmed:flights",
    "confirmed:flight_extra",
    "confirmed:flight:extra",
    "foo-confirmed:flight",
])
def test_fixed_flight_marker_rejects_substrings_and_extended_tokens(notes):
    assert not is_fixed_flight({"notes": notes})


def test_editing_fixed_notes_preserves_user_text_and_marker():
    fixed = {"notes": "confirmed:flight"}
    assert preserve_fixed_flight_marker(fixed, "靠窗 · 已值机") == (
        f"靠窗 · 已值机 · {FIXED_FLIGHT_MARKER}"
    )
    assert preserve_fixed_flight_marker(fixed, "") == FIXED_FLIGHT_MARKER
    assert preserve_fixed_flight_marker(fixed, None) == FIXED_FLIGHT_MARKER
    assert preserve_fixed_flight_marker(
        fixed, "靠窗 confirmed:flight",
    ) == "靠窗 confirmed:flight"

    # Tokens that merely contain the old text do not confer protection or
    # trigger preservation; an ordinary row remains unchanged.
    lookalike = {"notes": "notconfirmed:flight"}
    assert preserve_fixed_flight_marker(lookalike, "普通备注") == "普通备注"
