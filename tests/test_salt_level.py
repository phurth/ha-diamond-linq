"""Setting the salt level (Dashboard 'S')."""
from __future__ import annotations

import asyncio

from custom_components.ha_diamond_linq.ble_client import SoftenerBleClient
from custom_components.ha_diamond_linq.parser import FrameParser, salt_level_settings

# Live brine-tank frame: 5 regenerations left, alert at 4, 18" tank, 36" fill, 11 min refill.
LIVE = bytes.fromhex("75750100000600010100100000050412240b003a")


def _data(frame: bytes = LIVE):
    parser = FrameParser()
    assert parser.parse_frame(frame)
    return parser.data


def test_live_frame_round_trips() -> None:
    data = _data()
    assert (data.brine_tank_code, data.brine_fill_height_in, data.salt_per_regen_lbs) == (18, 36, 16.5)
    assert data.salt_remaining_lbs == 83 and data.salt_total_lbs == 374
    # Writing back what is shown changes nothing: 5 regens, alert 4 (as the valve reports).
    assert salt_level_settings(data, data.salt_remaining_lbs) == (5, 4)


def test_rounds_down_to_whole_regenerations() -> None:
    data = _data()
    assert salt_level_settings(data, 300) == (18, 4)   # 300 / 16.5 = 18.2
    assert salt_level_settings(data, 16) == (0, 4)
    assert salt_level_settings(data, 1000) == (22, 4)  # capped at a full tank (374 lb)
    assert salt_level_settings(data, -5) == (0, 4)


def test_not_set_up() -> None:
    raw = bytearray(LIVE)
    raw[13] = 0xFF
    assert salt_level_settings(_data(bytes(raw)), 100) is None


def test_command_frame() -> None:
    client = SoftenerBleClient.__new__(SoftenerBleClient)
    sent: list[bytes] = []

    async def write(data: bytes) -> bool:
        sent.append(data)
        return True

    client.async_write_command = write  # type: ignore[method-assign]
    assert asyncio.run(client.async_set_brine_tank(18, 36, 18, 4))
    assert sent == [bytes.fromhex("75" * 13 + "5312041224" + "7575")]


def test_firmware_gate() -> None:
    from custom_components.ha_diamond_linq.number import _firmware_number

    assert _firmware_number("C4.38") == 438
    assert _firmware_number("C6.11") == 611
    assert _firmware_number(None) is None


def test_add_salt() -> None:
    from custom_components.ha_diamond_linq.parser import salt_added_settings

    data = _data()  # 5 regenerations = 82.5 lb
    assert salt_added_settings(data, 100) == (11, 4)   # 182.5 lb -> 11 x 16.5 = 181.5 lb
    assert salt_added_settings(data, 16.5) == (6, 4)   # exact, no drift from the shown 83
    assert salt_added_settings(data, 1000) == (22, 4)  # capped at a full tank
    raw = bytearray(LIVE)
    raw[13] = 0xFF
    assert salt_added_settings(_data(bytes(raw)), 50) is None
