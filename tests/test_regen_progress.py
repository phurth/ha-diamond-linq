"""Regeneration step and time left (uu sub-record 1)."""
from __future__ import annotations

import pytest

from custom_components.ha_diamond_linq.parser import FrameParser


def _uu1(step_time=0, seconds=0, position=0, active=0, flags=0, soak=0) -> bytes:
    # Brine tank fields as seen on a live unit: 5 regens left, 18" tank, 36" fill, 11 min refill.
    raw = bytearray.fromhex("75750100000000000000000000050412240b003a")
    raw[5], raw[6], raw[7], raw[8], raw[10], raw[11] = step_time, seconds, position, active, flags, soak
    return bytes(raw)


def _parse(frame: bytes):
    parser = FrameParser()
    assert parser.parse_frame(frame)
    return parser.data


def test_live_backwash_frame() -> None:
    data = _parse(bytes.fromhex("75750100000600010100100000050412240b003a"))
    assert data.regenerating is True
    assert data.regen_step == "Backwash"
    assert data.regen_step_remaining_min == 6
    assert data.regens_remaining == 5  # salt fields still decoded


def test_in_service() -> None:
    data = _parse(_uu1())
    assert data.regenerating is False
    assert data.regen_step == "Service"
    assert data.regen_step_remaining_min == 0


@pytest.mark.parametrize(
    ("position", "step"),
    [(1, "Backwash"), (2, "Brine Draw"), (3, "Rapid Rinse"), (4, "Brine Fill"), (9, "Shutoff"), (7, "Unknown")],
)
def test_steps(position: int, step: str) -> None:
    assert _parse(_uu1(step_time=5, position=position, active=1)).regen_step == step


def test_valve_moving_has_no_time() -> None:
    data = _parse(_uu1(step_time=0x7F, position=2, active=1))
    assert data.regen_step == "Brine Draw"
    assert data.regen_step_remaining_min is None


def test_time_in_seconds() -> None:
    assert _parse(_uu1(step_time=90, seconds=1, position=3, active=1)).regen_step_remaining_min == 1.5


def test_brine_soak() -> None:
    data = _parse(_uu1(position=0, active=0, flags=0x08, soak=12))
    assert data.regenerating is True
    assert data.regen_step == "Brine Soak"
    assert data.regen_step_remaining_min == 12


def test_untouched_when_brine_tank_not_configured() -> None:
    raw = bytearray(_uu1(step_time=4, position=1, active=1))
    raw[13] = 0xFF
    data = _parse(bytes(raw))
    assert data.regen_step == "Backwash"
    assert data.regens_remaining is None
