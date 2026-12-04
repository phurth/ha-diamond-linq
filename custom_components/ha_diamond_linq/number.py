"""Number platform for Diamond Linq Water Softener (configuration setpoints)."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Optional

import voluptuous as vol

from homeassistant.components.number import (
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_platform
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, build_device_info
from .ble_client import SoftenerBleClient
from .parser import DiamondLinqData, salt_added_settings, salt_level_settings

_LOGGER = logging.getLogger(__name__)


def _override_days(data: DiamondLinqData) -> Optional[int]:
    """Read the regen-day-override string ("Disabled" / "N days") as an int."""
    v = data.regen_day_override
    if not v or v == "Disabled":
        return 0
    try:
        return int(v.split()[0])
    except (ValueError, IndexError):
        return None


@dataclass(frozen=True, kw_only=True)
class SoftenerNumberDescription(NumberEntityDescription):
    """Describes a Diamond Linq number setpoint."""

    value_fn: Callable[[DiamondLinqData], Any]
    set_fn: Callable[[SoftenerBleClient, float], Awaitable[bool]]


NUMBERS: tuple[SoftenerNumberDescription, ...] = (
    SoftenerNumberDescription(
        key="set_hardness",
        name="Water Hardness",
        native_unit_of_measurement="gpg",
        native_min_value=0,
        native_max_value=99,
        native_step=1,
        mode=NumberMode.BOX,
        icon="mdi:water-opacity",
        entity_category=EntityCategory.CONFIG,
        value_fn=lambda d: d.water_hardness_gpg,
        set_fn=lambda c, v: c.async_set_hardness(int(v)),
    ),
    SoftenerNumberDescription(
        key="set_reserve_capacity",
        name="Reserve Capacity",
        native_unit_of_measurement="%",
        native_min_value=0,
        native_max_value=49,
        native_step=1,
        mode=NumberMode.BOX,
        icon="mdi:gauge",
        entity_category=EntityCategory.CONFIG,
        value_fn=lambda d: d.reserve_capacity_pct,
        set_fn=lambda c, v: c.async_set_reserve_capacity(int(v)),
    ),
    SoftenerNumberDescription(
        key="set_regen_day_interval",
        name="Regen Day Interval",
        native_unit_of_measurement="d",
        native_min_value=0,
        native_max_value=30,
        native_step=1,
        mode=NumberMode.BOX,
        icon="mdi:calendar-refresh",
        entity_category=EntityCategory.CONFIG,
        value_fn=_override_days,
        set_fn=lambda c, v: c.async_set_regen_day_interval(int(v)),
    ),
    SoftenerNumberDescription(
        key="set_resin_grains",
        name="Resin Capacity",
        native_unit_of_measurement="grains",
        native_min_value=0,
        native_max_value=399000,
        native_step=1000,
        mode=NumberMode.BOX,
        icon="mdi:grain",
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
        value_fn=lambda d: d.resin_capacity_grains,
        set_fn=lambda c, v: c.async_set_resin_grains(int(v)),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Diamond Linq number entities."""
    data = hass.data[DOMAIN][entry.entry_id]
    coordinator = data["coordinator"]
    client = data["client"]
    entities: list[NumberEntity] = [
        SoftenerNumber(coordinator, client, entry, description) for description in NUMBERS
    ]
    entities.append(SoftenerSaltLevelNumber(coordinator, client, entry))
    async_add_entities(entities)

    entity_platform.async_get_current_platform().async_register_entity_service(
        SERVICE_ADD_SALT,
        {vol.Required("pounds"): vol.All(vol.Coerce(float), vol.Range(min=1, max=1000))},
        "async_add_salt",
    )


SERVICE_ADD_SALT = "add_salt"


