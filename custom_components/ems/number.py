"""Number platform for EMS integration."""
from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, VERSION

_LOGGER = logging.getLogger(__name__)

async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the EMS number entities from config entry."""
    storage = hass.data[DOMAIN][entry.entry_id]["storage"]
    async_add_entities([
        EmsMinBatSocEveningNumber(entry.entry_id, entry.title, storage),
        EmsMinBatSocMorningNumber(entry.entry_id, entry.title, storage),
        EmsMinSellPriceNumber(entry.entry_id, entry.title, storage),
        EmsMinDischargePriceNumber(entry.entry_id, entry.title, storage),
        EmsMinEnergyToDischargeNumber(entry.entry_id, entry.title, storage),
        EmsBoilerHeatingStartHourNumber(entry.entry_id, entry.title, storage),
        EmsBoilerHeatingEndHourNumber(entry.entry_id, entry.title, storage),
        EmsBoilerAutoTempLimitNumber(entry.entry_id, entry.title, storage),
        EmsMinArbitrageProfitNumber(entry.entry_id, entry.title, storage),
        EmsMaxDailyDischargeNumber(entry.entry_id, entry.title, storage),
        EmsPrechargeMinSavingNumber(entry.entry_id, entry.title, storage),
        EmsPrechargeTargetSocNumber(entry.entry_id, entry.title, storage),
        EmsPriceStatsDaysNumber(entry.entry_id, entry.title, storage),
        EmsStorageTargetSocNumber(entry.entry_id, entry.title, storage),
        EmsBalancingIntervalDaysNumber(entry.entry_id, entry.title, storage),
        EmsApplianceCycleHoursNumber(entry.entry_id, entry.title, storage),
        EmsApplianceMaxHorizonHoursNumber(entry.entry_id, entry.title, storage),
        EmsChargeBufferPctNumber(entry.entry_id, entry.title, storage),
    ])


class EmsMinBatSocEveningNumber(NumberEntity):
    """EMS Minimum Battery SOC Evening number entity."""

    _attr_has_entity_name = True
    _attr_native_min_value = 0.0
    _attr_native_max_value = 100.0
    _attr_native_step = 1.0
    _attr_mode = NumberMode.BOX
    _attr_icon = "mdi:battery-arrow-down-outline"
    _attr_native_unit_of_measurement = "%"

    def __init__(self, entry_id: str, device_name: str, storage: Any) -> None:
        """Initialize the number entity."""
        self._entry_id = entry_id
        self._device_name = device_name
        self._storage = storage
        self._attr_name = "Min bat SOC evening"
        self._attr_unique_id = f"{entry_id}_min_bat_soc_evening"
        self.entity_id = "number.ems_min_bat_soc_evening"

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
    def native_value(self) -> float:
        """Return the current minimum battery SOC for evening."""
        return self._storage.min_bat_soc_evening

    async def async_set_native_value(self, value: float) -> None:
        """Update the minimum battery SOC evening value."""
        clamped_value = float(max(self.native_min_value, min(value, self.native_max_value)))
        self._storage.min_bat_soc_evening = clamped_value
        await self._storage.async_save()
        self.async_write_ha_state()
        # Fire event to trigger immediate DP recalculation
        self.hass.bus.async_fire("ems_schedule_updated")


class EmsMinBatSocMorningNumber(NumberEntity):
    """EMS Minimum Battery SOC Morning number entity."""

    _attr_has_entity_name = True
    _attr_native_min_value = 0.0
    _attr_native_max_value = 100.0
    _attr_native_step = 1.0
    _attr_mode = NumberMode.BOX
    _attr_icon = "mdi:battery-arrow-down-outline"
    _attr_native_unit_of_measurement = "%"

    def __init__(self, entry_id: str, device_name: str, storage: Any) -> None:
        """Initialize the number entity."""
        self._entry_id = entry_id
        self._device_name = device_name
        self._storage = storage
        self._attr_name = "Min bat SOC morning"
        self._attr_unique_id = f"{entry_id}_min_bat_soc_morning"
        self.entity_id = "number.ems_min_bat_soc_morning"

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
    def native_value(self) -> float:
        """Return the current minimum battery SOC for morning."""
        return self._storage.min_bat_soc_morning

    async def async_set_native_value(self, value: float) -> None:
        """Update the minimum battery SOC morning value."""
        clamped_value = float(max(self.native_min_value, min(value, self.native_max_value)))
        self._storage.min_bat_soc_morning = clamped_value
        await self._storage.async_save()
        self.async_write_ha_state()
        # Fire event to trigger immediate DP recalculation
        self.hass.bus.async_fire("ems_schedule_updated")


class EmsMinSellPriceNumber(NumberEntity):
    """EMS Minimum Sell Price number entity."""

    _attr_has_entity_name = True
    _attr_native_min_value = 0.0
    _attr_native_max_value = 10.0
    _attr_native_step = 0.01
    _attr_mode = NumberMode.BOX
    _attr_icon = "mdi:currency-usd"

    def __init__(self, entry_id: str, device_name: str, storage: Any) -> None:
        """Initialize the number entity."""
        self._entry_id = entry_id
        self._device_name = device_name
        self._storage = storage
        self._attr_name = "Minimum Sell Price"
        self._attr_unique_id = f"{entry_id}_min_sell_price"
        self.entity_id = "number.ems_min_sell_price"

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
    def native_value(self) -> float:
        """Return the current minimum sell price."""
        return self._storage.min_sell_price

    async def async_set_native_value(self, value: float) -> None:
        """Update the minimum sell price value."""
        clamped_value = float(max(self.native_min_value, min(value, self.native_max_value)))
        self._storage.min_sell_price = clamped_value
        await self._storage.async_save()
        self.async_write_ha_state()
        # Fire event to trigger immediate DP recalculation
        self.hass.bus.async_fire("ems_schedule_updated")


class EmsMinEnergyToDischargeNumber(NumberEntity):
    """EMS Minimum Energy to Discharge number entity."""

    _attr_has_entity_name = True
    _attr_native_min_value = 0.0
    _attr_native_max_value = 100.0
    _attr_native_step = 0.1
    _attr_mode = NumberMode.BOX
    _attr_icon = "mdi:battery-minus"
    _attr_native_unit_of_measurement = "kWh"

    def __init__(self, entry_id: str, device_name: str, storage: Any) -> None:
        """Initialize the number entity."""
        self._entry_id = entry_id
        self._device_name = device_name
        self._storage = storage
        self._attr_name = "Min Energy to Discharge"
        self._attr_unique_id = f"{entry_id}_min_energy_to_discharge"
        self.entity_id = "number.ems_min_energy_to_discharge"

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
    def native_value(self) -> float:
        """Return the current minimum energy to discharge."""
        return self._storage.min_energy_to_discharge

    async def async_set_native_value(self, value: float) -> None:
        """Update the minimum energy to discharge value."""
        clamped_value = float(max(self.native_min_value, min(value, self.native_max_value)))
        self._storage.min_energy_to_discharge = clamped_value
        await self._storage.async_save()
        self.async_write_ha_state()
        # Fire event to trigger immediate DP recalculation
        self.hass.bus.async_fire("ems_schedule_updated")


class EmsMinDischargePriceNumber(NumberEntity):
    """EMS Minimum Discharge Price number entity."""

    _attr_has_entity_name = True
    _attr_native_min_value = 0.0
    _attr_native_max_value = 10.0
    _attr_native_step = 0.01
    _attr_mode = NumberMode.BOX
    _attr_icon = "mdi:currency-usd"

    def __init__(self, entry_id: str, device_name: str, storage: Any) -> None:
        """Initialize the number entity."""
        self._entry_id = entry_id
        self._device_name = device_name
        self._storage = storage
        self._attr_name = "Min Discharge Price"
        self._attr_unique_id = f"{entry_id}_min_discharge_price"
        self.entity_id = "number.ems_min_discharge_price"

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
    def native_value(self) -> float:
        """Return the current minimum discharge price."""
        return self._storage.min_discharge_price

    async def async_set_native_value(self, value: float) -> None:
        """Update the minimum discharge price value."""
        clamped_value = float(max(self.native_min_value, min(value, self.native_max_value)))
        self._storage.min_discharge_price = clamped_value
        await self._storage.async_save()
        self.async_write_ha_state()
        # Fire event to trigger immediate DP recalculation
        self.hass.bus.async_fire("ems_schedule_updated")
class EmsBoilerHeatingStartHourNumber(NumberEntity):
    """EMS Boiler Heating Start Hour number entity."""

    _attr_has_entity_name = True
    _attr_native_min_value = 0.0
    _attr_native_max_value = 23.0
    _attr_native_step = 1.0
    _attr_mode = NumberMode.BOX
    _attr_icon = "mdi:clock-start"
    _attr_native_unit_of_measurement = "h"

    def __init__(self, entry_id: str, device_name: str, storage: Any) -> None:
        """Initialize the number entity."""
        self._entry_id = entry_id
        self._device_name = device_name
        self._storage = storage
        self._attr_name = "Boiler Heating Start Hour"
        self._attr_unique_id = f"{entry_id}_boiler_heating_start_hour"
        self.entity_id = "number.ems_boiler_heating_start_hour"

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
    def native_value(self) -> float:
        """Return the current start hour."""
        return getattr(self._storage, "boiler_heating_start_hour", 0.0)

    async def async_set_native_value(self, value: float) -> None:
        """Update the start hour value."""
        clamped_value = float(max(self.native_min_value, min(value, self.native_max_value)))
        self._storage.boiler_heating_start_hour = clamped_value
        await self._storage.async_save()
        self.async_write_ha_state()
        # Fire event to trigger immediate DP recalculation
        self.hass.bus.async_fire("ems_schedule_updated")


class EmsBoilerHeatingEndHourNumber(NumberEntity):
    """EMS Boiler Heating End Hour number entity."""

    _attr_has_entity_name = True
    _attr_native_min_value = 0.0
    _attr_native_max_value = 23.0
    _attr_native_step = 1.0
    _attr_mode = NumberMode.BOX
    _attr_icon = "mdi:clock-end"
    _attr_native_unit_of_measurement = "h"

    def __init__(self, entry_id: str, device_name: str, storage: Any) -> None:
        """Initialize the number entity."""
        self._entry_id = entry_id
        self._device_name = device_name
        self._storage = storage
        self._attr_name = "Boiler Heating End Hour"
        self._attr_unique_id = f"{entry_id}_boiler_heating_end_hour"
        self.entity_id = "number.ems_boiler_heating_end_hour"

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
    def native_value(self) -> float:
        """Return the current end hour."""
        return getattr(self._storage, "boiler_heating_end_hour", 23.0)

    async def async_set_native_value(self, value: float) -> None:
        """Update the end hour value."""
        clamped_value = float(max(self.native_min_value, min(value, self.native_max_value)))
        self._storage.boiler_heating_end_hour = clamped_value
        await self._storage.async_save()
        self.async_write_ha_state()
        # Fire event to trigger immediate DP recalculation
        self.hass.bus.async_fire("ems_schedule_updated")


class EmsBoilerAutoTempLimitNumber(NumberEntity):
    """EMS Boiler Auto Mode Temp Limit number entity."""

    _attr_has_entity_name = True
    _attr_native_min_value = 40.0
    _attr_native_max_value = 85.0
    _attr_native_step = 1.0
    _attr_mode = NumberMode.BOX
    _attr_icon = "mdi:thermometer-alert"
    _attr_native_unit_of_measurement = "°C"

    def __init__(self, entry_id: str, device_name: str, storage: Any) -> None:
        """Initialize the number entity."""
        self._entry_id = entry_id
        self._device_name = device_name
        self._storage = storage
        self._attr_name = "Boiler Auto Temp Limit"
        self._attr_unique_id = f"{entry_id}_boiler_auto_temp_limit"
        self.entity_id = "number.ems_boiler_auto_temp_limit"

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
    def native_value(self) -> float:
        """Return the current auto temp limit."""
        entry = self.hass.config_entries.async_get_entry(self._entry_id)
        default_limit = 60.0
        if entry:
            default_limit = float(entry.options.get("elec_boiler_max_temp", entry.data.get("elec_boiler_max_temp", 60.0)))
        return getattr(self._storage, "boiler_auto_temp_limit", default_limit)

    async def async_set_native_value(self, value: float) -> None:
        """Update the auto temp limit value."""
        clamped_value = float(max(self.native_min_value, min(value, self.native_max_value)))
        self._storage.boiler_auto_temp_limit = clamped_value
        await self._storage.async_save()
        self.async_write_ha_state()
        # Fire event to trigger immediate DP recalculation
        self.hass.bus.async_fire("ems_schedule_updated")

class EmsMinArbitrageProfitNumber(NumberEntity):
    """EMS Minimum Arbitrage Profit number entity."""

    _attr_has_entity_name = True
    _attr_native_min_value = 0.0
    _attr_native_max_value = 5.0
    _attr_native_step = 0.01
    _attr_mode = NumberMode.BOX
    _attr_icon = "mdi:currency-usd"

    def __init__(self, entry_id: str, device_name: str, storage: Any) -> None:
        """Initialize the number entity."""
        self._entry_id = entry_id
        self._device_name = device_name
        self._storage = storage
        self._attr_name = "Min Arbitrage Profit"
        self._attr_unique_id = f"{entry_id}_min_arbitrage_profit"
        self.entity_id = "number.ems_min_arbitrage_profit"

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
    def native_value(self) -> float:
        """Return the current minimum arbitrage profit."""
        return getattr(self._storage, "min_arbitrage_profit", 0.0)

    async def async_set_native_value(self, value: float) -> None:
        """Update the minimum arbitrage profit value."""
        clamped_value = float(max(self.native_min_value, min(value, self.native_max_value)))
        self._storage.min_arbitrage_profit = clamped_value
        await self._storage.async_save()
        self.async_write_ha_state()
        # Fire event to trigger immediate DP recalculation
        self.hass.bus.async_fire("ems_schedule_updated")



class EmsMaxDailyDischargeNumber(NumberEntity):
    """EMS Maximum Daily Battery Discharge number entity."""

    _attr_has_entity_name = True
    _attr_native_min_value = 0.0
    _attr_native_max_value = 100.0
    _attr_native_step = 0.5
    _attr_mode = NumberMode.BOX
    _attr_icon = "mdi:battery-arrow-up-outline"
    _attr_native_unit_of_measurement = "kWh"

    def __init__(self, entry_id: str, device_name: str, storage: Any) -> None:
        """Initialize the number entity."""
        self._entry_id = entry_id
        self._device_name = device_name
        self._storage = storage
        self._attr_name = "Max daily battery discharge"
        self._attr_unique_id = f"{entry_id}_max_daily_discharge_kwh"
        self.entity_id = "number.ems_max_daily_discharge_kwh"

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
    def native_value(self) -> float:
        """Return the current max daily battery discharge."""
        return float(getattr(self._storage, "max_daily_discharge_kwh", 0.0))

    async def async_set_native_value(self, value: float) -> None:
        """Update the max daily battery discharge value."""
        clamped_value = float(max(self.native_min_value, min(value, self.native_max_value)))
        self._storage.max_daily_discharge_kwh = clamped_value
        await self._storage.async_save()
        self.async_write_ha_state()
        # Fire event to trigger immediate DP recalculation
        self.hass.bus.async_fire("ems_schedule_updated")


class _EmsStorageNumber(NumberEntity):
    """Base number entity backed by a field on EmsScheduleStorage."""

    _attr_has_entity_name = True
    _attr_mode = NumberMode.BOX
    _storage_field: str = ""
    _default_value: float = 0.0
    _is_int: bool = False
    _event_name: str = "ems_schedule_updated"

    def __init__(self, entry_id: str, device_name: str, storage: Any) -> None:
        """Initialize the number entity."""
        self._entry_id = entry_id
        self._device_name = device_name
        self._storage = storage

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
    def native_value(self) -> float:
        """Return current value from storage."""
        val = getattr(self._storage, self._storage_field, self._default_value)
        return float(int(val) if self._is_int else val)

    async def async_set_native_value(self, value: float) -> None:
        """Persist new value to storage and trigger DP recalculation."""
        clamped = max(self.native_min_value, min(float(value), self.native_max_value))
        setattr(self._storage, self._storage_field, int(round(clamped)) if self._is_int else float(clamped))
        await self._storage.async_save()
        self.async_write_ha_state()
        self.hass.bus.async_fire(self._event_name)


class EmsPrechargeMinSavingNumber(_EmsStorageNumber):
    """Minimum expected weekday price saving required for cheap-day precharge."""

    _attr_native_min_value = 0.05
    _attr_native_max_value = 2.0
    _attr_native_step = 0.05
    _attr_icon = "mdi:currency-usd"
    _attr_native_unit_of_measurement = "PLN/kWh"
    _storage_field = "precharge_min_saving"
    _default_value = 0.25

    def __init__(self, entry_id: str, device_name: str, storage: Any) -> None:
        super().__init__(entry_id, device_name, storage)
        self._attr_name = "Precharge Min Saving"
        self._attr_unique_id = f"{entry_id}_precharge_min_saving"
        self.entity_id = "number.ems_precharge_min_saving"


class EmsPrechargeTargetSocNumber(_EmsStorageNumber):
    """Target SOC (%) for cheap-day precharge."""

    _attr_native_min_value = 50.0
    _attr_native_max_value = 100.0
    _attr_native_step = 5.0
    _attr_icon = "mdi:battery-charging-90"
    _attr_native_unit_of_measurement = "%"
    _storage_field = "precharge_target_soc"
    _default_value = 95.0

    def __init__(self, entry_id: str, device_name: str, storage: Any) -> None:
        super().__init__(entry_id, device_name, storage)
        self._attr_name = "Precharge Target SOC"
        self._attr_unique_id = f"{entry_id}_precharge_target_soc"
        self.entity_id = "number.ems_precharge_target_soc"


class EmsPriceStatsDaysNumber(_EmsStorageNumber):
    """Rolling history window (days) for weekday price baseline."""

    _attr_native_min_value = 7.0
    _attr_native_max_value = 90.0
    _attr_native_step = 1.0
    _attr_icon = "mdi:calendar-range"
    _attr_native_unit_of_measurement = "d"
    _storage_field = "price_stats_days"
    _default_value = 28.0
    _is_int = True

    def __init__(self, entry_id: str, device_name: str, storage: Any) -> None:
        super().__init__(entry_id, device_name, storage)
        self._attr_name = "Price Stats Days"
        self._attr_unique_id = f"{entry_id}_price_stats_days"
        self.entity_id = "number.ems_price_stats_days"


class EmsStorageTargetSocNumber(_EmsStorageNumber):
    """Minimum storage SOC (%) maintained during Winter Preservation Mode."""

    _attr_native_min_value = 30.0
    _attr_native_max_value = 80.0
    _attr_native_step = 5.0
    _attr_icon = "mdi:battery-heart-variant"
    _attr_native_unit_of_measurement = "%"
    _storage_field = "storage_target_soc"
    _default_value = 50.0

    def __init__(self, entry_id: str, device_name: str, storage: Any) -> None:
        super().__init__(entry_id, device_name, storage)
        self._attr_name = "Storage Target SOC"
        self._attr_unique_id = f"{entry_id}_storage_target_soc"
        self.entity_id = "number.ems_storage_target_soc"


class EmsBalancingIntervalDaysNumber(_EmsStorageNumber):
    """Interval (days) between 100% balancing charges in Winter Preservation Mode (0 = off)."""

    _attr_native_min_value = 0.0
    _attr_native_max_value = 60.0
    _attr_native_step = 1.0
    _attr_icon = "mdi:battery-sync"
    _attr_native_unit_of_measurement = "d"
    _storage_field = "balancing_interval_days"
    _default_value = 14.0
    _is_int = True

    def __init__(self, entry_id: str, device_name: str, storage: Any) -> None:
        super().__init__(entry_id, device_name, storage)
        self._attr_name = "Balancing Interval"
        self._attr_unique_id = f"{entry_id}_balancing_interval_days"
        self.entity_id = "number.ems_balancing_interval_days"


class EmsApplianceCycleHoursNumber(_EmsStorageNumber):
    """Cycle duration (hours) for finding the optimal appliance start window."""

    _attr_native_min_value = 0.5
    _attr_native_max_value = 6.0
    _attr_native_step = 0.5
    _attr_icon = "mdi:timer-cog-outline"
    _attr_native_unit_of_measurement = "h"
    _storage_field = "appliance_cycle_hours"
    _default_value = 2.0
    _event_name = "ems_appliance_cycle_updated"

    def __init__(self, entry_id: str, device_name: str, storage: Any) -> None:
        super().__init__(entry_id, device_name, storage)
        self._attr_name = "Appliance cycle duration"
        self._attr_unique_id = f"{entry_id}_appliance_cycle_hours"
        self.entity_id = "number.ems_appliance_cycle_hours"


class EmsApplianceMaxHorizonHoursNumber(_EmsStorageNumber):
    """Maximum horizon (hours from now) by which the appliance cycle must finish."""

    _attr_native_min_value = 1.0
    _attr_native_max_value = 36.0
    _attr_native_step = 1.0
    _attr_icon = "mdi:clock-end"
    _attr_native_unit_of_measurement = "h"
    _storage_field = "appliance_max_horizon_hours"
    _default_value = 12.0
    _is_int = True
    _event_name = "ems_appliance_cycle_updated"

    def __init__(self, entry_id: str, device_name: str, storage: Any) -> None:
        super().__init__(entry_id, device_name, storage)
        self._attr_name = "Appliance max finish horizon"
        self._attr_unique_id = f"{entry_id}_appliance_max_horizon_hours"
        self.entity_id = "number.ems_appliance_max_horizon_hours"


class EmsChargeBufferPctNumber(_EmsStorageNumber):
    """Extra battery charge buffer (% of daily net grid demand) when end-horizon reserve is off."""

    _attr_native_min_value = 0.0
    _attr_native_max_value = 50.0
    _attr_native_step = 5.0
    _attr_icon = "mdi:battery-plus"
    _attr_native_unit_of_measurement = "%"
    _storage_field = "charge_buffer_pct"
    _default_value = 0.0

    def __init__(self, entry_id: str, device_name: str, storage: Any) -> None:
        super().__init__(entry_id, device_name, storage)
        self._attr_name = "Charge Buffer"
        self._attr_unique_id = f"{entry_id}_charge_buffer_pct"
        self.entity_id = "number.ems_charge_buffer_pct"
