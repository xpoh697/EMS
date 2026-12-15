"""Switch platform for EMS integration."""
from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
import logging

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_state_change_event

from .const import CONF_CURRENT_PV_GENERATION, DOMAIN, VERSION
from .dp_engine import is_pv_snow_auto_clear

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up EMS switch entities from config entry."""
    storage = hass.data[DOMAIN][entry.entry_id]["storage"]
    pv_power_entity_id = entry.options.get(CONF_CURRENT_PV_GENERATION, entry.data.get(CONF_CURRENT_PV_GENERATION))
    async_add_entities([
        EmsCheapDayPrechargeSwitch(entry.entry_id, entry.title, storage),
        EmsLimitExportMonthlyPvSwitch(entry.entry_id, entry.title, storage),
        EmsWinterPreservationSwitch(entry.entry_id, entry.title, storage),
        EmsEndHorizonReserveSwitch(entry.entry_id, entry.title, storage),
        EmsPvUnderSnowSwitch(entry.entry_id, entry.title, storage, pv_power_entity_id),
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


class EmsLimitExportMonthlyPvSwitch(SwitchEntity):
    """Switch to enable/disable monthly PV-balanced grid export limit."""

    _attr_has_entity_name = True
    _attr_icon = "mdi:transmission-tower-export"

    def __init__(self, entry_id: str, device_name: str, storage: Any) -> None:
        """Initialize the monthly PV export limit switch."""
        self._entry_id = entry_id
        self._device_name = device_name
        self._storage = storage
        self._attr_name = "Limit Export to Monthly PV"
        self._attr_unique_id = f"{entry_id}_limit_export_to_monthly_pv"
        self.entity_id = "switch.ems_limit_export_to_monthly_pv"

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
        """Return True if monthly PV export limit is enabled."""
        return bool(getattr(self._storage, "limit_export_to_monthly_pv", False))

    async def _async_set_state(self, enabled: bool) -> None:
        self._storage.limit_export_to_monthly_pv = enabled
        await self._storage.async_save()
        self.async_write_ha_state()
        tracker = self.hass.data.get(DOMAIN, {}).get(self._entry_id, {}).get("monthly_export_tracker")
        if tracker is not None:
            tracker._limit_enabled = enabled
            tracker._recompute_balance(notify_bus=True)
            tracker.async_write_ha_state()
        self.hass.bus.async_fire("ems_schedule_updated")

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on monthly PV export limit."""
        await self._async_set_state(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off monthly PV export limit."""
        await self._async_set_state(False)


class EmsWinterPreservationSwitch(SwitchEntity):
    """Switch to enable/disable winter battery preservation & periodic balancing."""

    _attr_has_entity_name = True
    _attr_icon = "mdi:snowflake-thermometer"

    def __init__(self, entry_id: str, device_name: str, storage: Any) -> None:
        """Initialize the winter preservation switch."""
        self._entry_id = entry_id
        self._device_name = device_name
        self._storage = storage
        self._attr_name = "Winter Preservation Mode"
        self._attr_unique_id = f"{entry_id}_winter_preservation_mode"
        self.entity_id = "switch.ems_winter_preservation_mode"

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
        """Return True if winter preservation mode is enabled."""
        return bool(getattr(self._storage, "winter_preservation_enabled", False))

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on winter preservation mode."""
        self._storage.winter_preservation_enabled = True
        await self._storage.async_save()
        self.async_write_ha_state()
        self.hass.bus.async_fire("ems_schedule_updated")

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off winter preservation mode."""
        self._storage.winter_preservation_enabled = False
        await self._storage.async_save()
        self.async_write_ha_state()
        self.hass.bus.async_fire("ems_schedule_updated")


class EmsEndHorizonReserveSwitch(SwitchEntity):
    """Switch to enable/disable the night reserve floor at the end of the DP horizon."""

    _attr_has_entity_name = True
    _attr_icon = "mdi:battery-lock-open-outline"

    def __init__(self, entry_id: str, device_name: str, storage: Any) -> None:
        """Initialize the end-horizon reserve switch."""
        self._entry_id = entry_id
        self._device_name = device_name
        self._storage = storage
        self._attr_name = "End Horizon Night Reserve"
        self._attr_unique_id = f"{entry_id}_end_horizon_reserve"
        self.entity_id = "switch.ems_end_horizon_reserve"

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
        """Return True if end-of-horizon night reserve is enabled."""
        return bool(getattr(self._storage, "end_horizon_reserve_enabled", True))

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on end-of-horizon night reserve."""
        self._storage.end_horizon_reserve_enabled = True
        await self._storage.async_save()
        self.async_write_ha_state()
        self.hass.bus.async_fire("ems_schedule_updated")

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off end-of-horizon night reserve."""
        self._storage.end_horizon_reserve_enabled = False
        await self._storage.async_save()
        self.async_write_ha_state()
        self.hass.bus.async_fire("ems_schedule_updated")


class EmsPvUnderSnowSwitch(SwitchEntity):
    """Switch indicating PV panels are covered by snow (zeroes PV forecast, freezes PV factor)."""

    _attr_has_entity_name = True
    _attr_icon = "mdi:weather-snowy"

    def __init__(
        self,
        entry_id: str,
        device_name: str,
        storage: Any,
        pv_power_entity_id: str | None = None,
    ) -> None:
        """Initialize the PV-under-snow switch."""
        self._entry_id = entry_id
        self._device_name = device_name
        self._storage = storage
        self._pv_power_entity_id = pv_power_entity_id
        self._attr_name = "PV Under Snow"
        self._attr_unique_id = f"{entry_id}_pv_under_snow"
        self.entity_id = "switch.ems_pv_under_snow"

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
        """Return True if PV-under-snow mode is active."""
        return bool(getattr(self._storage, "pv_under_snow", False))

    async def _async_set_state(self, enabled: bool) -> None:
        self._storage.pv_under_snow = enabled
        await self._storage.async_save()
        self.async_write_ha_state()
        self.hass.bus.async_fire("ems_pv_snow_updated")
        self.hass.bus.async_fire("ems_schedule_updated")

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable PV-under-snow mode."""
        await self._async_set_state(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable PV-under-snow mode."""
        await self._async_set_state(False)

    async def async_added_to_hass(self) -> None:
        """Listen to live PV generation and auto-clear snow mode above 1000 W."""
        await super().async_added_to_hass()
        if not self._pv_power_entity_id:
            return

        @callback
        def _handle_pv_power(event) -> None:
            if not self.is_on:
                return
            new_state = event.data.get("new_state")
            if new_state is None:
                return
            unit = new_state.attributes.get("unit_of_measurement")
            if is_pv_snow_auto_clear(new_state.state, unit, threshold_w=1000.0):
                _LOGGER.info(
                    "EMS PV Under Snow: detected live PV generation (%s %s > 1000 W), switching to normal mode.",
                    new_state.state,
                    unit or "W",
                )
                self.hass.async_create_task(self.async_turn_off())

        self.async_on_remove(
            async_track_state_change_event(self.hass, [self._pv_power_entity_id], _handle_pv_power)
        )

        cur_state = self.hass.states.get(self._pv_power_entity_id)
        if self.is_on and cur_state is not None:
            unit = cur_state.attributes.get("unit_of_measurement")
            if is_pv_snow_auto_clear(cur_state.state, unit, threshold_w=1000.0):
                self.hass.async_create_task(self.async_turn_off())