class SoftenerNumber(CoordinatorEntity, NumberEntity):
    """A Diamond Linq configuration setpoint."""

    entity_description: SoftenerNumberDescription
    _attr_has_entity_name = True

    def __init__(self, coordinator, client, entry, description) -> None:
        super().__init__(coordinator)
        self._client = client
        self.entity_description = description
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = build_device_info(
            entry.entry_id,
            coordinator.data.firmware_version if coordinator.data else None,
        )

    @property
    def native_value(self) -> Optional[float]:
        if self.coordinator.data is None:
            return None
        return self.entity_description.value_fn(self.coordinator.data)

    async def async_set_native_value(self, value: float) -> None:
        if await self.entity_description.set_fn(self._client, value):
            await self.coordinator.async_request_refresh()
        else:
            _LOGGER.warning("Set '%s' failed", self.entity_description.key)

    async def async_add_salt(self, pounds: float) -> None:
        raise HomeAssistantError(f"Add salt works on the Salt in Tank entity, not {self.entity_id}")


def _firmware_number(version: Optional[str]) -> Optional[int]:
    """"C4.38" -> 438."""
    m = re.fullmatch(r"C(\d+)\.(\d{2})", version or "")
    return int(m.group(1)) * 100 + int(m.group(2)) if m else None


# Firmware 6.00 and later take the salt level in a different frame (not supported).
_SALT_LEVEL_MAX_FIRMWARE = 599


class SoftenerSaltLevelNumber(CoordinatorEntity, NumberEntity):
    """Salt in the brine tank, in pounds — set it after adding salt.

    The valve keeps the level as whole regenerations, so a value is rounded
    down to a multiple of the salt used per regeneration (refill minutes x
    1.5 lb), as the vendor app does.
    """

    _attr_has_entity_name = True
    _attr_name = "Salt in Tank"
    _attr_icon = "mdi:shaker-outline"
    _attr_native_unit_of_measurement = "lb"
    _attr_native_min_value = 0
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator, client, entry) -> None:
        super().__init__(coordinator)
        self._client = client
        self._attr_unique_id = f"{entry.entry_id}_set_salt_level"
        self._attr_device_info = build_device_info(
            entry.entry_id,
            coordinator.data.firmware_version if coordinator.data else None,
        )

    @property
    def available(self) -> bool:
        data = self.coordinator.data
        return (
            super().available
            and data is not None
            and data.salt_per_regen_lbs is not None
            and bool(data.salt_total_lbs)
            and data.brine_tank_code is not None
            and data.brine_fill_height_in is not None
            and (_firmware_number(data.firmware_version) or 0) <= _SALT_LEVEL_MAX_FIRMWARE
        )

    @property
    def native_value(self) -> Optional[float]:
        data = self.coordinator.data
        return data.salt_remaining_lbs if data else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        data = self.coordinator.data
        if not data or not data.salt_per_regen_lbs:
            return None
        per_regen = data.salt_per_regen_lbs
        return {
            "regenerations_left": data.regens_remaining,
            "salt_per_regeneration_lb": per_regen,
            "note": (
                "Enter the pounds of salt in the tank, or use the Add salt action with the "
                "pounds you poured in. The softener stores this as whole "
                f"regenerations of {per_regen:g} lb, so the value is rounded down "
                f"(e.g. 100 lb is kept as {int(100 // per_regen)} regenerations = "
                f"{round(int(100 // per_regen) * per_regen)} lb)."
            ),
        }

    @property
    def native_max_value(self) -> float:
        data = self.coordinator.data
        return float(data.salt_total_lbs) if data and data.salt_total_lbs else 1000.0

    async def async_set_native_value(self, value: float) -> None:
        """Set the salt in the tank (pounds)."""
        data = self.coordinator.data
        await self._async_write(salt_level_settings(data, value) if data else None, f"set {value:.0f} lb")

    async def async_add_salt(self, pounds: float) -> None:
        """Add *pounds* to the softener's current salt count."""
        data = self.coordinator.data
        await self._async_write(salt_added_settings(data, pounds) if data else None, f"add {pounds:.0f} lb")

    async def _async_write(self, settings: tuple[int, int] | None, what: str) -> None:
        data = self.coordinator.data
        if not self.available or settings is None:
            raise HomeAssistantError("The brine tank isn't set up on the softener")
        regens, alert = settings
        _LOGGER.debug("Salt level (%s) -> %d regenerations (alert at %d)", what, regens, alert)
        if not await self._client.async_set_brine_tank(
            data.brine_tank_code, data.brine_fill_height_in, regens, alert
        ):
            raise HomeAssistantError("Couldn't send the salt level to the softener")
        await self.coordinator.async_request_refresh()
