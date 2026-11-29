"""Switch platform for EMS integration."""
from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, VERSION


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up EMS switch entities from config entry."""
    storage = hass.data[DOMAIN][entry.entry_id]["storage"]
    async_add_entities([
        EmsCheapDayPrechargeSwitch(entry.entry_id, entry.title, storage),
    ])


class EmsCheapDayPrechargeSwitch(SwitchEntity):
    """Switch to enable/disable cheap-day precharge for upcoming days."""

    _attr_has_entity_name = True
    _attr_icon = "mdi:battery-plus-outline"

    def __init__(self, entry_id: str, device_name: str, storage: Any) -> None:
        """Initialize the cheap-day precharge switch."""
        self._entry_id = entry_id
        self._device_name = device_name
        self._storage = storage
        self._attr_name = "Cheap Day Precharge"
        self._attr_unique_id = f"{entry_id}_cheap_day_precharge"
        self.entity_id = "switch.ems_cheap_day_precharge"

    @property
    def device_info(self) -> DeviceInfo:
        """Return device registry information."""
        return DeviceInfo(
            identifiers={(DOMAIN, self._entry_id)},
            name=self._device_name,
            manufacturer="Energy Trader System",
            model="EMS Controller",
            sw_version=VERSION,
        )

    @property
    def is_on(self) -> bool:
        """Return True if cheap-day precharge is enabled."""
        return bool(getattr(self._storage, "cheap_day_precharge_enabled", False))

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on cheap-day precharge."""
        self._storage.cheap_day_precharge_enabled = True
        await self._storage.async_save()
        self.async_write_ha_state()
        self.hass.bus.async_fire("ems_schedule_updated")

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off cheap-day precharge."""
        self._storage.cheap_day_precharge_enabled = False
        await self._storage.async_save()
        self.async_write_ha_state()
        self.hass.bus.async_fire("ems_schedule_updated")
