"""Sensor platform for EMS integration."""
from __future__ import annotations

import asyncio
import logging
import math
import time
from collections import deque
from datetime import date, datetime, timedelta
from typing import Any

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.util import dt as dt_util

from .utils import ems_log, is_debug_enabled, resolve_hourly_tariffs

from .const import (
    DOMAIN,
    VERSION,
    CONF_TOTAL_LOAD_CONSUMPTION,
    CONF_TOTAL_GRID_EXPORT,
    CONF_TOTAL_GRID_IMPORT,
    CONF_CURRENT_HOUSE_CONSUMPTION,
    CONF_INVERTER_MODES_LIST,
    CONF_GRID_SENSOR,
    DEFAULT_GRID_RECOVERY_TIMEOUT_S,
    CONF_CURRENT_PV_GENERATION,
    CONF_PV_GENERATION_TODAY,
    CONF_PV_FORECAST_TODAY,
    CONF_PV_FORECAST_TOMORROW,
    CONF_STATISTICS_DAYS,
    CONF_LOAD_PROFILE_MODE,
    CONF_OUTSIDE_TEMP_ENTITY,
    CONF_WEATHER_ENTITY,
    LOAD_PROFILE_P50,
    LOAD_PROFILE_P85,
    DEFAULT_LOAD_PROFILE_MODE,
    CONF_FALLBACK_CONSUMPTION,
    CONF_DEBUG,
    CONF_VACATION_MODE_ENTITY,
    CONF_PEOPLE_HOME_SENSOR,
    CONF_PRICE_BUY_SENSOR,
    CONF_PRICE_SELL_SENSOR,
    CONF_PRICE_BUY_MODE,
    CONF_PRICE_SELL_MODE,
    CONF_PRICE_BUY_FIXED,
    CONF_PRICE_SELL_FIXED,
    PRICE_MODE_SENSOR,
    PRICE_MODE_FIXED,
    DEFAULT_PRICE_MODE,
    DEFAULT_PRICE_BUY_FIXED,
    DEFAULT_PRICE_SELL_FIXED,
    CONF_SYSTEM_COST,
    CONF_MIN_SELL_PRICE,
    CONF_PRADCAST_TODAY_SENSOR,
    CONF_PRADCAST_TOMORROW_SENSOR,
    CONF_DISTRIBUTION_FEE_FALLBACK,
    DEFAULT_DISTRIBUTION_FEE_FALLBACK,
    CONF_BAT_PRICE,
    CONF_BAT_CYCLES,
    CONF_BAT_CAPACITY_ENTITY,
    CONF_BAT_MAX_CHARGE_CURRENT_ENTITY,
    CONF_BAT_CAPACITY_FALLBACK,
    CONF_BAT_MAX_CHARGE_POWER,
    CONF_BAT_MAX_DISCHARGE_POWER,
    CONF_MAX_DAILY_DISCHARGE_KWH,
    CONF_LIMIT_EXPORT_TO_MONTHLY_PV,
    CONF_CHEAP_DAY_PRECHARGE_ENABLED,
    CONF_PRECHARGE_MIN_SAVING,
    CONF_PRECHARGE_MIN_SAVING_PCT,
    CONF_PRECHARGE_TARGET_SOC,
    CONF_PRICE_STATS_DAYS,
    CONF_PV_TOTAL_PRODUCTION_SENSOR,
    CONF_MONTHLY_EXPORT_SENSOR,
    CONF_MONTHLY_EXPORT_SAFETY_MARGIN_KWH,
    DEFAULT_BAT_MAX_CHARGE_POWER,
    DEFAULT_BAT_MAX_DISCHARGE_POWER,
    DEFAULT_MAX_DAILY_DISCHARGE_KWH,
    DEFAULT_LIMIT_EXPORT_TO_MONTHLY_PV,
    DEFAULT_CHEAP_DAY_PRECHARGE_ENABLED,
    DEFAULT_PRECHARGE_MIN_SAVING,
    DEFAULT_PRECHARGE_MIN_SAVING_PCT,
    DEFAULT_PRECHARGE_TARGET_SOC,
    DEFAULT_PRICE_STATS_DAYS,
    DEFAULT_MONTHLY_EXPORT_SAFETY_MARGIN_KWH,
    CONF_BAT_CUR_POWER_ENTITY,
    CONF_BAT_SOC_ENTITY,
    CONF_BAT_VOLTAGE,
    CONF_BAT_CHARGE_TODAY_ENTITY,
    CONF_BAT_DISCHARGE_TODAY_ENTITY,
    CONF_INVERTER_LOSSES_TODAY_ENTITY,
    CONF_MIN_BAT_SOC,
    CONF_MIN_BAT_SOC_EVENING,
    CONF_MIN_BAT_SOC_MORNING,
    DEFAULT_STATISTICS_DAYS,
    DEFAULT_FALLBACK_CONSUMPTION,
    DEFAULT_DEBUG,
    DEFAULT_SYSTEM_COST,
    DEFAULT_MIN_SELL_PRICE,
    DEFAULT_BAT_PRICE,
    DEFAULT_BAT_CYCLES,
    DEFAULT_BAT_CAPACITY_FALLBACK,
    DEFAULT_MIN_BAT_SOC,
    DEFAULT_MIN_BAT_SOC_EVENING,
    DEFAULT_MIN_BAT_SOC_MORNING,
    SOC_HYSTERESIS,
    CONF_THERMOSTAT_SET_TEMP,
    CONF_ELEC_BOILER_MAX_TEMP,
    CONF_GAS_BOILER_MAX_TEMP,
    DEFAULT_THERMOSTAT_SET_TEMP,
    DEFAULT_ELEC_BOILER_MAX_TEMP,
    DEFAULT_GAS_BOILER_MAX_TEMP,
    STANDBY_LOSSES_PRESETS,
)
from .utils import ems_log, calculate_battery_degradation, parse_price_sensor, map_dp_to_physical, map_override_to_physical
from .dp_engine import run_unified_dp, DPConfig, get_cvcc_charge_multiplier, compute_top_off_power_w, find_best_appliance_window, compute_charge_buffer_kwh

_LOGGER = logging.getLogger(__name__)

def safe_float_list(val, default_val, length=24) -> list[float]:
    """Ensure a list is a 24-element float list, applying default values where needed."""
    if not isinstance(val, list):
        return [default_val] * length
    cleaned = []
    for x in val:
        try:
            cleaned.append(float(x) if x is not None else default_val)
        except (ValueError, TypeError):
            cleaned.append(default_val)
    if len(cleaned) < length:
        cleaned.extend([default_val] * (length - len(cleaned)))
    return cleaned[:length]

def safe_round(val: Any, decimals: int = 4) -> float:
    """Безопасно приводит значение к float и округляет до decimals знаков. Возвращает 0.0 при ошибке."""
    if val is None:
        return 0.0
    try:
        return round(float(val), decimals)
    except (ValueError, TypeError):
        return 0.0


def _safe_float(val: Any, default: float | None = None) -> float | None:
    """Safely cast value to float, returning default on error/None."""
    if val is None:
        return default
    try:
        return float(val)
    except (ValueError, TypeError):
        return default


def _safe_int(val: Any, default: int | None = None) -> int | None:
    """Safely cast value to int, returning default on error/None."""
    if val is None:
        return default
    try:
        return int(val)
    except (ValueError, TypeError):
        return default


def _safe_weekly_rte(hass: HomeAssistant | None, default: float = 0.865) -> float:
    """Return validated weekly round-trip efficiency clamped to [0.50, 0.99]."""
    if hass is None:
        return default
    weekly_state = hass.states.get("sensor.ems_battery_weekly_loss_rate")
    if weekly_state and weekly_state.state not in (None, "unknown", "unavailable") and not isinstance(weekly_state.state, bool):
        try:
            weekly_loss_pct = float(weekly_state.state)
            if math.isfinite(weekly_loss_pct) and 0.0 <= weekly_loss_pct <= 50.0:
                return max(0.50, min(0.99, (100.0 - weekly_loss_pct) / 100.0))
        except (ValueError, TypeError):
            pass
    raw_domain_rte = (hass.data.get(DOMAIN) or {}).get("weekly_round_trip_efficiency", default)
    if not isinstance(raw_domain_rte, bool):
        try:
            domain_rte = float(raw_domain_rte)
            if math.isfinite(domain_rte):
                return max(0.50, min(0.99, domain_rte))
        except (ValueError, TypeError):
            pass
    return default

def normalize_to_utc(dt_val) -> datetime | None:
    """Нормализует datetime или строковое представление даты/времени к UTC."""
    if dt_val is None:
        return None
    if isinstance(dt_val, datetime):
        return dt_util.as_utc(dt_val)
    if isinstance(dt_val, str):
        parsed = dt_util.parse_datetime(dt_val)
        if parsed:
            return dt_util.as_utc(parsed)
    return None


MAX_COUNTER_STEP_KWH = 30.0


def _resolve_restored_local_date(last_state, now: datetime) -> str | None:
    """Return local YYYY-MM-DD date from restored attributes or last_updated timestamp."""
    attrs = getattr(last_state, "attributes", None) or {}
    last_date = attrs.get("last_date")
    if isinstance(last_date, str) and len(last_date) == 10 and last_date[4] == "-" and last_date[7] == "-":
        return last_date
    last_updated = getattr(last_state, "last_updated", None)
    if isinstance(last_updated, datetime):
        return dt_util.as_local(last_updated).strftime("%Y-%m-%d")
    last_day = attrs.get("last_day")
    if last_day is not None:
        try:
            if int(last_day) != now.day:
                return "__stale_day__"
            return now.strftime("%Y-%m-%d")
        except (ValueError, TypeError):
            pass
    return None


def _resolve_restored_reset_date(last_state, now: datetime) -> str:
    """Resolve YYYY-MM-DD reset date from last_reset_day attribute with legacy int fallback."""
    today_str = now.strftime("%Y-%m-%d")
    if not last_state:
        return today_str
    attrs = getattr(last_state, "attributes", None) or {}
    saved_reset = attrs.get("last_reset_day")
    if isinstance(saved_reset, str) and len(saved_reset) == 10 and saved_reset[4] == "-" and saved_reset[7] == "-":
        return saved_reset
    last_updated = getattr(last_state, "last_updated", None)
    if isinstance(last_updated, datetime):
        return dt_util.as_local(last_updated).strftime("%Y-%m-%d")
    if saved_reset is not None:
        try:
            if int(saved_reset) == now.day:
                return today_str
            return "__stale_day__"
        except (ValueError, TypeError):
            pass
    return today_str


def _compute_safe_counter_delta(
    hass: HomeAssistant | None,
    entity_id: str,
    new_value: float,
    last_value: float | None,
    max_step_kwh: float = MAX_COUNTER_STEP_KWH,
) -> tuple[float | None, float | None, bool]:
    """Validate cumulative counter update, guarding against 0-drops and Modbus spikes.

    Returns (delta_to_add, updated_baseline, should_write_state).
    """
    if math.isnan(new_value) or math.isinf(new_value) or new_value < 0.0:
        return None, last_value, False
    if last_value is None:
        return None, new_value, True

    delta = new_value - last_value
    if delta < 0:
        if new_value <= 0.0 and last_value > 1.0:
            if hass is not None:
                ems_log(
                    hass,
                    _LOGGER,
                    logging.WARNING,
                    f"Ignoring anomalous drop to {new_value} from {last_value} for {entity_id}",
                )
            return None, last_value, False
        return None, new_value, True

    if delta > max_step_kwh:
        if hass is not None:
            ems_log(
                hass,
                _LOGGER,
                logging.WARNING,
                f"Ignoring anomalous jump delta={delta:.3f} kWh ({last_value} -> {new_value}) for {entity_id}",
            )
        return None, new_value, True

    return delta, new_value, True

def parse_solcast_forecast(hass: HomeAssistant, state_obj, target_date: date) -> tuple[list[float], bool]:
    """Parse Solcast detailedForecast, detailedHourly, and forecasts attributes to compute baseline hourly kWh."""
    hourly_baselines = [0.0] * 24
    if not state_obj:
        return hourly_baselines, False

    attrs = state_obj.attributes
    _LOGGER.info(
        "EMS PV Debug for %s: state=%s, attrs_keys=%s, detailedForecast_len=%s, analysis=%s, target_date=%s",
        state_obj.entity_id,
        state_obj.state,
        list(attrs.keys()),
        len(attrs.get("detailedForecast", [])) if isinstance(attrs.get("detailedForecast"), list) else "None",
        attrs.get("analysis"),
        target_date
    )
    forecast_list = None
    matched_attr = None

    # Check for different Solcast forecast list attributes
    for attr_name in ("detailedForecast", "detailedHourly", "forecasts"):
        val = attrs.get(attr_name)
        if isinstance(val, list) and len(val) > 0:
            forecast_list = val
            matched_attr = attr_name
            break

    analysis = attrs.get("analysis", {})
    intervals = []
    if isinstance(analysis, dict):
        intervals = analysis.get("intervals", [])

    if forecast_list:
        _LOGGER.info(
            "EMS TEMP DEBUG: forecast_list len=%d, matched_attr=%s, first 5 slots: %s",
            len(forecast_list),
            matched_attr,
            [{k: str(v) for k, v in slot.items() if k in ("period_start", "pv_estimate", "pv_estimate10", "estimate", "estimate10")} for slot in forecast_list[:5] if isinstance(slot, dict)]
        )
    if intervals:
        _LOGGER.info(
            "EMS TEMP DEBUG: intervals len=%d, first 5: %s",
            len(intervals),
            [str(slot) for slot in intervals[:5]]
        )

    if forecast_list is None:
        # Fallback: if no detailed forecast attribute is present, check if there's a simple state value
        try:
            total_val = float(state_obj.state)
        except (ValueError, TypeError):
            total_val = 0.0

        # Log a warning to notify the user that fallback is being used
        ems_log(
            hass,
            _LOGGER,
            logging.WARNING,
            f"Detailed PV forecast attributes not found on {state_obj.entity_id}. "
            f"Using hardcoded solar bell curve to distribute daily total of {total_val} kWh."
        )

        # Distribute total_val over daylight hours using a solar bell curve (sum of weights = 1.0)
        solar_weights = {
            6: 0.02, 7: 0.05, 8: 0.08, 9: 0.10, 10: 0.12, 11: 0.13,
            12: 0.13, 13: 0.12, 14: 0.10, 15: 0.07, 16: 0.04, 17: 0.02,
            18: 0.02,
        }
        if total_val > 0.0:
            for h in range(24):
                weight = solar_weights.get(h, 0.0)
                hourly_baselines[h] = round(total_val * weight, 4)
        return hourly_baselines, True

    # Group slots by local hour
    # Default slot duration: 1.0 for hourly forecast, 0.5 for half-hourly
    slot_duration = 1.0 if matched_attr == "detailedHourly" else 0.5
    if len(forecast_list) > 0:
        # Try to calculate duration dynamically from the first two periods
        try:
            first_slot = forecast_list[0]
            if isinstance(first_slot, dict):
                start_str = first_slot.get("period_start")
                if len(forecast_list) > 1:
                    second_slot = forecast_list[1]
                    if isinstance(second_slot, dict):
                        next_start_str = second_slot.get("period_start")
                        start_dt = start_str if isinstance(start_str, datetime) else dt_util.parse_datetime(start_str)
                        next_dt = next_start_str if isinstance(next_start_str, datetime) else dt_util.parse_datetime(next_start_str)
                        if start_dt and next_dt:
                            calculated_duration = abs((next_dt - start_dt).total_seconds()) / 3600.0
                            if calculated_duration > 0.0:
                                slot_duration = calculated_duration
        except Exception:
            pass

    # Build confidence map based on normalized UTC datetime
    confidence_map = {}
    if isinstance(intervals, list):
        for slot in intervals:
            if isinstance(slot, dict):
                p_start = slot.get("period_start")
                if p_start:
                    try:
                        p_dt = p_start if isinstance(p_start, datetime) else dt_util.parse_datetime(p_start)
                        if p_dt:
                            p_dt_utc = normalize_to_utc(p_dt)
                            if p_dt_utc:
                                confidence_map[p_dt_utc] = slot.get("confidence", 1.0)
                    except Exception:
                        pass

    has_slots_for_target_date = False
    for i, slot in enumerate(forecast_list):
        if not isinstance(slot, dict):
            continue

        period_start = slot.get("period_start")
        if not period_start:
            continue

        try:
            parsed_dt = period_start if isinstance(period_start, datetime) else dt_util.parse_datetime(period_start)
            if not parsed_dt:
                continue
            local_dt = dt_util.as_local(parsed_dt)
            if local_dt.date() != target_date:
                continue
            has_slots_for_target_date = True
            local_hour = local_dt.hour
        except Exception:
            continue

        try:
            pv_estimate = float(slot.get("pv_estimate", 0.0))
        except (ValueError, TypeError):
            pv_estimate = 0.0

        try:
            pv_estimate10 = float(slot.get("pv_estimate10", slot.get("estimate10", pv_estimate)))
        except (ValueError, TypeError):
            pv_estimate10 = 0.0

        # Retrieve confidence from mapped UTC datetime
        confidence = 1.0
        parsed_dt_utc = normalize_to_utc(parsed_dt)
        if parsed_dt_utc and parsed_dt_utc in confidence_map:
            confidence_val = confidence_map[parsed_dt_utc]
        else:
            confidence_val = analysis.get("confidence", 1.0)

        try:
            confidence = float(confidence_val)
        except (ValueError, TypeError):
            confidence = 1.0

        # Baseline formula: baseline_kwh = pv_estimate10 + confidence * (pv_estimate - pv_estimate10)
        # Note: estimate is in kW, so energy is power * duration
        baseline_kw = pv_estimate10 + confidence * (pv_estimate - pv_estimate10)
        baseline_kwh = baseline_kw * slot_duration

        if 0 <= local_hour < 24:
            hourly_baselines[local_hour] += baseline_kwh

    # Если для этой даты в детальном списке прогноза не нашлось ни одной записи,
    # делаем фолбэк на распределение суммарного значения по кривой
    if not has_slots_for_target_date:
        try:
            total_val = float(state_obj.state)
        except (ValueError, TypeError):
            total_val = 0.0

        ems_log(
            hass,
            _LOGGER,
            logging.WARNING,
            f"No forecast slots found for target date {target_date} on {state_obj.entity_id}. "
            f"Using hardcoded solar bell curve to distribute daily total of {total_val} kWh."
        )

        solar_weights = {
            6: 0.02, 7: 0.05, 8: 0.08, 9: 0.10, 10: 0.12, 11: 0.13,
            12: 0.13, 13: 0.12, 14: 0.10, 15: 0.07, 16: 0.04, 17: 0.02,
            18: 0.02,
        }
        if total_val > 0.0:
            for h in range(24):
                weight = solar_weights.get(h, 0.0)
                hourly_baselines[h] = round(total_val * weight, 4)
            return hourly_baselines, True

    return [round(val, 4) for val in hourly_baselines], False



async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the EMS sensors from config entry."""
    config = entry.data
    options = entry.options

    # Basic settings
    target_sensor_id = options.get(CONF_TOTAL_LOAD_CONSUMPTION, config.get(CONF_TOTAL_LOAD_CONSUMPTION))
    total_grid_export_id = options.get(CONF_TOTAL_GRID_EXPORT, config.get(CONF_TOTAL_GRID_EXPORT))
    total_grid_import_id = options.get(CONF_TOTAL_GRID_IMPORT, config.get(CONF_TOTAL_GRID_IMPORT))
    current_house_consumption_id = options.get(CONF_CURRENT_HOUSE_CONSUMPTION, config.get(CONF_CURRENT_HOUSE_CONSUMPTION))
    inverter_modes_list_id = options.get(CONF_INVERTER_MODES_LIST, config.get(CONF_INVERTER_MODES_LIST))
    statistics_days = options.get(CONF_STATISTICS_DAYS, config.get(CONF_STATISTICS_DAYS, DEFAULT_STATISTICS_DAYS))
    fallback_consumption = options.get(CONF_FALLBACK_CONSUMPTION, config.get(CONF_FALLBACK_CONSUMPTION, DEFAULT_FALLBACK_CONSUMPTION))

    # Boiler settings (to pass energy sensor)
    elec_boiler_energy_id = options.get("elec_boiler_energy", config.get("elec_boiler_energy"))

    # PV forecast settings
    current_pv_generation_id = options.get(CONF_CURRENT_PV_GENERATION, config.get(CONF_CURRENT_PV_GENERATION))
    pv_generation_today_id = options.get(CONF_PV_GENERATION_TODAY, config.get(CONF_PV_GENERATION_TODAY))
    pv_today_id = options.get(CONF_PV_FORECAST_TODAY, config.get(CONF_PV_FORECAST_TODAY))
    pv_tomorrow_id = options.get(CONF_PV_FORECAST_TOMORROW, config.get(CONF_PV_FORECAST_TOMORROW))

    # Financial settings
    price_buy_mode = options.get(CONF_PRICE_BUY_MODE, config.get(CONF_PRICE_BUY_MODE, DEFAULT_PRICE_MODE))
    price_sell_mode = options.get(CONF_PRICE_SELL_MODE, config.get(CONF_PRICE_SELL_MODE, DEFAULT_PRICE_MODE))
    price_buy_fixed = float(options.get(CONF_PRICE_BUY_FIXED, config.get(CONF_PRICE_BUY_FIXED, DEFAULT_PRICE_BUY_FIXED)))
    price_sell_fixed = float(options.get(CONF_PRICE_SELL_FIXED, config.get(CONF_PRICE_SELL_FIXED, DEFAULT_PRICE_SELL_FIXED)))
    price_buy_sensor_id = (
        None if price_buy_mode == PRICE_MODE_FIXED
        else options.get(CONF_PRICE_BUY_SENSOR, config.get(CONF_PRICE_BUY_SENSOR))
    )
    price_sell_sensor_id = (
        None if price_sell_mode == PRICE_MODE_FIXED
        else options.get(CONF_PRICE_SELL_SENSOR, config.get(CONF_PRICE_SELL_SENSOR))
    )
    system_cost = options.get(CONF_SYSTEM_COST, config.get(CONF_SYSTEM_COST, DEFAULT_SYSTEM_COST))
    min_sell_price = options.get(CONF_MIN_SELL_PRICE, config.get(CONF_MIN_SELL_PRICE, DEFAULT_MIN_SELL_PRICE))
    pradcast_today_sensor_id = options.get(CONF_PRADCAST_TODAY_SENSOR, config.get(CONF_PRADCAST_TODAY_SENSOR))
    pradcast_tomorrow_sensor_id = options.get(CONF_PRADCAST_TOMORROW_SENSOR, config.get(CONF_PRADCAST_TOMORROW_SENSOR))
    distribution_fee_fallback = float(options.get(CONF_DISTRIBUTION_FEE_FALLBACK, config.get(CONF_DISTRIBUTION_FEE_FALLBACK, DEFAULT_DISTRIBUTION_FEE_FALLBACK)))

    # Battery optimization settings
    bat_price = options.get(CONF_BAT_PRICE, config.get(CONF_BAT_PRICE, DEFAULT_BAT_PRICE))
    bat_cycles = options.get(CONF_BAT_CYCLES, config.get(CONF_BAT_CYCLES, DEFAULT_BAT_CYCLES))
    bat_capacity_fallback = float(options.get(CONF_BAT_CAPACITY_FALLBACK, config.get(CONF_BAT_CAPACITY_FALLBACK, DEFAULT_BAT_CAPACITY_FALLBACK)))
    bat_capacity_entity_id = options.get(CONF_BAT_CAPACITY_ENTITY, config.get(CONF_BAT_CAPACITY_ENTITY))
    if bat_capacity_entity_id in ("sensor.inverter_battery_capacity", ""):
        bat_capacity_entity_id = None
    bat_max_charge_power = float(options.get(
        CONF_BAT_MAX_CHARGE_POWER,
        config.get(CONF_BAT_MAX_CHARGE_POWER, DEFAULT_BAT_MAX_CHARGE_POWER)
    ))
    bat_max_discharge_power = float(options.get(
        CONF_BAT_MAX_DISCHARGE_POWER,
        config.get(CONF_BAT_MAX_DISCHARGE_POWER, DEFAULT_BAT_MAX_DISCHARGE_POWER)
    ))
    max_daily_discharge_kwh = float(options.get(
        CONF_MAX_DAILY_DISCHARGE_KWH,
        config.get(CONF_MAX_DAILY_DISCHARGE_KWH, DEFAULT_MAX_DAILY_DISCHARGE_KWH)
    ))
    bat_cur_power_entity_id = options.get(CONF_BAT_CUR_POWER_ENTITY, config.get(CONF_BAT_CUR_POWER_ENTITY))
    bat_soc_entity_id = options.get(CONF_BAT_SOC_ENTITY, config.get(CONF_BAT_SOC_ENTITY))
    bat_voltage_entity_id = options.get(CONF_BAT_VOLTAGE, config.get(CONF_BAT_VOLTAGE))
    bat_charge_today_entity_id = options.get(CONF_BAT_CHARGE_TODAY_ENTITY, config.get(CONF_BAT_CHARGE_TODAY_ENTITY))
    bat_discharge_today_entity_id = options.get(CONF_BAT_DISCHARGE_TODAY_ENTITY, config.get(CONF_BAT_DISCHARGE_TODAY_ENTITY))
    inverter_losses_today_entity_id = options.get(CONF_INVERTER_LOSSES_TODAY_ENTITY, config.get(CONF_INVERTER_LOSSES_TODAY_ENTITY))
    min_bat_soc_evening = options.get(CONF_MIN_BAT_SOC_EVENING, config.get(CONF_MIN_BAT_SOC_EVENING, DEFAULT_MIN_BAT_SOC_EVENING))
    min_bat_soc_morning = options.get(CONF_MIN_BAT_SOC_MORNING, config.get(CONF_MIN_BAT_SOC_MORNING, DEFAULT_MIN_BAT_SOC_MORNING))

    # Log errors or info for house consumption / basic settings
    if not target_sensor_id:
        ems_log(hass, _LOGGER, logging.ERROR, "Total load consumption sensor is not configured in settings!")
    else:
        ems_log(hass, _LOGGER, logging.INFO, f"Total load consumption sensor configured successfully: {target_sensor_id}")

    if not current_house_consumption_id:
        ems_log(hass, _LOGGER, logging.WARNING, "Current house consumption sensor is not configured in settings.")
    else:
        ems_log(hass, _LOGGER, logging.INFO, f"Current house consumption sensor configured successfully: {current_house_consumption_id}")

    if not inverter_modes_list_id:
        ems_log(hass, _LOGGER, logging.WARNING, "Inverter modes list is not configured in settings.")
    else:
        ems_log(hass, _LOGGER, logging.INFO, f"Inverter modes list configured successfully: {inverter_modes_list_id}")

    # Log errors or info for PV sensors
    if not current_pv_generation_id:
        ems_log(hass, _LOGGER, logging.WARNING, "Current PV generation sensor is not configured in settings.")
    else:
        ems_log(hass, _LOGGER, logging.INFO, f"Current PV generation sensor configured successfully: {current_pv_generation_id}")

    if not pv_generation_today_id:
        ems_log(hass, _LOGGER, logging.WARNING, "PV generation today sensor is not configured in settings.")
    else:
        ems_log(hass, _LOGGER, logging.INFO, f"PV generation today sensor configured successfully: {pv_generation_today_id}")

    if not pv_today_id:
        ems_log(hass, _LOGGER, logging.ERROR, "PV Forecast today sensor is not configured in settings!")
    else:
        ems_log(hass, _LOGGER, logging.INFO, f"PV Forecast today sensor configured successfully: {pv_today_id}")

    if not pv_tomorrow_id:
        ems_log(hass, _LOGGER, logging.ERROR, "PV Forecast tomorrow sensor is not configured in settings!")
    else:
        ems_log(hass, _LOGGER, logging.INFO, f"PV Forecast tomorrow sensor configured successfully: {pv_tomorrow_id}")

    # Log errors or info for Financial tariffs
    if price_buy_mode == PRICE_MODE_FIXED:
        ems_log(hass, _LOGGER, logging.INFO, f"Price buy configured as fixed value: {price_buy_fixed}")
    elif not price_buy_sensor_id:
        ems_log(hass, _LOGGER, logging.ERROR, "Price buy sensor is not configured in settings!")
    else:
        ems_log(hass, _LOGGER, logging.INFO, f"Price buy sensor configured successfully: {price_buy_sensor_id}")

    if price_sell_mode == PRICE_MODE_FIXED:
        ems_log(hass, _LOGGER, logging.INFO, f"Price sell configured as fixed value: {price_sell_fixed}")
    elif not price_sell_sensor_id:
        ems_log(hass, _LOGGER, logging.ERROR, "Price sell sensor is not configured in settings!")
    else:
        ems_log(hass, _LOGGER, logging.INFO, f"Price sell sensor configured successfully: {price_sell_sensor_id}")

    ems_log(hass, _LOGGER, logging.INFO, f"Minimum sell price configured: {min_sell_price}")

    # Log errors or info for Battery optimization sensors
    if not bat_capacity_entity_id:
        ems_log(hass, _LOGGER, logging.INFO, f"Battery capacity entity not set, using fallback: {bat_capacity_fallback} kWh")
    else:
        ems_log(hass, _LOGGER, logging.INFO, f"Battery capacity entity configured successfully: {bat_capacity_entity_id}")

    if not bat_soc_entity_id:
        ems_log(hass, _LOGGER, logging.ERROR, "Battery State of Charge (SOC) entity is not configured in settings!")
    else:
        ems_log(hass, _LOGGER, logging.INFO, f"Battery SOC entity configured successfully: {bat_soc_entity_id}")

    if not bat_cur_power_entity_id:
        ems_log(hass, _LOGGER, logging.WARNING, "Battery current power entity is not configured in settings.")
    else:
        ems_log(hass, _LOGGER, logging.INFO, f"Battery current power entity configured successfully: {bat_cur_power_entity_id}")

    if not bat_voltage_entity_id:
        ems_log(hass, _LOGGER, logging.ERROR, "Battery voltage entity is not configured in settings!")
    else:
        ems_log(hass, _LOGGER, logging.INFO, f"Battery voltage entity configured successfully: {bat_voltage_entity_id}")

    ems_log(hass, _LOGGER, logging.INFO, f"Minimum battery SOC configured: evening={min_bat_soc_evening}%, morning={min_bat_soc_morning}%")

    # Calculate and log battery degradation cost per kWh
    def update_degradation_cost():
        """Fetch capacity and calculate battery degradation cost per kWh."""
        from .const import CONF_BAT_CAPACITY_FALLBACK, DEFAULT_BAT_CAPACITY_FALLBACK
        bat_capacity_fallback = float(entry.options.get(CONF_BAT_CAPACITY_FALLBACK, entry.data.get(CONF_BAT_CAPACITY_FALLBACK, DEFAULT_BAT_CAPACITY_FALLBACK)))
        
        # Start with cached capacity or config fallback
        capacity = hass.data.get(DOMAIN, {}).get("last_known_capacity", bat_capacity_fallback) if bat_capacity_entity_id else bat_capacity_fallback

        if bat_capacity_entity_id:
            cap_state = hass.states.get(bat_capacity_entity_id)
            if cap_state and cap_state.state not in (None, "unknown", "unavailable"):
                try:
                    val = float(cap_state.state)
                    if val > 0.0:
                        unit = cap_state.attributes.get("unit_of_measurement")
                        if unit == "Wh" or val > 100.0:
                            val = val / 1000.0
                        capacity = val
                        
                        # Cache the valid capacity globally
                        if DOMAIN not in hass.data:
                            hass.data[DOMAIN] = {}
                        hass.data[DOMAIN]["last_known_capacity"] = val
                except (ValueError, TypeError):
                    pass

        if capacity <= 0.0 or not bat_capacity_entity_id:
            capacity = bat_capacity_fallback
            if DOMAIN in hass.data:
                hass.data[DOMAIN]["last_known_capacity"] = bat_capacity_fallback

        # Calculate degradation
        degradation = calculate_battery_degradation(bat_price, bat_cycles, capacity)

        # Save to domain data for future use
        if DOMAIN not in hass.data:
            hass.data[DOMAIN] = {}
        hass.data[DOMAIN]["bat_degradation_per_kwh"] = degradation

        # Log the calculated value
        ems_log(
            hass,
            _LOGGER,
            logging.INFO,
            f"Battery degradation calculated: {degradation:.6f} per kWh (Price: {bat_price}, Cycles: {bat_cycles}, Capacity: {capacity:.3f} kWh)"
        )

    # Initial calculation
    update_degradation_cost()

    # Track state changes of capacity entity if configured
    if bat_capacity_entity_id:
        async def _async_capacity_changed_listener(event):
            update_degradation_cost()

        cleanup = async_track_state_change_event(
            hass, [bat_capacity_entity_id], _async_capacity_changed_listener
        )
        entry.async_on_unload(cleanup)

    # Calculate and log buy/sell price sensors
    def update_prices():
        """Fetch and resolve buy/sell prices (sensor, fixed, or hybrid), then save to hass.data."""
        if DOMAIN not in hass.data:
            hass.data[DOMAIN] = {}

        if price_buy_mode == PRICE_MODE_SENSOR:
            existing_buy_tomorrow = hass.data[DOMAIN].get("price_buy_tomorrow", [])
            if any(v != 0.0 for v in existing_buy_tomorrow):
                hass.data[DOMAIN]["price_buy_prev_tomorrow"] = list(existing_buy_tomorrow)

        if price_sell_mode == PRICE_MODE_SENSOR:
            existing_sell_tomorrow = hass.data[DOMAIN].get("price_sell_tomorrow", [])
            if any(v != 0.0 for v in existing_sell_tomorrow):
                hass.data[DOMAIN]["price_sell_prev_tomorrow"] = list(existing_sell_tomorrow)

        buy_state = hass.states.get(price_buy_sensor_id) if (price_buy_mode == PRICE_MODE_SENSOR and price_buy_sensor_id) else None
        sell_state = hass.states.get(price_sell_sensor_id) if (price_sell_mode == PRICE_MODE_SENSOR and price_sell_sensor_id) else None
        prad_state_td = hass.states.get(pradcast_today_sensor_id) if pradcast_today_sensor_id else None
        prad_state_tmr = hass.states.get(pradcast_tomorrow_sensor_id) if pradcast_tomorrow_sensor_id else None

        resolved = resolve_hourly_tariffs(
            buy_mode=price_buy_mode,
            buy_fixed=price_buy_fixed,
            buy_state=buy_state,
            sell_mode=price_sell_mode,
            sell_fixed=price_sell_fixed,
            sell_state=sell_state,
            prad_today_state=prad_state_td,
            prad_tomorrow_state=prad_state_tmr,
            distribution_fee_fallback=distribution_fee_fallback,
            prev_buy_tomorrow=hass.data[DOMAIN].get("price_buy_prev_tomorrow"),
            prev_sell_tomorrow=hass.data[DOMAIN].get("price_sell_prev_tomorrow"),
        )

        if resolved["buy_rollover_used"]:
            ems_log(
                hass, _LOGGER, logging.WARNING,
                "Price buy today attribute missing — using prev-tomorrow snapshot as today (midnight rollover)"
            )
        if resolved["sell_rollover_used"]:
            ems_log(
                hass, _LOGGER, logging.WARNING,
                "Price sell today attribute missing — using prev-tomorrow snapshot as today (midnight rollover)"
            )

        hass.data[DOMAIN]["price_buy_today"] = resolved["buy_today"]
        hass.data[DOMAIN]["price_buy_tomorrow"] = resolved["buy_tomorrow"]
        hass.data[DOMAIN]["price_sell_today"] = resolved["sell_today"]
        hass.data[DOMAIN]["price_sell_tomorrow"] = resolved["sell_tomorrow"]
        hass.data[DOMAIN]["today_prices_source"] = resolved["today_source"]
        hass.data[DOMAIN]["tomorrow_prices_source"] = resolved["tomorrow_source"]
        hass.data[DOMAIN]["tomorrow_is_forecast"] = resolved["tomorrow_is_forecast"]
        hass.data[DOMAIN]["price_tomorrow_has_data"] = resolved["price_tomorrow_has_data"]

        ems_log(
            hass,
            _LOGGER,
            logging.INFO,
            f"Resolved Buy Prices (mode={price_buy_mode}) Today={resolved['buy_today'][:3]}..., "
            f"Tomorrow(has_data={resolved['buy_tomorrow_has_data']})={resolved['buy_tomorrow'][:3]}...; "
            f"Sell Prices (mode={price_sell_mode}) Today={resolved['sell_today'][:3]}..., "
            f"Tomorrow(has_data={resolved['sell_tomorrow_has_data']})={resolved['sell_tomorrow'][:3]}... "
            f"(sources today={resolved['today_source']}, tomorrow={resolved['tomorrow_source']}, forecast={resolved['tomorrow_is_forecast']})"
        )

    # Initial calculation
    update_prices()

    # Track state changes
    price_listeners = []
    if price_buy_sensor_id:
        async def _async_buy_price_changed(event):
            update_prices()
        price_listeners.append(
            async_track_state_change_event(hass, [price_buy_sensor_id], _async_buy_price_changed)
        )

    if price_sell_sensor_id:
        async def _async_sell_price_changed(event):
            update_prices()
        price_listeners.append(
            async_track_state_change_event(hass, [price_sell_sensor_id], _async_sell_price_changed)
        )

    if pradcast_today_sensor_id:
        async def _async_prad_today_changed(event):
            update_prices()
        price_listeners.append(
            async_track_state_change_event(hass, [pradcast_today_sensor_id], _async_prad_today_changed)
        )

    if pradcast_tomorrow_sensor_id:
        async def _async_prad_tomorrow_changed(event):
            update_prices()
        price_listeners.append(
            async_track_state_change_event(hass, [pradcast_tomorrow_sensor_id], _async_prad_tomorrow_changed)
        )

    for cleanup in price_listeners:
        entry.async_on_unload(cleanup)

    entities = []

    load_profile_mode_cfg = options.get(CONF_LOAD_PROFILE_MODE, config.get(CONF_LOAD_PROFILE_MODE, DEFAULT_LOAD_PROFILE_MODE))

    if target_sensor_id:
        entities.append(
            EmsLoadConsumptionSensor(
                entry.entry_id,
                entry.title,
                target_sensor_id,
                statistics_days,
                fallback_consumption,
                elec_boiler_energy_id,
                load_profile_mode_cfg,
            )
        )

    if pv_today_id:
        entities.append(
            EmsPvForecastTodaySensor(
                entry.entry_id,
                entry.title,
                pv_today_id,
                pv_generation_today_id,
                inverter_modes_list_id,
                bat_soc_entity_id,
            )
        )

    if pv_tomorrow_id:
        entities.append(
            EmsPvForecastTomorrowSensor(
                entry.entry_id,
                entry.title,
                pv_tomorrow_id,
            )
        )

    monthly_sellable_sensor = EmsMonthlySellableEnergySensor(
        entry.entry_id,
        entry.title,
        entry,
    )
    try:
        await monthly_sellable_sensor.async_prepare()
    except Exception as _m_err:
        ems_log(hass, _LOGGER, logging.WARNING, f"Monthly export baseline init deferred: {_m_err}")
    hass.data[DOMAIN][entry.entry_id]["monthly_export_tracker"] = monthly_sellable_sensor
    entities.append(monthly_sellable_sensor)

    weekday_baseline_sensor = EmsWeekdayPriceBaselineSensor(
        entry.entry_id,
        entry.title,
        entry,
    )
    hass.data[DOMAIN][entry.entry_id]["weekday_baseline_sensor"] = weekday_baseline_sensor
    entities.append(weekday_baseline_sensor)

    balancing_sensor = EmsDaysSinceLastBalancingSensor(
        entry.entry_id,
        entry.title,
        entry,
    )
    hass.data[DOMAIN][entry.entry_id]["balancing_sensor"] = balancing_sensor
    entities.append(balancing_sensor)

    if bat_soc_entity_id:
        entities.append(
            EmsDpSensor(
                entry.entry_id,
                entry.title,
                entry,
            )
        )
        entities.append(
            EmsSchedulerSensor(
                entry.entry_id,
                entry.title,
                entry,
            )
        )

    has_buy_tariff = (price_buy_mode == PRICE_MODE_FIXED) or bool(price_buy_sensor_id)
    has_sell_tariff = (price_sell_mode == PRICE_MODE_FIXED) or bool(price_sell_sensor_id)
    if total_grid_export_id and total_grid_import_id and target_sensor_id and has_buy_tariff and has_sell_tariff:
        entities.append(
            EmsTodayProfitSensor(
                entry_id=entry.entry_id,
                device_name=entry.title,
                load_consumption_sensor_id=target_sensor_id,
                grid_export_sensor_id=total_grid_export_id,
                grid_import_sensor_id=total_grid_import_id,
                price_buy_sensor_id=price_buy_sensor_id,
                price_sell_sensor_id=price_sell_sensor_id,
                price_buy_fixed=price_buy_fixed if price_buy_mode == PRICE_MODE_FIXED else None,
                price_sell_fixed=price_sell_fixed if price_sell_mode == PRICE_MODE_FIXED else None,
            )
        )
        entities.append(
            EmsRoiSensor(
                entry_id=entry.entry_id,
                device_name=entry.title,
                entry=entry,
            )
        )

    # Always register calibration sensor
    entities.append(
        EmsBoilerCalibrationSensor(
            entry.entry_id,
            entry.title,
        )
    )
    entities.append(
        EmsDiagnosticSensor(
            entry.entry_id,
            entry.title,
            entry,
        )
    )
    if bat_soc_entity_id:
        entities.append(
            EmsBoilerDpSensor(
                entry.entry_id,
                entry.title,
                entry,
            )
        )

    conversion_loss_sensor = EmsConversionLossesTodaySensor(
        entry.entry_id,
        entry.title,
        bat_soc_entity_id,
        bat_capacity_entity_id,
        fallback_capacity=float(entry.options.get(CONF_BAT_CAPACITY_FALLBACK, config.get(CONF_BAT_CAPACITY_FALLBACK, DEFAULT_BAT_CAPACITY_FALLBACK))),
        price_buy_sensor_id=price_buy_sensor_id,
        charge_sensor_id=bat_charge_today_entity_id,
        discharge_sensor_id=bat_discharge_today_entity_id,
        inverter_losses_sensor_id=inverter_losses_today_entity_id,
        fallback_min_soc=float(min_bat_soc_morning if min_bat_soc_morning is not None else 17.0),
        price_buy_fixed=price_buy_fixed if price_buy_mode == PRICE_MODE_FIXED else None,
    )
    entities.append(conversion_loss_sensor)
    entities.append(
        EmsRoundTripEfficiencySensor(
            entry.entry_id,
            entry.title,
            conversion_loss_sensor,
        )
    )
    entities.append(
        EmsConversionLossCostTodaySensor(
            entry.entry_id,
            entry.title,
            conversion_loss_sensor,
        )
    )
    weekly_loss_sensor = EmsWeeklyLossRateSensor(
        entry.entry_id,
        entry.title,
        conversion_loss_sensor,
    )
    conversion_loss_sensor.set_weekly_sensor(weekly_loss_sensor)
    entities.append(weekly_loss_sensor)
    hass.data[DOMAIN][entry.entry_id]["weekly_loss_sensor"] = weekly_loss_sensor

    # Daily energy accounting sensors (PV to battery & Battery to grid)
    pv_to_bat_sensor = EmsPvToBatteryTodaySensor(
        entry.entry_id,
        entry.title,
    )
    entities.append(pv_to_bat_sensor)

    bat_to_grid_sensor = EmsBatteryToGridTodaySensor(
        entry.entry_id,
        entry.title,
    )
    entities.append(bat_to_grid_sensor)

    daily_coordinator = EmsDailyEnergyAccountingCoordinator(
        hass,
        pv_to_bat_sensor,
        bat_to_grid_sensor,
        pv_power_id=options.get(CONF_CURRENT_PV_GENERATION, config.get(CONF_CURRENT_PV_GENERATION)),
        bat_power_id=options.get(CONF_BAT_CUR_POWER_ENTITY, config.get(CONF_BAT_CUR_POWER_ENTITY)),
        load_power_id=options.get(CONF_CURRENT_HOUSE_CONSUMPTION, config.get(CONF_CURRENT_HOUSE_CONSUMPTION)),
        grid_power_id="sensor.inverter_grid_power",
        bat_charge_today_id=options.get(CONF_BAT_CHARGE_TODAY_ENTITY, config.get(CONF_BAT_CHARGE_TODAY_ENTITY)),
        grid_export_today_id="sensor.inverter_today_energy_export",
    )
    daily_coordinator.async_start()
    entry.async_on_unload(daily_coordinator.async_stop)

    max_daily_profit_sensor = EmsMaxDailyProfitSensor(
        entry.entry_id,
        entry.title,
    )
    entities.append(max_daily_profit_sensor)

    appliance_best_time_sensor = EmsApplianceBestTimeSensor(
        entry.entry_id,
        entry.title,
        entry,
    )
    entities.append(appliance_best_time_sensor)

    if entities:
        async_add_entities(entities)


class EmsLoadConsumptionSensor(RestoreSensor, SensorEntity):
    """EMS sensor that tracks today's load consumption and stores weekday profiles."""

    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_has_entity_name = True

    def __init__(
        self,
        entry_id: str,
        device_name: str,
        target_sensor_id: str,
        statistics_days: int,
        fallback_consumption: float,
        boiler_sensor_id: str | None = None,
        load_profile_mode: str = DEFAULT_LOAD_PROFILE_MODE,
    ) -> None:
        """Initialize the load consumption sensor."""
        self._entry_id = entry_id
        self._device_name = device_name
        self._target_sensor_id = target_sensor_id
        self._boiler_sensor_id = boiler_sensor_id
        self._statistics_days = statistics_days
        self._fallback_consumption = fallback_consumption
        self._load_profile_mode = load_profile_mode

        self._attr_name = "Load Consumption"
        self._attr_unique_id = f"{entry_id}_load_consumption"

        # Internal state tracking
        now = dt_util.now()
        self._state: float = 0.0
        self._today_consumption: list[float] = [0.0] * 24
        self._last_total_value: float | None = None
        self._last_hour: int = now.hour
        self._last_day: int = now.day
        self._last_date: str = now.strftime("%Y-%m-%d")

        self._boiler_today_consumption: list[float] = [0.0] * 24
        self._boiler_last_total_value: float | None = None

        # Weekday averages mapping weekday (0-6) -> 24-element list
        self._averages: dict[int, list[float]] = {}
        self._boiler_averages: dict[int, list[float]] = {}
        for weekday in range(7):
            self._averages[weekday] = [self._fallback_consumption] * 24
            self._boiler_averages[weekday] = [0.0] * 24

        self._load_profiles: dict[str, list[float]] = {
            "p50_workday": [self._fallback_consumption] * 24,
            "p85_workday": [self._fallback_consumption] * 24,
            "p50_weekend": [self._fallback_consumption] * 24,
            "p85_weekend": [self._fallback_consumption] * 24,
        }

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
        """Return today's total consumption."""
        return self._state

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes."""
        day_keys = [
            "average_monday",
            "average_tuesday",
            "average_wednesday",
            "average_thursday",
            "average_friday",
            "average_saturday",
            "average_sunday",
        ]

        now = dt_util.now()
        today_weekday = now.weekday()

        is_workday_today = today_weekday < 5
        p50_today = self._load_profiles.get(
            "p50_workday" if is_workday_today else "p50_weekend",
            [self._fallback_consumption] * 24,
        )
        p85_today = self._load_profiles.get(
            "p85_workday" if is_workday_today else "p85_weekend",
            [self._fallback_consumption] * 24,
        )

        attrs = {
            "today": self._today_consumption,
            "average_today": self._averages.get(today_weekday, [self._fallback_consumption] * 24),
            "p50_today": p50_today,
            "p85_today": p85_today,
            "p50_workday": self._load_profiles.get("p50_workday", [self._fallback_consumption] * 24),
            "p85_workday": self._load_profiles.get("p85_workday", [self._fallback_consumption] * 24),
            "p50_weekend": self._load_profiles.get("p50_weekend", [self._fallback_consumption] * 24),
            "p85_weekend": self._load_profiles.get("p85_weekend", [self._fallback_consumption] * 24),
            "configured_profile_mode": self._load_profile_mode,
            "last_total_value": self._last_total_value,
            "last_hour": self._last_hour,
            "last_day": self._last_day,
            "last_date": self._last_date,
        }

        for idx, key in enumerate(day_keys):
            attrs[key] = self._averages.get(idx, [self._fallback_consumption] * 24)

        if self._boiler_sensor_id:
            attrs.update({
                "boiler_today": self._boiler_today_consumption,
                "boiler_average_today": self._boiler_averages.get(today_weekday, [0.0] * 24),
                "boiler_last_total_value": self._boiler_last_total_value,
            })
            for idx, key in enumerate(day_keys):
                attrs[f"boiler_{key}"] = self._boiler_averages.get(idx, [0.0] * 24)

        return attrs

    async def async_added_to_hass(self) -> None:
        """Handle entity registry addition and restore historical states."""
        await super().async_added_to_hass()

        if DOMAIN in self.hass.data and self._entry_id in self.hass.data[DOMAIN]:
            self.hass.data[DOMAIN][self._entry_id]["load_sensor"] = self

        now = dt_util.now()
        today_str = now.strftime("%Y-%m-%d")
        last_state = await self.async_get_last_state()
        if last_state:
            saved_date = _resolve_restored_local_date(last_state, now)
            if saved_date is not None and saved_date != today_str:
                self._state = 0.0
                self._today_consumption = [0.0] * 24
                self._last_total_value = None
                self._last_hour = now.hour
                self._last_day = now.day
                self._last_date = today_str
                self._boiler_today_consumption = [0.0] * 24
                self._boiler_last_total_value = None
            else:
                try:
                    self._state = float(last_state.state)
                except (ValueError, TypeError):
                    self._state = 0.0

                # Restore today's hourly values
                today_attr = last_state.attributes.get("today")
                if isinstance(today_attr, list) and len(today_attr) == 24:
                    self._today_consumption = safe_float_list(today_attr, 0.0)
                else:
                    self._today_consumption = [0.0] * 24

                # Restore tracker helpers
                self._last_total_value = _safe_float(last_state.attributes.get("last_total_value"))
                self._last_hour = _safe_int(last_state.attributes.get("last_hour"), now.hour)
                self._last_day = _safe_int(last_state.attributes.get("last_day"), now.day)
                self._last_date = today_str

                if self._boiler_sensor_id:
                    boiler_today_attr = last_state.attributes.get("boiler_today")
                    if isinstance(boiler_today_attr, list) and len(boiler_today_attr) == 24:
                        self._boiler_today_consumption = safe_float_list(boiler_today_attr, 0.0)
                    else:
                        self._boiler_today_consumption = [0.0] * 24
                    self._boiler_last_total_value = _safe_float(last_state.attributes.get("boiler_last_total_value"))
        else:
            self._state = 0.0
            self._today_consumption = [0.0] * 24
            self._last_hour = now.hour
            self._last_day = now.day
            self._last_date = today_str
            self._boiler_today_consumption = [0.0] * 24
            self._boiler_last_total_value = None

        # Initial fetch of averages from statistics
        await self.async_update_averages()

        # Listener for cumulative sensor changes
        listen_entities = [self._target_sensor_id]
        if self._boiler_sensor_id:
            listen_entities.append(self._boiler_sensor_id)
            
        self.async_on_remove(
            async_track_state_change_event(
                self.hass, listen_entities, self._async_sensor_state_listener
            )
        )

        # Hourly cron trigger (minute=0, second=0) for transitions and daily resets
        self.async_on_remove(
            async_track_time_change(
                self.hass, self._async_hourly_trigger, minute=0, second=0
            )
        )

    async def async_update_averages(self) -> None:
        """Fetch average hourly consumption for each weekday from DB statistics."""
        from .statistics import async_get_average_hourly_consumption, async_get_load_profiles

        ems_log(self.hass, _LOGGER, logging.DEBUG, "Updating EMS weekday average and P50/P85 statistics profiles")
        
        tasks = [
            async_get_average_hourly_consumption(self.hass, self._target_sensor_id, self._statistics_days),
            async_get_load_profiles(self.hass, self._target_sensor_id, self._statistics_days),
        ]
        if self._boiler_sensor_id:
            tasks.append(
                async_get_average_hourly_consumption(self.hass, self._boiler_sensor_id, self._statistics_days)
            )
            
        results = await asyncio.gather(*tasks, return_exceptions=True)
        
        averages = results[0] if not isinstance(results[0], Exception) else None
        load_profiles = results[1] if len(results) > 1 and not isinstance(results[1], Exception) else None
        boiler_averages = results[2] if self._boiler_sensor_id and len(results) > 2 and not isinstance(results[2], Exception) else None

        if load_profiles:
            for key in ("p50_workday", "p85_workday", "p50_weekend", "p85_weekend"):
                prof_list = []
                prof_map = load_profiles.get(key, {})
                for hour in range(24):
                    val = prof_map.get(hour, 0.0)
                    if val <= 0.0:
                        val = self._fallback_consumption
                    prof_list.append(round(val, 4))
                self._load_profiles[key] = prof_list
        else:
            for key in ("p50_workday", "p85_workday", "p50_weekend", "p85_weekend"):
                self._load_profiles[key] = [self._fallback_consumption] * 24

        if averages:
            for weekday in range(7):
                day_avg = []
                for hour in range(24):
                    val = averages.get(weekday, {}).get(hour, 0.0)
                    if val <= 0.0:
                        val = self._fallback_consumption
                    day_avg.append(round(val, 4))
                self._averages[weekday] = day_avg
        else:
            ems_log(self.hass, _LOGGER, logging.DEBUG, "No statistics database records available, using fallback profile")
            for weekday in range(7):
                self._averages[weekday] = [self._fallback_consumption] * 24

        if self._boiler_sensor_id:
            if boiler_averages:
                for weekday in range(7):
                    day_avg = []
                    for hour in range(24):
                        val = boiler_averages.get(weekday, {}).get(hour, 0.0)
                        day_avg.append(round(max(val, 0.0), 4))
                    self._boiler_averages[weekday] = day_avg
            else:
                ems_log(self.hass, _LOGGER, logging.DEBUG, "No boiler statistics available, using zero fallback")
                for weekday in range(7):
                    self._boiler_averages[weekday] = [0.0] * 24

    async def _async_hourly_trigger(self, datetime_now) -> None:
        """Handle transitioning to a new hour and resetting daily parameters at midnight."""
        now = dt_util.now()
        now_date = now.strftime("%Y-%m-%d")

        # Midnight reset check
        if now_date != self._last_date or now.day != self._last_day:
            ems_log(self.hass, _LOGGER, logging.INFO, "EMS load consumption midnight reset triggered")
            self._today_consumption = [0.0] * 24
            self._boiler_today_consumption = [0.0] * 24
            self._last_day = now.day
            self._last_date = now_date
            self._state = 0.0
            # Update averages at the start of a new day
            await self.async_update_averages()
        self._last_hour = now.hour
        self.async_write_ha_state()

    async def _async_sensor_state_listener(self, event) -> None:
        """Track state updates from the target cumulative sensors and calculate hourly deltas."""
        entity_id = event.data.get("entity_id")
        new_state = event.data.get("new_state")
        if new_state is None:
            ems_log(self.hass, _LOGGER, logging.ERROR, f"Sensor state for {entity_id} is None!")
            return

        if new_state.state in (None, "unknown", "unavailable"):
            ems_log(
                self.hass,
                _LOGGER,
                logging.ERROR,
                f"Sensor state for {entity_id} is invalid: {new_state.state}"
            )
            return

        try:
            new_value = float(new_state.state)
        except (ValueError, TypeError) as err:
            ems_log(
                self.hass,
                _LOGGER,
                logging.ERROR,
                f"Could not convert sensor state '{new_state.state}' to float for {entity_id}: {err}"
            )
            return

        # Successfully retrieved value - log as INFO
        ems_log(
            self.hass,
            _LOGGER,
            logging.INFO,
            f"Successfully retrieved value from {entity_id}: {new_value} kWh"
        )

        now = dt_util.now()
        now_date = now.strftime("%Y-%m-%d")

        # Double check midnight transition in case cron lagged
        if now_date != self._last_date or now.day != self._last_day:
            self._today_consumption = [0.0] * 24
            self._boiler_today_consumption = [0.0] * 24
            self._state = 0.0
            self._last_day = now.day
            self._last_date = now_date
            self._last_hour = now.hour
            await self.async_update_averages()

        is_boiler = (entity_id == self._boiler_sensor_id)
        last_val = self._boiler_last_total_value if is_boiler else self._last_total_value

        delta, updated_baseline, should_write = _compute_safe_counter_delta(
            self.hass, entity_id, new_value, last_val
        )
        if delta is None:
            if is_boiler:
                self._boiler_last_total_value = updated_baseline
            else:
                self._last_total_value = updated_baseline
            if should_write:
                if last_val is None:
                    self._last_hour = now.hour
                self.async_write_ha_state()
            return

        current_hour = now.hour

        if is_boiler:
            self._boiler_today_consumption[current_hour] = round(self._boiler_today_consumption[current_hour] + delta, 4)
            self._boiler_last_total_value = updated_baseline
        else:
            self._today_consumption[current_hour] = round(self._today_consumption[current_hour] + delta, 4)
            self._last_total_value = updated_baseline

            # Update the main state (cumulative consumption for today)
            self._state = round(sum(self._today_consumption), 4)

        self._last_hour = current_hour
        self.async_write_ha_state()


class EmsPvForecastTodaySensor(RestoreSensor, SensorEntity):
    """EMS sensor that tracks today's corrected PV forecast."""

    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_has_entity_name = True

    def __init__(
        self,
        entry_id: str,
        device_name: str,
        source_forecast_id: str,
        actual_generation_id: str | None,
        inverter_modes_list_id: str | None = None,
        bat_soc_entity_id: str | None = None,
    ) -> None:
        """Initialize the forecast sensor."""
        self._entry_id = entry_id
        self._device_name = device_name
        self._source_forecast_id = source_forecast_id
        self._actual_generation_id = actual_generation_id
        self._inverter_modes_list_id = inverter_modes_list_id
        self._bat_soc_entity_id = bat_soc_entity_id

        self._attr_name = "PV Forecast Today"
        self._attr_unique_id = f"{entry_id}_pv_forecast_today"
        self.entity_id = "sensor.pv_forecast_today"

        # Internal state
        now = dt_util.now()
        self._state: float = 0.0
        self._baselines: list[float] = [0.0] * 24
        self._forecasts: list[float] = [0.0] * 24
        self._factor: float = 1.0
        self._factor_history: list[float] = []
        self._is_fallback: bool = False
        self._curtail_occurred_today: bool = False
        self._snow_occurred_today: bool = False
        self._last_day: int = now.day
        self._last_date: str = now.strftime("%Y-%m-%d")
        self._actual_today_hourly: list[float] = [0.0] * 24
        self._last_actual_total: float | None = None
        self._factor_threshold: float = 0.5
        self._factor_type: str = "history_avg"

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

    def _is_pv_under_snow(self) -> bool:
        """Return True if pv_under_snow switch is active in storage."""
        if self.hass is None:
            return False
        storage = self.hass.data.get(DOMAIN, {}).get(self._entry_id, {}).get("storage")
        return bool(getattr(storage, "pv_under_snow", False)) if storage else False

    @property
    def native_value(self) -> float:
        """Return today's total forecast energy."""
        return self._state

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes."""
        return {
            "hourly_forecast": self._forecasts,
            "baseline": self._baselines,
            "factor_today": self._factor,
            "factor_history": self._factor_history,
            "source_sensor": self._source_forecast_id,
            "actual_sensor": self._actual_generation_id,
            "forecast_type": "fallback" if self._is_fallback else "forecast",
            "curtail_occurred_today": self._curtail_occurred_today,
            "pv_under_snow": self._is_pv_under_snow(),
            "snow_occurred_today": self._snow_occurred_today,
            "inverter_mode_sensor": self._inverter_modes_list_id,
            "battery_soc_sensor": self._bat_soc_entity_id,
            "actual_today_hourly": self._actual_today_hourly,
            "last_actual_total": self._last_actual_total,
            "last_date": self._last_date,
            "factor_threshold": self._factor_threshold,
            "factor_type": self._factor_type,
        }

    async def async_added_to_hass(self) -> None:
        """Handle entity registry addition and restore historical states."""
        await super().async_added_to_hass()

        now = dt_util.now()
        today_str = now.strftime("%Y-%m-%d")
        last_state = await self.async_get_last_state()
        if last_state:
            try:
                self._state = float(last_state.state)
            except (ValueError, TypeError):
                self._state = 0.0

            factor_attr = last_state.attributes.get("factor_today")
            if factor_attr is not None:
                try:
                    self._factor = float(factor_attr)
                except (ValueError, TypeError):
                    self._factor = 1.0
            else:
                self._factor = 1.0

            factor_history_attr = last_state.attributes.get("factor_history")
            self._factor_history = []
            if isinstance(factor_history_attr, list):
                for x in factor_history_attr:
                    try:
                        self._factor_history.append(float(x))
                    except (ValueError, TypeError):
                        pass

            self._curtail_occurred_today = bool(last_state.attributes.get("curtail_occurred_today", False))
            self._snow_occurred_today = bool(last_state.attributes.get("snow_occurred_today", False))

            actual_hourly_attr = last_state.attributes.get("actual_today_hourly")
            if isinstance(actual_hourly_attr, list) and len(actual_hourly_attr) == 24:
                self._actual_today_hourly = safe_float_list(actual_hourly_attr, 0.0)
            else:
                self._actual_today_hourly = [0.0] * 24

            self._last_actual_total = _safe_float(last_state.attributes.get("last_actual_total"))
            saved_date = _resolve_restored_local_date(last_state, now)
            if saved_date is not None and saved_date != today_str:
                self._last_date = saved_date
                self._last_day = -1
                self._state = 0.0
            else:
                self._last_date = today_str
                self._last_day = now.day
        else:
            self._state = 0.0
            self._factor = 1.0
            self._factor_history = []
            self._curtail_occurred_today = False
            self._snow_occurred_today = False
            self._actual_today_hourly = [0.0] * 24
            self._last_actual_total = None
            self._last_date = today_str
            self._last_day = now.day

        # Apply midnight transition immediately on cross-day restart even if forecast source is not ready yet
        self._handle_midnight_transition(now)

        # Update initial forecast
        self._update_forecast()

        # Track forecast source changes
        self.async_on_remove(
            async_track_state_change_event(
                self.hass, [self._source_forecast_id], self._async_update_listener
            )
        )

        # Track actual generation changes if configured
        if self._actual_generation_id:
            self.async_on_remove(
                async_track_state_change_event(
                    self.hass, [self._actual_generation_id], self._async_update_listener
                )
            )

        # Track inverter mode changes if configured
        if self._inverter_modes_list_id:
            self.async_on_remove(
                async_track_state_change_event(
                    self.hass, [self._inverter_modes_list_id], self._async_update_listener
                )
            )

        # Track battery SOC changes if configured
        if self._bat_soc_entity_id:
            self.async_on_remove(
                async_track_state_change_event(
                    self.hass, [self._bat_soc_entity_id], self._async_update_listener
                )
            )

        # Hourly trigger to update elapsed hours and handle midnight transitions
        self.async_on_remove(
            async_track_time_change(
                self.hass, self._async_hourly_trigger, minute=0, second=0
            )
        )

        # Listen for reset event
        self.async_on_remove(
            self.hass.bus.async_listen("ems_reset_pv_factor", self._handle_reset_pv_factor)
        )

        @callback
        def _handle_snow_update(event) -> None:
            self._update_forecast()
            self.async_write_ha_state()

        self.async_on_remove(
            self.hass.bus.async_listen("ems_pv_snow_updated", _handle_snow_update)
        )

    @callback
    def _handle_reset_pv_factor(self, event) -> None:
        """Reset PV forecast Layer 2 factor and history back to 1.0."""
        self._factor = 1.0
        self._factor_history = [1.0] * 7
        self._factor_type = "history_avg"
        _LOGGER.info("PV Forecast Today: PV factor reset requested. History and today's factor set to 1.0")
        self._update_forecast()
        self.async_write_ha_state()

    def _handle_midnight_transition(self, now) -> None:
        """Handle transitioning internal trackers at midnight."""
        now_date = now.strftime("%Y-%m-%d")
        if now_date != self._last_date or now.day != self._last_day:
            if self._factor is not None and not self._snow_occurred_today:
                self._factor_history.append(self._factor)
                self._factor_history = self._factor_history[-7:]
            self._curtail_occurred_today = False
            self._snow_occurred_today = self._is_pv_under_snow()
            self._actual_today_hourly = [0.0] * 24
            self._last_actual_total = None
            self._last_day = now.day
            self._last_date = now_date

    def _update_forecast(self) -> None:
        """Calculate probabilistic baseline and apply Layer 2 corrective factor with curtailment check."""
        state_obj = self.hass.states.get(self._source_forecast_id)
        if not state_obj:
            ems_log(self.hass, _LOGGER, logging.ERROR, f"Source PV forecast sensor {self._source_forecast_id} not found!")
            return

        now = dt_util.now()
        self._baselines, self._is_fallback = parse_solcast_forecast(self.hass, state_obj, now.date())

        current_hour = now.hour

        # Midnight transition check
        self._handle_midnight_transition(now)

        # Get actual today generation
        actual_today = 0.0
        if self._actual_generation_id:
            gen_state = self.hass.states.get(self._actual_generation_id)
            if gen_state and gen_state.state not in (None, "unknown", "unavailable"):
                try:
                    actual_today = float(gen_state.state)
                except (ValueError, TypeError):
                    pass

        # Check if curtailment is active in the current inverter mode and battery SOC >= calibration_limit_soc
        curtail_active = False
        if self._inverter_modes_list_id:
            mode_state = self.hass.states.get(self._inverter_modes_list_id)
            if mode_state and mode_state.state not in (None, "unknown", "unavailable"):
                try:
                    from .const import INVERTER_MODES
                    mode_config = INVERTER_MODES.get(mode_state.state)
                    if mode_config and mode_config.curtail_pv:
                        soc = 0.0
                        if self._bat_soc_entity_id:
                            soc_state = self.hass.states.get(self._bat_soc_entity_id)
                            if soc_state and soc_state.state not in (None, "unknown", "unavailable"):
                                try:
                                    soc = float(soc_state.state)
                                except (ValueError, TypeError):
                                    pass
                        # Ограничение генерации действительно только если текущий SOC >= порога калибровки режима
                        if soc >= mode_config.calibration_limit_soc:
                            curtail_active = True
                except Exception as err:
                    ems_log(self.hass, _LOGGER, logging.ERROR, f"Error checking inverter mode curtail_pv: {err}")

        if curtail_active:
            self._curtail_occurred_today = True

        snow_now = self._is_pv_under_snow()
        if snow_now:
            self._snow_occurred_today = True

        # Only update Layer 2 factor if curtailment/snow has not occurred today
        if not self._curtail_occurred_today and not self._snow_occurred_today:
            # Sum baseline from hour 0 to current_hour - 1
            baseline_elapsed = sum(self._baselines[0:current_hour])

            # Calculate actual generation of elapsed hours (excluding the current hour)
            actual_elapsed = max(0.0, actual_today - self._actual_today_hourly[current_hour])

            # Calculate dynamic threshold for morning noise (proportionate to total daily baseline, clamped between 0.5 and 3.0 kWh)
            total_baseline = sum(self._baselines) if self._baselines else 0.0
            self._factor_threshold = max(0.5, min(3.0, 0.1 * total_baseline))

            # Calculate Layer 2 corrective factor (safeguard against division by zero and morning noise)
            if baseline_elapsed > self._factor_threshold:
                self._factor = max(0.3, min(actual_elapsed / baseline_elapsed, 1.5))
                self._factor_type = "live"
            else:
                self._factor_type = "history_avg"
                if self._factor_history:
                    avg_factor = sum(self._factor_history) / len(self._factor_history)
                    self._factor = max(0.3, min(avg_factor, 1.5))
                else:
                    self._factor = 1.0

        # Apply factor (or 0.0 when panels are under snow) to remaining hours of today
        new_forecasts = []
        for h in range(24):
            if h >= current_hour:
                new_forecasts.append(0.0 if snow_now else round(self._baselines[h] * self._factor, 4))
            else:
                new_forecasts.append(self._baselines[h])

        self._forecasts = new_forecasts

        # Calculate total state: actual elapsed + corrected remaining (if actual data is available)
        if sum(self._actual_today_hourly) > 0.0:
            self._state = round(sum(self._actual_today_hourly[0:current_hour]) + sum(self._forecasts[current_hour:]), 4)
        else:
            self._state = round(sum(self._forecasts), 4)

        # Get actual_elapsed for logging
        actual_elapsed = max(0.0, actual_today - self._actual_today_hourly[current_hour]) if not self._curtail_occurred_today else 0.0

        ems_log(
            self.hass,
            _LOGGER,
            logging.INFO,
            f"Updated Today's PV Forecast: {self._state} kWh (Factor: {self._factor:.3f}, Curtail: {self._curtail_occurred_today}, Actual Today: {actual_today} kWh, Elapsed Actual: {actual_elapsed:.3f} kWh)"
        )

    async def _async_update_listener(self, event) -> None:
        """Handle state change event from source, actual generation, mode or SOC sensors."""
        entity_id = event.data.get("entity_id")
        new_state = event.data.get("new_state")

        # Double check midnight transition in case cron lagged
        now = dt_util.now()
        self._handle_midnight_transition(now)

        if entity_id == self._actual_generation_id and new_state is not None:
            if new_state.state not in (None, "unknown", "unavailable"):
                try:
                    new_value = float(new_state.state)
                    current_hour = now.hour
                    delta, updated_baseline, _ = _compute_safe_counter_delta(
                        self.hass,
                        entity_id,
                        new_value,
                        self._last_actual_total,
                        max_step_kwh=15.0,
                    )
                    self._last_actual_total = updated_baseline
                    if delta is not None:
                        self._actual_today_hourly[current_hour] = round(
                            self._actual_today_hourly[current_hour] + delta, 4
                        )
                except (ValueError, TypeError):
                    pass

        self._update_forecast()
        self.async_write_ha_state()

    async def _async_hourly_trigger(self, datetime_now) -> None:
        """Recalculate forecast on hourly transitions and handle midnight transitions."""
        now = dt_util.now()
        self._handle_midnight_transition(now)
        self._update_forecast()
        self.async_write_ha_state()


class EmsPvForecastTomorrowSensor(SensorEntity):
    """EMS sensor that tracks tomorrow's PV forecast."""

    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_has_entity_name = True

    def __init__(
        self,
        entry_id: str,
        device_name: str,
        source_forecast_id: str,
    ) -> None:
        """Initialize the forecast sensor."""
        self._entry_id = entry_id
        self._device_name = device_name
        self._source_forecast_id = source_forecast_id

        self._attr_name = "PV Forecast Tomorrow"
        self._attr_unique_id = f"{entry_id}_pv_forecast_tomorrow"
        self.entity_id = "sensor.pv_forecast_tomorrow"

        # Internal state
        self._state: float = 0.0
        self._baselines: list[float] = [0.0] * 24
        self._forecasts: list[float] = [0.0] * 24
        self._factor: float = 1.0
        self._is_fallback: bool = False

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

    def _is_pv_under_snow(self) -> bool:
        """Return True if pv_under_snow switch is active in storage."""
        if self.hass is None:
            return False
        storage = self.hass.data.get(DOMAIN, {}).get(self._entry_id, {}).get("storage")
        return bool(getattr(storage, "pv_under_snow", False)) if storage else False

    @property
    def native_value(self) -> float:
        """Return tomorrow's total forecast energy."""
        return self._state

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes."""
        return {
            "hourly_forecast": self._forecasts,
            "baseline": self._baselines,
            "factor_today": self._factor,
            "source_sensor": self._source_forecast_id,
            "pv_under_snow": self._is_pv_under_snow(),
            "forecast_type": "fallback" if self._is_fallback else "forecast",
        }

    async def async_added_to_hass(self) -> None:
        """Handle entity registry addition."""
        await super().async_added_to_hass()

        self._update_forecast()

        # Track forecast source changes
        self.async_on_remove(
            async_track_state_change_event(
                self.hass, [self._source_forecast_id], self._async_update_listener
            )
        )

        # Track today's forecast changes to dynamically update tomorrow's scaling factor
        self.async_on_remove(
            async_track_state_change_event(
                self.hass, ["sensor.pv_forecast_today"], self._async_today_sensor_changed
            )
        )

        # Hourly trigger to keep updated if needed
        self.async_on_remove(
            async_track_time_change(
                self.hass, self._async_hourly_trigger, minute=0, second=0
            )
        )

        @callback
        def _handle_snow_update(event) -> None:
            self._update_forecast()
            self.async_write_ha_state()

        self.async_on_remove(
            self.hass.bus.async_listen("ems_pv_snow_updated", _handle_snow_update)
        )

    def _update_forecast(self) -> None:
        """Calculate probabilistic baseline for tomorrow and apply today's Layer 2 factor."""
        state_obj = self.hass.states.get(self._source_forecast_id)
        if not state_obj:
            ems_log(self.hass, _LOGGER, logging.ERROR, f"Source PV forecast sensor {self._source_forecast_id} not found!")
            return

        now = dt_util.now()
        tomorrow_date = (now + timedelta(days=1)).date()
        self._baselines, self._is_fallback = parse_solcast_forecast(self.hass, state_obj, tomorrow_date)

        factor = 1.0
        today_state = self.hass.states.get("sensor.pv_forecast_today")
        if today_state:
            factor_history = today_state.attributes.get("factor_history")
            if isinstance(factor_history, list) and factor_history:
                try:
                    history_floats = [float(x) for x in factor_history if x is not None]
                    if history_floats:
                        factor = sum(history_floats) / len(history_floats)
                    else:
                        factor_attr = today_state.attributes.get("factor_today")
                        if factor_attr is not None:
                            factor = float(factor_attr)
                except (ValueError, TypeError):
                    pass
            else:
                factor_attr = today_state.attributes.get("factor_today")
                if factor_attr is not None:
                    try:
                        factor = float(factor_attr)
                    except (ValueError, TypeError):
                        pass

        self._factor = max(0.3, min(factor, 1.5))
        if self._is_pv_under_snow():
            self._forecasts = [0.0] * 24
            self._state = 0.0
        else:
            self._forecasts = [round(val * self._factor, 4) for val in self._baselines]
            self._state = round(sum(self._forecasts), 4)

        ems_log(
            self.hass,
            _LOGGER,
            logging.INFO,
            f"Updated Tomorrow's PV Forecast: {self._state} kWh (Factor: {factor:.3f}, Base Total: {sum(self._baselines):.3f} kWh)"
        )

    async def _async_update_listener(self, event) -> None:
        """Handle state change event from source sensor."""
        self._update_forecast()
        self.async_write_ha_state()

    async def _async_today_sensor_changed(self, event) -> None:
        """Handle state change event from today's PV forecast sensor."""
        new_state = event.data.get("new_state")
        if new_state is None or new_state.state in (None, "unknown", "unavailable"):
            return

        factor = 1.0
        factor_history = new_state.attributes.get("factor_history")
        if isinstance(factor_history, list) and factor_history:
            try:
                history_floats = [float(x) for x in factor_history if x is not None]
                if history_floats:
                    factor = sum(history_floats) / len(history_floats)
                else:
                    factor_attr = new_state.attributes.get("factor_today")
                    if factor_attr is not None:
                        factor = float(factor_attr)
            except (ValueError, TypeError):
                pass
        else:
            factor_attr = new_state.attributes.get("factor_today")
            if factor_attr is not None:
                try:
                    factor = float(factor_attr)
                except (ValueError, TypeError):
                    return
            else:
                return

        factor = max(0.3, min(factor, 1.5))

        # Avoid updating if factor hasn't changed (saves DB writes and spams)
        if abs(self._factor - factor) < 0.0001:
            return

        self._update_forecast()
        self.async_write_ha_state()

    async def _async_hourly_trigger(self, datetime_now) -> None:
        """Recalculate forecast on hourly transitions."""
        self._update_forecast()
        self.async_write_ha_state()


class EmsDpSensor(SensorEntity):
    """EMS Dynamic Programming Strategy Sensor."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    SOC_HYSTERESIS = SOC_HYSTERESIS

    def __init__(self, entry_id: str, device_name: str, entry: ConfigEntry) -> None:
        """Initialize the DP strategy sensor."""
        self._entry_id = entry_id
        self._device_name = device_name
        self._entry = entry
        self._attr_name = "DP Strategy"
        self._attr_unique_id = f"{entry_id}_dp_strategy"
        self.entity_id = "sensor.dp"

        # State and attributes
        self._state: str = "idle"
        self._charge_hours: list[dict] = []
        self._discharge_hours: list[dict] = []
        self._pv_charge_hours: list[dict] = []
        self._self_consume_hours: list[dict] = []
        self._paid_import_hours: list[dict] = []
        self._solar_export_hours: list[dict] = []
        self._schedule: list[dict] = []
        self._stats: dict = {}
        self._error_msg: str | None = None
        self._last_known_capacity: float = 15.0

        # Throttling/hysteresis helpers
        self._last_calc_time: datetime | None = None
        self._last_calc_soc: float | None = None
        self._last_calc_pv_today: float | None = None
        self._last_calc_pv_tomorrow: float | None = None
        self._calc_duration: float | None = None
        self._reactive_debounce_time: datetime | None = None
        self._vacation_mode: bool = False
        self._boiler_average_budget_today: float = 0.0
        self._boiler_average_profile_today: list[float] = [0.0] * 24
        self._boiler_average_budget_tomorrow: float = 0.0
        self._boiler_average_profile_tomorrow: list[float] = [0.0] * 24
        self._boiler_expected_consumption_today: float = 0.0
        self._boiler_expected_consumption_tomorrow: float = 0.0
        self._curtailed_pv_today: float = 0.0
        self._curtailed_pv_tomorrow: float = 0.0
        self._last_hour_action: str | None = None
        self._last_action_hour: int = -1
        self._monthly_limit_snapshot: dict[str, Any] = {}
        self._temp_scaling_info: dict[str, Any] = {}
        self._cached_hist_avg_temp: float | None = None
        self._cached_hist_temp_ts: datetime | None = None
        self._cached_tomorrow_temp: float | None = None
        self._cached_tomorrow_temp_ts: datetime | None = None
        self._cached_hist_hourly_temps: dict[int, float] = {}
        self._cached_fcst_hourly_temps: dict = {}
        self._cached_fcst_daily_temps: dict = {}
        self._midnight_timer_unsub: Any = None
        self._last_dp_buy_prices: list[float] | None = None
        self._last_dp_sell_prices: list[float] | None = None
        self._strategy_lock = asyncio.Lock()
        self._strategy_gen: int = 0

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
    def native_value(self) -> str:
        """Return recommended action for current hour."""
        return self._state

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes."""
        storage = self.hass.data[DOMAIN][self._entry_id]["storage"]
        return {
            "charge_hours": self._charge_hours,
            "discharge_hours": self._discharge_hours,
            "pv_charge_hours": self._pv_charge_hours,
            "self_consume_hours": self._self_consume_hours,
            "paid_import_hours": self._paid_import_hours,
            "solar_export_hours": self._solar_export_hours,
            "schedule": self._schedule,
            "stats": self._stats,
            "error": self._error_msg,
            "last_calculation": self._last_calc_time.isoformat() if self._last_calc_time else None,
            "calculation_duration": self._calc_duration,
            "overrides": storage.get_overrides(),
            "boiler_overrides": storage.get_boiler_overrides() if hasattr(storage, "get_boiler_overrides") else {},
            "vacation_mode": self._vacation_mode,
            "boiler_average_budget_today": self._boiler_average_budget_today,
            "boiler_average_profile_today": self._boiler_average_profile_today,
            "boiler_average_budget_tomorrow": self._boiler_average_budget_tomorrow,
            "boiler_average_profile_tomorrow": self._boiler_average_profile_tomorrow,
            "boiler_expected_consumption_today": self._boiler_expected_consumption_today,
            "boiler_expected_consumption_tomorrow": self._boiler_expected_consumption_tomorrow,
            "curtailed_pv_today": self._curtailed_pv_today,
            "curtailed_pv_tomorrow": self._curtailed_pv_tomorrow,
            "limit_export_to_monthly_pv": self._monthly_limit_snapshot.get("limit_enabled", False),
            "monthly_pv_kwh": self._monthly_limit_snapshot.get("monthly_pv_kwh"),
            "monthly_export_kwh": self._monthly_limit_snapshot.get("monthly_export_kwh"),
            "monthly_export_remaining_kwh": self._monthly_limit_snapshot.get("remaining_kwh"),
            "monthly_export_safety_margin_kwh": self._monthly_limit_snapshot.get("safety_margin_kwh"),
            "monthly_export_limit_reached": self._monthly_limit_snapshot.get("limit_reached", False),
            "temp_factor_today": self._temp_scaling_info.get("factor_today", 1.0),
            "temp_factor_tomorrow": self._temp_scaling_info.get("factor_tomorrow", 1.0),
            "hist_avg_temp": self._temp_scaling_info.get("hist_avg_temp"),
            "outside_temp_now": self._temp_scaling_info.get("outside_temp_now"),
            "forecast_temp_tomorrow": self._temp_scaling_info.get("forecast_temp_tomorrow"),
            "temp_factors_today": self._temp_scaling_info.get("factors_today"),
            "temp_factors_tomorrow": self._temp_scaling_info.get("factors_tomorrow"),
            "hist_hourly_temps": self._temp_scaling_info.get("hist_hourly_temps"),
            "fcst_hourly_temps_today": self._temp_scaling_info.get("fcst_hourly_temps_today"),
            "fcst_hourly_temps_tomorrow": self._temp_scaling_info.get("fcst_hourly_temps_tomorrow"),
        }

    async def async_added_to_hass(self) -> None:
        """Handle entity registry addition."""
        await super().async_added_to_hass()

        self.hass.data.setdefault(DOMAIN, {}).setdefault(self._entry_id, {})["dp_sensor"] = self

        # Initial calculation
        await self.async_update_strategy(force=True)

        # Recalculate on every hour transition
        self.async_on_remove(
            async_track_time_change(
                self.hass, self._async_hourly_trigger, minute=0, second=0
            )
        )

        # Listen to manual heating cycle updates
        async def handle_manual_heating_update(event):
            self.async_write_ha_state()

        self.async_on_remove(
            self.hass.bus.async_listen("ems_manual_heating_updated", handle_manual_heating_update)
        )

        config = self._entry.data
        options = self._entry.options
        price_buy_mode = options.get(CONF_PRICE_BUY_MODE, config.get(CONF_PRICE_BUY_MODE, DEFAULT_PRICE_MODE))
        price_sell_mode = options.get(CONF_PRICE_SELL_MODE, config.get(CONF_PRICE_SELL_MODE, DEFAULT_PRICE_MODE))
        price_buy_sensor_id = None if price_buy_mode == PRICE_MODE_FIXED else options.get(CONF_PRICE_BUY_SENSOR, config.get(CONF_PRICE_BUY_SENSOR))
        price_sell_sensor_id = None if price_sell_mode == PRICE_MODE_FIXED else options.get(CONF_PRICE_SELL_SENSOR, config.get(CONF_PRICE_SELL_SENSOR))
        bat_soc_entity_id = options.get(CONF_BAT_SOC_ENTITY, config.get(CONF_BAT_SOC_ENTITY))
        total_load_consumption_id = options.get(CONF_TOTAL_LOAD_CONSUMPTION, config.get(CONF_TOTAL_LOAD_CONSUMPTION))

        # Recalculate on SOC changes with throttling
        if bat_soc_entity_id:
            self.async_on_remove(
                async_track_state_change_event(
                    self.hass, [bat_soc_entity_id], self._async_soc_listener
                )
            )

        # Listen for tariff, consumption and forecast changes
        generic_listeners = []
        vacation_entity_id = options.get(CONF_VACATION_MODE_ENTITY, config.get(CONF_VACATION_MODE_ENTITY))
        if vacation_entity_id:
            generic_listeners.append(vacation_entity_id)
        if price_buy_sensor_id:
            generic_listeners.append(price_buy_sensor_id)
        if price_sell_sensor_id:
            generic_listeners.append(price_sell_sensor_id)
        if total_load_consumption_id:
            generic_listeners.append(total_load_consumption_id)
        pradcast_tmr_id = options.get(CONF_PRADCAST_TOMORROW_SENSOR, config.get(CONF_PRADCAST_TOMORROW_SENSOR))
        if pradcast_tmr_id:
            generic_listeners.append(pradcast_tmr_id)
        generic_listeners.extend([
            "sensor.pv_forecast_today",
            "sensor.pv_forecast_tomorrow",
            "sensor.boiler_dp"
        ])

        self.async_on_remove(
            async_track_state_change_event(
                self.hass, generic_listeners, self._async_generic_listener
            )
        )

        # Listen for manual override updates
        self.async_on_remove(
            self.hass.bus.async_listen("ems_schedule_updated", self._async_force_update)
        )
        self.async_on_remove(
            self.hass.bus.async_listen("ems_monthly_export_updated", self._async_monthly_export_updated)
        )

    async def async_will_remove_from_hass(self) -> None:
        """Cancel pending timers before entity removal."""
        if self._midnight_timer_unsub is not None:
            self._midnight_timer_unsub()
            self._midnight_timer_unsub = None
        if getattr(self, "hass", None) is not None:
            entry_bus = self.hass.data.get(DOMAIN, {}).get(self._entry_id)
            if isinstance(entry_bus, dict) and entry_bus.get("dp_sensor") is self:
                entry_bus.pop("dp_sensor", None)
        await super().async_will_remove_from_hass()

    async def _async_hourly_trigger(self, datetime_now) -> None:
        """Handle hourly recalculation (with 60s midnight pause for price rollover)."""
        now = dt_util.now()
        storage = self.hass.data[DOMAIN][self._entry_id]["storage"]
        storage.cleanup_old_dates(now.strftime("%Y-%m-%d"))

        if now.hour == 0 and now.minute == 0:
            ems_log(
                self.hass,
                _LOGGER,
                logging.INFO,
                "EMS DP: midnight detected — pausing 60s for price sensor rollover",
            )
            if self._midnight_timer_unsub is not None:
                self._midnight_timer_unsub()
                self._midnight_timer_unsub = None

            async def _run_after_midnight_pause(_now) -> None:
                self._midnight_timer_unsub = None
                ems_log(self.hass, _LOGGER, logging.INFO, "EMS DP: midnight 60s pause elapsed — forcing recalculation")
                await self.async_update_strategy(force=True)

            self._midnight_timer_unsub = async_call_later(self.hass, 60, _run_after_midnight_pause)
            return

        ems_log(self.hass, _LOGGER, logging.DEBUG, "EMS DP: hourly recalculation triggered")
        await self.async_update_strategy(force=True)

    async def _async_force_update(self, event) -> None:
        """Force recalculation when overrides change."""
        ems_log(self.hass, _LOGGER, logging.DEBUG, "EMS DP trigger: manual overrides changed")
        await self.async_update_strategy(force=True)

    async def _async_monthly_export_updated(self, event) -> None:
        """Recalculate DP when monthly PV export quota changes significantly or crosses zero."""
        ems_log(self.hass, _LOGGER, logging.DEBUG, "EMS DP trigger: monthly export budget updated")
        await self.async_update_strategy(force=True)

    async def _async_generic_listener(self, event) -> None:
        """Handle changes in generic sensors immediately."""
        entity_id = event.data.get("entity_id")
        new_state = event.data.get("new_state")
        old_state = event.data.get("old_state")

        ems_log(
            self.hass,
            _LOGGER,
            logging.DEBUG,
            "EMS DP generic listener: entity_id=%s old=%s new=%s",
            entity_id,
            old_state.state if old_state else "None",
            new_state.state if new_state else "None",
        )

        if new_state:
            # Check if it's a PV forecast update and compare with 5% threshold
            if entity_id in ("sensor.pv_forecast_today", "sensor.pv_forecast_tomorrow"):
                try:
                    new_val = float(new_state.state)
                except (ValueError, TypeError):
                    new_val = 0.0
                
                last_val = (
                    self._last_calc_pv_today 
                    if entity_id == "sensor.pv_forecast_today" 
                    else self._last_calc_pv_tomorrow
                )
                
                if last_val is not None:
                    if last_val == 0.0 and new_val == 0.0:
                        change_pct = 0.0
                    elif last_val == 0.0:
                        change_pct = 1.0
                    else:
                        change_pct = abs(new_val - last_val) / last_val
                    
                    if change_pct < 0.05:
                        ems_log(
                            self.hass,
                            _LOGGER,
                            logging.DEBUG,
                            f"EMS DP: PV forecast update from {entity_id} ignored (change {change_pct * 100:.1f}% < 5%)"
                        )
                        return

            # Break feedback loop: if the event comes from sensor.boiler_dp, only
            # trigger if the schedule content (planning fields) has actually changed.
            # sensor.boiler_dp always re-writes last_calculation/calculation_duration,
            # so attribute-level changes alone must NOT re-trigger sensor.dp.
            if entity_id == "sensor.boiler_dp":
                now_dt = dt_util.now()
                if self._last_calc_time is not None and (now_dt - self._last_calc_time).total_seconds() < 90:
                    ems_log(
                        self.hass,
                        _LOGGER,
                        logging.DEBUG,
                        "EMS DP: cross-trigger from sensor.boiler_dp debounced (< 90s since last calc)"
                    )
                    return

                def _boiler_sched_key(slot):
                    if not isinstance(slot, dict):
                        return ()
                    return (
                        slot.get("date"),
                        slot.get("hour"),
                        slot.get("mode"),
                        safe_round(slot.get("energy"), 4),
                    )

                old_sched = (
                    old_state.attributes.get("schedule")
                    if old_state is not None
                    else None
                )
                new_sched = new_state.attributes.get("schedule")

                if old_sched is not None and isinstance(old_sched, list) and isinstance(new_sched, list):
                    if [_boiler_sched_key(s) for s in old_sched] == [_boiler_sched_key(s) for s in new_sched]:
                        ems_log(
                            self.hass,
                            _LOGGER,
                            logging.DEBUG,
                            "EMS DP: boiler_dp schedule unchanged — skipping re-calculation"
                        )
                        return

            was_invalid = not old_state or old_state.state in (None, "unknown", "unavailable")
            is_valid = new_state.state not in (None, "unknown", "unavailable")
            
            # Check if current plan has only 0.0 prices but now we have parsed prices
            has_no_prices_in_plan = not any(slot.get("buy_price", 0.0) for slot in self._schedule)
            buy_prices_today = self.hass.data.get(DOMAIN, {}).get("price_buy_today", [])
            has_prices_now = any(buy_prices_today)

            # Check if tomorrow prices just arrived OR official Pstryk prices replaced PradCast forecast
            from datetime import timedelta
            tomorrow_date_str = (dt_util.now() + timedelta(days=1)).strftime("%Y-%m-%d")
            plan_has_tomorrow = any(slot.get("date") == tomorrow_date_str for slot in self._schedule)
            has_tomorrow_prices = bool(self.hass.data.get(DOMAIN, {}).get("price_tomorrow_has_data", False))
            tomorrow_source = self.hass.data.get(DOMAIN, {}).get("tomorrow_prices_source")
            tomorrow_is_fcst_now = bool(
                self.hass.data.get(DOMAIN, {}).get("tomorrow_is_forecast", tomorrow_source == "pradcast_forecast")
            )

            tomorrow_prices_just_arrived = has_tomorrow_prices and (
                not plan_has_tomorrow
                or (getattr(self, "_tomorrow_is_forecast", False) and not tomorrow_is_fcst_now and tomorrow_source in ("pstryk", "fixed"))
            )

            sell_prices_today = self.hass.data.get(DOMAIN, {}).get("price_sell_today", [])
            is_price_entity = entity_id in (
                self._entry.options.get(CONF_PRICE_BUY_SENSOR, self._entry.data.get(CONF_PRICE_BUY_SENSOR)),
                self._entry.options.get(CONF_PRICE_SELL_SENSOR, self._entry.data.get(CONF_PRICE_SELL_SENSOR)),
            )
            prices_changed = False
            if is_price_entity and is_valid:
                if (
                    self._last_dp_buy_prices is None
                    or list(buy_prices_today) != self._last_dp_buy_prices
                    or list(sell_prices_today) != self._last_dp_sell_prices
                ):
                    prices_changed = True
                    if self._midnight_timer_unsub is not None:
                        self._midnight_timer_unsub()
                        self._midnight_timer_unsub = None

            force = (
                (was_invalid and is_valid)
                or (has_no_prices_in_plan and has_prices_now)
                or tomorrow_prices_just_arrived
                or prices_changed
            )
            
            ems_log(
                self.hass,
                _LOGGER,
                logging.DEBUG,
                "EMS DP trigger: update from %s (force=%s)",
                entity_id,
                force,
            )
            await self.async_update_strategy(force=force)

    async def _async_soc_listener(self, event) -> None:
        """Handle SOC updates with 2% change or 10 min throttle."""
        new_state = event.data.get("new_state")
        if not new_state or new_state.state in (None, "unknown", "unavailable"):
            return

        try:
            soc = float(new_state.state)
        except (ValueError, TypeError):
            return

        now = dt_util.now()
        if (
            self._last_calc_time is None
            or self._last_calc_soc is None
            or abs(soc - self._last_calc_soc) >= 2.0
            or (now - self._last_calc_time).total_seconds() > 600
        ):
            ems_log(
                self.hass,
                _LOGGER,
                logging.DEBUG,
                f"EMS DP trigger: SOC changed to {soc}% (last calculated: {self._last_calc_soc}%)"
            )
            await self.async_update_strategy()

    async def async_update_strategy(self, force: bool = False) -> None:
        """Gather states and call DP execution inside executor pool."""
        now = dt_util.now()

        # Midnight 60s guard: skip non-forced triggers in the first minute of the day
        if not force and now.hour == 0 and now.minute == 0:
            ems_log(
                self.hass,
                _LOGGER,
                logging.DEBUG,
                "EMS DP: skipping non-forced update during midnight 60s price rollover window",
            )
            return

        # Debounce/cooldown check
        if not force and self._reactive_debounce_time is not None:
            cooldown_rem = (now - self._reactive_debounce_time).total_seconds()
            if cooldown_rem < 60:
                ems_log(
                    self.hass,
                    _LOGGER,
                    logging.DEBUG,
                    f"EMS DP: update debounced (cooldown: {60 - cooldown_rem:.1f}s remaining)"
                )
                return

        self._strategy_gen += 1
        my_gen = self._strategy_gen
        async with self._strategy_lock:
            if my_gen != self._strategy_gen:
                return
            await self._async_update_strategy_locked(force=force, my_gen=my_gen)

    async def _async_update_strategy_locked(self, force: bool, my_gen: int) -> None:
        """Execute strategy calculation serialized under _strategy_lock."""
        now = dt_util.now()
        start_time = time.perf_counter()

        try:
            config = self._entry.data
            options = self._entry.options
            storage = self.hass.data[DOMAIN][self._entry_id]["storage"]

            # 1. Validate mandatory configuration keys are present
            price_buy_mode = options.get(CONF_PRICE_BUY_MODE, config.get(CONF_PRICE_BUY_MODE, DEFAULT_PRICE_MODE))
            price_sell_mode = options.get(CONF_PRICE_SELL_MODE, config.get(CONF_PRICE_SELL_MODE, DEFAULT_PRICE_MODE))
            required_keys = [
                CONF_TOTAL_LOAD_CONSUMPTION,
                CONF_PV_FORECAST_TODAY,
                CONF_PV_FORECAST_TOMORROW,
                CONF_BAT_SOC_ENTITY,
            ]
            if price_buy_mode != PRICE_MODE_FIXED:
                required_keys.append(CONF_PRICE_BUY_SENSOR)
            if price_sell_mode != PRICE_MODE_FIXED:
                required_keys.append(CONF_PRICE_SELL_SENSOR)
            for key in required_keys:
                entity_id = options.get(key, config.get(key))
                if not entity_id:
                    ems_log(
                        self.hass,
                        _LOGGER,
                        logging.WARNING,
                        f"Required configuration parameter '{key}' is missing! Please configure it in integration settings."
                    )
                    self._state = "unavailable"
                    self._error_msg = f"Missing parameter '{key}'"
                    self.async_write_ha_state()
                    return

            total_load_consumption_id = options.get(CONF_TOTAL_LOAD_CONSUMPTION, config.get(CONF_TOTAL_LOAD_CONSUMPTION))
            bat_capacity_entity_id = options.get(CONF_BAT_CAPACITY_ENTITY, config.get(CONF_BAT_CAPACITY_ENTITY))
            if bat_capacity_entity_id in ("sensor.inverter_battery_capacity", ""):
                bat_capacity_entity_id = None
            bat_soc_entity_id = options.get(CONF_BAT_SOC_ENTITY, config.get(CONF_BAT_SOC_ENTITY))
            bat_voltage_entity_id = options.get(CONF_BAT_VOLTAGE, config.get(CONF_BAT_VOLTAGE))

            # 2. Check states of required entities
            price_buy_id = None if price_buy_mode == PRICE_MODE_FIXED else options.get(CONF_PRICE_BUY_SENSOR, config.get(CONF_PRICE_BUY_SENSOR))
            price_sell_id = None if price_sell_mode == PRICE_MODE_FIXED else options.get(CONF_PRICE_SELL_SENSOR, config.get(CONF_PRICE_SELL_SENSOR))
            for entity_id in [
                total_load_consumption_id,
                bat_soc_entity_id,
                price_buy_id,
                price_sell_id,
            ]:
                if not entity_id:
                    continue
                state_obj = self.hass.states.get(entity_id)
                if not state_obj or state_obj.state in (None, "unknown", "unavailable"):
                    ems_log(
                        self.hass,
                        _LOGGER,
                        logging.WARNING,
                        f"Required sensor '{entity_id}' is in state '{state_obj.state if state_obj else 'None'}'. Skipping strategy update."
                    )
                    self._state = "unavailable"
                    self._error_msg = f"Sensor '{entity_id}' is unavailable"
                    self.async_write_ha_state()
                    return

            fallback_consumption = options.get(CONF_FALLBACK_CONSUMPTION, config.get(CONF_FALLBACK_CONSUMPTION, DEFAULT_FALLBACK_CONSUMPTION))
            min_sell_price = storage.min_sell_price
            min_discharge_price = storage.min_discharge_price
            bat_max_charge_power = float(options.get(
                CONF_BAT_MAX_CHARGE_POWER,
                config.get(CONF_BAT_MAX_CHARGE_POWER, DEFAULT_BAT_MAX_CHARGE_POWER)
            ))
            bat_max_discharge_power = float(options.get(
                CONF_BAT_MAX_DISCHARGE_POWER,
                config.get(CONF_BAT_MAX_DISCHARGE_POWER, DEFAULT_BAT_MAX_DISCHARGE_POWER)
            ))
            max_daily_discharge_kwh = float(getattr(storage, "max_daily_discharge_kwh", options.get(
                CONF_MAX_DAILY_DISCHARGE_KWH,
                config.get(CONF_MAX_DAILY_DISCHARGE_KWH, DEFAULT_MAX_DAILY_DISCHARGE_KWH)
            )))
            min_bat_soc_evening = float(getattr(storage, "min_bat_soc_evening", 15.0))
            min_bat_soc_morning = float(getattr(storage, "min_bat_soc_morning", 15.0))
            current_hour = dt_util.now().hour
            base_min_soc = min(min_bat_soc_evening, min_bat_soc_morning)
            min_bat_soc = base_min_soc

            # Parse capacity with fallback
            bat_capacity_fallback = float(options.get(CONF_BAT_CAPACITY_FALLBACK, config.get(CONF_BAT_CAPACITY_FALLBACK, DEFAULT_BAT_CAPACITY_FALLBACK)))
            capacity = self._last_known_capacity if (self._last_known_capacity != 15.0 and bat_capacity_entity_id) else bat_capacity_fallback
            cap_state = self.hass.states.get(bat_capacity_entity_id) if bat_capacity_entity_id else None
            if cap_state and cap_state.state not in (None, "unknown", "unavailable"):
                try:
                    val = float(cap_state.state)
                    if val > 0.0:
                        unit = cap_state.attributes.get("unit_of_measurement")
                        if unit == "Wh" or val > 100.0:
                            val = val / 1000.0
                        capacity = val
                        self._last_known_capacity = val
                        self.hass.data[DOMAIN]["last_known_capacity"] = val
                except (ValueError, TypeError):
                    ems_log(
                        self.hass,
                        _LOGGER,
                        logging.WARNING,
                        f"Battery capacity sensor '{bat_capacity_entity_id}' has non-numeric state '{cap_state.state}'. Using fallback: {capacity} kWh."
                    )
            else:
                capacity = self.hass.data[DOMAIN].get("last_known_capacity", capacity) if bat_capacity_entity_id else bat_capacity_fallback

            # Parse current SOC
            soc = 50.0
            soc_state = self.hass.states.get(bat_soc_entity_id)
            if soc_state and soc_state.state not in (None, "unknown", "unavailable"):
                try:
                    val = float(soc_state.state)
                    if 0.0 <= val <= 100.0:
                        soc = val
                    else:
                        ems_log(
                            self.hass,
                            _LOGGER,
                            logging.ERROR,
                            f"Battery SOC value {val}% from '{bat_soc_entity_id}' is outside the valid range [0, 100]. Please verify that 'Battery State of Charge (SOC)' is configured with the correct sensor in integration settings."
                        )
                        self._state = "unavailable"
                        self._error_msg = f"Invalid SOC value {val}%"
                        self.async_write_ha_state()
                        return
                except (ValueError, TypeError):
                    ems_log(
                        self.hass,
                        _LOGGER,
                        logging.ERROR,
                        f"Battery SOC sensor '{bat_soc_entity_id}' has non-numeric state '{soc_state.state}'. Skipping strategy update."
                    )
                    self._state = "unavailable"
                    self._error_msg = "Invalid SOC value type"
                    self.async_write_ha_state()
                    return

            # Check bat_emergency: if SOC is at or below emergency threshold, force bat_emergency state
            bat_soc_emergency_val = options.get("bat_soc_emergency", config.get("bat_soc_emergency", 10.0))
            try:
                bat_soc_emergency_val = float(bat_soc_emergency_val)
            except (ValueError, TypeError):
                bat_soc_emergency_val = 10.0

            is_emergency = isinstance(soc, (int, float)) and soc <= bat_soc_emergency_val
            if is_emergency:
                ems_log(
                    self.hass,
                    _LOGGER,
                    logging.WARNING,
                    f"Battery SOC {soc}% is at or below emergency threshold {bat_soc_emergency_val}%. Battery in emergency state.",
                )
                self._last_calc_soc = soc  # prevent listener from getting stuck

            # Apply SOC hysteresis
            effective_soc = soc
            if (
                self._state not in ("discharge", "self_consume")
                and self._last_calc_soc is not None
                and soc < min_bat_soc + self.SOC_HYSTERESIS
            ):
                effective_soc = min(soc, min_bat_soc)

            cycle_cost = self.hass.data.get(DOMAIN, {}).get("bat_degradation_per_kwh", 0.0)

            buy_prices_today = self.hass.data.get(DOMAIN, {}).get("price_buy_today", [0.0] * 24)
            buy_prices_tomorrow = self.hass.data.get(DOMAIN, {}).get("price_buy_tomorrow", [0.0] * 24)
            sell_prices_today = self.hass.data.get(DOMAIN, {}).get("price_sell_today", [0.0] * 24)
            sell_prices_tomorrow = self.hass.data.get(DOMAIN, {}).get("price_sell_tomorrow", [0.0] * 24)

            pv_today = [0.0] * 24
            pv_today_state = self.hass.states.get("sensor.pv_forecast_today")
            if pv_today_state:
                pv_today = pv_today_state.attributes.get("hourly_forecast", [0.0] * 24)

            pv_tomorrow = [0.0] * 24
            pv_tomorrow_state = self.hass.states.get("sensor.pv_forecast_tomorrow")
            if pv_tomorrow_state:
                pv_tomorrow = pv_tomorrow_state.attributes.get("hourly_forecast", [0.0] * 24)

            consumption_today = [fallback_consumption] * 24
            consumption_tomorrow = [fallback_consumption] * 24
            boiler_today = [0.0] * 24
            boiler_tomorrow = [0.0] * 24

            expected_consumption_today = 0.0
            expected_consumption_tomorrow = 0.0

            # Шаг 2 Плана А: Сбор фактически запланированного потребления бойлера из sensor.boiler_dp
            planned_boiler_today = [0.0] * 24
            planned_boiler_tomorrow = [0.0] * 24
            boiler_dp_state = self.hass.states.get("sensor.boiler_dp")
            ems_log(self.hass, _LOGGER, logging.DEBUG, "EMS DP: boiler_dp_state found=%s state=%s", boiler_dp_state is not None, boiler_dp_state.state if boiler_dp_state else "None")
            if boiler_dp_state and boiler_dp_state.state not in (None, "unknown", "unavailable"):
                boiler_schedule = boiler_dp_state.attributes.get("schedule", []) or []
                if isinstance(boiler_schedule, list):
                    ems_log(
                        self.hass,
                        _LOGGER,
                        logging.DEBUG,
                        "EMS DP: read boiler schedule: %s",
                        ", ".join([f"H{s.get('hour')}:{s.get('mode')}={s.get('energy', 0.0)}" for s in boiler_schedule if isinstance(s, dict)])
                    )
                ems_log(self.hass, _LOGGER, logging.DEBUG, "EMS DP: boiler_schedule length=%d", len(boiler_schedule))
                now = dt_util.now()
                today_str = now.strftime("%Y-%m-%d")
                tomorrow_str = (now + timedelta(days=1)).strftime("%Y-%m-%d")
                for slot in boiler_schedule:
                    slot_date = slot.get("date")
                    slot_hour = slot.get("hour")
                    if slot_date and slot_hour is not None:
                        try:
                            slot_hour = int(slot_hour)
                        except (ValueError, TypeError):
                            continue
                        if 0 <= slot_hour < 24:
                            mode = slot.get("mode", "IDLE")
                            try:
                                energy = float(slot.get("energy", 0.0) or 0.0)
                            except (ValueError, TypeError):
                                energy = 0.0
                            
                            planned_kwh = 0.0
                            if mode in ("ELEC", "ELEC_PUMP"):
                                planned_kwh = energy
                            elif mode in ("PUMP_ONLY", "GAS_PUMP"):
                                planned_kwh = 0.1
                            
                            if slot_date == today_str:
                                planned_boiler_today[slot_hour] = planned_kwh
                                expected_consumption_today += energy
                            elif slot_date == tomorrow_str:
                                planned_boiler_tomorrow[slot_hour] = planned_kwh
                                expected_consumption_tomorrow += energy
                ems_log(self.hass, _LOGGER, logging.DEBUG, "EMS DP: planned_boiler_today sum=%.2fkWh, planned_boiler_tomorrow sum=%.2fkWh", sum(planned_boiler_today), sum(planned_boiler_tomorrow))

            self._boiler_expected_consumption_today = expected_consumption_today
            self._boiler_expected_consumption_tomorrow = expected_consumption_tomorrow

            from homeassistant.helpers import entity_registry as _er_mod
            _load_registry = _er_mod.async_get(self.hass)
            _load_entity_id = _load_registry.async_get_entity_id("sensor", DOMAIN, f"{self._entry_id}_load_consumption") or "sensor.load_consumption"
            load_state = self.hass.states.get(_load_entity_id)
            ems_log(self.hass, _LOGGER, logging.DEBUG, "EMS DP: load_consumption entity=%s found=%s", _load_entity_id, load_state is not None)
            self._boiler_average_budget_today = 0.0
            self._boiler_average_profile_today = [0.0] * 24
            self._boiler_average_budget_tomorrow = 0.0
            self._boiler_average_profile_tomorrow = [0.0] * 24
            raw_today = list(consumption_today)
            raw_tomorrow = list(consumption_tomorrow)
            if load_state:
                now = dt_util.now()
                today_weekday = now.weekday()
                tomorrow_weekday = (now + timedelta(days=1)).weekday()
                day_keys = [
                    "average_monday", "average_tuesday", "average_wednesday",
                    "average_thursday", "average_friday", "average_saturday",
                    "average_sunday",
                ]
                tomorrow_key = day_keys[tomorrow_weekday]
                fallback_today = load_state.attributes.get("average_today", [fallback_consumption] * 24)
                fallback_tomorrow = load_state.attributes.get(tomorrow_key, [fallback_consumption] * 24)

                load_profile_mode = options.get(
                    CONF_LOAD_PROFILE_MODE,
                    config.get(CONF_LOAD_PROFILE_MODE, DEFAULT_LOAD_PROFILE_MODE),
                )
                if load_profile_mode in (LOAD_PROFILE_P50, LOAD_PROFILE_P85):
                    prefix = "p85" if load_profile_mode == LOAD_PROFILE_P85 else "p50"
                    today_bucket = "workday" if today_weekday < 5 else "weekend"
                    tomorrow_bucket = "workday" if tomorrow_weekday < 5 else "weekend"
                    raw_today = load_state.attributes.get(f"{prefix}_{today_bucket}") or fallback_today
                    raw_tomorrow = load_state.attributes.get(f"{prefix}_{tomorrow_bucket}") or fallback_tomorrow
                else:
                    raw_today = fallback_today
                    raw_tomorrow = fallback_tomorrow

                boiler_today = load_state.attributes.get("boiler_average_today", [0.0] * 24)
                boiler_tomorrow = load_state.attributes.get(f"boiler_{tomorrow_key}", [0.0] * 24)

                clean_boiler_today = safe_float_list(boiler_today, 0.0)
                clean_boiler_tomorrow = safe_float_list(boiler_tomorrow, 0.0)
                self._boiler_average_profile_today = clean_boiler_today
                self._boiler_average_budget_today = sum(clean_boiler_today)
                self._boiler_average_profile_tomorrow = clean_boiler_tomorrow
                self._boiler_average_budget_tomorrow = sum(clean_boiler_tomorrow)

            vacation_entity_id = options.get(CONF_VACATION_MODE_ENTITY) or config.get(CONF_VACATION_MODE_ENTITY)
            vacation_mode = False
            if vacation_entity_id:
                _vac_state = self.hass.states.get(vacation_entity_id)
                if _vac_state is not None:
                    vacation_mode = (_vac_state.state == "on")
            self._vacation_mode = vacation_mode

            if vacation_mode:
                if len(raw_today) == 24 and len(boiler_today) == 24:
                    consumption_today = [max(0.0, float(c) - float(b)) for c, b in zip(raw_today, boiler_today)]
                else:
                    consumption_today = raw_today

                if len(raw_tomorrow) == 24 and len(boiler_tomorrow) == 24:
                    consumption_tomorrow = [max(0.0, float(c) - float(b)) for c, b in zip(raw_tomorrow, boiler_tomorrow)]
                else:
                    consumption_tomorrow = raw_tomorrow
                
                ems_log(
                    self.hass,
                    _LOGGER,
                    logging.INFO,
                    "EMS DP: Vacation mode is ENABLED. Net house load used (boiler average subtracted: sum_today=%.2f, sum_tomorrow=%.2f)",
                    sum(boiler_today),
                    sum(boiler_tomorrow)
                )
            else:
                consumption_today = raw_today
                consumption_tomorrow = raw_tomorrow
                ems_log(
                    self.hass,
                    _LOGGER,
                    logging.DEBUG,
                    "EMS DP: Vacation mode is DISABLED. Full house load profile used (including boiler: sum_today=%.2fkWh, sum_tomorrow=%.2fkWh)",
                    sum(consumption_today),
                    sum(consumption_tomorrow)
                )

            # Sanitize lists with safe_float_list
            buy_prices_today = safe_float_list(buy_prices_today, 0.0)
            buy_prices_tomorrow = safe_float_list(buy_prices_tomorrow, 0.0)
            sell_prices_today = safe_float_list(sell_prices_today, 0.0)
            sell_prices_tomorrow = safe_float_list(sell_prices_tomorrow, 0.0)
            self._last_dp_buy_prices = list(buy_prices_today)
            self._last_dp_sell_prices = list(sell_prices_today)
            pv_today = safe_float_list(pv_today, 0.0)
            pv_tomorrow = safe_float_list(pv_tomorrow, 0.0)
            consumption_today = safe_float_list(consumption_today, fallback_consumption)
            consumption_tomorrow = safe_float_list(consumption_tomorrow, fallback_consumption)

            outside_temp_entity = options.get(CONF_OUTSIDE_TEMP_ENTITY, config.get(CONF_OUTSIDE_TEMP_ENTITY))
            weather_entity = options.get(CONF_WEATHER_ENTITY, config.get(CONF_WEATHER_ENTITY))
            if outside_temp_entity:
                from .season_manager import (
                    async_fetch_hourly_forecast_temps,
                    compute_hourly_temp_load_factors,
                )
                from .statistics import async_get_hourly_average_temperatures

                outside_temp_now: float | None = None
                t_st = self.hass.states.get(outside_temp_entity)
                if t_st and t_st.state not in (None, "unknown", "unavailable"):
                    try:
                        outside_temp_now = float(t_st.state)
                    except (ValueError, TypeError):
                        outside_temp_now = None

                stats_days = int(options.get(CONF_STATISTICS_DAYS, config.get(CONF_STATISTICS_DAYS, DEFAULT_STATISTICS_DAYS)))
                if self._cached_hist_temp_ts is None or (now - self._cached_hist_temp_ts).total_seconds() > 1800:
                    hist_hourly, hist_overall = await async_get_hourly_average_temperatures(
                        self.hass, outside_temp_entity, stats_days
                    )
                    if hist_overall is not None:
                        self._cached_hist_hourly_temps = hist_hourly
                        self._cached_hist_avg_temp = hist_overall
                        self._cached_hist_temp_ts = now

                today_d = now.date()
                tomorrow_d = (now + timedelta(days=1)).date()
                if weather_entity and (
                    self._cached_tomorrow_temp_ts is None
                    or (now - self._cached_tomorrow_temp_ts).total_seconds() > 1800
                    or tomorrow_d not in self._cached_fcst_hourly_temps
                ):
                    h_fcst, d_fcst = await async_fetch_hourly_forecast_temps(
                        self.hass, weather_entity, [today_d, tomorrow_d]
                    )
                    self._cached_fcst_hourly_temps = h_fcst
                    self._cached_fcst_daily_temps = d_fcst
                    self._cached_tomorrow_temp = d_fcst.get(tomorrow_d)
                    self._cached_tomorrow_temp_ts = now

                today_fcst_hours = dict(self._cached_fcst_hourly_temps.get(today_d, {}))
                if outside_temp_now is not None:
                    today_fcst_hours[now.hour] = outside_temp_now
                today_fallback_t = self._cached_fcst_daily_temps.get(today_d)
                if today_fallback_t is None:
                    today_fallback_t = outside_temp_now

                tomorrow_fcst_hours = dict(self._cached_fcst_hourly_temps.get(tomorrow_d, {}))
                forecast_temp_tomorrow = self._cached_tomorrow_temp if self._cached_tomorrow_temp is not None else outside_temp_now

                factors_today = compute_hourly_temp_load_factors(
                    today_fcst_hours,
                    self._cached_hist_hourly_temps,
                    fallback_temp=today_fallback_t,
                    fallback_hist=self._cached_hist_avg_temp,
                )
                factors_tomorrow = compute_hourly_temp_load_factors(
                    tomorrow_fcst_hours,
                    self._cached_hist_hourly_temps,
                    fallback_temp=forecast_temp_tomorrow,
                    fallback_hist=self._cached_hist_avg_temp,
                )

                consumption_today = [
                    round(v * factors_today[h], 4) if h < len(factors_today) else v
                    for h, v in enumerate(consumption_today)
                ]
                consumption_tomorrow = [
                    round(v * factors_tomorrow[h], 4) if h < len(factors_tomorrow) else v
                    for h, v in enumerate(consumption_tomorrow)
                ]

                rem_factors_today = factors_today[now.hour:] if now.hour < len(factors_today) else factors_today
                avg_factor_today = round(sum(rem_factors_today) / len(rem_factors_today), 4) if rem_factors_today else 1.0
                avg_factor_tomorrow = round(sum(factors_tomorrow) / len(factors_tomorrow), 4) if factors_tomorrow else 1.0

                self._temp_scaling_info = {
                    "factor_today": avg_factor_today,
                    "factor_tomorrow": avg_factor_tomorrow,
                    "factors_today": factors_today,
                    "factors_tomorrow": factors_tomorrow,
                    "hist_hourly_temps": self._cached_hist_hourly_temps,
                    "fcst_hourly_temps_today": today_fcst_hours,
                    "fcst_hourly_temps_tomorrow": tomorrow_fcst_hours,
                    "hist_avg_temp": self._cached_hist_avg_temp,
                    "outside_temp_now": outside_temp_now,
                    "forecast_temp_tomorrow": forecast_temp_tomorrow,
                }
            else:
                self._temp_scaling_info = {
                    "factor_today": 1.0,
                    "factor_tomorrow": 1.0,
                    "factors_today": None,
                    "factors_tomorrow": None,
                    "hist_avg_temp": None,
                    "outside_temp_now": None,
                    "forecast_temp_tomorrow": None,
                }

            storage = self.hass.data[DOMAIN][self._entry_id]["storage"]
            overrides = storage.get_overrides()

            self._reactive_debounce_time = now
            already_sold_today = 0.0
            sold_state = self.hass.states.get("sensor.ems_battery_to_grid_today")
            if sold_state and sold_state.state not in (None, "unknown", "unavailable"):
                try:
                    already_sold_today = float(sold_state.state)
                except (ValueError, TypeError):
                    already_sold_today = 0.0

            has_tomorrow_prices = bool(self.hass.data.get(DOMAIN, {}).get("price_tomorrow_has_data", False))
            weekly_rte = _safe_weekly_rte(self.hass)
            tomorrow_source = self.hass.data.get(DOMAIN, {}).get("tomorrow_prices_source")
            tomorrow_is_forecast = bool(
                self.hass.data.get(DOMAIN, {}).get("tomorrow_is_forecast", tomorrow_source == "pradcast_forecast")
            )

            limit_export_to_monthly_pv = bool(getattr(
                storage,
                "limit_export_to_monthly_pv",
                options.get(
                    CONF_LIMIT_EXPORT_TO_MONTHLY_PV,
                    config.get(CONF_LIMIT_EXPORT_TO_MONTHLY_PV, DEFAULT_LIMIT_EXPORT_TO_MONTHLY_PV),
                ),
            ))
            monthly_tracker = self.hass.data.get(DOMAIN, {}).get(self._entry_id, {}).get("monthly_export_tracker")
            monthly_export_remaining_kwh = 0.0
            if monthly_tracker is not None:
                m_snap = monthly_tracker.get_budget_snapshot()
                self._monthly_limit_snapshot = m_snap
                if limit_export_to_monthly_pv:
                    if m_snap.get("fail_closed") or m_snap.get("remaining_kwh") is None:
                        monthly_export_remaining_kwh = 0.0
                    else:
                        monthly_export_remaining_kwh = max(0.0, float(m_snap["remaining_kwh"]))
            else:
                self._monthly_limit_snapshot = {
                    "limit_enabled": limit_export_to_monthly_pv,
                    "limit_reached": limit_export_to_monthly_pv,
                }

            cheap_day_precharge_enabled = bool(getattr(
                storage,
                "cheap_day_precharge_enabled",
                options.get(
                    CONF_CHEAP_DAY_PRECHARGE_ENABLED,
                    config.get(CONF_CHEAP_DAY_PRECHARGE_ENABLED, DEFAULT_CHEAP_DAY_PRECHARGE_ENABLED),
                ),
            ))
            precharge_min_saving = float(getattr(
                storage,
                "precharge_min_saving",
                options.get(
                    CONF_PRECHARGE_MIN_SAVING,
                    config.get(CONF_PRECHARGE_MIN_SAVING, DEFAULT_PRECHARGE_MIN_SAVING),
                ),
            ))
            precharge_min_saving_pct = float(getattr(
                storage,
                "precharge_min_saving_pct",
                options.get(
                    CONF_PRECHARGE_MIN_SAVING_PCT,
                    config.get(CONF_PRECHARGE_MIN_SAVING_PCT, DEFAULT_PRECHARGE_MIN_SAVING_PCT),
                ),
            ))
            precharge_target_soc = float(getattr(
                storage,
                "precharge_target_soc",
                options.get(
                    CONF_PRECHARGE_TARGET_SOC,
                    config.get(CONF_PRECHARGE_TARGET_SOC, DEFAULT_PRECHARGE_TARGET_SOC),
                ),
            ))
            price_stats_days = int(getattr(
                storage,
                "price_stats_days",
                options.get(
                    CONF_PRICE_STATS_DAYS,
                    config.get(CONF_PRICE_STATS_DAYS, DEFAULT_PRICE_STATS_DAYS),
                ),
            ))

            today_date_str = now.strftime("%Y-%m-%d")
            tomorrow_date_str = (now + timedelta(days=1)).strftime("%Y-%m-%d")
            price_hist_changed = storage.record_daily_min_price(
                today_date_str, buy_prices_today, max_keep_days=price_stats_days
            )
            if has_tomorrow_prices and not tomorrow_is_forecast:
                price_hist_changed |= storage.record_daily_min_price(
                    tomorrow_date_str, buy_prices_tomorrow, max_keep_days=price_stats_days
                )
            if price_hist_changed:
                self.hass.async_create_task(storage.async_save())

            post_horizon_wds = [
                (now + timedelta(days=2)).weekday(),
                (now + timedelta(days=3)).weekday(),
            ]
            expected_post_horizon_buy = storage.get_expected_weekday_min_buy(
                post_horizon_wds,
                stats_days=price_stats_days,
                ref_date_str=today_date_str,
            )

            if storage.update_grid_charge_price(
                is_grid_charging_now=False,
                current_buy_price=None,
                current_soc=effective_soc,
                min_soc=min_bat_soc,
                now_dt=now,
            ):
                self.hass.async_create_task(storage.async_save())
            prior_grid_charge_buy_price = storage.last_grid_charge_price
            if storage.update_last_full_soc(effective_soc, now):
                self.hass.async_create_task(storage.async_save())
            winter_preservation_enabled = bool(getattr(storage, "winter_preservation_enabled", False))
            preservation_target_soc = 0.0
            storage_floor_soc = 0.0
            is_fixed_buy = (
                options.get(CONF_PRICE_BUY_MODE, config.get(CONF_PRICE_BUY_MODE, DEFAULT_PRICE_MODE))
                == PRICE_MODE_FIXED
            )
            if winter_preservation_enabled and (
                is_fixed_buy or (buy_prices_today and (max(buy_prices_today) - min(buy_prices_today)) < 0.05)
            ):
                storage_floor_soc = float(getattr(storage, "storage_target_soc", 50.0))
                preservation_target_soc = 100.0 if storage.needs_balancing(now) else storage_floor_soc

            import functools
            func = functools.partial(
                self._calculate_strategy_sync,
                effective_soc,
                capacity,
                min_bat_soc,
                bat_max_charge_power,
                bat_max_discharge_power,
                min_sell_price,
                min_discharge_price,
                storage.min_energy_to_discharge,
                cycle_cost,
                buy_prices_today,
                buy_prices_tomorrow,
                sell_prices_today,
                sell_prices_tomorrow,
                pv_today,
                pv_tomorrow,
                consumption_today,
                consumption_tomorrow,
                fallback_consumption,
                overrides,
                vacation_mode,
                planned_boiler_today,
                planned_boiler_tomorrow,
                self._boiler_average_profile_today,
                self._boiler_average_profile_tomorrow,
                min_bat_soc_evening=min_bat_soc_evening,
                min_bat_soc_morning=min_bat_soc_morning,
                min_arbitrage_profit=storage.min_arbitrage_profit,
                max_daily_discharge_kwh=max_daily_discharge_kwh,
                already_sold_today=already_sold_today,
                has_tomorrow_prices=has_tomorrow_prices,
                weekly_rte=weekly_rte,
                tomorrow_is_forecast=tomorrow_is_forecast,
                limit_export_to_monthly_pv=limit_export_to_monthly_pv,
                monthly_export_remaining_kwh=monthly_export_remaining_kwh,
                cheap_day_precharge_enabled=cheap_day_precharge_enabled,
                precharge_min_saving=precharge_min_saving,
                precharge_min_saving_pct=precharge_min_saving_pct,
                precharge_target_soc=precharge_target_soc,
                expected_post_horizon_buy=expected_post_horizon_buy,
                prior_grid_charge_buy_price=prior_grid_charge_buy_price,
                preservation_target_soc=preservation_target_soc,
                storage_floor_soc=storage_floor_soc,
                end_horizon_reserve_enabled=bool(getattr(storage, "end_horizon_reserve_enabled", True)),
                charge_buffer_pct=float(getattr(storage, "charge_buffer_pct", 0.0)),
            )
            result = await self.hass.async_add_executor_job(func)
            if my_gen != self._strategy_gen:
                ems_log(
                    self.hass,
                    _LOGGER,
                    logging.DEBUG,
                    f"EMS DP: discarding stale calculation (gen={my_gen}, latest={self._strategy_gen})",
                )
                return

            self._charge_hours = result.get("charge_hours", [])
            self._discharge_hours = result.get("discharge_hours", [])
            self._pv_charge_hours = result.get("pv_charge_hours", [])
            self._self_consume_hours = result.get("self_consume_hours", [])
            self._paid_import_hours = result.get("paid_import_hours", [])
            self._solar_export_hours = result.get("solar_export_hours", [])
            self._schedule = result.get("schedule", [])
            self._stats = result.get("stats", {})
            wd_names = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
            entry_bus = self.hass.data.get(DOMAIN, {}).get(self._entry_id, {})
            entry_bus["precharge_snapshot"] = {
                "expected_post_horizon_buy": expected_post_horizon_buy,
                "post_horizon_weekdays": [wd_names[w] for w in post_horizon_wds],
                "precharge_enabled": cheap_day_precharge_enabled,
                "precharge_min_saving": precharge_min_saving,
                "precharge_min_saving_pct": precharge_min_saving_pct,
                "precharge_target_soc": precharge_target_soc,
                "precharge_threshold_mode": "percent",
                "historical_baseline_diagnostic_only": True,
                "applied_to_plan": False,
                "price_stats_days": price_stats_days,
                "precharge_max_buy_cost": (
                    round(float(expected_post_horizon_buy) - float(precharge_min_saving), 4)
                    if expected_post_horizon_buy is not None
                    else None
                ),
            }
            baseline_sensor = entry_bus.get("weekday_baseline_sensor")
            if baseline_sensor is not None:
                baseline_sensor.async_refresh_from_storage()
            balancing_sensor = entry_bus.get("balancing_sensor")
            if balancing_sensor is not None:
                balancing_sensor.async_refresh_from_storage()

            if is_emergency:
                self._state = "bat_emergency"
                if self._schedule:
                    self._schedule[0]["action"] = "bat_emergency"
                    self._schedule[0]["physical_mode"] = "bat_emergency"
                    self._schedule[0]["energy_kwh"] = 0.0
                    self._schedule[0]["power_w"] = 0.0
            else:
                self._state = result.get("current_action", "idle")

            cur_buy_now = buy_prices_today[now.hour] if now.hour < len(buy_prices_today) else None
            if storage.update_grid_charge_price(
                is_grid_charging_now=(self._state == "grid_charge"),
                current_buy_price=cur_buy_now,
                current_soc=effective_soc,
                min_soc=min_bat_soc,
                now_dt=now,
            ):
                self.hass.async_create_task(storage.async_save())
            self._error_msg = result.get("error")
            self._tomorrow_is_forecast = bool(
                self.hass.data.get(DOMAIN, {}).get(
                    "tomorrow_is_forecast",
                    self.hass.data.get(DOMAIN, {}).get("tomorrow_prices_source") == "pradcast_forecast",
                )
            )
            if self._error_msg:
                ems_log(self.hass, _LOGGER, logging.ERROR, f"EMS DP calculation error: {self._error_msg}")
            self._curtailed_pv_today = result.get("curtailed_pv_today", 0.0)
            self._curtailed_pv_tomorrow = result.get("curtailed_pv_tomorrow", 0.0)

            self._last_calc_time = dt_util.now()
            self._last_calc_soc = soc
            self._last_hour_action = self._state
            self._last_action_hour = self._last_calc_time.hour

            # Update last calculated PV forecast values
            pv_today_entity = self.hass.states.get("sensor.pv_forecast_today")
            if pv_today_entity:
                try:
                    self._last_calc_pv_today = float(pv_today_entity.state)
                except (ValueError, TypeError):
                    self._last_calc_pv_today = 0.0

            pv_tomorrow_entity = self.hass.states.get("sensor.pv_forecast_tomorrow")
            if pv_tomorrow_entity:
                try:
                    self._last_calc_pv_tomorrow = float(pv_tomorrow_entity.state)
                except (ValueError, TypeError):
                    self._last_calc_pv_tomorrow = 0.0

            self._calc_duration = round(time.perf_counter() - start_time, 3)

            self.async_write_ha_state()
        except Exception as err:
            self._calc_duration = None
            ems_log(
                self.hass,
                _LOGGER,
                logging.ERROR,
                f"Error in async_update_strategy: {err}",
                exc_info=True
            )

    def _calculate_strategy_sync(
        self,
        soc: float,
        capacity: float,
        min_bat_soc: float,
        bat_max_charge_power: float,
        bat_max_discharge_power: float,
        min_sell_price: float,
        min_discharge_price: float,
        min_energy_to_discharge: float,
        cycle_cost: float,
        buy_prices_today: list[float],
        buy_prices_tomorrow: list[float],
        sell_prices_today: list[float],
        sell_prices_tomorrow: list[float],
        pv_today: list[float],
        pv_tomorrow: list[float],
        consumption_today: list[float],
        consumption_tomorrow: list[float],
        fallback_consumption: float,
        overrides: dict[str, dict[str, str]],
        vacation_mode: bool = False,
        planned_boiler_today: list[float] = None,
        planned_boiler_tomorrow: list[float] = None,
        boiler_average_today: list[float] = None,
        boiler_average_tomorrow: list[float] = None,
        min_bat_soc_evening: float | None = None,
        min_bat_soc_morning: float | None = None,
        min_arbitrage_profit: float = 0.0,
        max_daily_discharge_kwh: float = 0.0,
        already_sold_today: float = 0.0,
        has_tomorrow_prices: bool | None = None,
        weekly_rte: float | None = None,
        tomorrow_is_forecast: bool | None = None,
        limit_export_to_monthly_pv: bool = False,
        monthly_export_remaining_kwh: float = 0.0,
        cheap_day_precharge_enabled: bool = False,
        precharge_min_saving: float = 0.25,
        precharge_min_saving_pct: float = 10.0,
        precharge_target_soc: float = 95.0,
        expected_post_horizon_buy: float | None = None,
        prior_grid_charge_buy_price: float | None = None,
        preservation_target_soc: float = 0.0,
        storage_floor_soc: float = 0.0,
        end_horizon_reserve_enabled: bool = True,
        charge_buffer_pct: float = 0.0,
    ) -> dict[str, Any]:
        """Build grid of slots and call DP core helper."""
        from . import dp_engine
        run_unified_dp = dp_engine.run_unified_dp
        DPConfig = dp_engine.DPConfig
        from .const import INVERTER_MODES

        if min_bat_soc_evening is None:
            min_bat_soc_evening = min_bat_soc
        if min_bat_soc_morning is None:
            min_bat_soc_morning = min_bat_soc
        base_min_soc = min(min_bat_soc_evening, min_bat_soc_morning)

        if planned_boiler_today is None:
            planned_boiler_today = [0.0] * 24
        if planned_boiler_tomorrow is None:
            planned_boiler_tomorrow = [0.0] * 24

        sum_curtailed_today = 0.0
        sum_curtailed_tomorrow = 0.0

        now = dt_util.now()
        current_hour = now.hour

        now_minute = now.minute
        now_second = now.second
        remaining_seconds = (59 - now_minute) * 60 + (60 - now_second)
        remaining_hour_fraction = max(remaining_seconds / 3600.0, 1 / 3600.0)
        today_str = now.strftime("%Y-%m-%d")
        tomorrow_str = (now + timedelta(days=1)).strftime("%Y-%m-%d")

        slots = []
        # Today
        for h in range(current_hour, 24):
            override = overrides.get(today_str, {}).get(str(h))
            slots.append({
                "date": today_str,
                "hour": h,
                "buy_price": buy_prices_today[h] if h < len(buy_prices_today) else 0.0,
                "sell_price": sell_prices_today[h] if h < len(sell_prices_today) else 0.0,
                "pv_kwh": pv_today[h] if h < len(pv_today) else 0.0,
                "consumption_kwh": consumption_today[h] if h < len(consumption_today) else fallback_consumption,
                "planned_boiler_kwh": float(planned_boiler_today[h]) if (h < len(planned_boiler_today) and planned_boiler_today[h] is not None) else 0.0,
                "override": override,
            })
        # Tomorrow — use the flag stored by update_prices() rather than any()
        # because any([0.0]*24) == False even when data was legitimately received
        # (Nordpool can publish zero or negative prices during energy surplus periods).
        if has_tomorrow_prices is None:
            has_tomorrow_prices = bool(self.hass.data.get(DOMAIN, {}).get("price_tomorrow_has_data", False))
        if has_tomorrow_prices:
            for h in range(24):
                override = overrides.get(tomorrow_str, {}).get(str(h))
                slots.append({
                    "date": tomorrow_str,
                    "hour": h,
                    "buy_price": buy_prices_tomorrow[h] if h < len(buy_prices_tomorrow) else 0.0,
                    "sell_price": sell_prices_tomorrow[h] if h < len(sell_prices_tomorrow) else 0.0,
                    "pv_kwh": pv_tomorrow[h] if h < len(pv_tomorrow) else 0.0,
                    "consumption_kwh": consumption_tomorrow[h] if h < len(consumption_tomorrow) else fallback_consumption,
                    "planned_boiler_kwh": float(planned_boiler_tomorrow[h]) if (h < len(planned_boiler_tomorrow) and planned_boiler_tomorrow[h] is not None) else 0.0,
                    "override": override,
                })

        usable_capacity = capacity * (1 - base_min_soc / 100)
        current_usable = capacity * (soc - base_min_soc) / 100
        current_usable = max(0.0, min(current_usable, usable_capacity))

        # Reserve calculation (night hours average demand)
        sunrise_hour = 7  # fallback default
        target_pv = pv_tomorrow if any(pv_tomorrow) else pv_today
        if len(target_pv) == 24:
            for h in range(24):
                if target_pv[h] > 0.05:
                    sunrise_hour = h
                    break
        night_hours = [23] + list(range(0, sunrise_hour))

        profile = consumption_tomorrow if has_tomorrow_prices else consumption_today
        reserve = sum(profile[h] for h in night_hours if h < len(profile))
        min_end_usable = min(reserve, usable_capacity) if end_horizon_reserve_enabled else 0.0

        # Dynamically obtain live weekly round-trip efficiency from sensor/bus
        weekly_rte_val = _safe_float(weekly_rte)
        if weekly_rte_val is None or not math.isfinite(weekly_rte_val):
            weekly_rte_val = _safe_weekly_rte(self.hass)
        weekly_rte = max(0.50, min(0.99, weekly_rte_val))

        try:
            live_eta_charge = round(math.sqrt(weekly_rte), 4)
            live_eta_discharge = round(math.sqrt(weekly_rte), 4)
        except Exception:
            live_eta_charge = 0.930
            live_eta_discharge = 0.930

        horizon_buy = [slot["buy_price"] for slot in slots]
        global_min_buy = min(horizon_buy) if horizon_buy else 0.0
        global_max_buy = max(horizon_buy) if horizon_buy else 0.0
        if (global_max_buy - global_min_buy) < 0.05:
            # Flat tariff: never value end-of-horizon reserve above immediate self-consumption value,
            # otherwise DP hoards PV-charged energy forever instead of feeding the house.
            min_end_usable = 0.0
            terminal_value = max(min_sell_price, round(global_min_buy * live_eta_discharge - cycle_cost - 0.02, 4))
        else:
            terminal_value = max(min_sell_price, global_min_buy + cycle_cost)
            if not end_horizon_reserve_enabled and charge_buffer_pct > 0.0:
                target_buf_date = tomorrow_str if has_tomorrow_prices else today_str
                min_end_usable = compute_charge_buffer_kwh(
                    slots,
                    target_buf_date,
                    charge_buffer_pct,
                    usable_capacity,
                    live_eta_charge,
                    live_eta_discharge,
                    cycle_cost,
                )

        precharge_target_usable = 0.0
        precharge_max_buy_cost = 0.0
        if cheap_day_precharge_enabled and (
            (global_max_buy - global_min_buy) >= 0.05 or global_min_buy <= 0.0
        ):
            tmr_pv_surplus = sum(
                max(
                    0.0,
                    (pv_tomorrow[h] if h < len(pv_tomorrow) else 0.0)
                    - (consumption_tomorrow[h] if h < len(consumption_tomorrow) else 0.0),
                )
                for h in range(24)
            )
            raw_target_usable = max(0.0, (precharge_target_soc - base_min_soc) / 100.0 * capacity)
            precharge_target_usable = min(usable_capacity, max(0.0, raw_target_usable - tmr_pv_surplus))
            if precharge_target_usable > 0.0 and min_end_usable > precharge_target_usable:
                min_end_usable = precharge_target_usable

        if tomorrow_is_forecast is None:
            tomorrow_source = self.hass.data.get(DOMAIN, {}).get("tomorrow_prices_source")
            tomorrow_is_forecast = bool(
                self.hass.data.get(DOMAIN, {}).get("tomorrow_is_forecast", tomorrow_source == "pradcast_forecast")
            )

        # Calculate remaining daily discharge budget
        rem_today = max(0.0, max_daily_discharge_kwh - already_sold_today) if max_daily_discharge_kwh > 0.0 else 0.0
        remaining_daily_discharge = {
            today_str: rem_today,
            tomorrow_str: max_daily_discharge_kwh,
        }
        today_month_key = today_str[:7]
        tomorrow_month_key = tomorrow_str[:7]
        remaining_monthly_export = {
            today_month_key: max(0.0, float(monthly_export_remaining_kwh)),
        }
        if tomorrow_month_key != today_month_key:
            # Next calendar month starts with 0 actual PV generated until sunrise
            remaining_monthly_export[tomorrow_month_key] = 0.0

        preservation_floor_usable = 0.0
        if preservation_target_soc > base_min_soc:
            preservation_floor_usable = min(
                usable_capacity,
                max(0.0, (preservation_target_soc - base_min_soc) / 100.0 * capacity),
            )
            min_end_usable = max(min_end_usable, preservation_floor_usable)
            terminal_value = max(terminal_value, global_min_buy + cycle_cost)

        dp_config = DPConfig(
            min_sell_price=min_sell_price,
            min_discharge_price=min_discharge_price,
            battery_max_discharge_power=bat_max_discharge_power / 1000.0,
            battery_max_charge_power=bat_max_charge_power / 1000.0,
            battery_min_soc=int(round(base_min_soc)),
            battery_capacity=capacity,
            min_energy_to_discharge=min_energy_to_discharge,
            battery_min_soc_evening=max(min_bat_soc_evening, storage_floor_soc),
            battery_min_soc_morning=max(min_bat_soc_morning, storage_floor_soc),
            min_arbitrage_profit=min_arbitrage_profit,
            eta_charge=live_eta_charge,
            eta_discharge=live_eta_discharge,
            tomorrow_is_forecast=tomorrow_is_forecast,
            max_daily_discharge_kwh=max_daily_discharge_kwh,
            remaining_daily_discharge=remaining_daily_discharge,
            limit_export_to_monthly_pv=limit_export_to_monthly_pv,
            remaining_monthly_export=remaining_monthly_export,
            disable_discharge=(max_daily_discharge_kwh == 0.0),
            precharge_target_usable=precharge_target_usable,
            precharge_max_buy_cost=precharge_max_buy_cost,
            precharge_min_saving_pct=precharge_min_saving_pct,
            prior_grid_charge_buy_price=prior_grid_charge_buy_price,
            preservation_floor_usable=preservation_floor_usable,
        )

        if boiler_average_today is None:
            boiler_average_today = [0.0] * 24
        if boiler_average_tomorrow is None:
            boiler_average_tomorrow = [0.0] * 24

        # Create a copy of slots for the DP solver.
        # Since the boiler's average profile is already included in consumption_kwh (if vacation_mode is False),
        # we adjust consumption_kwh by subtracting the boiler's historical average and adding the actual planned boiler heating.
        math_slots = []
        for slot in slots:
            math_slot = slot.copy()
            h = slot["hour"]
            is_tomorrow = slot["date"] == tomorrow_str
            avg_profile = boiler_average_tomorrow if is_tomorrow else boiler_average_today
            avg_boiler = avg_profile[h] if h < len(avg_profile) else 0.0
            planned_boiler = slot["planned_boiler_kwh"]
            base_cons = slot["consumption_kwh"]

            if not vacation_mode:
                adjusted_cons = max(0.0, base_cons - avg_boiler + planned_boiler)
            else:
                adjusted_cons = max(0.0, base_cons + planned_boiler)

            math_slot["consumption_kwh"] = adjusted_cons
            math_slot["planned_boiler_kwh"] = 0.0  # merged into consumption_kwh
            math_slots.append(math_slot)

        try:
            (
                chg_h,
                dis_h,
                pvc_h,
                sc_h,
                pim_h,
                stats,
            ) = run_unified_dp(
                slots=math_slots,
                current_usable=current_usable,
                usable_capacity=usable_capacity,
                cycle_cost=cycle_cost,
                terminal_value_per_kwh=terminal_value,
                min_end_usable=min_end_usable,
                config=dp_config,
                remaining_hour_fraction=remaining_hour_fraction,
            )

            # Two-pass dynamic morning min SOC: after first DP determines discharge
            # hours, re-run with updated last_sell_hour_by_date so hours after the
            # last sell use the lower morning limit (allows deeper self-consumption).
            if (dp_config.battery_min_soc_evening or 0) > (dp_config.battery_min_soc_morning or 0):
                _lsh = stats.get("last_sell_hour_by_date", {})
                if _lsh != dp_config.last_sell_hour_by_date or not dp_config.sales_resolved:
                    dp_config.last_sell_hour_by_date = _lsh
                    dp_config.sales_resolved = True
                    (
                        chg_h,
                        dis_h,
                        pvc_h,
                        sc_h,
                        pim_h,
                        stats,
                    ) = run_unified_dp(
                        slots=math_slots,
                        current_usable=current_usable,
                        usable_capacity=usable_capacity,
                        cycle_cost=cycle_cost,
                        terminal_value_per_kwh=terminal_value,
                        min_end_usable=min_end_usable,
                        config=dp_config,
                        remaining_hour_fraction=remaining_hour_fraction,
                    )

            # Check if total planned discharge is less than the minimum configured limit
            if (
                dp_config.min_energy_to_discharge > 0.0
                and 0.0 < stats.get("planned_battery_discharge_kwh", 0.0) < dp_config.min_energy_to_discharge
            ):
                _LOGGER.info(
                    "Planned battery discharge (%.2f kWh) is less than minimum limit (%.2f kWh). Re-running DP with discharge disabled.",
                    stats.get("planned_battery_discharge_kwh", 0.0),
                    dp_config.min_energy_to_discharge,
                )
                dp_config.disable_discharge = True
                dp_config.last_sell_hour_by_date = {}
                dp_config.sales_resolved = True
                (
                    chg_h,
                    dis_h,
                    pvc_h,
                    sc_h,
                    pim_h,
                    stats,
                ) = run_unified_dp(
                    slots=math_slots,
                    current_usable=current_usable,
                    usable_capacity=usable_capacity,
                    cycle_cost=cycle_cost,
                    terminal_value_per_kwh=terminal_value,
                    min_end_usable=min_end_usable,
                    config=dp_config,
                    remaining_hour_fraction=remaining_hour_fraction,
                )
        except Exception as ex:
            return {
                "current_action": "idle",
                "error": f"DP calculation error: {str(ex)}",
            }

        current_action = "idle"
        solar_export_hours = []
        schedule = []

        chg_keys = {(h["date"], h["hour"]): h for h in chg_h}
        dis_keys = {(h["date"], h["hour"]): h for h in dis_h}
        pvc_keys = {(h["date"], h["hour"]): h for h in pvc_h}
        sc_keys = {(h["date"], h["hour"]): h for h in sc_h}
        pim_keys = {(h["date"], h["hour"]): h for h in pim_h}

        for idx, slot in enumerate(slots):
            key = (slot["date"], slot["hour"])
            action = "idle"
            energy = 0.0

            if key in chg_keys:
                action = "grid_charge"
                energy = chg_keys[key].get("planned_energy_kwh", 0.0)
            elif key in dis_keys:
                action = "discharge"
                energy = dis_keys[key].get("planned_energy_kwh", 0.0)
            elif key in pvc_keys:
                action = "pv_charge"
                energy = pvc_keys[key].get("charge_kwh", 0.0)
            elif key in sc_keys:
                action = "self_consume"
                energy = sc_keys[key].get("planned_energy_kwh", 0.0)
            elif key in pim_keys:
                action = "paid_import"
                energy = pim_keys[key].get("planned_grid_import_kwh", 0.0)
            else:
                slot_rem_frac = remaining_hour_fraction if idx == 0 else 1.0
                # Use math_slots[idx]["consumption_kwh"], which already replaces historical avg_boiler
                # with actual planned_boiler (no avg_boiler + planned_boiler double-counting).
                slot_consumption_rate = (
                    math_slots[idx].get("consumption_kwh", 0.0)
                    + slot.get("ev_kwh", 0.0)
                )
                slot_pv_rate = slot.get("pv_kwh", 0.0)
                total_consumption = slot_consumption_rate * slot_rem_frac
                effective_pv = slot_pv_rate * slot_rem_frac
                pv_surplus = max(0.0, effective_pv - total_consumption)
                pv_surplus_rate = max(0.0, slot_pv_rate - slot_consumption_rate)
                if pv_surplus > 0.1:
                    action = "solar_export"
                    solar_export_hours.append({
                        "date": slot["date"],
                        "hour": slot["hour"],
                        "pv_kwh": round(pv_surplus, 2),
                    })
                elif pv_surplus_rate > 1e-4:
                    action = "normal"

            if idx == 0:
                slot_min_soc = dp_config.get_min_soc(slot["hour"], slot.get("date"))
                base_floor_soc = dp_config.battery_min_soc_morning if dp_config.battery_min_soc_morning is not None else float(dp_config.battery_min_soc)
                effective_min_soc = min(slot_min_soc, base_floor_soc)
                # Scale pv and consumption to remaining hour fraction for slot 0
                slot_consumption = (
                    math_slots[idx].get("consumption_kwh", 0.0)
                    + slot.get("ev_kwh", 0.0)
                ) * remaining_hour_fraction
                slot_pv = slot.get("pv_kwh", 0.0) * remaining_hour_fraction
                slot_pv_surplus = max(0.0, slot_pv - slot_consumption)

                # Anti-chattering: prevent mid-hour drop from self_consume to idle if house still has load
                # and battery is safely above minimum SOC (prevents micro-arbitrage jitter & fractional load drop)
                if (
                    self._last_hour_action == "self_consume"
                    and action == "idle"
                    and now.hour == self._last_action_hour
                    and slot.get("consumption_kwh", 0.0) > 0.01
                    and soc > (effective_min_soc + 0.2)
                ):
                    action = "self_consume"

                _slot_m_key = str(slot.get("date") or "")[:7]
                _monthly_blocked_slot0 = dp_config.limit_export_to_monthly_pv and (
                    float(dp_config.remaining_monthly_export.get(_slot_m_key, 0.0)) <= 1e-4
                )
                _daily_blocked_slot0 = (
                    dp_config.max_daily_discharge_kwh > 0.0
                    and rem_today <= 1e-4
                )
                can_hold_discharge = (
                    not slot.get("override")
                    and not dp_config.disable_discharge
                    and not _monthly_blocked_slot0
                    and not _daily_blocked_slot0
                    and slot.get("sell_price", 0.0) >= min_discharge_price
                    and slot.get("sell_price", 0.0) > 0.0
                    and soc > (effective_min_soc + 0.2)
                )

                # Anti-chattering for discharge: prevent mid-hour drop to self_consume/idle/normal/solar_export
                # only while discharge remains permitted by min_discharge_price and safe SOC
                if (
                    self._last_hour_action == "discharge"
                    and action in ("self_consume", "idle", "normal", "solar_export")
                    and now.hour == self._last_action_hour
                    and can_hold_discharge
                ):
                    action = "discharge"

                # Anti-chattering for grid_charge: prevent mid-hour drop to pv_charge/idle/normal
                # if grid charging was already active in this hour and hour remains cheap
                if (
                    self._last_hour_action == "grid_charge"
                    and action in ("pv_charge", "idle", "normal")
                    and now.hour == self._last_action_hour
                    and not slot.get("override")
                ):
                    if soc >= 95.0:
                        # Battery is virtually full; allow transition to pv_charge/idle
                        action = "pv_charge" if slot_pv_surplus > 0.0 else "idle"
                    elif slot.get("buy_price", 1.0) <= (global_min_buy + 0.15) or slot_pv_surplus < 0.5:
                        # Hour is cheap or PV surplus is not overwhelming; hold grid_charge
                        action = "grid_charge"
                        if energy <= 0.0:
                            needed_kwh = (95.0 - soc) * dp_config.battery_capacity / 100.0
                            energy = min(dp_config.battery_max_charge_power * remaining_hour_fraction, max(0.5, needed_kwh))

                # Anti-chattering for pv_charge: prevent flipping into grid_charge
                # when pv_charge was active in this hour, unless substantial net grid energy is required
                if (
                    self._last_hour_action == "pv_charge"
                    and action == "grid_charge"
                    and now.hour == self._last_action_hour
                    and not slot.get("override")
                ):
                    net_grid_needed = max(0.0, energy - slot_pv_surplus)
                    if soc >= 92.0 or net_grid_needed < 0.5:
                        action = "pv_charge"

                # Anti-chattering for pv_charge: prevent mid-hour drop to solar_export/idle/normal
                # when pv_charge was active in this hour and battery is not fully saturated
                if (
                    self._last_hour_action == "pv_charge"
                    and action in ("solar_export", "idle", "normal")
                    and now.hour == self._last_action_hour
                    and soc < 99.0
                    and not slot.get("override")
                ):
                    action = "pv_charge"

                # End-of-hour lock: if within 900s of the hour boundary and same hour,
                # prevent transient drop or premature cutoff if battery is within safe limits
                now_m = now.minute
                now_s = now.second
                rem_sec = (59 - now_m) * 60 + (60 - now_s)
                if rem_sec < 900 and now.hour == self._last_action_hour and not slot.get("override"):
                    if self._last_hour_action == "discharge" and can_hold_discharge:
                        action = "discharge"
                    elif self._last_hour_action == "pv_charge" and soc < 99.0:
                        action = "pv_charge"
                    elif self._last_hour_action == "self_consume" and soc > (effective_min_soc + 0.2):
                        action = "self_consume"
                    elif self._last_hour_action == "grid_charge" and soc < 95.0:
                        action = "grid_charge"
                current_action = action

            # Calculate cheap_ahead for the slot (next 6 hours, ONLY negative price)
            cheap_ahead = False
            if action != "self_consume":
                horizon_end = min(idx + 7, len(slots))
                for f_idx in range(idx + 1, horizon_end):
                    future_p_buy = slots[f_idx]["buy_price"]
                    if future_p_buy < 0.0:
                        cheap_ahead = True
                        break

            _is_override_slot = bool(slot.get("override"))
            _map_fn = map_override_to_physical if _is_override_slot else map_dp_to_physical
            physical_mode, mapping_reason = _map_fn(
                action=action,
                sell_price=slot["sell_price"],
                pv_kwh=slot["pv_kwh"],
                min_sell_price=min_sell_price,
                min_discharge_price=min_discharge_price,
                cheap_ahead=cheap_ahead,
            )

            expected_soc_val = stats.get("expected_trajectory", [])[idx] if idx < len(stats.get("expected_trajectory", [])) else 0.0
            # Calculate curtailed solar energy
            mode_config = INVERTER_MODES.get(physical_mode)
            curtail_active = mode_config.curtail_pv if mode_config else False
            wasted = 0.0
            if curtail_active:
                consumption_actual = (
                    float(math_slots[idx].get("consumption_kwh", 0.0) or 0.0)
                    + float(slot.get("ev_kwh", 0.0) or 0.0)
                )
                battery_charge = float(energy) if action in ("pv_charge", "grid_charge") else 0.0
                wasted = max(0.0, float(slot.get("pv_kwh", 0.0) or 0.0) - consumption_actual - battery_charge)
                wasted = round(wasted, 4)

            if slot["date"] == today_str:
                sum_curtailed_today += wasted
            elif slot["date"] == tomorrow_str:
                sum_curtailed_tomorrow += wasted

            schedule.append({
                "date": slot["date"],
                "hour": slot["hour"],
                "buy_price": slot["buy_price"],
                "sell_price": slot["sell_price"],
                "pv_kwh": slot["pv_kwh"],
                "consumption_kwh": slot["consumption_kwh"],
                "action": action,
                "physical_mode": physical_mode,
                "mapping_reason": mapping_reason,
                "energy_kwh": round(energy, 2),
                "expected_soc": expected_soc_val,
                "planned_boiler_kwh": slot["planned_boiler_kwh"],
                "curtailed_pv_kwh": wasted,
            })

        return {
            "current_action": current_action,
            "charge_hours": chg_h,
            "discharge_hours": dis_h,
            "pv_charge_hours": pvc_h,
            "self_consume_hours": sc_h,
            "paid_import_hours": pim_h,
            "solar_export_hours": solar_export_hours,
            "schedule": schedule,
            "stats": stats,
            "error": None,
            "curtailed_pv_today": round(sum_curtailed_today, 2),
            "curtailed_pv_tomorrow": round(sum_curtailed_tomorrow, 2),
            "applied_weekly_rte_pct": round(weekly_rte * 100.0, 1),
            "applied_charge_efficiency_pct": round(live_eta_charge * 100.0, 1),
            "applied_discharge_efficiency_pct": round(live_eta_discharge * 100.0, 1),
        }


class EmsSchedulerSensor(SensorEntity):
    """EMS Scheduler State and Overrides Sensor."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _HYSTERESIS_W = 200
    _BUFFER_WINDOW_S = 180  # 3 minutes

    def __init__(self, entry_id: str, device_name: str, entry: ConfigEntry) -> None:
        """Initialize the scheduler sensor."""
        self._entry_id = entry_id
        self._device_name = device_name
        self._entry = entry
        self._attr_name = "Scheduler"
        self._attr_unique_id = f"{entry_id}_scheduler"
        self.entity_id = "sensor.scheduler"

        self._pv_buffer: deque = deque()
        self._load_buffer: deque = deque()
        self._dynamic_sale_pv_active: bool = False
        self._pv_export_soc_override_active: bool = False
        self._last_active_power_w: float = 0.0
        self._last_active_amps: float = 0.0
        self._last_active_hour: int = -1
        self._set_power_w: float = 0.0
        self._set_amps: float = 0.0
        self._set_action: str | None = None
        self._set_hour: int = -1
        self._grid_sensor_id: str | None = None
        self._grid_outage: bool = False
        self._grid_outage_start: str | None = None
        self._grid_recovery_timer_canceler = None
        self._offgrid_history: list = []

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

    # ------------------------------------------------------------------
    # Rolling average helpers
    # ------------------------------------------------------------------
    def _push_buffer(self, buf: deque, value_w: float) -> None:
        """Append timestamped reading and trim entries older than 3 min."""
        now_ts = time.monotonic()
        buf.append((now_ts, value_w))
        cutoff = now_ts - self._BUFFER_WINDOW_S
        while buf and buf[0][0] < cutoff:
            buf.popleft()

    def _avg_buffer(self, buf: deque) -> float | None:
        """Return mean of buffer values, or None if empty."""
        if not buf:
            return None
        return sum(v for _, v in buf) / len(buf)

    def _read_power_w(self, entity_id: str | None) -> float | None:
        """Read a power sensor value and normalise to watts."""
        if not entity_id:
            return None
        state = self.hass.states.get(entity_id)
        if not state or state.state in (None, "unknown", "unavailable"):
            return None
        try:
            val = float(state.state)
        except (ValueError, TypeError):
            return None
        unit = (state.attributes.get("unit_of_measurement") or "").strip()
        if unit.lower() in ("kw",):
            val *= 1000.0
        return val

    def _update_dynamic_switching(self) -> None:
        """Update the dynamic override state based on rolling buffers."""
        # Calculate PV Export SOC override (SOC > 90% and time >= 12)
        config = self._entry.data
        options = self._entry.options
        bat_soc_entity_id = options.get(CONF_BAT_SOC_ENTITY, config.get(CONF_BAT_SOC_ENTITY))

        soc = None
        if bat_soc_entity_id:
            soc_state = self.hass.states.get(bat_soc_entity_id)
            if soc_state and soc_state.state not in (None, "unknown", "unavailable"):
                try:
                    soc = float(soc_state.state)
                except (ValueError, TypeError):
                    pass

        now = dt_util.now()
        if now.hour < 12 or soc is None:
            self._pv_export_soc_override_active = False
        else:
            if self._pv_export_soc_override_active:
                if soc < 88.0:
                    self._pv_export_soc_override_active = False
            else:
                if soc > 90.0:
                    self._pv_export_soc_override_active = True

        dp_state = self.hass.states.get("sensor.dp")
        if dp_state is None or dp_state.state in ("unknown", "unavailable"):
            self._dynamic_sale_pv_active = False
            return

        schedule = self._slice_schedule_from_now(dp_state.attributes.get("schedule", []), now)
        if not schedule:
            self._dynamic_sale_pv_active = False
            return

        base_mode = schedule[0].get("physical_mode", dp_state.state)

        # Dynamic switching is only evaluated if base planned mode is sale_pv_no_bat
        if base_mode != "sale_pv_no_bat":
            self._dynamic_sale_pv_active = False
            return

        avg_pv = self._avg_buffer(self._pv_buffer)
        avg_load = self._avg_buffer(self._load_buffer)

        # Fall back if we don't have enough data
        if avg_pv is None or avg_load is None:
            self._dynamic_sale_pv_active = False
            return

        if self._dynamic_sale_pv_active:
            if avg_pv > avg_load + self._HYSTERESIS_W:
                self._dynamic_sale_pv_active = False
        else:
            if avg_pv < avg_load - self._HYSTERESIS_W:
                self._dynamic_sale_pv_active = True

    def _is_monthly_export_blocked(self) -> tuple[bool, str]:
        """Return (blocked, reason) when monthly PV-balanced export quota is exhausted or unavailable."""
        config = self._entry.data
        options = self._entry.options
        storage = self.hass.data.get(DOMAIN, {}).get(self._entry_id, {}).get("storage")
        enabled = bool(getattr(
            storage,
            "limit_export_to_monthly_pv",
            options.get(
                CONF_LIMIT_EXPORT_TO_MONTHLY_PV,
                config.get(CONF_LIMIT_EXPORT_TO_MONTHLY_PV, DEFAULT_LIMIT_EXPORT_TO_MONTHLY_PV),
            ),
        )) if storage is not None else bool(options.get(
            CONF_LIMIT_EXPORT_TO_MONTHLY_PV,
            config.get(CONF_LIMIT_EXPORT_TO_MONTHLY_PV, DEFAULT_LIMIT_EXPORT_TO_MONTHLY_PV),
        ))
        if not enabled:
            return False, ""

        tracker = self.hass.data.get(DOMAIN, {}).get(self._entry_id, {}).get("monthly_export_tracker")
        if tracker is None:
            return True, "monthly_pv_export_limit_reached: tracker_not_ready"

        snap = tracker.get_budget_snapshot()
        rem = snap.get("remaining_kwh")
        if snap.get("fail_closed") or rem is None:
            return True, f"monthly_pv_export_limit_reached: sensor_unavailable ({snap.get('status', 'unknown')})"

        if float(rem) <= 0.0:
            pv_m = snap.get("monthly_pv_kwh")
            exp_m = snap.get("monthly_export_kwh")
            margin = snap.get("safety_margin_kwh", 0.0)
            pv_s = f"{pv_m:.2f}" if pv_m is not None else "n/a"
            exp_s = f"{exp_m:.2f}" if exp_m is not None else "n/a"
            return True, f"monthly_pv_export_limit_reached: remaining=0.00 kWh (pv={pv_s}, exp={exp_s}, margin={margin:.2f})"

        return False, "" 

    @staticmethod
    def _slice_schedule_from_now(schedule: list[dict] | None, now: datetime) -> list[dict]:
        """Slice DP schedule starting at current local (date, hour) or nearest upcoming slot."""
        if not schedule:
            return []
        today_str = now.strftime("%Y-%m-%d")
        current_hour = now.hour
        first_upcoming_idx: int | None = None
        for idx, slot in enumerate(schedule):
            if not isinstance(slot, dict):
                continue
            slot_date = str(slot.get("date") or "")
            slot_hour = _safe_int(slot.get("hour"))
            if slot_hour is None:
                continue
            if slot_date == today_str and slot_hour == current_hour:
                return schedule[idx:]
            if first_upcoming_idx is None and (slot_date, slot_hour) >= (today_str, current_hour):
                first_upcoming_idx = idx
        if first_upcoming_idx is not None:
            return schedule[first_upcoming_idx:]
        return schedule

    def _get_max_daily_discharge_kwh(self, storage: Any) -> float:
        """Read configured max daily discharge cap in kWh."""
        config = self._entry.data
        options = self._entry.options
        raw = getattr(
            storage,
            "max_daily_discharge_kwh",
            options.get(
                CONF_MAX_DAILY_DISCHARGE_KWH,
                config.get(CONF_MAX_DAILY_DISCHARGE_KWH, DEFAULT_MAX_DAILY_DISCHARGE_KWH),
            ),
        )
        return float(_safe_float(raw, 0.0) or 0.0)

    def _is_daily_discharge_blocked(self, storage: Any) -> tuple[bool, str]:
        """Return (blocked, reason) when daily battery-to-grid discharge limit is exhausted."""
        max_daily = self._get_max_daily_discharge_kwh(storage)
        if max_daily <= 0.0:
            return True, "daily_battery_discharge_limit_reached: 0.00 >= 0.00 kWh"
        cur_sold = 0.0
        sold_state = self.hass.states.get("sensor.ems_battery_to_grid_today")
        if sold_state and sold_state.state not in (None, "unknown", "unavailable"):
            cur_sold = float(_safe_float(sold_state.state, 0.0) or 0.0)
        if cur_sold >= max_daily:
            return True, f"daily_battery_discharge_limit_reached: {cur_sold:.2f} >= {max_daily:.2f} kWh"
        return False, ""

    @staticmethod
    def _is_override_effective(
        active_override: str | None,
        soc: float | None,
        schedule: list[dict],
        storage: Any,
        now: datetime,
    ) -> bool:
        """Return True when active manual override has not yet reached its target_soc."""
        if not active_override:
            return False
        parts = active_override.split(":", 1)
        ov_act = parts[0]
        ov_target = _safe_float(parts[1]) if len(parts) == 2 else None
        if ov_act == "grid_charge":
            target_soc = ov_target if ov_target is not None else 100.0
            return soc is None or soc < target_soc
        if ov_act == "discharge":
            if ov_target is not None:
                target_soc = ov_target
            else:
                min_morning = float(getattr(storage, "min_bat_soc_morning", 15.0))
                min_evening = float(getattr(storage, "min_bat_soc_evening", 15.0))
                if now.hour < 12:
                    target_soc = min_morning
                else:
                    today_str = now.strftime("%Y-%m-%d")
                    lsh = max(
                        (
                            int(s.get("hour", 0))
                            for s in schedule
                            if s.get("date") == today_str
                            and s.get("action") == "discharge"
                            and (_safe_int(s.get("hour"), 0) or 0) >= 12
                        ),
                        default=-1,
                    )
                    target_soc = min_evening if (lsh >= 12 and now.hour <= lsh) else min_morning
            return soc is None or soc > target_soc
        return True

    @property
    def native_value(self) -> str | None:
        """Return the state of the scheduler (current active mode)."""
        config = self._entry.data
        options = self._entry.options
        from .const import CONF_BAT_SOC_ENTITY, CONF_BAT_SOC_EMERGENCY, DEFAULT_BAT_SOC_EMERGENCY

        # Safety Guard: If grid is lost, force OffGrid mode with highest priority
        if self._grid_outage:
            return "OffGrid"

        bat_soc_entity_id = options.get(CONF_BAT_SOC_ENTITY, config.get(CONF_BAT_SOC_ENTITY))
        bat_soc_emergency_val = options.get(CONF_BAT_SOC_EMERGENCY, config.get(CONF_BAT_SOC_EMERGENCY, DEFAULT_BAT_SOC_EMERGENCY))
        try:
            bat_soc_emergency_val = float(bat_soc_emergency_val)
        except (ValueError, TypeError):
            bat_soc_emergency_val = DEFAULT_BAT_SOC_EMERGENCY

        # Read actual SOC
        soc = None
        if bat_soc_entity_id:
            soc_state = self.hass.states.get(bat_soc_entity_id)
            if soc_state and soc_state.state not in (None, "unknown", "unavailable"):
                try:
                    soc = float(soc_state.state)
                except (ValueError, TypeError):
                    pass

        # If actual SOC is <= emergency threshold, force bat_emergency
        if soc is not None and soc <= bat_soc_emergency_val:
            return "bat_emergency"

        storage = self.hass.data[DOMAIN][self._entry_id]["storage"]
        overrides = storage.get_overrides()

        # Calculate active override for the current hour
        now = dt_util.now()
        today_str = now.strftime("%Y-%m-%d")
        current_hour = now.hour
        active_override = overrides.get(today_str, {}).get(str(current_hour))

        dp_state = self.hass.states.get("sensor.dp")
        schedule = (
            self._slice_schedule_from_now(dp_state.attributes.get("schedule", []), now)
            if dp_state is not None
            else []
        )

        override_effective = self._is_override_effective(active_override, soc, schedule, storage, now)
        if active_override is not None and override_effective:
            # Parse override action (may be "action:target_soc" format)
            active_override_action = active_override.split(":", 1)[0]
            current_slot = schedule[0] if schedule else {}
            sell_price = current_slot.get("sell_price", 0.0)
            pv_kwh = current_slot.get("pv_kwh", 0.0)

            cheap_ahead = False
            if active_override_action != "self_consume" and schedule:
                horizon_end = min(7, len(schedule))
                for f_idx in range(1, horizon_end):
                    future_p_buy = schedule[f_idx].get("buy_price", 99.0)
                    if future_p_buy < 0.0:
                        cheap_ahead = True
                        break

            physical_mode, _ = map_override_to_physical(
                action=active_override_action,
                sell_price=sell_price,
                pv_kwh=pv_kwh,
                min_sell_price=storage.min_sell_price,
                min_discharge_price=storage.min_discharge_price,
                cheap_ahead=cheap_ahead,
            )
            if physical_mode == "sale_pv_bat" and (
                self._is_daily_discharge_blocked(storage)[0] or self._is_monthly_export_blocked()[0]
            ):
                return "sale_pv"
            return physical_mode

        if dp_state is None or dp_state.state in ("unknown", "unavailable"):
            return None

        if not schedule:
            return None

        base_mode = schedule[0].get("physical_mode", dp_state.state)

        # Apply battery SOC > 90% and time >= 12 override for pv export (sale_pv_no_bat)
        if not override_effective and base_mode == "sale_pv_no_bat" and self._pv_export_soc_override_active:
            return "sale_pv"

        # Apply precalculated dynamic switching
        if base_mode == "sale_pv_no_bat" and self._dynamic_sale_pv_active:
            return "sale_pv"

        # Apply PV surplus override for IDLE mode
        if not override_effective and base_mode == "idle":
            pv_sensor_id = options.get(CONF_CURRENT_PV_GENERATION, config.get(CONF_CURRENT_PV_GENERATION))
            load_sensor_id = options.get(CONF_CURRENT_HOUSE_CONSUMPTION, config.get(CONF_CURRENT_HOUSE_CONSUMPTION))

            current_pv = self._avg_buffer(self._pv_buffer)
            if current_pv is None and pv_sensor_id:
                current_pv = self._read_power_w(pv_sensor_id)

            current_load = self._avg_buffer(self._load_buffer)
            if current_load is None and load_sensor_id:
                current_load = self._read_power_w(load_sensor_id)

            if current_pv is not None and current_load is not None and current_pv > (current_load + 50.0):
                current_slot = schedule[0] if schedule else {}
                try:
                    sell_price = float(current_slot.get("sell_price", 0.0))
                except (ValueError, TypeError):
                    sell_price = 0.0
                try:
                    min_sell_price = float(storage.min_sell_price)
                except (ValueError, TypeError):
                    min_sell_price = 0.0

                return "sale_pv" if sell_price >= min_sell_price else "stop_sale"

        if base_mode == "sale_pv_bat" and (
            self._is_daily_discharge_blocked(storage)[0] or self._is_monthly_export_blocked()[0]
        ):
            return "sale_pv"

        return base_mode

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes."""
        storage = self.hass.data[DOMAIN][self._entry_id]["storage"]
        dp_state = self.hass.states.get("sensor.dp")

        now = dt_util.now()
        today_str = now.strftime("%Y-%m-%d")
        current_hour = now.hour

        schedule = []
        last_dp_call = None
        if dp_state is not None:
            schedule = self._slice_schedule_from_now(dp_state.attributes.get("schedule", []), now)
            last_dp_call = dp_state.attributes.get("last_calculation")

        overrides = storage.get_overrides()

        # Calculate active override for the current hour
        active_override = overrides.get(today_str, {}).get(str(current_hour))

        # Retrieve configuration details for SOC estimation
        config = self._entry.data
        options = self._entry.options
        from .const import (
            CONF_BAT_CAPACITY_ENTITY,
            CONF_BAT_SOC_ENTITY,
            CONF_MIN_BAT_SOC,
            DEFAULT_MIN_BAT_SOC,
            CONF_BAT_SOC_EMERGENCY,
            DEFAULT_BAT_SOC_EMERGENCY,
        )

        bat_capacity_entity_id = options.get(CONF_BAT_CAPACITY_ENTITY, config.get(CONF_BAT_CAPACITY_ENTITY))
        if bat_capacity_entity_id in ("sensor.inverter_battery_capacity", ""):
            bat_capacity_entity_id = None
        bat_soc_entity_id = options.get(CONF_BAT_SOC_ENTITY, config.get(CONF_BAT_SOC_ENTITY))
        bat_voltage_entity_id = options.get(CONF_BAT_VOLTAGE, config.get(CONF_BAT_VOLTAGE))
        bms_ccl_entity_id = options.get(CONF_BAT_MAX_CHARGE_CURRENT_ENTITY, config.get(CONF_BAT_MAX_CHARGE_CURRENT_ENTITY))
        min_bat_soc_evening = float(getattr(storage, "min_bat_soc_evening", 15.0))
        min_bat_soc_morning = float(getattr(storage, "min_bat_soc_morning", 15.0))
        base_min_soc = min(min_bat_soc_evening, min_bat_soc_morning)
        min_bat_soc = base_min_soc
        bat_soc_emergency_val = options.get(CONF_BAT_SOC_EMERGENCY, config.get(CONF_BAT_SOC_EMERGENCY, DEFAULT_BAT_SOC_EMERGENCY))
        try:
            bat_soc_emergency_val = float(bat_soc_emergency_val)
        except (ValueError, TypeError):
            bat_soc_emergency_val = DEFAULT_BAT_SOC_EMERGENCY

        bat_max_charge_power = float(options.get(
            CONF_BAT_MAX_CHARGE_POWER,
            config.get(CONF_BAT_MAX_CHARGE_POWER, DEFAULT_BAT_MAX_CHARGE_POWER)
        ))
        bat_max_discharge_power = float(options.get(
            CONF_BAT_MAX_DISCHARGE_POWER,
            config.get(CONF_BAT_MAX_DISCHARGE_POWER, DEFAULT_BAT_MAX_DISCHARGE_POWER)
        ))
        max_daily_discharge_kwh = float(getattr(storage, "max_daily_discharge_kwh", options.get(
            CONF_MAX_DAILY_DISCHARGE_KWH,
            config.get(CONF_MAX_DAILY_DISCHARGE_KWH, DEFAULT_MAX_DAILY_DISCHARGE_KWH)
        )))

        # Parse capacity with fallback
        bat_capacity_fallback = float(options.get(CONF_BAT_CAPACITY_FALLBACK, config.get(CONF_BAT_CAPACITY_FALLBACK, DEFAULT_BAT_CAPACITY_FALLBACK)))
        capacity = self.hass.data[DOMAIN].get("last_known_capacity", bat_capacity_fallback) if bat_capacity_entity_id else bat_capacity_fallback
        if bat_capacity_entity_id:
            cap_state = self.hass.states.get(bat_capacity_entity_id)
            if cap_state and cap_state.state not in (None, "unknown", "unavailable"):
                try:
                    val = float(cap_state.state)
                    if val > 0.0:
                        unit = cap_state.attributes.get("unit_of_measurement")
                        if unit == "Wh" or val > 100.0:
                            val = val / 1000.0
                        capacity = val
                except (ValueError, TypeError):
                    pass

        # Parse SOC
        soc = 50.0
        if bat_soc_entity_id:
            soc_state = self.hass.states.get(bat_soc_entity_id)
            if soc_state and soc_state.state not in (None, "unknown", "unavailable"):
                try:
                    val = float(soc_state.state)
                    if 0.0 <= val <= 100.0:
                        soc = val
                    else:
                        ems_log(
                            self.hass,
                            _LOGGER,
                            logging.ERROR,
                            f"Battery SOC value {val}% from '{bat_soc_entity_id}' is outside the valid range [0, 100]. Please verify that 'Battery State of Charge (SOC)' is configured with the correct sensor in integration settings."
                        )
                except (ValueError, TypeError):
                    pass

        # Parse voltage
        voltage = 51.2
        if bat_voltage_entity_id and bat_voltage_entity_id != bat_capacity_entity_id:
            volt_state = self.hass.states.get(bat_voltage_entity_id)
            if volt_state and volt_state.state not in (None, "unknown", "unavailable"):
                try:
                    voltage = float(volt_state.state)
                except (ValueError, TypeError):
                    pass
        safe_voltage = voltage if voltage > 0.0 else 51.2

        # Optional live BMS max charge current (CCL) in Amps -> Watt cap for top-off
        bms_ccl_max_w: float | None = None
        if bms_ccl_entity_id:
            ccl_state = self.hass.states.get(bms_ccl_entity_id)
            if ccl_state and ccl_state.state not in (None, "unknown", "unavailable"):
                try:
                    ccl_a = float(ccl_state.state)
                    if ccl_a >= 0.0:
                        bms_ccl_max_w = ccl_a * safe_voltage
                except (ValueError, TypeError):
                    pass

        # Simulate SOC, power and current progression over the plan
        usable_capacity = capacity * (1 - base_min_soc / 100)
        current_usable = capacity * (soc - base_min_soc) / 100
        current_usable = max(0.0, min(current_usable, usable_capacity))

        usable_energy = current_usable
        safe_capacity = capacity if capacity > 0.0 else 5.12
        current_physical_kwh = safe_capacity * (soc / 100.0) if soc is not None else safe_capacity * 0.5

        # Determine live battery efficiency
        weekly_rte = _safe_weekly_rte(self.hass)

        try:
            live_eta_charge = round(math.sqrt(weekly_rte), 4)
            live_eta_discharge = round(math.sqrt(weekly_rte), 4)
        except Exception:
            live_eta_charge = 0.930
            live_eta_discharge = 0.930

        dispatched_plan = []

        # For the first slot (current hour), energy_kwh covers only the
        # remaining portion of the hour. Normalize it back to a full-hour rate
        # so that displayed power/amps reflect the actual operating level.
        now_minute = now.minute
        now_second = now.second
        remaining_seconds = (59 - now_minute) * 60 + (60 - now_second)
        remaining_hour_fraction = max(remaining_seconds / 3600.0, 1 / 3600.0)

        # Compute last discharge hour in [12..23] per date for dynamic morning min SOC
        last_sell_hour_by_date: dict[str, int] = {}
        for _s in schedule:
            if _s.get("action") == "discharge":
                _s_date = _s.get("date", "")
                _s_hour = int(_s.get("hour", 0))
                if _s_hour >= 12:
                    if _s_date not in last_sell_hour_by_date or _s_hour > last_sell_hour_by_date[_s_date]:
                        last_sell_hour_by_date[_s_date] = _s_hour

        override_effective = self._is_override_effective(active_override, soc, schedule, storage, now)
        limit_blocked_reason: str | None = None

        for slot_idx, slot in enumerate(schedule):
            action = slot.get("action", "idle")
            energy = slot.get("energy_kwh", 0.0)

            power_w = 0.0
            current_a = 0.0

            # If battery is in emergency state, force first slot to bat_emergency with 0 energy
            if slot_idx == 0 and soc is not None and soc <= bat_soc_emergency_val:
                action = "bat_emergency"
                energy = 0.0
                energy_for_power = 0.0
            else:
                # Normalize first slot energy to full-hour rate for power display
                if slot_idx == 0 and remaining_hour_fraction < 1.0:
                    energy_for_power = energy / remaining_hour_fraction
                    if action in ("discharge", "self_consume"):
                        energy_for_power = min(energy_for_power, bat_max_discharge_power / 1000.0)
                    elif action in ("grid_charge", "pv_charge"):
                        energy_for_power = min(energy_for_power, bat_max_charge_power / 1000.0)
                    else:
                        energy_for_power = min(energy_for_power, max(bat_max_charge_power, bat_max_discharge_power) / 1000.0)
                else:
                    energy_for_power = energy

            if action in ("grid_charge", "pv_charge"):
                slot_start_soc = (
                    soc
                    if (slot_idx == 0 and soc is not None)
                    else max(0.0, min(100.0, (current_physical_kwh / safe_capacity) * 100.0))
                )
                end_usable = min(usable_capacity, usable_energy + energy)
                current_physical_kwh = min(safe_capacity, current_physical_kwh + energy)
                slot_end_soc = max(0.0, min(100.0, (current_physical_kwh / safe_capacity) * 100.0))
                energy_for_power = min(energy_for_power, bat_max_charge_power / 1000.0)
                is_top_off = (
                    action == "grid_charge"
                    and energy_for_power > 0.0
                    and slot_start_soc >= 90.0
                    and slot_end_soc >= 99.0
                )
                # 3x power headroom for small grid charge (<1.0 kWh) to prevent battery sag and absorb home surges from grid
                if is_top_off:
                    base_power_w = energy_for_power * (3000.0 if energy_for_power < 1.0 else 1000.0)
                    power_w = compute_top_off_power_w(
                        base_power_w,
                        bat_max_charge_power,
                        bms_ccl_max_w if slot_idx == 0 else None,
                    )
                elif action == "grid_charge" and 0.0 < energy_for_power < 1.0:
                    power_w = min(bat_max_charge_power, max(600.0, energy_for_power * 3000.0))
                else:
                    power_w = min(bat_max_charge_power, energy_for_power * 1000.0)
                if slot_idx == 0 and bms_ccl_max_w is not None:
                    power_w = min(power_w, bms_ccl_max_w)
                current_a = power_w / safe_voltage
            elif action in ("discharge", "self_consume"):
                end_usable = max(0.0, usable_energy - energy)
                current_physical_kwh = max(0.0, current_physical_kwh - energy)
                energy_for_power = min(energy_for_power, bat_max_discharge_power / 1000.0)
                power_w = min(bat_max_discharge_power, energy_for_power * 1000.0)
                current_a = power_w / safe_voltage
            else:
                end_usable = usable_energy

            try:
                slot_hour = int(slot.get("hour", current_hour))
            except (ValueError, TypeError):
                slot_hour = current_hour
            # Dynamic min SOC with 12:00 reference point:
            # - Before 12:00: always morning limit
            # - From 12:00: evening limit up to last sale hour, morning limit thereafter or if no sales
            _slot_date = str(slot.get("date", ""))
            if slot_hour < 12:
                slot_min_bat_soc = min_bat_soc_morning
            elif _slot_date in last_sell_hour_by_date:
                if 12 <= slot_hour <= last_sell_hour_by_date[_slot_date]:
                    slot_min_bat_soc = min_bat_soc_evening
                else:
                    slot_min_bat_soc = min_bat_soc_morning
            else:
                slot_min_bat_soc = min_bat_soc_morning

            # If action is discharge but calculated power dropped to 0 (e.g. at end-of-hour discrete step),
            # hold max discharge power as long as SOC is above cutoff
            if action == "discharge" and power_w <= 0.0 and soc is not None and soc > (slot_min_bat_soc + 0.5):
                power_w = round(bat_max_discharge_power, 1)
                current_a = round(power_w / safe_voltage, 1)

            # Calculate SOC at the end of the hour based on continuous physical battery energy
            end_soc = max(0.0, min(100.0, (current_physical_kwh / safe_capacity) * 100.0))

            slot_soc = soc if (slot_idx == 0 and soc is not None) else end_soc
            slot_data = {
                **slot,
                "soc": round(soc if (slot_idx == 0 and soc is not None and soc <= bat_soc_emergency_val) else end_soc, 1),
                "power_w": round(power_w, 1),
                "current_a": round(current_a, 1),
            }
            if slot_idx == 0 and soc is not None and soc <= bat_soc_emergency_val:
                slot_data["action"] = "bat_emergency"
                slot_data["physical_mode"] = "bat_emergency"
            else:

                slot_date = slot.get("date", today_str)
                slot_override = overrides.get(slot_date, {}).get(str(slot_hour))

                if slot_override and slot_idx == 0:
                    _ov_parts = slot_override.split(":", 1)
                    _ov_act = _ov_parts[0]
                    _ov_target_soc = None
                    if len(_ov_parts) == 2:
                        try:
                            _ov_target_soc = float(_ov_parts[1])
                        except (ValueError, TypeError):
                            _ov_target_soc = None

                    if _ov_act == "grid_charge":
                        _target_soc = _ov_target_soc if _ov_target_soc is not None else 100.0
                        if slot_soc < _target_soc:
                            slot_data["action"] = "grid_charge"
                            slot_data["physical_mode"] = "buy"
                            cvcc_m = get_cvcc_charge_multiplier(slot_soc)
                            is_top_off = (_target_soc >= 99.0 and slot_soc >= 90.0)

                            # Required power to reach _target_soc over remaining time
                            rem_fraction = remaining_hour_fraction if (slot_idx == 0 and remaining_hour_fraction > 0) else 1.0
                            soc_gap = max(0.0, _target_soc - slot_soc)
                            eff_chg = live_eta_charge if live_eta_charge > 0 else 1.0
                            req_p_w = (soc_gap / 100.0 * safe_capacity) / (rem_fraction * eff_chg) * 1000.0

                            # Top-off (>=90% -> >=99%) enforces >=3500W (or live BMS CCL cap if configured) so YamBMS Auto CVL handles taper
                            if is_top_off:
                                p_w = round(
                                    compute_top_off_power_w(
                                        req_p_w,
                                        bat_max_charge_power,
                                        bms_ccl_max_w if slot_idx == 0 else None,
                                    ),
                                    1,
                                )
                            else:
                                p_w = min(bat_max_charge_power * cvcc_m, max(600.0, req_p_w))
                                if slot_idx == 0 and bms_ccl_max_w is not None:
                                    p_w = min(p_w, bms_ccl_max_w)
                                p_w = round(p_w, 1)
                            slot_data["power_w"] = p_w
                            slot_data["current_a"] = round(p_w / safe_voltage, 1)
                            slot_data["target_soc"] = _target_soc

                            if slot_idx == 0 and soc is not None:
                                chg_kwh = (p_w / 1000.0) * rem_fraction * eff_chg
                                realistic_soc = round(min(_target_soc, min(100.0, soc + (chg_kwh / safe_capacity) * 100.0)), 1)
                                slot_data["soc"] = realistic_soc
                    elif _ov_act == "discharge":
                        _target_soc = _ov_target_soc if _ov_target_soc is not None else slot_min_bat_soc
                        if slot_soc > _target_soc:
                            slot_data["action"] = "discharge"
                            slot_data["physical_mode"] = "sale_pv_bat"

                            rem_fraction = remaining_hour_fraction if (slot_idx == 0 and remaining_hour_fraction > 0) else 1.0
                            soc_gap = max(0.0, slot_soc - _target_soc)
                            eff_dis = live_eta_discharge if live_eta_discharge > 0 else 1.0
                            req_p_w = (soc_gap / 100.0 * safe_capacity * eff_dis) / rem_fraction * 1000.0

                            p_w = round(min(bat_max_discharge_power, max(600.0, req_p_w)), 1)
                            slot_data["power_w"] = p_w
                            slot_data["current_a"] = round(p_w / safe_voltage, 1)
                            slot_data["target_soc"] = _target_soc

                            if slot_idx == 0 and soc is not None:
                                dis_kwh = (p_w / 1000.0) * rem_fraction / eff_dis
                                realistic_soc = round(max(_target_soc, max(slot_min_bat_soc, soc - (dis_kwh / safe_capacity) * 100.0)), 1)
                                slot_data["soc"] = realistic_soc
                    elif _ov_act in ("sale_pv_no_bat", "sale_pv", "sale_pv_bat", "stop_sale", "no_pv_sale_no_bat", "idle"):
                        slot_data["action"] = _ov_act
                        slot_data["physical_mode"] = _ov_act
                        slot_data["power_w"] = 0.0
                        slot_data["current_a"] = 0.0
                        if slot_idx == 0 and soc is not None:
                            slot_data["soc"] = round(soc, 1)

                if slot_idx == 0:
                    is_high_soc_override = (self._pv_export_soc_override_active and not override_effective)
                else:
                    is_high_soc_override = (slot_hour >= 12 and slot_soc > 90.0 and slot_override is None)

                if is_high_soc_override and slot_data.get("physical_mode") == "sale_pv_no_bat":
                    slot_data["physical_mode"] = "sale_pv"
                if (
                    slot_idx == 0
                    and slot_data.get("physical_mode") == "sale_pv_no_bat"
                    and self._dynamic_sale_pv_active
                ):
                    slot_data["physical_mode"] = "sale_pv"

            # Enforce daily battery discharge and monthly PV export limits on active slot
            if slot_idx == 0 and (
                slot_data.get("action") == "discharge"
                or slot_data.get("physical_mode") == "sale_pv_bat"
            ):
                _d_blocked, _d_reason = self._is_daily_discharge_blocked(storage)
                if _d_blocked:
                    slot_data["action"] = "self_consume"
                    slot_data["physical_mode"] = "sale_pv"
                    slot_data["mapping_reason"] = _d_reason
                    slot_data["power_w"] = 0.0
                    slot_data["current_a"] = 0.0
                    slot_data.pop("target_soc", None)
                    limit_blocked_reason = _d_reason
                else:
                    _m_blocked, _m_reason = self._is_monthly_export_blocked()
                    if _m_blocked:
                        slot_data["action"] = "self_consume"
                        slot_data["physical_mode"] = "sale_pv"
                        slot_data["mapping_reason"] = _m_reason
                        slot_data["power_w"] = 0.0
                        slot_data["current_a"] = 0.0
                        slot_data.pop("target_soc", None)
                        limit_blocked_reason = _m_reason

            if slot_idx == 0 and self._grid_outage:
                slot_data["action"] = "OffGrid"
                slot_data["physical_mode"] = "OffGrid"
                slot_data["mapping_reason"] = f"EMERGENCY: OffGrid | Grid lost at {self._grid_outage_start}"
                slot_data["power_w"] = 0.0
                slot_data["current_a"] = 0.0
                slot_data.pop("target_soc", None)

            dispatched_plan.append(slot_data)
            usable_energy = end_usable

        # Determine raw_mode and mapping_reason for the current state
        raw_mode = None
        mapping_reason = None

        if dp_state is not None and dp_state.state not in (None, "unknown", "unavailable"):
            raw_mode = dp_state.state

        if schedule:
            raw_mode = schedule[0].get("action", raw_mode)
            mapping_reason = schedule[0].get("mapping_reason")

        # Get base_mode for surplus check
        base_mode = None
        if schedule:
            base_mode = schedule[0].get("physical_mode")
        elif dp_state is not None:
            base_mode = dp_state.state

        # Apply PV surplus override for IDLE mode in attributes
        if not override_effective and base_mode == "idle" and not self._grid_outage:
            pv_sensor_id = options.get(CONF_CURRENT_PV_GENERATION, config.get(CONF_CURRENT_PV_GENERATION))
            load_sensor_id = options.get(CONF_CURRENT_HOUSE_CONSUMPTION, config.get(CONF_CURRENT_HOUSE_CONSUMPTION))

            current_pv = self._avg_buffer(self._pv_buffer)
            if current_pv is None and pv_sensor_id:
                current_pv = self._read_power_w(pv_sensor_id)

            current_load = self._avg_buffer(self._load_buffer)
            if current_load is None and load_sensor_id:
                current_load = self._read_power_w(load_sensor_id)

            if current_pv is not None and current_load is not None and current_pv > (current_load + 50.0):
                current_slot = schedule[0] if schedule else {}
                try:
                    sell_price = float(current_slot.get("sell_price", 0.0))
                except (ValueError, TypeError):
                    sell_price = 0.0
                try:
                    min_sell_price = float(storage.min_sell_price)
                except (ValueError, TypeError):
                    min_sell_price = 0.0

                overridden_mode = "sale_pv" if sell_price >= min_sell_price else "stop_sale"
                mapping_reason = f"idle_pv_surplus_override: {overridden_mode} (PV {current_pv:.1f}W > Load {current_load:.1f}W + 50W, Sell Price {sell_price:.4f} vs Min {min_sell_price:.4f})"
                if dispatched_plan:
                    dispatched_plan[0]["physical_mode"] = overridden_mode

        # Apply battery SOC > 90% and time >= 12 override for pv export mapping reason
        if not override_effective and base_mode == "sale_pv_no_bat" and self._pv_export_soc_override_active:
            if soc is not None:
                mapping_reason = f"soc_high_noon_override: sale_pv (SOC {soc:.1f}% > 90% (hysteresis >= 88%), hour {current_hour} >= 12)"
            else:
                mapping_reason = f"soc_high_noon_override: sale_pv (hour {current_hour} >= 12)"

        if active_override is not None and override_effective:
            raw_mode = active_override.split(":", 1)[0]
            current_slot = schedule[0] if schedule else {}
            sell_price = current_slot.get("sell_price", 0.0)
            pv_kwh = current_slot.get("pv_kwh", 0.0)

            cheap_ahead = False
            if raw_mode != "self_consume" and schedule:
                horizon_end = min(7, len(schedule))
                for f_idx in range(1, horizon_end):
                    future_p_buy = schedule[f_idx].get("buy_price", 99.0)
                    if future_p_buy < 0.0:
                        cheap_ahead = True
                        break

            _, override_reason = map_override_to_physical(
                action=raw_mode,
                sell_price=sell_price,
                pv_kwh=pv_kwh,
                min_sell_price=storage.min_sell_price,
                min_discharge_price=storage.min_discharge_price,
                cheap_ahead=cheap_ahead,
            )
            mapping_reason = f"override: {active_override} | {override_reason}"

        if limit_blocked_reason is not None and not self._grid_outage:
            raw_mode = "self_consume"
            mapping_reason = limit_blocked_reason

        if soc is not None and soc <= bat_soc_emergency_val and not self._grid_outage:
            raw_mode = "bat_emergency"
            mapping_reason = "battery_emergency"

        # Track the last active power/amps for the current hour
        if now.hour != self._last_active_hour:
            self._last_active_power_w = 0.0
            self._last_active_amps = 0.0
            self._last_active_hour = now.hour

        current_power = 0.0
        current_amps = 0.0
        current_target_soc = soc

        if dispatched_plan:
            current_slot = dispatched_plan[0]
            slot_power = float(current_slot.get("power_w", 0.0) or 0.0)
            slot_amps = float(current_slot.get("current_a", 0.0) or 0.0)
            slot_action = current_slot.get("action", raw_mode)

            # 5% Deadband filter: prevent jittering the inverter setpoint every second.
            # Update the baseline setpoint only if:
            # 1. Action/mode changed or hour changed.
            # 2. Power drops to 0.0 (stopped) or starts from 0.0.
            # 3. Calculated power deviates by > 5% from the currently set baseline.
            is_mode_changed = (slot_action != self._set_action or now.hour != self._set_hour)
            is_zero_transition = (slot_power <= 0.0 or self._set_power_w <= 0.0)

            if is_mode_changed or is_zero_transition:
                self._set_power_w = round(slot_power, 1)
                self._set_amps = round(slot_amps, 1)
                self._set_action = slot_action
                self._set_hour = now.hour
            else:
                delta_pct = abs(slot_power - self._set_power_w) / self._set_power_w
                if delta_pct > 0.05:
                    self._set_power_w = round(slot_power, 1)
                    self._set_amps = round(slot_amps, 1)

            if self._set_power_w > 0.0:
                self._last_active_power_w = self._set_power_w
                self._last_active_amps = self._set_amps

            current_power = self._set_power_w
            current_amps = self._set_amps
            current_slot["power_w"] = self._set_power_w
            current_slot["current_a"] = self._set_amps
            current_target_soc = current_slot.get("target_soc", current_slot.get("soc", soc))

        avg_pv = self._avg_buffer(self._pv_buffer)
        avg_load = self._avg_buffer(self._load_buffer)

        return {
            "current_plan": dispatched_plan,
            "last_dp_call": last_dp_call,
            "last_override_change": storage.last_override_change,
            "overrides": overrides,
            "active_override": "OffGrid" if self._grid_outage else active_override,
            "raw_mode": "OffGrid" if self._grid_outage else raw_mode,
            "mapping_reason": f"EMERGENCY: OffGrid | Grid offline since {self._grid_outage_start}" if self._grid_outage else mapping_reason,
            "grid_sensor": self._grid_sensor_id,
            "grid_outage": self._grid_outage,
            "grid_status": "offline" if self._grid_outage else "online",
            "offgrid_active": self._grid_outage,
            "offgrid_start": self._grid_outage_start,
            "offgrid_history": self._offgrid_history,
            "battery_soc": soc,
            "battery_soc_entity": bat_soc_entity_id,
            "profit_entity": "sensor.dp",
            "power": current_power,
            "target_soc": current_target_soc,
            "amps": current_amps,
            "avg_pv_w": round(avg_pv, 1) if avg_pv is not None else None,
            "avg_load_w": round(avg_load, 1) if avg_load is not None else None,
            "pv_load_switch_active": self._dynamic_sale_pv_active,
            "today_prices_source": self.hass.data.get(DOMAIN, {}).get("today_prices_source", "pstryk"),
            "today_is_forecast": (self.hass.data.get(DOMAIN, {}).get("today_prices_source") == "pradcast_forecast"),
            "tomorrow_prices_available": self.hass.data.get(DOMAIN, {}).get("price_tomorrow_has_data", False),
            "tomorrow_prices_source": self.hass.data.get(DOMAIN, {}).get("tomorrow_prices_source", "none"),
            "tomorrow_is_forecast": bool(
                self.hass.data.get(DOMAIN, {}).get(
                    "tomorrow_is_forecast",
                    self.hass.data.get(DOMAIN, {}).get("tomorrow_prices_source") == "pradcast_forecast",
                )
            ),
            "version": VERSION,
        }

    async def async_added_to_hass(self) -> None:
        """Handle entity registry addition."""
        await super().async_added_to_hass()

        # Listen for state changes of sensor.dp to update plan/scheduler state
        self.async_on_remove(
            async_track_state_change_event(
                self.hass, ["sensor.dp"], self._async_dp_changed
            )
        )

        # Subscribe to PV generation and house consumption power sensors
        config = self._entry.data
        options = self._entry.options
        pv_sensor_id = options.get(CONF_CURRENT_PV_GENERATION, config.get(CONF_CURRENT_PV_GENERATION))
        load_sensor_id = options.get(CONF_CURRENT_HOUSE_CONSUMPTION, config.get(CONF_CURRENT_HOUSE_CONSUMPTION))

        if pv_sensor_id:
            self.async_on_remove(
                async_track_state_change_event(
                    self.hass, [pv_sensor_id], self._async_pv_changed
                )
            )
        if load_sensor_id:
            self.async_on_remove(
                async_track_state_change_event(
                    self.hass, [load_sensor_id], self._async_load_changed
                )
            )

        # Listen for manual override updates
        self.async_on_remove(
            self.hass.bus.async_listen("ems_schedule_updated", self._async_override_changed)
        )

        # Subscribe to Grid Presence Sensor
        self._grid_sensor_id = options.get(CONF_GRID_SENSOR, config.get(CONF_GRID_SENSOR))
        if not self._grid_sensor_id and self.hass.states.get("binary_sensor.inverter_grid"):
            self._grid_sensor_id = "binary_sensor.inverter_grid"

        if self._grid_sensor_id:
            # Check initial state at startup
            initial_grid = self.hass.states.get(self._grid_sensor_id)
            if initial_grid and initial_grid.state == "off":
                self._grid_outage = True
                self._grid_outage_start = dt_util.now().isoformat()
                ems_log(self.hass, _LOGGER, logging.WARNING, f"[OFFGRID START] Grid initially offline via {self._grid_sensor_id} on startup. OffGrid mode active.")
                inverter_modes_list_id = options.get(CONF_INVERTER_MODES_LIST, config.get(CONF_INVERTER_MODES_LIST))
                if inverter_modes_list_id:
                    domain = inverter_modes_list_id.split(".")[0]
                    self.hass.async_create_task(
                        self.hass.services.async_call(
                            domain,
                            "select_option",
                            {"entity_id": inverter_modes_list_id, "option": "OffGrid"},
                            blocking=False,
                        )
                    )
            self.async_on_remove(
                async_track_state_change_event(
                    self.hass, [self._grid_sensor_id], self._async_grid_changed
                )
            )

        # Subscribe to Battery SOC sensor
        bat_soc_entity_id = options.get(CONF_BAT_SOC_ENTITY, config.get(CONF_BAT_SOC_ENTITY))
        if bat_soc_entity_id:
            self.async_on_remove(
                async_track_state_change_event(
                    self.hass, [bat_soc_entity_id], self._async_soc_changed
                )
            )

        # React immediately when monthly or daily discharge quota updates
        self.async_on_remove(
            self.hass.bus.async_listen("ems_monthly_export_updated", self._async_monthly_limit_changed)
        )
        self.async_on_remove(
            async_track_state_change_event(
                self.hass,
                ["sensor.ems_monthly_sellable_energy", "sensor.ems_battery_to_grid_today"],
                self._async_monthly_limit_changed,
            )
        )
        # Re-evaluate active slot and dynamic switching cleanly on every hour boundary (:00:00)
        self.async_on_remove(
            async_track_time_change(
                self.hass, self._async_hourly_trigger, minute=0, second=0
            )
        )

    async def async_will_remove_from_hass(self) -> None:
        """Cancel pending grid recovery timer before entity removal."""
        if self._grid_recovery_timer_canceler is not None:
            self._grid_recovery_timer_canceler()
            self._grid_recovery_timer_canceler = None
        await super().async_will_remove_from_hass()

    async def _async_hourly_trigger(self, _datetime_now) -> None:
        """Handle hourly transitions (including midnight slot switch before DP recalculates)."""
        self._update_dynamic_switching()
        self.async_write_ha_state()

    async def _async_dp_changed(self, event) -> None:
        """Handle DP sensor changes."""
        self._update_dynamic_switching()
        self.async_write_ha_state()

    async def _async_monthly_limit_changed(self, event) -> None:
        """Handle monthly PV export quota updates immediately."""
        self.async_write_ha_state()

    async def _async_grid_changed(self, event) -> None:
        """Handle grid presence sensor state changes."""
        new_state = event.data.get("new_state")
        if not new_state:
            return

        state_val = new_state.state
        now_dt = dt_util.now()
        now_iso = now_dt.isoformat()
        config = self._entry.data
        options = self._entry.options
        inverter_modes_list_id = options.get(CONF_INVERTER_MODES_LIST, config.get(CONF_INVERTER_MODES_LIST))

        if state_val == "off":
            # Grid lost!
            if self._grid_recovery_timer_canceler:
                self._grid_recovery_timer_canceler()
                self._grid_recovery_timer_canceler = None

            if not self._grid_outage:
                self._grid_outage = True
                self._grid_outage_start = now_iso
                ems_log(
                    self.hass,
                    _LOGGER,
                    logging.WARNING,
                    f"[OFFGRID START] Grid lost via {self._grid_sensor_id} at {now_iso}! Activating Emergency OffGrid mode.",
                )

                # Immediately switch inverter_modes_list to OffGrid
                if inverter_modes_list_id:
                    domain = inverter_modes_list_id.split(".")[0]
                    try:
                        await self.hass.services.async_call(
                            domain,
                            "select_option",
                            {"entity_id": inverter_modes_list_id, "option": "OffGrid"},
                            blocking=False,
                        )
                        ems_log(
                            self.hass,
                            _LOGGER,
                            logging.INFO,
                            f"[OFFGRID] Immediate switch of {inverter_modes_list_id} to OffGrid dispatched.",
                        )
                    except Exception as e:
                        ems_log(
                            self.hass,
                            _LOGGER,
                            logging.ERROR,
                            f"[OFFGRID] Failed to switch {inverter_modes_list_id}: {e}",
                        )

                self.async_write_ha_state()

        elif state_val == "on" and self._grid_outage:
            old_state = event.data.get("old_state")
            if self._grid_recovery_timer_canceler is not None and old_state and old_state.state == "on":
                return

            # Grid returned - schedule stabilization before clearing offgrid mode
            ems_log(
                self.hass,
                _LOGGER,
                logging.INFO,
                f"[OFFGRID RESTORING] Grid returned via {self._grid_sensor_id}. Starting {DEFAULT_GRID_RECOVERY_TIMEOUT_S}s stabilization timer...",
            )

            async def _finalize_recovery(*_):
                if self._grid_outage:
                    start_dt = dt_util.parse_datetime(self._grid_outage_start) if self._grid_outage_start else now_dt
                    dur_min = round((dt_util.now() - (start_dt or now_dt)).total_seconds() / 60.0, 1)
                    incident = {
                        "start": self._grid_outage_start,
                        "end": dt_util.now().isoformat(),
                        "duration_min": dur_min,
                    }
                    self._offgrid_history.insert(0, incident)
                    self._offgrid_history = self._offgrid_history[:10]  # keep last 10
                    self._grid_outage = False
                    self._grid_outage_start = None
                    self._grid_recovery_timer_canceler = None
                    ems_log(
                        self.hass,
                        _LOGGER,
                        logging.INFO,
                        f"[OFFGRID END] Grid stabilized after {dur_min} min. Restoring normal schedule.",
                    )

                    # Trigger state update
                    self.async_write_ha_state()

                    # Also switch inverter_modes_list back to normal mode
                    if inverter_modes_list_id:
                        domain = inverter_modes_list_id.split(".")[0]
                        normal_mode = self.native_value or "sale_pv"
                        try:
                            await self.hass.services.async_call(
                                domain,
                                "select_option",
                                {"entity_id": inverter_modes_list_id, "option": normal_mode},
                                blocking=False,
                            )
                        except Exception as e:
                            ems_log(self.hass, _LOGGER, logging.ERROR, f"Error restoring mode on {inverter_modes_list_id}: {e}")

            if self._grid_recovery_timer_canceler:
                self._grid_recovery_timer_canceler()
            self._grid_recovery_timer_canceler = async_call_later(
                self.hass, DEFAULT_GRID_RECOVERY_TIMEOUT_S, _finalize_recovery
            )

    async def _async_override_changed(self, event) -> None:
        """Handle manual override updates."""
        self._update_dynamic_switching()
        self.async_write_ha_state()

    async def _async_soc_changed(self, event) -> None:
        """Handle battery SOC changes."""
        self._update_dynamic_switching()
        self.async_write_ha_state()

    async def _async_pv_changed(self, event) -> None:
        """Handle PV generation sensor changes — update rolling buffer."""
        new_state = event.data.get("new_state")
        if not new_state or new_state.state in (None, "unknown", "unavailable"):
            return
        config = self._entry.data
        options = self._entry.options
        entity_id = options.get(CONF_CURRENT_PV_GENERATION, config.get(CONF_CURRENT_PV_GENERATION))
        val_w = self._read_power_w(entity_id)
        if val_w is not None:
            self._push_buffer(self._pv_buffer, val_w)
        self._update_dynamic_switching()
        self.async_write_ha_state()

    async def _async_load_changed(self, event) -> None:
        """Handle house consumption sensor changes — update rolling buffer."""
        new_state = event.data.get("new_state")
        if not new_state or new_state.state in (None, "unknown", "unavailable"):
            return
        config = self._entry.data
        options = self._entry.options
        entity_id = options.get(CONF_CURRENT_HOUSE_CONSUMPTION, config.get(CONF_CURRENT_HOUSE_CONSUMPTION))
        val_w = self._read_power_w(entity_id)
        if val_w is not None:
            self._push_buffer(self._load_buffer, val_w)
        self._update_dynamic_switching()
        self.async_write_ha_state()


class EmsTodayProfitSensor(RestoreSensor, SensorEntity):
    """EMS sensor that tracks today's monetary profit."""

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_has_entity_name = True

    def __init__(
        self,
        entry_id: str,
        device_name: str,
        load_consumption_sensor_id: str,
        grid_export_sensor_id: str,
        grid_import_sensor_id: str,
        price_buy_sensor_id: str | None = None,
        price_sell_sensor_id: str | None = None,
        price_buy_fixed: float | None = None,
        price_sell_fixed: float | None = None,
    ) -> None:
        """Initialize the profit sensor."""
        self._entry_id = entry_id
        self._device_name = device_name
        self._load_consumption_sensor_id = load_consumption_sensor_id
        self._grid_export_sensor_id = grid_export_sensor_id
        self._grid_import_sensor_id = grid_import_sensor_id
        self._price_buy_sensor_id = price_buy_sensor_id
        self._price_sell_sensor_id = price_sell_sensor_id
        self._price_buy_fixed = price_buy_fixed
        self._price_sell_fixed = price_sell_fixed

        self._attr_name = "Today Profit"
        self._attr_unique_id = f"{entry_id}_today_profit"
        self.entity_id = "sensor.today_profit"

        # Internal state tracking
        self._state: float = 0.0
        self._today_import_kwh: float = 0.0
        self._today_import_price: float = 0.0
        self._today_export_kwh: float = 0.0
        self._today_export_price: float = 0.0
        self._today_house_consumption_cost: float = 0.0

        now = dt_util.now()
        self._last_load_value: float | None = None
        self._last_import_value: float | None = None
        self._last_export_value: float | None = None
        self._last_day: int = now.day
        self._last_date: str = now.strftime("%Y-%m-%d")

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
        """Return today's total profit."""
        return self._state

    @property
    def native_unit_of_measurement(self) -> str | None:
        """Return the unit of measurement."""
        if hasattr(self.hass.config, "currency"):
            return self.hass.config.currency
        return "EUR"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes."""
        return {
            "today_import_kwh": self._today_import_kwh,
            "today_import_price": self._today_import_price,
            "today_export_kwh": self._today_export_kwh,
            "today_export_price": self._today_export_price,
            "today_house_consumption_cost": self._today_house_consumption_cost,
            "last_load_value": self._last_load_value,
            "last_import_value": self._last_import_value,
            "last_export_value": self._last_export_value,
            "last_day": self._last_day,
            "last_date": self._last_date,
        }

    async def async_added_to_hass(self) -> None:
        """Handle entity registry addition and restore historical states."""
        await super().async_added_to_hass()

        now = dt_util.now()
        today_str = now.strftime("%Y-%m-%d")
        last_state = await self.async_get_last_state()
        if last_state:
            saved_date = _resolve_restored_local_date(last_state, now)
            if saved_date is not None and saved_date != today_str:
                self._reset_today(now.day, today_str)
                self._last_load_value = None
                self._last_import_value = None
                self._last_export_value = None
            else:
                try:
                    self._state = float(last_state.state)
                except (ValueError, TypeError):
                    self._state = 0.0

                # Restore attributes
                self._today_import_kwh = float(_safe_float(last_state.attributes.get("today_import_kwh"), 0.0) or 0.0)
                self._today_import_price = float(_safe_float(last_state.attributes.get("today_import_price"), 0.0) or 0.0)
                self._today_export_kwh = float(_safe_float(last_state.attributes.get("today_export_kwh"), 0.0) or 0.0)
                self._today_export_price = float(_safe_float(last_state.attributes.get("today_export_price"), 0.0) or 0.0)
                self._today_house_consumption_cost = float(_safe_float(last_state.attributes.get("today_house_consumption_cost"), 0.0) or 0.0)

                self._last_load_value = _safe_float(last_state.attributes.get("last_load_value"))
                self._last_import_value = _safe_float(last_state.attributes.get("last_import_value"))
                self._last_export_value = _safe_float(last_state.attributes.get("last_export_value"))
                self._last_day = _safe_int(last_state.attributes.get("last_day"), now.day) or now.day
                self._last_date = today_str
        else:
            self._reset_today(now.day, today_str)
            self._last_load_value = None
            self._last_import_value = None
            self._last_export_value = None

        # Listen to state changes of source sensors
        self.async_on_remove(
            async_track_state_change_event(
                self.hass, [self._load_consumption_sensor_id], self._async_load_changed
            )
        )
        self.async_on_remove(
            async_track_state_change_event(
                self.hass, [self._grid_export_sensor_id], self._async_export_changed
            )
        )
        self.async_on_remove(
            async_track_state_change_event(
                self.hass, [self._grid_import_sensor_id], self._async_import_changed
            )
        )

        # Midnight reset check cron trigger
        self.async_on_remove(
            async_track_time_change(
                self.hass, self._async_midnight_trigger, hour=0, minute=0, second=0
            )
        )

    async def _async_midnight_trigger(self, datetime_now) -> None:
        """Reset profit metrics at midnight."""
        now = dt_util.now()
        now_date = now.strftime("%Y-%m-%d")
        if now_date != self._last_date or now.day != self._last_day:
            ems_log(self.hass, _LOGGER, logging.INFO, "EMS today profit midnight reset triggered")
            self._reset_today(now.day, now_date)
            self.async_write_ha_state()

    def _get_current_prices(self) -> tuple[float, float]:
        """Get current buy and sell prices."""
        buy_price = 0.0
        sell_price = 0.0

        if self._price_buy_fixed is not None:
            buy_price = float(self._price_buy_fixed)
        elif self._price_buy_sensor_id:
            buy_state = self.hass.states.get(self._price_buy_sensor_id)
            if buy_state and buy_state.state not in (None, "unknown", "unavailable"):
                try:
                    buy_price = float(buy_state.state)
                except (ValueError, TypeError):
                    pass

        if self._price_sell_fixed is not None:
            sell_price = float(self._price_sell_fixed)
        elif self._price_sell_sensor_id:
            sell_state = self.hass.states.get(self._price_sell_sensor_id)
            if sell_state and sell_state.state not in (None, "unknown", "unavailable"):
                try:
                    sell_price = float(sell_state.state)
                except (ValueError, TypeError):
                    pass

        return buy_price, sell_price

    async def _async_load_changed(self, event) -> None:
        """Handle house consumption sensor updates."""
        new_state = event.data.get("new_state")
        if not new_state or new_state.state in (None, "unknown", "unavailable"):
            return

        try:
            new_value = float(new_state.state)
        except (ValueError, TypeError):
            return

        now = dt_util.now()
        now_date = now.strftime("%Y-%m-%d")
        if now_date != self._last_date or now.day != self._last_day:
            self._reset_today(now.day, now_date)

        delta, updated_baseline, should_write = _compute_safe_counter_delta(
            self.hass, self._load_consumption_sensor_id, new_value, self._last_load_value
        )
        if delta is None:
            self._last_load_value = updated_baseline
            if should_write:
                self.async_write_ha_state()
            return

        buy_price, _ = self._get_current_prices()
        self._today_house_consumption_cost = round(self._today_house_consumption_cost + delta * buy_price, 4)
        self._last_load_value = updated_baseline
        self._update_profit()

    async def _async_export_changed(self, event) -> None:
        """Handle grid export sensor updates."""
        new_state = event.data.get("new_state")
        if not new_state or new_state.state in (None, "unknown", "unavailable"):
            return

        try:
            new_value = float(new_state.state)
        except (ValueError, TypeError):
            return

        now = dt_util.now()
        now_date = now.strftime("%Y-%m-%d")
        if now_date != self._last_date or now.day != self._last_day:
            self._reset_today(now.day, now_date)

        delta, updated_baseline, should_write = _compute_safe_counter_delta(
            self.hass, self._grid_export_sensor_id, new_value, self._last_export_value
        )
        if delta is None:
            self._last_export_value = updated_baseline
            if should_write:
                self.async_write_ha_state()
            return

        _, sell_price = self._get_current_prices()
        self._today_export_kwh = round(self._today_export_kwh + delta, 4)
        self._today_export_price = round(self._today_export_price + delta * sell_price, 4)
        self._last_export_value = updated_baseline
        self._update_profit()

    async def _async_import_changed(self, event) -> None:
        """Handle grid import sensor updates."""
        new_state = event.data.get("new_state")
        if not new_state or new_state.state in (None, "unknown", "unavailable"):
            return

        try:
            new_value = float(new_state.state)
        except (ValueError, TypeError):
            return

        now = dt_util.now()
        now_date = now.strftime("%Y-%m-%d")
        if now_date != self._last_date or now.day != self._last_day:
            self._reset_today(now.day, now_date)

        delta, updated_baseline, should_write = _compute_safe_counter_delta(
            self.hass, self._grid_import_sensor_id, new_value, self._last_import_value
        )
        if delta is None:
            self._last_import_value = updated_baseline
            if should_write:
                self.async_write_ha_state()
            return

        buy_price, _ = self._get_current_prices()
        self._today_import_kwh = round(self._today_import_kwh + delta, 4)
        self._today_import_price = round(self._today_import_price + delta * buy_price, 4)
        self._last_import_value = updated_baseline
        self._update_profit()

    def _reset_today(self, current_day: int, current_date: str | None = None) -> None:
        """Reset daily accumulators."""
        self._today_import_kwh = 0.0
        self._today_import_price = 0.0
        self._today_export_kwh = 0.0
        self._today_export_price = 0.0
        self._today_house_consumption_cost = 0.0
        self._last_day = current_day
        self._last_date = current_date or dt_util.now().strftime("%Y-%m-%d")
        self._state = 0.0

    def _update_profit(self) -> None:
        """Recalculate profit and write state."""
        self._state = round(
            self._today_house_consumption_cost + self._today_export_price - self._today_import_price,
            4
        )
        self.async_write_ha_state()


class EmsRoiSensor(RestoreSensor, SensorEntity):
    """EMS sensor that tracks cumulative ROI and estimated payback date."""

    _attr_has_entity_name = True

    def __init__(
        self,
        entry_id: str,
        device_name: str,
        entry,
    ) -> None:
        """Initialize the ROI sensor."""
        self._entry_id = entry_id
        self._device_name = device_name
        self._entry = entry

        self._attr_name = "ROI"
        self._attr_unique_id = f"{entry_id}_roi"
        self.entity_id = "sensor.roi"

        # Cumulative returned amount (excluding current day)
        self._historical_returned: float = 0.0
        # Today's profit contribution from sensor.today_profit (not yet closed day)
        self._last_today_profit: float = 0.0
        # Daily history list (up to 30 values) for averages
        self._daily_history: list[float] = []
        self._last_day: int = dt_util.now().day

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

    def _get_system_cost(self) -> float:
        """Get current system cost from entry options/data."""
        options = self._entry.options
        data = self._entry.data
        val = options.get(CONF_SYSTEM_COST, data.get(CONF_SYSTEM_COST, DEFAULT_SYSTEM_COST))
        try:
            return float(val)
        except (ValueError, TypeError):
            return 0.0

    def _compute_state_and_attrs(self) -> tuple[float, dict]:
        """Calculate state (roi_percentage) and attributes."""
        system_cost = self._get_system_cost()
        total_returned = round(self._historical_returned + self._last_today_profit, 4)

        remaining_cost = round(system_cost - total_returned, 4) if system_cost > 0.0 else 0.0
        roi_percentage = round((total_returned / system_cost) * 100, 2) if system_cost > 0.0 else 0.0

        # Average calculations
        if self._daily_history:
            avg_daily = round(sum(self._daily_history) / len(self._daily_history), 4)
        else:
            avg_daily = 0.0

        avg_weekly = round(avg_daily * 7, 4)
        avg_monthly = round(avg_daily * 30, 4)

        # Estimated payback date
        if total_returned >= system_cost and system_cost > 0.0:
            estimated_payback = "Fully Recouped"
        elif avg_daily <= 0.0 or system_cost <= 0.0:
            estimated_payback = "Never"
        else:
            days_needed = remaining_cost / avg_daily
            payback_dt = dt_util.now() + timedelta(days=days_needed)
            estimated_payback = payback_dt.strftime("%Y-%m-%d")

        unit = "EUR"
        if hasattr(self.hass, "config") and hasattr(self.hass.config, "currency"):
            unit = self.hass.config.currency

        attrs = {
            "total_returned": total_returned,
            "remaining_cost": remaining_cost,
            "system_cost": system_cost,
            "roi_percentage": roi_percentage,
            "average_daily_profit": avg_daily,
            "average_weekly_profit": avg_weekly,
            "average_monthly_profit": avg_monthly,
            "estimated_payback_date": estimated_payback,
            "days_in_history": len(self._daily_history),
            "unit": unit,
            # Persistence helpers
            "_historical_returned": self._historical_returned,
            "_daily_history": self._daily_history,
            "_last_day": self._last_day,
        }
        return roi_percentage, attrs

    @property
    def native_value(self) -> float:
        """Return ROI percentage as the sensor state."""
        roi, _ = self._compute_state_and_attrs()
        return roi

    @property
    def native_unit_of_measurement(self) -> str:
        """Return % as unit."""
        return "%"

    @property
    def state_class(self):
        """Return state class."""
        return SensorStateClass.MEASUREMENT

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes."""
        _, attrs = self._compute_state_and_attrs()
        return attrs

    async def async_added_to_hass(self) -> None:
        """Handle entity registry addition and restore historical states."""
        await super().async_added_to_hass()

        last_state = await self.async_get_last_state()
        if last_state:
            self._historical_returned = float(_safe_float(last_state.attributes.get("_historical_returned"), 0.0) or 0.0)
            raw_history = last_state.attributes.get("_daily_history", [])
            if isinstance(raw_history, list):
                cleaned_hist = []
                for x in raw_history:
                    fx = _safe_float(x)
                    if fx is not None:
                        cleaned_hist.append(fx)
                self._daily_history = cleaned_hist
            self._last_day = _safe_int(last_state.attributes.get("_last_day"), dt_util.now().day) or dt_util.now().day

            # Restore last today_profit from the actual today_profit sensor
            profit_state = self.hass.states.get("sensor.today_profit")
            if profit_state and profit_state.state not in (None, "unknown", "unavailable"):
                try:
                    self._last_today_profit = float(profit_state.state)
                except (ValueError, TypeError):
                    self._last_today_profit = 0.0

        # Track changes to today_profit sensor
        self.async_on_remove(
            async_track_state_change_event(
                self.hass, ["sensor.today_profit"], self._async_profit_changed
            )
        )

        # Midnight trigger to close the day
        self.async_on_remove(
            async_track_time_change(
                self.hass, self._async_midnight_trigger, hour=0, minute=0, second=0
            )
        )

    async def _async_midnight_trigger(self, datetime_now) -> None:
        """Close current day: archive profit and reset."""
        now = dt_util.now()
        if now.day == self._last_day:
            return

        ems_log(self.hass, _LOGGER, logging.INFO, f"EMS ROI midnight reset: archiving day profit {self._last_today_profit}")

        # Archive yesterday's profit
        self._historical_returned = round(self._historical_returned + self._last_today_profit, 4)
        self._daily_history.append(round(self._last_today_profit, 4))
        # Keep only last 30 days for averages
        if len(self._daily_history) > 30:
            self._daily_history = self._daily_history[-30:]

        self._last_today_profit = 0.0
        self._last_day = now.day
        self.async_write_ha_state()

    async def _async_profit_changed(self, event) -> None:
        """Handle sensor.today_profit state changes."""
        new_state = event.data.get("new_state")
        if not new_state or new_state.state in (None, "unknown", "unavailable"):
            return

        try:
            new_profit = float(new_state.state)
        except (ValueError, TypeError):
            return

        now = dt_util.now()
        # Handle day rollover in case midnight trigger lagged
        if now.day != self._last_day:
            self._historical_returned = round(self._historical_returned + self._last_today_profit, 4)
            self._daily_history.append(round(self._last_today_profit, 4))
            if len(self._daily_history) > 30:
                self._daily_history = self._daily_history[-30:]
            self._last_today_profit = 0.0
            self._last_day = now.day

        self._last_today_profit = new_profit
        self.async_write_ha_state()


class EmsBoilerCalibrationSensor(RestoreSensor, SensorEntity):
    """EMS sensor that tracks boiler calibration status and stores calibration coefficients."""

    _attr_has_entity_name = True

    def __init__(self, entry_id: str, device_name: str) -> None:
        """Initialize the calibration sensor."""
        self._entry_id = entry_id
        self._device_name = device_name

        self._attr_name = "Boiler Calibration"
        self._attr_unique_id = f"{entry_id}_boiler_calibration"
        self.entity_id = "sensor.boiler_calibration"

        # Default states
        self._state: str = "idle"
        self._gas_only = {"efficiency_c_per_m3": 0.0, "last_calibrated": None}
        self._gas_with_pump = {"efficiency_c_per_m3": 0.0, "last_calibrated": None}
        self._elec_only = {"efficiency_c_per_kwh": 0.0, "heater_power_kw": 2.5, "last_calibrated": None}
        self._elec_with_pump = {"efficiency_c_per_kwh": 0.0, "heater_power_kw": 2.5, "last_calibrated": None}

        # Newton's Law LUT: 11 температурных брэкетов 5°C для каждого бойлера
        _lut_brackets = [
            "75_70", "70_65", "65_60", "60_55", "55_50",
            "50_45", "45_40", "40_35", "35_30", "30_25", "25_20",
        ]
        self._standby_losses = {
            "gas":  {k: {"value": v, "updated_at": None} for k, v in STANDBY_LOSSES_PRESETS["gas"].items()},
            "elec": {k: {"value": v, "updated_at": None} for k, v in STANDBY_LOSSES_PRESETS["elec"].items()},
            "last_calibrated": None,
        }
        self._standby_costs = {}  # real-time cost metrics от _async_calculate_costs
        self._calibration_data = {}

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
    def native_value(self) -> str:
        """Return the current calibration phase/state."""
        return self._state

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes."""
        return {
            "last_updated": dt_util.now().isoformat(),
            "gas_only": self._gas_only,
            "gas_with_pump": self._gas_with_pump,
            "elec_only": self._elec_only,
            "elec_with_pump": self._elec_with_pump,
            "standby_losses": self._standby_losses,
            "standby_costs": self._standby_costs,
            "calibration_data": self._calibration_data,
        }

    async def async_added_to_hass(self) -> None:
        """Handle entity registry addition and restore historical states."""
        await super().async_added_to_hass()

        # Try to restore from store first
        store = self.hass.data[DOMAIN][self._entry_id].get("calibration_store")
        store_loaded = False
        if store:
            data = store.get_all()
            # If we have some actual calibration done, load them
            has_data = any(
                data[k].get("last_calibrated") is not None
                for k in ["gas_only", "gas_with_pump", "elec_only", "elec_with_pump", "standby_losses"]
            )
            if has_data:
                self._gas_only = data.get("gas_only", self._gas_only)
                self._gas_with_pump = data.get("gas_with_pump", self._gas_with_pump)
                self._elec_only = data.get("elec_only", self._elec_only)
                self._elec_with_pump = data.get("elec_with_pump", self._elec_with_pump)
                stored_sl = data.get("standby_losses", {})
                self._standby_losses = self._migrate_standby_losses(stored_sl)
                store_loaded = True
                store.update_phase("standby_losses", self._standby_losses)
                self.hass.async_create_task(store.async_save())

        last_state = await self.async_get_last_state()
        if last_state:
            self._state = "idle"
            attrs = last_state.attributes
            if "calibration_data" in attrs:
                self._calibration_data = attrs["calibration_data"]

            # If store didn't have calibrated data, fallback to last_state (which may migrate old states)
            if not store_loaded:
                if "gas_only" in attrs:
                    self._gas_only = attrs["gas_only"]
                if "gas_with_pump" in attrs:
                    self._gas_with_pump = attrs["gas_with_pump"]
                if "elec_only" in attrs:
                    self._elec_only = attrs["elec_only"]
                if "elec_with_pump" in attrs:
                    self._elec_with_pump = attrs["elec_with_pump"]
                if "standby_losses" in attrs:
                    self._standby_losses = self._migrate_standby_losses(attrs["standby_losses"])

                # Populate the store so it is saved for future loads
                if store:
                    store.update_phase("gas_only", self._gas_only)
                    store.update_phase("gas_with_pump", self._gas_with_pump)
                    store.update_phase("elec_only", self._elec_only)
                    store.update_phase("elec_with_pump", self._elec_with_pump)
                    store.update_phase("standby_losses", self._standby_losses)
                    self.hass.async_create_task(store.async_save())

        # Register reference in controller if available
        controller = self.hass.data[DOMAIN][self._entry_id].get("boiler_controller")
        if controller:
            controller.calibration_sensor = self
            if self._calibration_data and self._calibration_data.get("phase"):
                self.hass.async_create_task(controller.async_recover_calibration(self._calibration_data))

    # -------------------------------------------------------------------------
    # Public helpers for BoilerController
    # -------------------------------------------------------------------------

    def get_standby_losses(self) -> dict:
        """Возвращает текущую LUT тепловых потерь (gas/elec брэкеты)."""
        return self._standby_losses

    def get_gas_efficiency(self) -> float | None:
        """Возвращает коэффициент газового бойлера °C/m³ (из лучшей калибровки)."""
        # Предпочитаем gas_with_pump как более точный (учитывает оба бойлера)
        eff = self._gas_with_pump.get("efficiency_c_per_m3", 0.0)
        if not eff:
            eff = self._gas_only.get("efficiency_c_per_m3", 0.0)
        return float(eff) if eff else None

    def update_standby_costs(self, costs: dict) -> None:
        """Обновляет real-time метрики стоимости стендбай и записывает в HA."""
        self._standby_costs.update(costs)
        self.async_write_ha_state()

    @staticmethod
    def _migrate_standby_losses(data: dict) -> dict:
        """Мигрирует старый формат и выполняет умное слияние с пресетными значениями.

        Поддерживает три формата входных данных:
        - Старый flat float: {"gas_hourly_loss_c": X, "elec_hourly_loss_c": Y}
        - Старый LUT float: {"gas": {"75_70": 4.36, ...}, "elec": {...}}
        - Новый LUT dict: {"gas": {"75_70": {"value": 4.36, "updated_at": "..."}}, ...}
        """
        _lut_brackets = [
            "75_70", "70_65", "65_60", "60_55", "55_50",
            "50_45", "45_40", "40_35", "35_30", "30_25", "25_20",
        ]
        if "gas" in data and isinstance(data["gas"], dict):
            gas_lut = data["gas"]
            elec_lut = data.get("elec", {})
        else:
            # Очень старый flat-формат — разворачиваем в LUT
            old_gas  = float(data.get("gas_hourly_loss_c",  0.0))
            old_elec = float(data.get("elec_hourly_loss_c", 0.0))
            gas_lut  = {b: old_gas  for b in _lut_brackets}
            elec_lut = {b: old_elec for b in _lut_brackets}

        def _extract_bracket(raw_val, preset_val: float) -> dict:
            """Возвращает брэкет в новом формате {value, updated_at}."""
            if isinstance(raw_val, dict):
                # Уже новый формат
                extracted = float(raw_val.get("value", 0.0))
                updated_at = raw_val.get("updated_at")
            else:
                extracted = float(raw_val) if raw_val is not None else 0.0
                updated_at = None
            value = extracted if extracted > 0.0 else preset_val
            return {"value": value, "updated_at": updated_at}

        merged_gas = {}
        for b in _lut_brackets:
            merged_gas[b] = _extract_bracket(
                gas_lut.get(b), float(STANDBY_LOSSES_PRESETS["gas"][b])
            )

        merged_elec = {}
        for b in _lut_brackets:
            merged_elec[b] = _extract_bracket(
                elec_lut.get(b), float(STANDBY_LOSSES_PRESETS["elec"][b])
            )

        return {
            "gas":  merged_gas,
            "elec": merged_elec,
            "last_calibrated": data.get("last_calibrated"),
        }

    def update_calibration_coefficient(self, phase: str, data: dict) -> None:
        """Update coefficients in the sensor and write state to HA."""
        store_phase = phase
        if phase == "gas_only":
            self._gas_only.update(data)
        elif phase == "gas_with_pump":
            self._gas_with_pump.update(data)
        elif phase == "elec_only":
            self._elec_only.update(data)
        elif phase == "elec_with_pump":
            self._elec_with_pump.update(data)
        elif phase == "overnight_loss":
            # Вложенное слияние: обновляем только переданные брэкеты
            import copy
            date_str = data.get("last_calibrated") or dt_util.now().strftime("%Y-%m-%d %H:%M:%S")
            
            # Форматируем и сливаем брэкеты газа
            if "gas" in data and isinstance(data["gas"], dict):
                self._standby_losses.setdefault("gas", {})
                for k, v in data["gas"].items():
                    if isinstance(v, dict):
                        try:
                            val = float(v.get("value", 0.0))
                        except (ValueError, TypeError):
                            val = float(self._standby_losses["gas"].get(k, {}).get("value", 0.0))
                        self._standby_losses["gas"][k] = {
                            "value": val,
                            "updated_at": v.get("updated_at") or date_str
                        }
                    else:
                        try:
                            val = float(v)
                        except (ValueError, TypeError):
                            val = float(self._standby_losses["gas"].get(k, {}).get("value", 0.0))
                        self._standby_losses["gas"][k] = {
                            "value": val,
                            "updated_at": date_str
                        }
                        
            # Форматируем и сливаем брэкеты электричества
            if "elec" in data and isinstance(data["elec"], dict):
                self._standby_losses.setdefault("elec", {})
                for k, v in data["elec"].items():
                    if isinstance(v, dict):
                        try:
                            val = float(v.get("value", 0.0))
                        except (ValueError, TypeError):
                            val = float(self._standby_losses["elec"].get(k, {}).get("value", 0.0))
                        self._standby_losses["elec"][k] = {
                            "value": val,
                            "updated_at": v.get("updated_at") or date_str
                        }
                    else:
                        try:
                            val = float(v)
                        except (ValueError, TypeError):
                            val = float(self._standby_losses["elec"].get(k, {}).get("value", 0.0))
                        self._standby_losses["elec"][k] = {
                            "value": val,
                            "updated_at": date_str
                        }
                        
            if "last_calibrated" in data:
                self._standby_losses["last_calibrated"] = data["last_calibrated"]
                
            store_phase = "standby_losses"
            data = copy.deepcopy(self._standby_losses)

        # Update in store and persist to disk immediately
        store = self.hass.data[DOMAIN][self._entry_id].get("calibration_store")
        if store:
            store.update_phase(store_phase, data)
            self.hass.async_create_task(store.async_save())

        self.async_write_ha_state()

    def set_calibration_state(self, state: str, calibration_data: dict = None) -> None:
        """Set active calibration phase and update transient data."""
        self._state = state
        self._calibration_data = calibration_data or {}
        self.async_write_ha_state()

    async def async_reset_calibration(self, reset_type: str = "all") -> None:
        """Reset calibration parameters to default values and save immediately."""
        import copy
        
        if reset_type in ("all", "heating"):
            self._gas_only = {"efficiency_c_per_m3": 0.0, "last_calibrated": None}
            self._gas_with_pump = {"efficiency_c_per_m3": 0.0, "last_calibrated": None}
            self._elec_only = {"efficiency_c_per_kwh": 0.0, "heater_power_kw": 2.5, "last_calibrated": None}
            self._elec_with_pump = {"efficiency_c_per_kwh": 0.0, "heater_power_kw": 2.5, "last_calibrated": None}

        if reset_type in ("all", "standby"):
            self._standby_losses = {
                "gas":  {k: {"value": v, "updated_at": None} for k, v in STANDBY_LOSSES_PRESETS["gas"].items()},
                "elec": {k: {"value": v, "updated_at": None} for k, v in STANDBY_LOSSES_PRESETS["elec"].items()},
                "last_calibrated": None,
            }
            self._standby_costs = {}

        self._calibration_data = {}
        self._state = "idle"

        store = self.hass.data[DOMAIN][self._entry_id].get("calibration_store")
        if store:
            store.reset(reset_type)
            await store.async_save()

        self.async_write_ha_state()


class EmsDiagnosticSensor(SensorEntity):
    """EMS Diagnostic Sensor that monitors boiler temperature sensors."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entry_id: str, device_name: str, entry: ConfigEntry) -> None:
        """Initialize the diagnostic sensor."""
        self._entry_id = entry_id
        self._device_name = device_name
        self._entry = entry
        self._attr_name = "EMS Diagnostic"
        self._attr_unique_id = f"{entry_id}_ems_diagnostic"
        self.entity_id = "sensor.ems_diagnostic"

        self._state: str = "OK"
        self._gas_boiler_temp_sensor: str | None = None
        self._gas_boiler_temp_state: str = "missing"
        self._gas_boiler_temp: float | None = None
        self._gas_boiler_effective_volume: float = 0.0

        self._elec_boiler_temp_sensor: str | None = None
        self._elec_boiler_temp_state: str = "missing"
        self._elec_boiler_temp: float | None = None
        self._elec_boiler_effective_volume: float = 0.0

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
    def native_value(self) -> str:
        """Return the current diagnostic state."""
        return self._state

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes."""
        return {
            "gas_boiler_temp_sensor": self._gas_boiler_temp_sensor,
            "gas_boiler_temp_state": self._gas_boiler_temp_state,
            "gas_boiler_temp": self._gas_boiler_temp,
            "gas_boiler_effective_volume": self._gas_boiler_effective_volume,
            "elec_boiler_temp_sensor": self._elec_boiler_temp_sensor,
            "elec_boiler_temp_state": self._elec_boiler_temp_state,
            "elec_boiler_temp": self._elec_boiler_temp,
            "elec_boiler_effective_volume": self._elec_boiler_effective_volume,
        }

    async def async_added_to_hass(self) -> None:
        """Handle entity registry addition."""
        await super().async_added_to_hass()
        config = self._entry.data
        options = self._entry.options
        gas_sensor = options.get("gas_boiler_climate", config.get("gas_boiler_climate"))
        elec_sensor = options.get("elec_boiler_temp", config.get("elec_boiler_temp"))

        listeners = []
        if gas_sensor:
            listeners.append(gas_sensor)
        if elec_sensor:
            listeners.append(elec_sensor)

        if listeners:
            self.async_on_remove(
                async_track_state_change_event(
                    self.hass, listeners, self._async_sensor_changed
                )
            )

        self._update_state()

    async def _async_sensor_changed(self, event) -> None:
        """Handle temperature sensor updates."""
        self._update_state()
        self.async_write_ha_state()

    def _update_state(self) -> None:
        """Update sensor state and attributes based on temperature sensor availability."""
        config = self._entry.data
        options = self._entry.options

        gas_sensor = options.get("gas_boiler_climate", config.get("gas_boiler_climate"))
        elec_sensor = options.get("elec_boiler_temp", config.get("elec_boiler_temp"))
        gas_cap = float(options.get("gas_boiler_capacity", config.get("gas_boiler_capacity", 100.0)))
        elec_cap = float(options.get("elec_boiler_capacity", config.get("elec_boiler_capacity", 100.0)))

        gas_ok = False
        gas_temp_val = None
        gas_temp_state = "missing"

        if gas_sensor:
            state = self.hass.states.get(gas_sensor)
            if state and state.state not in (None, "unknown", "unavailable"):
                temp_attr = state.attributes.get("current_temperature")
                if temp_attr is not None:
                    try:
                        gas_temp_val = float(temp_attr)
                        gas_ok = True
                        gas_temp_state = "available"
                    except (ValueError, TypeError):
                        gas_temp_state = "invalid_value"
                else:
                    gas_temp_state = "missing_temperature_attribute"
            else:
                gas_temp_state = "unavailable"

        elec_ok = False
        elec_temp_val = None
        elec_temp_state = "missing"

        if elec_sensor:
            state = self.hass.states.get(elec_sensor)
            if state and state.state not in (None, "unknown", "unavailable"):
                try:
                    elec_temp_val = float(state.state)
                    elec_ok = True
                    elec_temp_state = "available"
                except (ValueError, TypeError):
                    elec_temp_state = "invalid_value"
            else:
                elec_temp_state = "unavailable"

        self._gas_boiler_temp_sensor = gas_sensor
        self._gas_boiler_temp_state = gas_temp_state
        self._gas_boiler_temp = gas_temp_val
        self._gas_boiler_effective_volume = gas_cap if gas_ok else 0.0

        self._elec_boiler_temp_sensor = elec_sensor
        self._elec_boiler_temp_state = elec_temp_state
        self._elec_boiler_temp = elec_temp_val
        self._elec_boiler_effective_volume = elec_cap if elec_ok else 0.0

        if gas_ok and elec_ok:
            self._state = "OK"
        else:
            self._state = "ERROR"


class EmsBoilerDpSensor(RestoreSensor, SensorEntity):
    """EMS Boiler Dynamic Programming Scheduler Sensor."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entry_id: str, device_name: str, entry: ConfigEntry) -> None:
        """Initialize the Boiler DP sensor."""
        self._entry_id = entry_id
        self._device_name = device_name
        self._entry = entry
        self._attr_name = "Boiler DP"
        self._attr_unique_id = f"{entry_id}_boiler_dp"
        self.entity_id = "sensor.boiler_dp"

        self._gas_sensor: str | None = None
        self._elec_sensor: str | None = None
        self._people_home_sensor: str | None = None

        self._state: str = "IDLE"
        self._recommended_bypass: str = "OFF"
        self._schedule: list[dict] = []
        self._stats: dict = {}
        self._heating_start_hour: int = 0
        self._heating_end_hour: int = 23
        self._boiler_auto_temp_limit: float = 60.0
        self._t_start: float | None = None
        self._t_min: float | None = None
        self._t_max_elec: float | None = None
        self._t_max_gas: float | None = None
        self._vol_elec: float | None = None
        self._vol_gas: float | None = None
        self._gas_cost_m3: float | None = None
        self._last_calc_time: datetime | None = None
        self._last_calc_temp: float | None = None
        self._reactive_debounce_time: datetime | None = None
        self._calc_duration: float | None = None
        self._t_gas: float | None = None
        self._t_elec: float | None = None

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
    def native_value(self) -> str:
        """Return the current recommended action."""
        return self._state

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes."""
        controller = self.hass.data[DOMAIN][self._entry_id].get("boiler_controller")
        manual_active = False
        manual_mode = None
        manual_setpoint = None
        gas_heating_delayed = False
        if controller:
            manual_active = getattr(controller, "_manual_heating_active", False)
            manual_mode = getattr(controller, "_manual_heating_mode", None)
            manual_setpoint = getattr(controller, "_manual_heating_setpoint", None)
            gas_heating_delayed = getattr(controller, "_gas_heating_delayed", False)

        storage = self.hass.data[DOMAIN][self._entry_id]["storage"]
        return {
            "schedule": self._schedule,
            "boiler_overrides": storage.get_boiler_overrides() if hasattr(storage, "get_boiler_overrides") else {},
            "stats": self._stats,
            "recommended_bypass": self._recommended_bypass,
            "t_start": self._t_start,
            "t_gas": self._t_gas,
            "t_elec": self._t_elec,
            "t_min": self._t_min,
            "t_max_elec": self._t_max_elec,
            "t_max_gas": self._t_max_gas,
            "config_t_min": float(self._entry.options.get(CONF_THERMOSTAT_SET_TEMP, self._entry.data.get(CONF_THERMOSTAT_SET_TEMP, DEFAULT_THERMOSTAT_SET_TEMP))),
            "config_max_elec": float(self._entry.options.get(CONF_ELEC_BOILER_MAX_TEMP, self._entry.data.get(CONF_ELEC_BOILER_MAX_TEMP, DEFAULT_ELEC_BOILER_MAX_TEMP))),
            "config_max_gas": float(self._entry.options.get(CONF_GAS_BOILER_MAX_TEMP, self._entry.data.get(CONF_GAS_BOILER_MAX_TEMP, DEFAULT_GAS_BOILER_MAX_TEMP))),
            "vol_elec": self._vol_elec,
            "vol_gas": self._vol_gas,
            "gas_cost_m3": self._gas_cost_m3,
            "last_calculation": self._last_calc_time.isoformat() if self._last_calc_time else None,
            "last_calc_temp": self._last_calc_temp,
            "calculation_duration": self._calc_duration,
            "manual_heating_active": manual_active,
            "manual_heating_mode": manual_mode,
            "manual_heating_setpoint": manual_setpoint,
            "gas_heating_delayed": gas_heating_delayed,
            "heating_start_hour": self._heating_start_hour,
            "heating_end_hour": self._heating_end_hour,
            "vacation_mode": self._vacation_mode,
            "boiler_auto_temp_limit": self._boiler_auto_temp_limit,
            "today_cold_water": controller.get_today_cold_water_liters() if controller else 0.0,
            "today_hot_water": controller.get_today_hot_water_liters() if controller else 0.0,
            "today_expected_hot_water": controller.get_today_expected_hot_water_liters() if controller else 0.0,
            "dhw_hourly_profile": controller.get_dhw_hourly_profile() if controller else [0.0] * 24,
            "dhw_forecast_profile": controller.get_dhw_today_forecast_profile() if controller else [0.0] * 24,
            "cold_hourly_profile": controller.get_cold_hourly_profile() if controller else [0.0] * 24,
        }

    def _are_people_home(self) -> bool:
        """Check if people are home based on the configured presence sensor."""
        if not self._people_home_sensor:
            return True
        state = self.hass.states.get(self._people_home_sensor)
        if not state or state.state in (None, "unknown", "unavailable"):
            return True
        val = state.state.lower()
        if val in ("0", "off", "not_home", "false"):
            return False
        try:
            if float(state.state) == 0:
                return False
        except ValueError:
            pass
        return True

    async def async_added_to_hass(self) -> None:
        """Handle entity registry addition and restore state."""
        await super().async_added_to_hass()

        last_state = await self.async_get_last_state()
        if last_state:
            self._state = last_state.state
            attrs = last_state.attributes
            self._schedule = attrs.get("schedule", [])
            self._stats = attrs.get("stats", {})
            self._recommended_bypass = attrs.get("recommended_bypass", "OFF")
            self._t_start = attrs.get("t_start")
            self._heating_start_hour = attrs.get("heating_start_hour", 0)
            self._heating_end_hour = attrs.get("heating_end_hour", 23)
            try:
                self._boiler_auto_temp_limit = float(attrs.get("boiler_auto_temp_limit", 60.0))
            except (ValueError, TypeError):
                self._boiler_auto_temp_limit = 60.0
            self._t_min = attrs.get("t_min")
            self._t_max_elec = attrs.get("t_max_elec")
            self._t_max_gas = attrs.get("t_max_gas")
            self._vol_elec = attrs.get("vol_elec")
            self._vol_gas = attrs.get("vol_gas")
            self._gas_cost_m3 = attrs.get("gas_cost_m3")
            self._t_gas = attrs.get("t_gas")
            self._t_elec = attrs.get("t_elec")
            self._last_calc_temp = attrs.get("last_calc_temp")
            if attrs.get("last_calculation"):
                try:
                    self._last_calc_time = datetime.fromisoformat(attrs["last_calculation"])
                except (ValueError, TypeError):
                    self._last_calc_time = None

        # Listen to target state changes
        config = self._entry.data
        options = self._entry.options
        self._gas_sensor = options.get("gas_boiler_climate", config.get("gas_boiler_climate"))
        self._elec_sensor = options.get("elec_boiler_temp", config.get("elec_boiler_temp"))
        self._people_home_sensor = options.get(CONF_PEOPLE_HOME_SENSOR, config.get(CONF_PEOPLE_HOME_SENSOR))

        listeners = [
            "sensor.dp",
            "sensor.boiler_calibration",
            "number.ems_boiler_heating_start_hour",
            "number.ems_boiler_heating_end_hour",
            "number.ems_boiler_auto_temp_limit",
        ]
        vacation_entity_id = options.get(CONF_VACATION_MODE_ENTITY, config.get(CONF_VACATION_MODE_ENTITY))
        if vacation_entity_id:
            listeners.append(vacation_entity_id)
        if self._gas_sensor:
            listeners.append(self._gas_sensor)
        if self._elec_sensor:
            listeners.append(self._elec_sensor)
        if self._people_home_sensor:
            listeners.append(self._people_home_sensor)

        self.async_on_remove(
            async_track_state_change_event(
                self.hass, listeners, self._async_state_changed_listener
            )
        )

        # Recalculate on every hour transition
        self.async_on_remove(
            async_track_time_change(
                self.hass, self._async_hourly_trigger, minute=0, second=0
            )
        )

        # Recalculate immediately when manual overrides change
        self.async_on_remove(
            self.hass.bus.async_listen("ems_schedule_updated", self._async_schedule_updated_listener)
        )

        # Initial trigger
        await self.async_update_boiler_dp(force=True)

    async def _async_schedule_updated_listener(self, _event=None) -> None:
        """Handle forced recalculation when manual overrides are updated."""
        ems_log(self.hass, _LOGGER, logging.DEBUG, "EMS Boiler DP: schedule updated event received, recalculating")
        await self.async_update_boiler_dp(force=True)

    async def _async_hourly_trigger(self, datetime_now) -> None:
        """Handle hourly recalculation."""
        await self.async_update_boiler_dp(force=True)

    async def _async_state_changed_listener(self, event) -> None:
        """Handle monitored entity state changes with debouncing."""
        entity_id = event.data.get("entity_id")
        new_state = event.data.get("new_state")
        old_state = event.data.get("old_state")

        ems_log(
            self.hass,
            _LOGGER,
            logging.DEBUG,
            "EMS Boiler DP listener: entity_id=%s old=%s new=%s",
            entity_id,
            old_state.state if old_state else "None",
            new_state.state if new_state else "None",
        )

        # Ignore attribute-only changes for the people_home_sensor (e.g. GPS update spam)
        if entity_id == self._people_home_sensor:
            if old_state is not None and new_state is not None and old_state.state == new_state.state:
                ems_log(
                    self.hass,
                    _LOGGER,
                    logging.DEBUG,
                    "EMS Boiler DP: attribute-only update for presence sensor %s ignored",
                    entity_id
                )
                return

        # Break feedback loop: если событие от sensor.dp — проверяем реальное
        # изменение расписания (дата, час, цены buy/sell, physical_mode).
        # Поля last_calculation/calculation_duration меняются всегда, поэтому
        # attribute-only изменения НЕ должны повторно запускать sensor.boiler_dp.
        if entity_id == "sensor.dp":
            now_dt = dt_util.now()
            if self._last_calc_time is not None and (now_dt - self._last_calc_time).total_seconds() < 90:
                ems_log(
                    self.hass,
                    _LOGGER,
                    logging.DEBUG,
                    "EMS Boiler DP: cross-trigger from sensor.dp debounced (< 90s since last calc)"
                )
                return

            if self.hass.data.setdefault(DOMAIN, {}).get("boiler_recalculating"):
                self.hass.data[DOMAIN]["boiler_recalculating"] = False
                ems_log(
                    self.hass,
                    _LOGGER,
                    logging.DEBUG,
                    "EMS Boiler DP: feedback loop from sensor.dp skipped"
                )
                return

            def _dp_sched_key(slot):
                if not isinstance(slot, dict):
                    return ()
                pm = slot.get("physical_mode")
                norm_mode = "charge_or_pv" if pm in ("buy", "sale_pv") else pm
                return (
                    slot.get("date"),
                    slot.get("hour"),
                    safe_round(slot.get("buy_price"), 4),
                    safe_round(slot.get("sell_price"), 4),
                    norm_mode,
                )

            old_sched = (
                old_state.attributes.get("schedule")
                if old_state is not None
                else None
            )
            new_sched = (
                new_state.attributes.get("schedule")
                if new_state is not None
                else None
            )

            if old_sched is not None and isinstance(old_sched, list) and isinstance(new_sched, list):
                if [_dp_sched_key(s) for s in old_sched] == [_dp_sched_key(s) for s in new_sched]:
                    ems_log(
                        self.hass,
                        _LOGGER,
                        logging.DEBUG,
                        "EMS Boiler DP: sensor.dp schedule unchanged — skipping re-calculation"
                    )
                    return

        was_invalid = not old_state or old_state.state in (None, "unknown", "unavailable")
        is_valid = new_state and new_state.state not in (None, "unknown", "unavailable")

        force = False
        if entity_id not in (self._gas_sensor, self._elec_sensor, "sensor.dp"):
            force = True
        elif was_invalid and is_valid:
            force = True
        await self.async_update_boiler_dp(force=force)

    async def async_update_boiler_dp(self, force: bool = False) -> None:
        """Calculate the Boiler DP schedule inside executor."""
        self.hass.data.setdefault(DOMAIN, {})["boiler_recalculating"] = True
        try:
            await self._async_update_boiler_dp_inner(force=force)
        except Exception as err:
            ems_log(
                self.hass,
                _LOGGER,
                logging.ERROR,
                f"Unexpected error in async_update_boiler_dp: {err}",
                exc_info=True,
            )
        finally:
            self.hass.data.setdefault(DOMAIN, {})["boiler_recalculating"] = False

    async def _async_update_boiler_dp_inner(self, force: bool = False) -> None:
        """Inner Boiler DP update guarded by outer exception handler."""
        now = dt_util.now()

        # Debounce/cooldown check
        if not force and self._last_calc_time is not None:
            cooldown_rem = (now - self._last_calc_time).total_seconds()
            if cooldown_rem < 60:
                ems_log(
                    self.hass,
                    _LOGGER,
                    logging.DEBUG,
                    f"EMS Boiler DP: update debounced (cooldown: {60 - cooldown_rem:.1f}s remaining)"
                )
                self.hass.data.setdefault(DOMAIN, {})["boiler_recalculating"] = False
                return
        config = self._entry.data
        options = self._entry.options

        # 1. Retrieve temperature sensors and calculate current weighted system temp
        gas_sensor = options.get("gas_boiler_climate", config.get("gas_boiler_climate"))
        elec_sensor = options.get("elec_boiler_temp", config.get("elec_boiler_temp"))

        gas_cap = float(options.get("gas_boiler_capacity", config.get("gas_boiler_capacity", 100.0)))
        elec_cap = float(options.get("elec_boiler_capacity", config.get("elec_boiler_capacity", 100.0)))

        # Evaluate availability of gas temp
        gas_ok = False
        t_gas = 0.0
        if gas_sensor:
            state = self.hass.states.get(gas_sensor)
            if state and state.state not in (None, "unknown", "unavailable"):
                temp_attr = state.attributes.get("current_temperature")
                if temp_attr is not None:
                    try:
                        t_gas = float(temp_attr)
                        gas_ok = True
                    except (ValueError, TypeError):
                        pass

        # Evaluate availability of elec temp
        elec_ok = False
        t_elec = 0.0
        if elec_sensor:
            state = self.hass.states.get(elec_sensor)
            if state and state.state not in (None, "unknown", "unavailable"):
                try:
                    t_elec = float(state.state)
                    elec_ok = True
                except (ValueError, TypeError):
                    pass

        # Effective volumes (0.0 if sensor unavailable/missing)
        vol_gas = gas_cap if gas_ok else 0.0
        vol_elec = elec_cap if elec_ok else 0.0

        # Primary active DHW temperature calculation (electric boiler when available)
        if elec_ok:
            t_curr = t_elec
        elif gas_ok:
            t_curr = t_gas
        else:
            t_curr = 20.0  # Safe default if no sensor is available/configured

        vacation_entity_id = options.get(CONF_VACATION_MODE_ENTITY) or config.get(CONF_VACATION_MODE_ENTITY)
        vacation_mode = False
        if vacation_entity_id:
            _vac_state = self.hass.states.get(vacation_entity_id)
            if _vac_state is not None:
                vacation_mode = (_vac_state.state == "on")
        self._vacation_mode = vacation_mode

        if vacation_mode:
            # Populate vacation schedule with IDLE slots
            schedule_list = []
            for h in range(now.hour, 24):
                schedule_list.append({
                    "date": now.strftime("%Y-%m-%d"),
                    "hour": h,
                    "mode": "IDLE",
                    "temp_start": round(t_curr, 2),
                    "temp_end": round(t_curr, 2),
                    "cost": 0.0,
                    "energy": 0.0,
                    "bypass": False,
                })
            # Tomorrow slots if available
            dp_state = self.hass.states.get("sensor.dp")
            dp_schedule = dp_state.attributes.get("schedule", []) if dp_state else []
            tomorrow_str = (now + timedelta(days=1)).strftime("%Y-%m-%d")
            for slot in dp_schedule:
                if slot.get("date") == tomorrow_str:
                    schedule_list.append({
                        "date": tomorrow_str,
                        "hour": slot.get("hour"),
                        "mode": "IDLE",
                        "temp_start": round(t_curr, 2),
                        "temp_end": round(t_curr, 2),
                        "cost": 0.0,
                        "energy": 0.0,
                        "bypass": False,
                    })
            
            self._state = "VACATION"
            self._schedule = schedule_list
            self._stats = {
                "mode": "vacation",
                "total_pv_budget_today": 0.0,
                "boiler_used_today": 0.0,
                "remaining_pv_today": 0.0,
            }
            self._recommended_bypass = "OFF"
            self._heating_start_hour = int(self.hass.states.get("number.ems_boiler_heating_start_hour").state if self.hass.states.get("number.ems_boiler_heating_start_hour") else 0)
            self._heating_end_hour = int(self.hass.states.get("number.ems_boiler_heating_end_hour").state if self.hass.states.get("number.ems_boiler_heating_end_hour") else 23)
            self._t_start = round(t_curr, 2)
            self._t_gas = round(t_gas, 2) if 't_gas' in locals() else 0.0
            self._t_elec = round(t_elec, 2) if 't_elec' in locals() else 0.0
            self._t_min = float(options.get("thermostat_set_temp", config.get("thermostat_set_temp", 45.0)))
            self._t_max_elec = float(options.get("elec_boiler_max_temp", config.get("elec_boiler_max_temp", 70.0)))
            self._t_max_gas = float(options.get("gas_boiler_max_temp", config.get("gas_boiler_max_temp", 50.0)))
            self._vol_elec = vol_elec
            self._vol_gas = vol_gas
            self._gas_cost_m3 = float(options.get("gas_cost_m3", config.get("gas_cost_m3", 0.0)))
            self._last_calc_time = now
            self._last_calc_temp = t_curr
            self._calc_duration = 0.0
            self.async_write_ha_state()
            ems_log(self.hass, _LOGGER, logging.INFO, "EMS Boiler DP: Vacation mode is ENABLED. Boiler schedule set to IDLE.")
            self.hass.data.setdefault(DOMAIN, {})["boiler_recalculating"] = False
            return

        # 2. Check debounce and cooldown conditions
        if not force:
            if self._reactive_debounce_time is not None:
                cooldown_rem = (now - self._reactive_debounce_time).total_seconds()
                if cooldown_rem < 60.0:
                    ems_log(
                        self.hass,
                        _LOGGER,
                        logging.DEBUG,
                        "EMS Boiler DP: update debounced (cooldown: %.1fs remaining)",
                        60.0 - cooldown_rem
                    )
                    self.hass.data.setdefault(DOMAIN, {})["boiler_recalculating"] = False
                    return

            if self._last_calc_time is not None and self._last_calc_temp is not None:
                time_delta = (now - self._last_calc_time).total_seconds()
                
                # Safe retrieval of limits and storage parameters
                t_min = float(options.get(CONF_THERMOSTAT_SET_TEMP, config.get(CONF_THERMOSTAT_SET_TEMP, DEFAULT_THERMOSTAT_SET_TEMP)))
                storage = self.hass.data[DOMAIN].get(self._entry_id, {}).get("storage")
                
                t_max_elec = float(options.get(CONF_ELEC_BOILER_MAX_TEMP, config.get(CONF_ELEC_BOILER_MAX_TEMP, DEFAULT_ELEC_BOILER_MAX_TEMP)))
                boiler_auto_temp_limit = float(getattr(storage, "boiler_auto_temp_limit", t_max_elec)) if storage else t_max_elec
                t_max_elec = max(t_min + 0.5, min(t_max_elec, boiler_auto_temp_limit))
                
                t_max_gas = float(options.get(CONF_GAS_BOILER_MAX_TEMP, config.get(CONF_GAS_BOILER_MAX_TEMP, DEFAULT_GAS_BOILER_MAX_TEMP)))
                t_max_gas = max(t_min + 0.5, min(t_max_gas, boiler_auto_temp_limit))

                current_mode = str(self._state or "IDLE").upper()
                is_heating_gas = "GAS" in current_mode
                is_heating_elec = "ELEC" in current_mode
                
                skip_recalc = False
                reason = ""
                
                if time_delta < 3600.0:
                    if is_heating_gas:
                        # Газовый нагрев активен: не пересчитываем DP, пока не нагреемся до t_max_gas (или пока температура не начнет падать)
                        if t_curr < t_max_gas - 0.5 and t_curr >= self._last_calc_temp - 0.5:
                            skip_recalc = True
                            reason = f"Gas heating in progress (temp {t_curr:.2f}°C < target {t_max_gas:.2f}°C)"
                    elif is_heating_elec:
                        # Электрический нагрев активен: не пересчитываем DP, пока не нагреемся до t_max_elec (или пока температура не начнет падать)
                        if t_curr < t_max_elec - 0.5 and t_curr >= self._last_calc_temp - 0.5:
                            skip_recalc = True
                            reason = f"Electric heating in progress (temp {t_curr:.2f}°C < target {t_max_elec:.2f}°C)"
                    else:
                        # Режимы IDLE/PUMP: пропускаем перерасчет при малых колебаниях и если текущая температура безопасна
                        temp_delta = abs(t_curr - self._last_calc_temp)
                        if temp_delta < 2.0 and t_curr >= t_min - 0.5:
                            skip_recalc = True
                            reason = f"Idle/Pump mode with minor temp change ({temp_delta:.2f}°C < 2.0°C and temp {t_curr:.2f}°C >= min {t_min:.2f}°C)"

                if skip_recalc:
                    ems_log(
                        self.hass,
                        _LOGGER,
                        logging.DEBUG,
                        "EMS Boiler DP: update skipped — %s (time_delta=%.1fs < 3600s)",
                        reason,
                        time_delta,
                    )
                    self.hass.data.setdefault(DOMAIN, {})["boiler_recalculating"] = False
                    return

        # 3. Retrieve schedule slots from sensor.dp
        dp_state = self.hass.states.get("sensor.dp")
        dp_schedule = []
        if dp_state and dp_state.state not in ("unknown", "unavailable"):
            dp_schedule = dp_state.attributes.get("schedule", [])

        if not dp_schedule:
            ems_log(self.hass, _LOGGER, logging.INFO, "EMS Boiler DP: sensor.dp is unavailable or has no schedule. Constructing fallback schedule from grid tariffs.")
            
            buy_today = self.hass.data.get(DOMAIN, {}).get("price_buy_today", [])
            buy_tomorrow = self.hass.data.get(DOMAIN, {}).get("price_buy_tomorrow", [])
            sell_today = self.hass.data.get(DOMAIN, {}).get("price_sell_today", [])
            sell_tomorrow = self.hass.data.get(DOMAIN, {}).get("price_sell_tomorrow", [])
            
            # If we don't have prices, we cannot optimize. Default to safe IDLE mode.
            if not buy_today or len(buy_today) < 24:
                ems_log(self.hass, _LOGGER, logging.WARNING, "EMS Boiler DP: Grid tariff buy prices are unavailable or incomplete. Defaulting to safe IDLE mode.")
                self.hass.data.setdefault(DOMAIN, {})["boiler_recalculating"] = False
                self._state = "IDLE"
                self._schedule = []
                self._recommended_bypass = "OFF"
                self.async_write_ha_state()
                return
                
            today_str = now.strftime("%Y-%m-%d")
            tomorrow_str = (now + timedelta(days=1)).strftime("%Y-%m-%d")
            
            # Ensure sell prices are present, fallback to buy prices or 0.0
            if not sell_today or len(sell_today) < 24:
                sell_today = [0.0] * 24
            if not sell_tomorrow or len(sell_tomorrow) < 24:
                sell_tomorrow = [0.0] * 24
            if not buy_tomorrow or len(buy_tomorrow) < 24:
                buy_tomorrow = [0.0] * 24
                
            dp_schedule = []
            for h in range(now.hour, 24):
                dp_schedule.append({
                    "date": today_str,
                    "hour": h,
                    "buy_price": buy_today[h],
                    "sell_price": sell_today[h],
                    "pv_kwh": 0.0,
                    "expected_soc": 50.0,
                    "physical_mode": "buy",
                    "planned_boiler_kwh": 0.0,
                })
            for h in range(24):
                dp_schedule.append({
                    "date": tomorrow_str,
                    "hour": h,
                    "buy_price": buy_tomorrow[h],
                    "sell_price": sell_tomorrow[h],
                    "pv_kwh": 0.0,
                    "expected_soc": 50.0,
                    "physical_mode": "buy",
                    "planned_boiler_kwh": 0.0,
                })

        # Get historical average boiler profile
        boiler_today_profile = [0.0] * 24
        boiler_tomorrow_profile = [0.0] * 24
        try:
            from homeassistant.helpers import entity_registry as _er_mod
            _load_registry = _er_mod.async_get(self.hass)
            _load_entity_id = _load_registry.async_get_entity_id(
                "sensor", DOMAIN, f"{self._entry_id}_load_consumption"
            ) or "sensor.load_consumption"
            load_state = self.hass.states.get(_load_entity_id)
            if load_state:
                tomorrow_weekday = (now + timedelta(days=1)).weekday()
                day_keys = [
                    "average_monday", "average_tuesday", "average_wednesday",
                    "average_thursday", "average_friday", "average_saturday",
                    "average_sunday",
                ]
                tomorrow_key = day_keys[tomorrow_weekday]
                raw_b_today = load_state.attributes.get("boiler_average_today", [0.0] * 24)
                raw_b_tomorrow = load_state.attributes.get(f"boiler_{tomorrow_key}", [0.0] * 24)
                
                boiler_today_profile = safe_float_list(raw_b_today, 0.0)
                boiler_tomorrow_profile = safe_float_list(raw_b_tomorrow, 0.0)
        except Exception as ex:
            _LOGGER.warning("EMS Boiler DP: failed to parse historical average profiles: %s", ex)

        # Convert schedule from sensor.dp back to list of dicts required by run_boiler_dp
        slots = []
        today_str = now.strftime("%Y-%m-%d")
        for slot in dp_schedule:
            slot_date = slot.get("date")
            slot_hour = int(slot.get("hour", 0))
            
            hist_boiler = 0.0
            if slot_date == today_str:
                if slot_hour < len(boiler_today_profile):
                    hist_boiler = boiler_today_profile[slot_hour]
            else:
                if slot_hour < len(boiler_tomorrow_profile):
                    hist_boiler = boiler_tomorrow_profile[slot_hour]

            base_house_cons = float(slot.get("consumption_kwh", 0.0))
            if not vacation_mode:
                base_house_cons = max(0.0, base_house_cons - float(hist_boiler))

            slots.append({
                "date": slot_date,
                "hour": slot.get("hour"),
                "buy_price": float(slot.get("buy_price", 0.0)),
                "sell_price": float(slot.get("sell_price", 0.0)),
                "physical_mode": slot.get("physical_mode", "idle"),
                "expected_soc": float(slot.get("expected_soc", 50.0)),
                "pv_kwh": float(slot.get("pv_kwh", 0.0)),
                "consumption_kwh": base_house_cons,
                "planned_boiler_kwh": float(hist_boiler),
                "actual_planned_boiler_kwh": float(slot.get("planned_boiler_kwh", 0.0)),
                "action": slot.get("action", "idle"),
                "energy_kwh": float(slot.get("energy_kwh", 0.0)),
            })
        ems_log(
            self.hass,
            _LOGGER,
            logging.DEBUG,
            "EMS Boiler DP: first 3 slots for run_boiler_dp: %s",
            ", ".join([f"H{s['hour']} Cons={s['consumption_kwh']} Boiler={s['planned_boiler_kwh']}" for s in slots[:3]])
        )

        if is_debug_enabled(self.hass):
            def _write_debug_dump(file_path: str, data: dict) -> None:
                try:
                    import json as _json_mod
                    with open(file_path, "w", encoding="utf-8") as f:
                        _json_mod.dump(data, f, indent=2)
                except Exception as err:
                    _LOGGER.warning("EMS Boiler DP: failed to write debug dump: %s", err)

            dump_path = self.hass.config.path("ems_debug_slots.json")
            dump_data = {
                "timestamp": now.isoformat(),
                "boiler_dp_state": self._state,
                "boiler_dp_schedule": self._schedule,
                "slots_passed": slots,
            }
            self.hass.async_create_task(
                self.hass.async_add_executor_job(_write_debug_dump, dump_path, dump_data)
            )

        # 4. Retrieve calibration coefficients from sensor.boiler_calibration
        cal_state = self.hass.states.get("sensor.boiler_calibration")
        if not cal_state or cal_state.state in ("unknown", "unavailable"):
            ems_log(self.hass, _LOGGER, logging.WARNING, "EMS Boiler DP: sensor.boiler_calibration is not available.")
            self.hass.data.setdefault(DOMAIN, {})["boiler_recalculating"] = False
            self._state = "NO CALIB DATA"
            self.async_write_ha_state()
            return

        cal_attrs = cal_state.attributes
        cal_data = {
            "gas_only": cal_attrs.get("gas_only", {}),
            "gas_with_pump": cal_attrs.get("gas_with_pump", {}),
            "elec_only": cal_attrs.get("elec_only", {}),
            "elec_with_pump": cal_attrs.get("elec_with_pump", {}),
            "standby_losses": cal_attrs.get("standby_losses", {}),
        }

        # 5. Extract limits and settings
        t_min = float(options.get(CONF_THERMOSTAT_SET_TEMP, config.get(CONF_THERMOSTAT_SET_TEMP, DEFAULT_THERMOSTAT_SET_TEMP)))
        storage = self.hass.data[DOMAIN][self._entry_id]["storage"]

        t_max_elec = float(options.get(CONF_ELEC_BOILER_MAX_TEMP, config.get(CONF_ELEC_BOILER_MAX_TEMP, DEFAULT_ELEC_BOILER_MAX_TEMP)))
        boiler_auto_temp_limit = float(getattr(storage, "boiler_auto_temp_limit", t_max_elec))
        t_max_elec = max(t_min + 0.5, min(t_max_elec, boiler_auto_temp_limit))

        t_max_gas = float(options.get(CONF_GAS_BOILER_MAX_TEMP, config.get(CONF_GAS_BOILER_MAX_TEMP, DEFAULT_GAS_BOILER_MAX_TEMP)))
        t_max_gas = max(t_min + 0.5, min(t_max_gas, boiler_auto_temp_limit))

        gas_cost_m3 = float(options.get("gas_cost_m3", config.get("gas_cost_m3", 0.0)))

        # 6. Execute run_boiler_dp in the executor thread pool
        start_time = time.perf_counter()
        try:
            t_gas_val = t_gas if gas_ok else 20.0
            t_elec_val = t_elec if elec_ok else 20.0

            bypass_valve = options.get("bypass_valve", config.get("bypass_valve"))
            bypass_start = False
            if bypass_valve:
                state = self.hass.states.get(bypass_valve)
                if state and state.state == "on":
                    bypass_start = True

            storage = self.hass.data[DOMAIN][self._entry_id]["storage"]
            heating_start_hour = int(round(getattr(storage, "boiler_heating_start_hour", 0.0)))
            heating_end_hour = int(round(getattr(storage, "boiler_heating_end_hour", 23.0)))

            # Parse battery capacity
            capacity = 5.12
            bat_capacity_entity_id = options.get(CONF_BAT_CAPACITY_ENTITY, config.get(CONF_BAT_CAPACITY_ENTITY))
            if bat_capacity_entity_id:
                cap_state = self.hass.states.get(bat_capacity_entity_id)
                if cap_state and cap_state.state not in (None, "unknown", "unavailable"):
                    try:
                        capacity = float(cap_state.state)
                        unit = cap_state.attributes.get("unit_of_measurement")
                        if unit == "Wh" or capacity > 100.0:
                            capacity = capacity / 1000.0
                    except (ValueError, TypeError):
                        pass

            # Calculate actual boiler consumption today
            actual_boiler_today = 0.0
            try:
                load_sensor = self.hass.data.get(DOMAIN, {}).get(self._entry_id, {}).get("load_sensor")
                if load_sensor and hasattr(load_sensor, "_boiler_today_consumption"):
                    actual_boiler_today = sum(float(x) for x in load_sensor._boiler_today_consumption if x is not None)

                if actual_boiler_today <= 0.0:
                    for st in self.hass.states.async_all():
                        if "load_consumption" in st.entity_id:
                            boiler_today = st.attributes.get("boiler_today")
                            if isinstance(boiler_today, list):
                                s = sum(float(x) for x in boiler_today if x is not None)
                                if s > 0:
                                    actual_boiler_today = s
                                    break
            except Exception as ex:
                _LOGGER.warning("EMS Boiler DP: failed to calculate actual boiler today: %s", ex)

            storage = self.hass.data[DOMAIN][self._entry_id]["storage"]
            try:
                min_bat_soc = float(getattr(storage, "min_bat_soc", 20.0))
                min_bat_soc = max(0.0, min(100.0, min_bat_soc))
            except (ValueError, TypeError):
                min_bat_soc = 20.0

            min_bat_soc_evening = float(getattr(storage, "min_bat_soc_evening", min_bat_soc))
            min_bat_soc_morning = float(getattr(storage, "min_bat_soc_morning", min_bat_soc))

            battery_cycle_cost = float(self.hass.data.get(DOMAIN, {}).get("bat_degradation_per_kwh", 0.0))
            b_controller = self.hass.data[DOMAIN][self._entry_id].get("boiler_controller")
            dhw_forecast = b_controller.get_dhw_today_forecast_profile() if b_controller else [0.0] * 24

            # Retrieve boiler mode overrides from storage
            boiler_overrides = storage.get_boiler_overrides() if hasattr(storage, "get_boiler_overrides") else {}

            from .boiler_dp_engine import run_boiler_dp
            import functools
            func = functools.partial(
                run_boiler_dp,
                slots,
                t_gas_val,
                t_elec_val,
                bypass_start,
                t_min,
                t_max_elec,
                t_max_gas,
                vol_elec,
                vol_gas,
                gas_cost_m3,
                cal_data,
                0.001,  # temp_reward
                heating_start_hour,
                heating_end_hour,
                capacity,
                actual_boiler_today,
                min_bat_soc,
                vacation_mode,
                battery_cycle_cost,
                min_bat_soc_evening=min_bat_soc_evening,
                min_bat_soc_morning=min_bat_soc_morning,
                dhw_forecast_profile=dhw_forecast,
                boiler_overrides=boiler_overrides if boiler_overrides else None,
            )
            current_action, schedule_list, stats_dict = await self.hass.async_add_executor_job(func)

            # Apply occupancy override for gas heating
            if not self._are_people_home():
                if current_action in ("GAS", "GAS_PUMP"):
                    ems_log(
                        self.hass,
                        _LOGGER,
                        logging.INFO,
                        "EMS Boiler DP: Occupancy sensor override applied (no one home). Overriding %s to IDLE",
                        current_action
                    )
                    current_action = "IDLE"
                if schedule_list and schedule_list[0].get("mode") in ("GAS", "GAS_PUMP"):
                    schedule_list[0]["mode"] = "IDLE"
                    schedule_list[0]["bypass"] = bool(
                        elec_ok and ((t_elec >= 35.0) if bypass_start else (t_elec >= 37.0))
                    )

            self._state = current_action
            self._schedule = schedule_list
            self._stats = stats_dict
            ems_log(
                self.hass,
                _LOGGER,
                logging.DEBUG,
                "EMS Boiler DP: run_boiler_dp returned action=%s schedule_len=%d",
                current_action,
                len(schedule_list)
            )
            old_bypass = self._recommended_bypass
            if schedule_list:
                first_bypass = schedule_list[0].get("bypass", False)
                self._recommended_bypass = "ON" if first_bypass else "OFF"
            else:
                self._recommended_bypass = "OFF"
            
            if old_bypass == self._recommended_bypass:
                self.hass.data.setdefault(DOMAIN, {})["boiler_recalculating"] = False
            self._heating_start_hour = heating_start_hour
            self._heating_end_hour = heating_end_hour
            self._boiler_auto_temp_limit = boiler_auto_temp_limit
        except Exception as err:
            ems_log(self.hass, _LOGGER, logging.ERROR, f"Error running boiler DP optimizer: {err}", exc_info=True)
            self._state = "error"
            self._schedule = []
            self._stats = {"error": str(err)}
            self._recommended_bypass = "OFF"
            self.hass.data.setdefault(DOMAIN, {})["boiler_recalculating"] = False

        self._t_start = round(t_curr, 2)
        self._t_gas = round(t_gas_val, 2)
        self._t_elec = round(t_elec_val, 2)
        self._t_min = t_min
        self._t_max_elec = t_max_elec
        self._t_max_gas = t_max_gas
        self._vol_elec = vol_elec
        self._vol_gas = vol_gas
        self._gas_cost_m3 = gas_cost_m3
        self._last_calc_time = now
        self._last_calc_temp = t_curr
        self._reactive_debounce_time = now
        self._calc_duration = round(time.perf_counter() - start_time, 3)

        self.async_write_ha_state()

class EmsConversionLossesTodaySensor(RestoreSensor, SensorEntity):
    """EMS sensor tracking today's AC-DC-AC conversion losses and cycle efficiency."""

    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_has_entity_name = True
    _attr_icon = "mdi:lightning-bolt"

    def __init__(
        self,
        entry_id: str,
        device_name: str,
        bat_soc_entity_id: str | None,
        bat_capacity_entity_id: str | None,
        fallback_capacity: float,
        price_buy_sensor_id: str | None,
        charge_sensor_id: str | None = None,
        discharge_sensor_id: str | None = None,
        inverter_losses_sensor_id: str | None = None,
        fallback_min_soc: float = 17.0,
        price_buy_fixed: float | None = None,
    ) -> None:
        self._entry_id = entry_id
        self._device_name = device_name
        self._bat_soc_entity_id = bat_soc_entity_id
        self._bat_capacity_entity_id = bat_capacity_entity_id
        self._fallback_capacity = fallback_capacity
        self._price_buy_sensor_id = price_buy_sensor_id
        self._fallback_min_soc = fallback_min_soc
        self._price_buy_fixed = price_buy_fixed

        self._attr_name = "Conversion Losses Today"
        self._attr_unique_id = f"{entry_id}_conversion_losses_today"
        self.entity_id = "sensor.ems_conversion_losses_today"

        self._midnight_soc: float | None = None
        self._last_reset_day: str = dt_util.now().strftime("%Y-%m-%d")
        self._current_soc: float | None = None
        self._current_energy_kwh: float = 0.0
        self._midnight_energy_kwh: float = 0.0
        self._charge_today_kwh: float = 0.0
        self._discharge_today_kwh: float = 0.0
        self._stored_delta_kwh: float = 0.0
        self._battery_losses_kwh: float = 0.0
        self._raw_battery_losses_kwh: float = 0.0
        self._inverter_losses_kwh: float = 0.0
        self._inverter_standby_losses_kwh: float | None = None
        self._total_losses_kwh: float = 0.0
        self._rte_pct: float = 86.5
        self._total_losses_pct: float = 0.0
        self._daily_loss_estimate_pct: float = 0.0
        self._battery_losses_pct: float = 0.0
        self._inverter_losses_pct: float = 0.0
        self._partial_cycle: bool = True
        self._stored_delta_valid: bool = False
        self._stale_charge_baseline: float | None = None
        self._stale_discharge_baseline: float | None = None
        self._cost_loss_pln: float = 0.0

        self._charge_sensor_id: str | None = charge_sensor_id
        self._discharge_sensor_id: str | None = discharge_sensor_id
        self._inverter_losses_sensor_id: str | None = inverter_losses_sensor_id

        self._listeners: list = []

    def register_child_listener(self, cb) -> None:
        self._listeners.append(cb)

    def _notify_children(self) -> None:
        for cb in self._listeners:
            try:
                cb()
            except Exception:
                pass

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self._entry_id)},
            name=self._device_name,
            manufacturer="Energy Trader System",
            model="EMS Controller",
            sw_version=VERSION,
        )

    @property
    def native_value(self) -> float:
        return round(self._total_losses_kwh, 3)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attrs = {
            "battery_charge_today_kwh": round(self._charge_today_kwh, 3),
            "battery_discharge_today_kwh": round(self._discharge_today_kwh, 3),
            "battery_current_energy_kwh": round(self._current_energy_kwh, 3),
            "battery_midnight_energy_kwh": round(self._midnight_energy_kwh, 3),
            "battery_stored_delta_kwh": round(self._stored_delta_kwh, 3),
            "battery_losses_today_kwh": round(self._battery_losses_kwh, 3),
            "raw_battery_losses_today_kwh": round(self._raw_battery_losses_kwh, 3),
            "inverter_ac_losses_today_kwh": round(self._inverter_losses_kwh, 3),
            "throughput_today_kwh": round(self._charge_today_kwh + self._discharge_today_kwh, 3),
            "round_trip_efficiency_pct": self._rte_pct,
            "total_losses_pct": self._total_losses_pct,
            "daily_loss_estimate_pct": self._daily_loss_estimate_pct,
            "battery_losses_pct": self._battery_losses_pct,
            "inverter_ac_losses_pct": self._inverter_losses_pct,
            "partial_cycle": self._partial_cycle,
            "stored_delta_valid": self._stored_delta_valid,
            "awaiting_counter_reset": (
                self._stale_charge_baseline is not None or self._stale_discharge_baseline is not None
            ),
            "stale_charge_baseline_kwh": (
                round(self._stale_charge_baseline, 3) if self._stale_charge_baseline is not None else None
            ),
            "stale_discharge_baseline_kwh": (
                round(self._stale_discharge_baseline, 3) if self._stale_discharge_baseline is not None else None
            ),
            "loss_cost_today_pln": self._cost_loss_pln,
            "current_soc": round(self._current_soc, 1) if self._current_soc is not None else None,
            "midnight_soc": round(self._midnight_soc, 1) if self._midnight_soc is not None else None,
            "last_reset_day": self._last_reset_day,
        }
        if self._inverter_standby_losses_kwh is not None:
            attrs["inverter_standby_losses_today_kwh"] = round(self._inverter_standby_losses_kwh, 3)
        return attrs

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        now = dt_util.now()
        today_str = now.strftime("%Y-%m-%d")
        restored_date = _resolve_restored_reset_date(last_state, now)
        self._last_reset_day = restored_date
        if last_state and last_state.attributes:
            attrs = last_state.attributes
            if restored_date == today_str:
                restored_midnight = _safe_float(attrs.get("midnight_soc"))
                if (
                    restored_midnight is not None
                    and math.isfinite(restored_midnight)
                    and 0.0 <= restored_midnight <= 100.0
                ):
                    self._midnight_soc = restored_midnight
                sc = _safe_float(attrs.get("stale_charge_baseline_kwh"))
                if sc is not None and math.isfinite(sc) and sc > 0.1:
                    self._stale_charge_baseline = sc
                sd = _safe_float(attrs.get("stale_discharge_baseline_kwh"))
                if sd is not None and math.isfinite(sd) and sd > 0.1:
                    self._stale_discharge_baseline = sd
            elif now.hour == 0 and now.minute <= 15:
                # Restarted right after midnight before inverter may have reset daily counters.
                prev_c = _safe_float(attrs.get("battery_charge_today_kwh")) or 0.0
                prev_sc = _safe_float(attrs.get("stale_charge_baseline_kwh")) or 0.0
                raw_prev_c = prev_c + prev_sc
                if math.isfinite(raw_prev_c) and raw_prev_c > 0.1:
                    self._stale_charge_baseline = raw_prev_c
                prev_d = _safe_float(attrs.get("battery_discharge_today_kwh")) or 0.0
                prev_sd = _safe_float(attrs.get("stale_discharge_baseline_kwh")) or 0.0
                raw_prev_d = prev_d + prev_sd
                if math.isfinite(raw_prev_d) and raw_prev_d > 0.1:
                    self._stale_discharge_baseline = raw_prev_d
            restored_rte = _safe_float(attrs.get("round_trip_efficiency_pct"), 86.5)
            if restored_rte is not None and math.isfinite(restored_rte):
                self._rte_pct = round(max(50.0, min(99.0, float(restored_rte))), 1)

        watch_entities = [e for e in [
            self._bat_soc_entity_id,
            self._bat_capacity_entity_id,
            self._charge_sensor_id,
            self._discharge_sensor_id,
            self._inverter_losses_sensor_id,
            self._price_buy_sensor_id,
        ] if e]

        if watch_entities:
            self.async_on_remove(
                async_track_state_change_event(self.hass, watch_entities, self._handle_update)
            )

        self.async_on_remove(
            async_track_time_change(self.hass, self._handle_midnight, hour=0, minute=0, second=0)
        )
        self._calculate_losses()

    def set_weekly_sensor(self, weekly_sensor: Any) -> None:
        """Link the weekly loss sensor to receive completed daily stats."""
        self._weekly_sensor = weekly_sensor

    @callback
    def _handle_midnight(self, _now) -> None:
        now = dt_util.now()
        now_date = now.strftime("%Y-%m-%d")
        if now_date == self._last_reset_day:
            return
        prev_charge = self._charge_today_kwh
        prev_discharge = self._discharge_today_kwh
        prev_raw_bat = self._raw_battery_losses_kwh
        prev_inv = self._inverter_losses_kwh
        prev_total = self._total_losses_kwh
        prev_stored_valid = self._stored_delta_valid

        # Commit yesterday's completed stats to weekly history before reset.
        # record_day() is idempotent by date, so keeping _last_reset_day update
        # after it prevents both duplicate overwrite and crash-window day loss.
        if getattr(self, "_weekly_sensor", None) is not None and (prev_charge > 0.0 or prev_discharge > 0.0):
            try:
                record_date = None
                if isinstance(self._last_reset_day, str) and len(self._last_reset_day) == 10:
                    try:
                        parsed_last = date.fromisoformat(self._last_reset_day)
                        if (now.date() - parsed_last).days == 1:
                            record_date = self._last_reset_day
                    except ValueError:
                        record_date = None
                if record_date is not None:
                    effective_input = max(prev_charge, prev_discharge)
                    self._weekly_sensor.record_day(
                        record_date,
                        effective_input,
                        prev_total,
                        charge_kwh=prev_charge,
                        discharge_kwh=prev_discharge,
                        raw_battery_losses_kwh=prev_raw_bat if prev_stored_valid else None,
                        inverter_losses_kwh=prev_inv,
                    )
            except Exception as err:
                _LOGGER.warning("Failed to record daily stats to weekly loss sensor: %s", err)

        self._last_reset_day = now_date
        # Preserve yesterday's raw sensor readings ONLY near midnight so late daytime
        # restarts never subtract today's accumulated morning charge/discharge.
        if now.hour == 0 and now.minute <= 15:
            raw_c_now = self._get_float(self._charge_sensor_id)
            if raw_c_now is not None and raw_c_now > 0.1:
                self._stale_charge_baseline = max(0.0, raw_c_now)
            else:
                self._stale_charge_baseline = None
            raw_d_now = self._get_float(self._discharge_sensor_id)
            if raw_d_now is not None and raw_d_now > 0.1:
                self._stale_discharge_baseline = max(0.0, raw_d_now)
            else:
                self._stale_discharge_baseline = None
        else:
            self._stale_charge_baseline = None
            self._stale_discharge_baseline = None
        if now.hour == 0 and now.minute <= 5:
            soc = self._get_float(self._bat_soc_entity_id)
            if soc is not None and 0.0 <= soc <= 100.0:
                self._midnight_soc = soc
            else:
                self._midnight_soc = None
        else:
            # Restarted later in the day: let _calculate_losses() infer midnight SOC via net_kwh
            self._midnight_soc = None
        self._charge_today_kwh = 0.0
        self._discharge_today_kwh = 0.0
        self._raw_battery_losses_kwh = 0.0
        self._battery_losses_kwh = 0.0
        self._inverter_losses_kwh = 0.0
        self._total_losses_kwh = 0.0
        self._stored_delta_valid = False
        self._calculate_losses()
        self.async_write_ha_state()
        self._notify_children()

    @callback
    def _handle_update(self, event) -> None:
        self._calculate_losses()
        self.async_write_ha_state()
        self._notify_children()

    def _get_float(self, eid: str | None) -> float | None:
        if not eid:
            return None
        st = self.hass.states.get(eid)
        if st and st.state not in (None, "unknown", "unavailable"):
            try:
                val = float(st.state)
                if math.isfinite(val):
                    return val
                return None
            except (ValueError, TypeError):
                return None
        return None

    def _apply_stale_counter_filter(self, raw_val: float | None, attr_name: str) -> float:
        """Subtract yesterday's un-reset counter baseline until the counter genuinely drops."""
        baseline = getattr(self, attr_name)
        if raw_val is None:
            return 0.0
        val = max(0.0, raw_val)
        if baseline is not None:
            if val <= 0.5 or val < baseline * 0.5:
                setattr(self, attr_name, None)
                return val
            return max(0.0, val - baseline)
        return val

    def _calculate_losses(self) -> None:
        now = dt_util.now()
        if now.strftime("%Y-%m-%d") != self._last_reset_day:
            self._handle_midnight(now)
            return

        soc = self._get_float(self._bat_soc_entity_id)
        if soc is not None and not (0.0 <= soc <= 100.0):
            soc = None

        cap = None
        if self._bat_capacity_entity_id and self.hass:
            cap_state = self.hass.states.get(self._bat_capacity_entity_id)
            if cap_state and cap_state.state not in (None, "unknown", "unavailable"):
                try:
                    raw_cap = float(cap_state.state)
                    if math.isfinite(raw_cap) and raw_cap > 0.0:
                        unit = str(cap_state.attributes.get("unit_of_measurement") or "").strip().lower()
                        if unit == "wh" or raw_cap > 100.0:
                            raw_cap /= 1000.0
                        cap = raw_cap
                except (ValueError, TypeError):
                    pass
        if cap is None:
            fb_cap = _safe_float(self._fallback_capacity)
            if fb_cap is not None and math.isfinite(fb_cap) and fb_cap > 0.0:
                cap = float(fb_cap)

        raw_charge = self._get_float(self._charge_sensor_id)
        raw_discharge = self._get_float(self._discharge_sensor_id)
        self._charge_today_kwh = self._apply_stale_counter_filter(raw_charge, "_stale_charge_baseline")
        self._discharge_today_kwh = self._apply_stale_counter_filter(raw_discharge, "_stale_discharge_baseline")
        raw_inv_standby = self._get_float(self._inverter_losses_sensor_id)
        self._inverter_standby_losses_kwh = max(0.0, raw_inv_standby) if raw_inv_standby is not None else None

        # GUARD CLAUSE: If charge and discharge sensors are not configured,
        # never calculate conversion losses!
        if not self._charge_sensor_id or not self._discharge_sensor_id:
            self._total_losses_kwh = 0.0
            self._battery_losses_kwh = 0.0
            self._raw_battery_losses_kwh = 0.0
            self._inverter_losses_kwh = 0.0
            self._stored_delta_valid = False
            self._cost_loss_pln = 0.0
            return

        self._current_soc = soc

        # Current remaining energy in battery (kWh)
        if soc is not None and cap is not None and cap > 0.0:
            self._current_energy_kwh = (soc / 100.0) * cap
        else:
            self._current_energy_kwh = 0.0

        # Midnight SOC determination (trust valid restored/captured midnight_soc of any value)
        if self._midnight_soc is None:
            if cap is not None and cap > 0.0 and soc is not None:
                net_kwh = self._charge_today_kwh - self._discharge_today_kwh
                inferred = soc - (net_kwh / cap) * 100.0
                if math.isfinite(inferred) and 0.0 <= inferred <= 100.0:
                    self._midnight_soc = inferred
                else:
                    self._midnight_soc = float(self._fallback_min_soc)
            else:
                self._midnight_soc = float(self._fallback_min_soc)

        # Midnight energy in battery (kWh)
        if self._midnight_soc is not None and cap is not None and cap > 0.0:
            self._midnight_energy_kwh = (self._midnight_soc / 100.0) * cap
        else:
            self._midnight_energy_kwh = 0.0

        throughput_kwh = self._charge_today_kwh + self._discharge_today_kwh
        # 1. Guaranteed dynamic internal resistance loss (I^2*R) ~2.5% of throughput
        min_bat_loss = throughput_kwh * 0.025

        # Net change in stored battery energy over today (kWh)
        if soc is not None and cap is not None and cap > 0.0 and self._midnight_soc is not None:
            self._stored_delta_kwh = self._current_energy_kwh - self._midnight_energy_kwh
            # 2. Integral energy balance: Energy in - Energy out - Change in stored energy
            raw_bat_loss = self._charge_today_kwh - self._discharge_today_kwh - self._stored_delta_kwh
            if math.isfinite(raw_bat_loss):
                self._raw_battery_losses_kwh = raw_bat_loss
                self._stored_delta_valid = True
                # Daily display clamps against BMS quantization jitter; signed raw_bat_loss is
                # preserved for rolling 7-day aggregation in EmsWeeklyLossRateSensor.
                self._battery_losses_kwh = max(min_bat_loss, raw_bat_loss)
            else:
                self._raw_battery_losses_kwh = 0.0
                self._stored_delta_valid = False
                self._battery_losses_kwh = min_bat_loss
        else:
            self._stored_delta_kwh = 0.0
            self._raw_battery_losses_kwh = 0.0
            self._stored_delta_valid = False
            self._battery_losses_kwh = min_bat_loss

        # Inverter AC-DC-AC dynamic conversion loss:
        # 4.0% loss per conversion during power transfer (excludes 24h idle standby consumption)
        self._inverter_losses_kwh = throughput_kwh * 0.04

        self._total_losses_kwh = self._battery_losses_kwh + self._inverter_losses_kwh

        # Use max(charge, discharge) as the equivalent cycled energy denominator so neither
        # charge-only mornings nor discharge-only days halve the denominator.
        cycle_base_kwh = max(0.5, self._charge_today_kwh, self._discharge_today_kwh)
        self._partial_cycle = (self._charge_today_kwh < 1.0 or self._discharge_today_kwh < 1.0)

        fixed_buy = _safe_float(self._price_buy_fixed)
        if fixed_buy is not None and math.isfinite(fixed_buy):
            buy_price = fixed_buy
        else:
            sensor_buy = self._get_float(self._price_buy_sensor_id) if self._price_buy_sensor_id else None
            buy_price = sensor_buy if sensor_buy is not None else 0.85
        self._cost_loss_pln = round(self._total_losses_kwh * buy_price, 2)

        # Fallback RTE from weekly rolling sensor -> domain bus -> default 86.5%
        fallback_rte: float | None = None
        weekly_sensor = getattr(self, "_weekly_sensor", None)
        if weekly_sensor is not None:
            ws_rte = _safe_float(getattr(weekly_sensor, "_weekly_rte_pct", None))
            if ws_rte is not None and math.isfinite(ws_rte) and 50.0 <= ws_rte <= 99.0:
                fallback_rte = ws_rte
        if fallback_rte is None and self.hass:
            domain_rte = _safe_float((self.hass.data.get(DOMAIN) or {}).get("weekly_round_trip_efficiency"))
            if domain_rte is not None and math.isfinite(domain_rte) and 0.50 <= domain_rte <= 0.99:
                fallback_rte = round(domain_rte * 100.0, 1)
        if fallback_rte is None:
            fallback_rte = 86.5

        if throughput_kwh >= 1.0:
            self._battery_losses_pct = round(
                max(0.0, min(100.0, (self._battery_losses_kwh / cycle_base_kwh) * 100.0)), 1
            )
            self._inverter_losses_pct = round(
                max(0.0, min(100.0, (self._inverter_losses_kwh / cycle_base_kwh) * 100.0)), 1
            )
            self._total_losses_pct = round(self._battery_losses_pct + self._inverter_losses_pct, 1)
            self._daily_loss_estimate_pct = self._total_losses_pct
            if self._partial_cycle:
                # Avoid presenting one-way half-cycle residuals (e.g. LFP charge-voltage offset)
                # as a full round-trip efficiency.
                self._rte_pct = round(fallback_rte, 1)
            else:
                self._rte_pct = round(max(50.0, min(99.0, 100.0 - self._total_losses_pct)), 1)
        else:
            self._battery_losses_pct = 0.0
            self._inverter_losses_pct = 0.0
            self._total_losses_pct = 0.0
            self._daily_loss_estimate_pct = 0.0
            self._rte_pct = round(fallback_rte, 1)


class EmsRoundTripEfficiencySensor(SensorEntity):
    """EMS sensor reporting current battery round-trip efficiency."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "%"
    _attr_has_entity_name = True
    _attr_icon = "mdi:battery-sync"

    def __init__(
        self,
        entry_id: str,
        device_name: str,
        parent: EmsConversionLossesTodaySensor,
    ) -> None:
        self._entry_id = entry_id
        self._device_name = device_name
        self._parent = parent
        self._attr_name = "Battery Round Trip Efficiency"
        self._attr_unique_id = f"{entry_id}_battery_round_trip_efficiency"
        self.entity_id = "sensor.ems_battery_round_trip_efficiency"

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self._entry_id)},
            name=self._device_name,
            manufacturer="Energy Trader System",
            model="EMS Controller",
            sw_version=VERSION,
        )

    @property
    def native_value(self) -> float:
        return self._parent._rte_pct

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        p = self._parent
        throughput = p._charge_today_kwh + p._discharge_today_kwh
        is_fallback = throughput < 1.0 or p._partial_cycle
        return {
            "source": "weekly_fallback" if is_fallback else "daily_cycle",
            "measurement_boundary": "ac_to_ac_modeled",
            "partial_cycle": p._partial_cycle,
            "daily_loss_estimate_pct": p._daily_loss_estimate_pct,
            "battery_losses_pct": p._battery_losses_pct,
            "inverter_ac_losses_pct": p._inverter_losses_pct,
            "charge_today_kwh": round(p._charge_today_kwh, 3),
            "discharge_today_kwh": round(p._discharge_today_kwh, 3),
            "awaiting_counter_reset": (
                p._stale_charge_baseline is not None or p._stale_discharge_baseline is not None
            ),
        }

    async def async_added_to_hass(self) -> None:
        self._parent.register_child_listener(self.async_write_ha_state)


class EmsConversionLossCostTodaySensor(SensorEntity):
    """EMS sensor reporting monetary cost of AC-DC-AC conversion losses today."""

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_native_unit_of_measurement = "PLN"
    _attr_has_entity_name = True
    _attr_icon = "mdi:cash-minus"

    def __init__(
        self,
        entry_id: str,
        device_name: str,
        parent: EmsConversionLossesTodaySensor,
    ) -> None:
        self._entry_id = entry_id
        self._device_name = device_name
        self._parent = parent
        self._attr_name = "Conversion Loss Cost Today"
        self._attr_unique_id = f"{entry_id}_conversion_loss_cost_today"
        self.entity_id = "sensor.ems_conversion_loss_cost_today"

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self._entry_id)},
            name=self._device_name,
            manufacturer="Energy Trader System",
            model="EMS Controller",
            sw_version=VERSION,
        )

    @property
    def native_value(self) -> float:
        return self._parent._cost_loss_pln

    async def async_added_to_hass(self) -> None:
        self._parent.register_child_listener(self.async_write_ha_state)

class EmsWeeklyLossRateSensor(RestoreSensor, SensorEntity):
    """EMS sensor reporting rolling 7-day average loss rate (%)."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "%"
    _attr_has_entity_name = True
    _attr_icon = "mdi:chart-bell-curve-cumulative"

    def __init__(
        self,
        entry_id: str,
        device_name: str,
        conversion_sensor: EmsConversionLossesTodaySensor,
    ) -> None:
        self._entry_id = entry_id
        self._device_name = device_name
        self._conversion_sensor = conversion_sensor

        self._attr_name = "Battery Weekly Loss Rate"
        self._attr_unique_id = f"{entry_id}_battery_weekly_loss_rate"
        self.entity_id = "sensor.ems_battery_weekly_loss_rate"

        self._history_7d: list[dict[str, Any]] = []
        self._weekly_loss_pct: float = 13.5
        self._weekly_rte_pct: float = 86.5
        self._total_input_7d_kwh: float = 0.0
        self._total_losses_7d_kwh: float = 0.0
        self._dc_battery_loss_pct_7d: float | None = None
        self._inverter_loss_pct_7d: float | None = None
        self._valid_days_count: int = 0
        self._v2_days_count: int = 0
        self._warned_outlier_dates: set[str] = set()

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self._entry_id)},
            name=self._device_name,
            manufacturer="Energy Trader System",
            model="EMS Controller",
            sw_version=VERSION,
        )

    @property
    def native_value(self) -> float:
        return self._weekly_loss_pct

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        one_way = round(math.sqrt(max(0.5, min(0.99, self._weekly_rte_pct / 100.0))) * 100.0, 1)
        return {
            "schema_version": 2,
            "measurement_boundary": "ac_to_ac_modeled",
            "weekly_efficiency_pct": self._weekly_rte_pct,
            "weekly_charge_efficiency_pct": one_way,
            "weekly_discharge_efficiency_pct": one_way,
            "dc_battery_loss_pct_7d": self._dc_battery_loss_pct_7d,
            "inverter_loss_pct_7d": self._inverter_loss_pct_7d,
            "history_days_count": len(self._history_7d),
            "valid_days_count": self._valid_days_count,
            "v2_days_count": self._v2_days_count,
            "total_input_7d_kwh": round(self._total_input_7d_kwh, 3),
            "total_losses_7d_kwh": round(self._total_losses_7d_kwh, 3),
            "daily_history": self._history_7d,
        }

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        try:
            last_state = await self.async_get_last_state()
            if last_state and last_state.attributes:
                hist = last_state.attributes.get("daily_history")
                if isinstance(hist, list):
                    dedup: dict[str, dict[str, Any]] = {}
                    for d in hist:
                        if isinstance(d, dict) and isinstance(d.get("date"), str) and d.get("date"):
                            dedup[d["date"]] = d
                    cleaned = [dedup[k] for k in sorted(dedup.keys())]
                    self._history_7d = cleaned[-7:]
                self._recalculate_weekly()
        except Exception as err:
            _LOGGER.warning("Failed to restore battery efficiency history: %s", err)
            self._history_7d = []
            self._recalculate_weekly()

        self._conversion_sensor.register_child_listener(self._handle_parent_update)
        self._publish_to_domain()

    @callback
    def _handle_parent_update(self) -> None:
        self._recalculate_weekly()
        self.async_write_ha_state()
        self._publish_to_domain()

    def clear_history(self, target_date: str | None = None) -> None:
        """Clear all daily history or remove a specific date."""
        if target_date:
            self._history_7d = [d for d in self._history_7d if d.get("date") != target_date]
            self._warned_outlier_dates.discard(target_date)
        else:
            self._history_7d = []
            self._warned_outlier_dates.clear()
        self._recalculate_weekly()
        self._publish_to_domain()
        self.async_write_ha_state()

    def _warn_outlier_once(self, date_str: str | None, msg: str, *args) -> None:
        key = str(date_str or "")
        if key in self._warned_outlier_dates:
            return
        self._warned_outlier_dates.add(key)
        _LOGGER.warning(msg, *args)

    def record_day(
        self,
        date_str: str,
        input_kwh: float,
        losses_kwh: float,
        *,
        charge_kwh: float | None = None,
        discharge_kwh: float | None = None,
        raw_battery_losses_kwh: float | None = None,
        inverter_losses_kwh: float | None = None,
    ) -> None:
        """Called by conversion sensor at midnight with completed day results (idempotent per date)."""
        if not isinstance(date_str, str) or not date_str:
            return
        # Idempotency: never overwrite an already-committed date on duplicate midnight triggers.
        if any(d.get("date") == date_str for d in self._history_7d):
            return

        has_v2 = False
        if (
            charge_kwh is not None
            and discharge_kwh is not None
            and raw_battery_losses_kwh is not None
            and inverter_losses_kwh is not None
        ):
            try:
                v2_vals = [
                    float(v)
                    for v in (charge_kwh, discharge_kwh, raw_battery_losses_kwh, inverter_losses_kwh, losses_kwh)
                ]
                has_v2 = all(math.isfinite(v) for v in v2_vals)
            except (ValueError, TypeError):
                return
        if has_v2:
            c_val = max(0.0, float(charge_kwh))
            d_val = max(0.0, float(discharge_kwh))
            day_base = max(c_val, d_val)
            if day_base < 1.0:
                return
            loss_val = max(0.0, float(losses_kwh))
            raw_bat_val = float(raw_battery_losses_kwh)
            inv_val = max(0.0, float(inverter_losses_kwh))
            loss_pct = round((loss_val / day_base) * 100.0, 1)
            self._history_7d.append({
                "schema_version": 2,
                "date": date_str,
                "input_kwh": round(day_base, 3),
                "losses_kwh": round(loss_val, 3),
                "loss_pct": loss_pct,
                "charge_kwh": round(c_val, 3),
                "discharge_kwh": round(d_val, 3),
                "raw_battery_losses_kwh": round(raw_bat_val, 3),
                "inverter_losses_kwh": round(inv_val, 3),
            })
        else:
            try:
                inp_val = float(input_kwh)
                loss_val = float(losses_kwh)
            except (ValueError, TypeError):
                return
            if not (math.isfinite(inp_val) and math.isfinite(loss_val)):
                return
            if inp_val < 1.0:
                return
            loss_pct = round((loss_val / inp_val) * 100.0, 1)
            self._history_7d.append({
                "date": date_str,
                "input_kwh": round(inp_val, 3),
                "losses_kwh": round(loss_val, 3),
                "loss_pct": loss_pct,
            })

        self._history_7d.sort(key=lambda d: str(d.get("date", "")))
        if len(self._history_7d) > 7:
            self._history_7d = self._history_7d[-7:]
        active_dates = {str(d.get("date", "")) for d in self._history_7d}
        self._warned_outlier_dates.intersection_update(active_dates)
        self._recalculate_weekly()
        self._publish_to_domain()

    def _recalculate_weekly(self) -> None:
        MAX_PLAUSIBLE_LOSS_PCT = 25.0
        MAX_RAW_BAT_DELTA_RATIO = 0.25
        MIN_RAW_BAT_DELTA_ABS = 3.0

        active_dates = {str(d.get("date", "")) for d in self._history_7d}
        self._warned_outlier_dates.intersection_update(active_dates)

        if not self._history_7d:
            parent_partial = bool(getattr(self._conversion_sensor, "_partial_cycle", True))
            parent_loss = _safe_float(getattr(self._conversion_sensor, "_total_losses_pct", 0.0), 0.0)
            if (
                not parent_partial
                and parent_loss is not None
                and math.isfinite(parent_loss)
                and 1.0 <= parent_loss <= MAX_PLAUSIBLE_LOSS_PCT
            ):
                self._weekly_loss_pct = round(parent_loss, 1)
            else:
                self._weekly_loss_pct = 13.5
            self._weekly_rte_pct = round(max(50.0, min(99.0, 100.0 - self._weekly_loss_pct)), 1)
            self._total_input_7d_kwh = 0.0
            self._total_losses_7d_kwh = 0.0
            self._dc_battery_loss_pct_7d = None
            self._inverter_loss_pct_7d = None
            self._valid_days_count = 0
            self._v2_days_count = 0
            return

        v1_input = 0.0
        v1_losses = 0.0
        v2_charge = 0.0
        v2_discharge = 0.0
        v2_raw_bat = 0.0
        v2_inv = 0.0
        valid_count = 0
        v2_count = 0

        for d in self._history_7d:
            date_str = d.get("date")
            if d.get("schema_version") == 2:
                c_val = _safe_float(d.get("charge_kwh"))
                d_val = _safe_float(d.get("discharge_kwh"))
                raw_bat = _safe_float(d.get("raw_battery_losses_kwh"))
                inv_val = _safe_float(d.get("inverter_losses_kwh"))
                if (
                    c_val is None or d_val is None or raw_bat is None or inv_val is None
                    or not all(math.isfinite(v) for v in (c_val, d_val, raw_bat, inv_val))
                ):
                    self._warn_outlier_once(
                        date_str,
                        "EMS: Discarded invalid v2 battery efficiency entry on %s",
                        date_str,
                    )
                    continue
                c_val = max(0.0, c_val)
                d_val = max(0.0, d_val)
                inv_val = max(0.0, inv_val)
                day_base = max(c_val, d_val)
                if day_base < 1.0:
                    continue
                raw_limit = max(MIN_RAW_BAT_DELTA_ABS, MAX_RAW_BAT_DELTA_RATIO * day_base)
                eff_day_loss_pct = ((max(0.0, raw_bat) + inv_val) / day_base) * 100.0
                if abs(raw_bat) > raw_limit or eff_day_loss_pct > MAX_PLAUSIBLE_LOSS_PCT:
                    self._warn_outlier_once(
                        date_str,
                        "EMS: Discarded battery efficiency outlier on %s: raw_bat=%.3f kWh, loss_pct=%.1f%% (> %.1f%%)",
                        date_str,
                        raw_bat,
                        eff_day_loss_pct,
                        MAX_PLAUSIBLE_LOSS_PCT,
                    )
                    continue
                v2_charge += c_val
                v2_discharge += d_val
                v2_raw_bat += raw_bat
                v2_inv += inv_val
                valid_count += 1
                v2_count += 1
            else:
                inp = _safe_float(d.get("input_kwh"))
                losses = _safe_float(d.get("losses_kwh"))
                loss_pct = _safe_float(d.get("loss_pct"))
                if (
                    inp is None or losses is None
                    or not math.isfinite(inp) or not math.isfinite(losses)
                ):
                    continue
                if inp < 1.0:
                    continue
                computed_pct = (losses / inp) * 100.0
                check_pct = loss_pct if (loss_pct is not None and math.isfinite(loss_pct)) else computed_pct
                if (
                    check_pct > MAX_PLAUSIBLE_LOSS_PCT
                    or check_pct < 0.0
                    or computed_pct > MAX_PLAUSIBLE_LOSS_PCT
                    or computed_pct < 0.0
                ):
                    self._warn_outlier_once(
                        date_str,
                        "EMS: Discarded battery efficiency outlier on %s: loss_pct=%.1f%% (> %.1f%%)",
                        date_str,
                        max(check_pct, computed_pct),
                        MAX_PLAUSIBLE_LOSS_PCT,
                    )
                    continue
                v1_input += inp
                v1_losses += losses
                valid_count += 1

        self._valid_days_count = valid_count
        self._v2_days_count = v2_count

        if valid_count == 0:
            self._weekly_loss_pct = 13.5
            self._weekly_rte_pct = 86.5
            self._total_input_7d_kwh = 0.0
            self._total_losses_7d_kwh = 0.0
            self._dc_battery_loss_pct_7d = None
            self._inverter_loss_pct_7d = None
            return

        v2_throughput = v2_charge + v2_discharge
        v2_input = max(v2_charge, v2_discharge)
        # Apply the physical cell-resistance floor ONCE across the signed 7-day aggregate
        # so charge-day voltage offsets cancel against discharge-day recoveries.
        v2_bat_loss = max(v2_throughput * 0.025, v2_raw_bat) if v2_throughput > 0.0 else 0.0
        v2_losses = v2_bat_loss + v2_inv

        if v2_input >= 1.0:
            self._dc_battery_loss_pct_7d = round((v2_bat_loss / v2_input) * 100.0, 1)
            self._inverter_loss_pct_7d = round((v2_inv / v2_input) * 100.0, 1)
        else:
            self._dc_battery_loss_pct_7d = None
            self._inverter_loss_pct_7d = None

        sum_in = v1_input + v2_input
        sum_loss = v1_losses + v2_losses
        self._total_input_7d_kwh = sum_in
        self._total_losses_7d_kwh = sum_loss

        if sum_in >= 1.0 and math.isfinite(sum_in) and math.isfinite(sum_loss):
            weighted_loss = (sum_loss / sum_in) * 100.0
            self._weekly_loss_pct = round(max(1.0, min(50.0, weighted_loss)), 1)
            self._weekly_rte_pct = round(max(50.0, min(99.0, 100.0 - self._weekly_loss_pct)), 1)
        else:
            self._weekly_loss_pct = 13.5
            self._weekly_rte_pct = 86.5

    def _publish_to_domain(self) -> None:
        if self.hass and DOMAIN in self.hass.data:
            safe_loss = max(1.0, min(50.0, float(self._weekly_loss_pct))) if math.isfinite(self._weekly_loss_pct) else 13.5
            safe_rte = max(50.0, min(99.0, float(self._weekly_rte_pct))) if math.isfinite(self._weekly_rte_pct) else 86.5
            self.hass.data[DOMAIN]["weekly_loss_rate_pct"] = safe_loss
            self.hass.data[DOMAIN]["weekly_round_trip_efficiency"] = safe_rte / 100.0
            one_way = round(math.sqrt(safe_rte / 100.0), 4)
            self.hass.data[DOMAIN]["weekly_charge_efficiency"] = one_way
            self.hass.data[DOMAIN]["weekly_discharge_efficiency"] = one_way




class EmsDailyEnergyFlowSensorBase(RestoreSensor, SensorEntity):
    """Base sensor for tracking daily energy flow with 7-day history."""

    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_has_entity_name = True

    def __init__(
        self,
        entry_id: str,
        device_name: str,
        unique_suffix: str,
        name: str,
        entity_id: str,
        icon: str,
    ) -> None:
        self._entry_id = entry_id
        self._device_name = device_name
        self._attr_name = name
        self._attr_unique_id = f"{entry_id}_{unique_suffix}"
        self.entity_id = entity_id
        self._attr_icon = icon

        self._today_kwh: float = 0.0
        self._current_power_w: float = 0.0
        self._last_update_ts: float | None = None
        self._last_state_write_ts: float = 0.0
        self._last_state_write_kwh: float = 0.0
        self._last_reset_day: str = dt_util.now().strftime("%Y-%m-%d")
        self._history_7d: list[dict[str, Any]] = []

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self._entry_id)},
            name=self._device_name,
            manufacturer="Energy Trader System",
            model="EMS Controller",
            sw_version=VERSION,
        )

    @property
    def native_value(self) -> float:
        return round(self._today_kwh, 2)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        tot = sum(float(_safe_float(d.get("kwh"), 0.0) or 0.0) for d in self._history_7d)
        avg = tot / max(1, len(self._history_7d)) if self._history_7d else 0.0
        return {
            "current_power_w": round(self._current_power_w, 1),
            "history_7_days": self._history_7d,
            "total_7_days_kwh": round(tot, 2),
            "average_daily_kwh": round(avg, 2),
            "last_reset_day": self._last_reset_day,
        }

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state and last_state.state not in (None, "unknown", "unavailable"):
            try:
                self._today_kwh = float(last_state.state)
                self._last_state_write_kwh = self._today_kwh
            except (ValueError, TypeError):
                self._today_kwh = 0.0

        now = dt_util.now()
        if last_state and last_state.attributes:
            hist = last_state.attributes.get("history_7_days")
            if isinstance(hist, list):
                cleaned_hist = []
                for d in hist:
                    if isinstance(d, dict) and "date" in d:
                        kwh_val = _safe_float(d.get("kwh"), 0.0)
                        cleaned_hist.append({
                            "date": str(d.get("date")),
                            "kwh": float(kwh_val if kwh_val is not None else 0.0),
                        })
                self._history_7d = cleaned_hist[-7:]
        self._last_reset_day = _resolve_restored_reset_date(last_state, now)

        # Midnight reset check if restarted on another day
        if now.strftime("%Y-%m-%d") != self._last_reset_day:
            self._archive_and_reset(now)

        self.async_on_remove(
            async_track_time_change(self.hass, self._handle_midnight, hour=0, minute=0, second=0)
        )

    @callback
    def _handle_midnight(self, _now) -> None:
        now = dt_util.now()
        if now.strftime("%Y-%m-%d") != self._last_reset_day:
            self._archive_and_reset(now)
        self.async_write_ha_state()

    def _archive_and_reset(self, now) -> None:
        yesterday_str = (now - timedelta(days=1)).strftime("%Y-%m-%d")
        self._history_7d = [d for d in self._history_7d if d.get("date") != yesterday_str]
        self._history_7d.append({
            "date": yesterday_str,
            "kwh": round(self._today_kwh, 2),
        })
        if len(self._history_7d) > 7:
            self._history_7d = self._history_7d[-7:]
        self._today_kwh = 0.0
        self._last_reset_day = now.strftime("%Y-%m-%d")
        self._last_state_write_kwh = 0.0
        self._last_update_ts = None

    def add_power_sample(self, power_w: float, now_ts: float, cap_max_kwh: float | None = None) -> None:
        now = dt_util.now()
        if now.strftime("%Y-%m-%d") != self._last_reset_day:
            self._archive_and_reset(now)
        self._current_power_w = power_w
        if self._last_update_ts is not None:
            dt_s = now_ts - self._last_update_ts
            if 0 < dt_s <= 30.0 and power_w > 0.0:
                delta_kwh = (power_w * dt_s) / 3600000.0
                self._today_kwh += delta_kwh
                if cap_max_kwh is not None and cap_max_kwh > 0.0:
                    self._today_kwh = min(self._today_kwh, cap_max_kwh)

        self._last_update_ts = now_ts

        # Throttle state writes: every 0.01 kWh change or every 30 seconds
        if (self._today_kwh - self._last_state_write_kwh >= 0.01) or (now_ts - self._last_state_write_ts >= 30.0):
            self._last_state_write_ts = now_ts
            self._last_state_write_kwh = self._today_kwh
            if self.hass:
                self.async_write_ha_state()


class EmsPvToBatteryTodaySensor(EmsDailyEnergyFlowSensorBase):
    """Sensor tracking daily energy charged into battery from solar PV."""

    def __init__(self, entry_id: str, device_name: str) -> None:
        super().__init__(
            entry_id=entry_id,
            device_name=device_name,
            unique_suffix="pv_to_battery_today",
            name="PV to Battery Today",
            entity_id="sensor.ems_pv_to_battery_today",
            icon="mdi:solar-power-variant",
        )


class EmsBatteryToGridTodaySensor(EmsDailyEnergyFlowSensorBase):
    """Sensor tracking daily energy discharged from battery to grid."""

    def __init__(self, entry_id: str, device_name: str) -> None:
        super().__init__(
            entry_id=entry_id,
            device_name=device_name,
            unique_suffix="battery_to_grid_today",
            name="Battery to Grid Today",
            entity_id="sensor.ems_battery_to_grid_today",
            icon="mdi:transmission-tower-export",
        )


class EmsDailyEnergyAccountingCoordinator:
    """Coordinates power measurement and integration for daily PV-to-battery and Battery-to-grid sensors."""

    def __init__(
        self,
        hass: HomeAssistant,
        pv_sensor: EmsPvToBatteryTodaySensor,
        grid_sensor: EmsBatteryToGridTodaySensor,
        pv_power_id: str | None,
        bat_power_id: str | None,
        load_power_id: str | None,
        grid_power_id: str | None,
        bat_charge_today_id: str | None = None,
        grid_export_today_id: str | None = None,
    ) -> None:
        self._hass = hass
        self._pv_sensor = pv_sensor
        self._grid_sensor = grid_sensor
        self._pv_power_id = pv_power_id
        self._bat_power_id = bat_power_id
        self._load_power_id = load_power_id
        self._grid_power_id = grid_power_id
        self._bat_charge_today_id = bat_charge_today_id
        self._grid_export_today_id = grid_export_today_id
        self._unsub: list = []

    def _get_float(self, entity_id: str | None, default: float | None = 0.0) -> float | None:
        if not entity_id or not self._hass:
            return default
        state = self._hass.states.get(entity_id)
        if not state or state.state in (None, "unknown", "unavailable"):
            return default
        try:
            return float(state.state)
        except (ValueError, TypeError):
            return default

    def _get_power_w(self, entity_id: str | None, default: float | None = 0.0) -> float | None:
        if not entity_id or not self._hass:
            return default
        state = self._hass.states.get(entity_id)
        if not state or state.state in (None, "unknown", "unavailable"):
            return default
        try:
            val = float(state.state)
        except (ValueError, TypeError):
            return default
        unit = str(state.attributes.get("unit_of_measurement") or "").strip().lower()
        return val * 1000.0 if unit in ("kw", "квт") else val

    def _get_energy_kwh(self, entity_id: str | None, default: float | None = None) -> float | None:
        if not entity_id or not self._hass:
            return default
        state = self._hass.states.get(entity_id)
        if not state or state.state in (None, "unknown", "unavailable"):
            return default
        try:
            val = float(state.state)
        except (ValueError, TypeError):
            return default
        unit = str(state.attributes.get("unit_of_measurement") or "").strip().lower()
        if unit == "wh":
            return val / 1000.0
        if unit == "mwh":
            return val * 1000.0
        return val

    def async_start(self) -> None:
        # Resolve grid power sensor fallback if not explicit
        if not self._grid_power_id or not self._hass.states.get(self._grid_power_id):
            if self._hass.states.get("sensor.inverter_grid_power"):
                self._grid_power_id = "sensor.inverter_grid_power"
            elif self._hass.states.get("sensor.grid_usage"):
                self._grid_power_id = "sensor.grid_usage"

        if not self._grid_export_today_id or not self._hass.states.get(self._grid_export_today_id):
            if self._hass.states.get("sensor.inverter_today_energy_export"):
                self._grid_export_today_id = "sensor.inverter_today_energy_export"

        watch = [e for e in [self._pv_power_id, self._bat_power_id, self._load_power_id, self._grid_power_id] if e]
        if watch:
            self._unsub.append(
                async_track_state_change_event(self._hass, watch, self._handle_power_update)
            )
        # Periodic 15s tick so stationary power isn't dropped by the dt_s <= 30.0 filter
        self._unsub.append(
            async_track_time_interval(
                self._hass, self._handle_power_update, timedelta(seconds=15)
            )
        )
        # Initial run
        self._handle_power_update()

    def async_stop(self) -> None:
        for unsub in self._unsub:
            try:
                unsub()
            except Exception:
                pass
        self._unsub.clear()

    @callback
    def _handle_power_update(self, event=None) -> None:
        import time
        now_ts = time.time()
        p_pv = max(0.0, float(self._get_power_w(self._pv_power_id, 0.0) or 0.0))
        p_bat = float(self._get_power_w(self._bat_power_id, 0.0) or 0.0)
        p_load = max(0.0, float(self._get_power_w(self._load_power_id, 0.0) or 0.0))

        # Grid power: negative = export, positive = import
        p_grid_val = self._get_power_w(self._grid_power_id, None)
        if p_grid_val is not None:
            p_grid = float(p_grid_val)
        else:
            # Power balance fallback: Grid = Load - PV - Battery
            p_grid = p_load - p_pv - p_bat

        p_bat_chg = max(0.0, -p_bat)
        p_bat_dis = max(0.0, p_bat)
        p_grid_exp = max(0.0, -p_grid)
        p_grid_imp = max(0.0, p_grid)

        # 1. PV to Battery
        load_deficit_covered_by_grid = min(p_load, p_grid_imp)
        load_covered_by_pv = max(0.0, p_load - load_deficit_covered_by_grid)
        pv_avail = max(0.0, p_pv - load_covered_by_pv)
        p_pv_to_bat = min(p_bat_chg, pv_avail)

        # 2. Battery to Grid
        pv_surplus = max(0.0, p_pv - p_load)
        export_from_bat = max(0.0, p_grid_exp - pv_surplus)
        p_bat_to_grid = min(p_bat_dis, export_from_bat)

        cap_chg = self._get_energy_kwh(self._bat_charge_today_id, None)
        cap_exp = self._get_energy_kwh(self._grid_export_today_id, None)

        self._pv_sensor.add_power_sample(p_pv_to_bat, now_ts, cap_chg)
        self._grid_sensor.add_power_sample(p_bat_to_grid, now_ts, cap_exp)



class EmsMaxDailyProfitSensor(RestoreSensor, SensorEntity):
    """EMS sensor that tracks all-time maximum daily profit and top-10 historical records."""

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_has_entity_name = True
    _attr_icon = "mdi:trophy"
    _attr_suggested_display_precision = 2

    def __init__(
        self,
        entry_id: str,
        device_name: str,
    ) -> None:
        """Initialize the max daily profit sensor."""
        self._entry_id = entry_id
        self._device_name = device_name

        self._attr_name = "Max Daily Profit"
        self._attr_unique_id = f"{entry_id}_max_daily_profit"
        self.entity_id = "sensor.ems_max_daily_profit"

        self._records: dict[str, float] = {}
        self._max_profit: float = 0.0
        self._max_profit_date: str | None = None
        self._last_written_today_profit: float = 0.0
        self._last_day: int = dt_util.now().day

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
    def native_unit_of_measurement(self) -> str | None:
        """Return native currency unit."""
        if hasattr(self.hass, "config") and hasattr(self.hass.config, "currency"):
            return self.hass.config.currency
        return "PLN"

    @property
    def native_value(self) -> float:
        """Return the all-time maximum daily profit."""
        return round(self._max_profit, 2)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return top 10 daily profits and statistics."""
        sorted_records = sorted(
            self._records.items(),
            key=lambda x: x[1],
            reverse=True,
        )
        top_10 = [
            {
                "rank": rank,
                "date": d,
                "profit": round(val, 2),
            }
            for rank, (d, val) in enumerate(sorted_records[:10], 1)
        ]
        return {
            "all_time_high_date": self._max_profit_date,
            "top_10_profits": top_10,
            "days_tracked": len(self._records),
            "_records": self._records,
            "_last_day": self._last_day,
        }

    def _recalculate_top(self) -> None:
        """Find max profit and all_time_high_date."""
        if not self._records:
            self._max_profit = 0.0
            self._max_profit_date = None
            return

        sorted_records = sorted(self._records.items(), key=lambda x: x[1], reverse=True)
        top_date, top_val = sorted_records[0]
        self._max_profit = round(top_val, 2)
        self._max_profit_date = top_date

    def _seed_from_roi_and_today(self) -> None:
        """Seed initial history from sensor.roi _daily_history and today_profit."""
        now = dt_util.now()
        today = now.date()
        today_str = today.strftime("%Y-%m-%d")

        roi_state = self.hass.states.get("sensor.roi")
        if roi_state and roi_state.attributes:
            raw_history = roi_state.attributes.get("_daily_history")
            if isinstance(raw_history, list) and raw_history:
                n = len(raw_history)
                for idx, p in enumerate(raw_history):
                    try:
                        p_val = float(p)
                        if 0.0 < p_val <= 500.0:
                            days_ago = n - idx
                            past_date = today - timedelta(days=days_ago)
                            self._records[past_date.strftime("%Y-%m-%d")] = round(p_val, 2)
                    except (ValueError, TypeError):
                        pass

        profit_state = self.hass.states.get("sensor.today_profit")
        if profit_state and profit_state.state not in (None, "unknown", "unavailable"):
            try:
                today_val = float(profit_state.state)
                if 0.0 < today_val <= 500.0:
                    self._records[today_str] = round(today_val, 2)
                    self._last_written_today_profit = round(today_val, 2)
            except (ValueError, TypeError):
                pass

        self._recalculate_top()

    def _update_today_profit(self) -> None:
        """Check today_profit sensor upon startup."""
        profit_state = self.hass.states.get("sensor.today_profit")
        if profit_state and profit_state.state not in (None, "unknown", "unavailable"):
            try:
                today_val = float(profit_state.state)
                today_str = dt_util.now().strftime("%Y-%m-%d")
                if 0.0 < today_val <= 500.0:
                    cur = self._records.get(today_str, 0.0)
                    if today_val > cur:
                        self._records[today_str] = round(today_val, 2)
                        self._last_written_today_profit = round(today_val, 2)
            except (ValueError, TypeError):
                pass

    async def async_added_to_hass(self) -> None:
        """Handle entity registry addition and restore historical states."""
        await super().async_added_to_hass()

        last_state = await self.async_get_last_state()
        if last_state:
            restored_records = {}
            internal_records = last_state.attributes.get("_records")
            if isinstance(internal_records, dict):
                for k, v in internal_records.items():
                    try:
                        restored_records[str(k)] = float(v)
                    except (ValueError, TypeError):
                        pass

            top_list = last_state.attributes.get("top_10_profits")
            if isinstance(top_list, list):
                for item in top_list:
                    if isinstance(item, dict) and "date" in item and "profit" in item:
                        try:
                            restored_records[str(item["date"])] = float(item["profit"])
                        except (ValueError, TypeError):
                            pass

            self._records = restored_records
            self._max_profit_date = last_state.attributes.get("all_time_high_date")
            try:
                self._max_profit = float(last_state.state)
            except (ValueError, TypeError):
                self._max_profit = 0.0
            self._last_day = _safe_int(last_state.attributes.get("_last_day"), dt_util.now().day) or dt_util.now().day

        # Seed from sensor.roi if empty or fewer than 5 records
        if len(self._records) < 5:
            self._seed_from_roi_and_today()
        else:
            self._update_today_profit()
            self._recalculate_top()

        # Track changes to sensor.today_profit
        self.async_on_remove(
            async_track_state_change_event(
                self.hass, ["sensor.today_profit"], self._async_profit_changed
            )
        )

        # Midnight trigger
        self.async_on_remove(
            async_track_time_change(
                self.hass, self._async_midnight_trigger, hour=0, minute=0, second=0
            )
        )

    @callback
    def _async_profit_changed(self, event) -> None:
        """Handle sensor.today_profit state changes with throttling."""
        new_state = event.data.get("new_state")
        if not new_state or new_state.state in (None, "unknown", "unavailable"):
            return

        try:
            today_val = float(new_state.state)
        except (ValueError, TypeError):
            return

        # Sanity check: valid profit between 0 and 500 PLN
        if today_val <= 0.0 or today_val > 500.0:
            return

        today_str = dt_util.now().strftime("%Y-%m-%d")
        current_today_record = self._records.get(today_str, 0.0)

        # Only update if value increased
        if today_val <= current_today_record:
            return

        self._records[today_str] = round(today_val, 2)
        old_max = self._max_profit
        self._recalculate_top()

        is_new_all_time_high = (self._max_profit > old_max and self._max_profit_date == today_str)
        profit_delta = today_val - self._last_written_today_profit

        # Write state immediately on new ATH or on >= 0.5 PLN increments
        if is_new_all_time_high or profit_delta >= 0.5:
            self._last_written_today_profit = round(today_val, 2)
            self.async_write_ha_state()

    async def _async_midnight_trigger(self, datetime_now) -> None:
        """Lock final day profit at midnight and roll over to new day."""
        now = dt_util.now()
        if now.day == self._last_day:
            return

        ems_log(self.hass, _LOGGER, logging.INFO, f"EMS MaxDailyProfit midnight rollover: closed day with records count {len(self._records)}")

        self._last_day = now.day
        self._last_written_today_profit = 0.0

        # Prune if too large (> 365 records): keep top 50 all-time + most recent 365
        if len(self._records) > 365:
            top_keys = set(k for k, _ in sorted(self._records.items(), key=lambda x: x[1], reverse=True)[:50])
            recent_keys = set(sorted(self._records.keys())[-365:])
            keep_keys = top_keys | recent_keys
            self._records = {k: v for k, v in self._records.items() if k in keep_keys}

        self._recalculate_top()
        self.async_write_ha_state()



class EmsMonthlySellableEnergySensor(RestoreSensor, SensorEntity):
    """Sensor tracking remaining sellable grid export energy balanced by monthly PV generation."""

    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_has_entity_name = True
    _attr_translation_key = "monthly_sellable_energy"

    def __init__(self, entry_id: str, device_name: str, entry: ConfigEntry) -> None:
        """Initialize the monthly sellable energy sensor."""
        self._entry_id = entry_id
        self._device_name = device_name
        self._entry = entry
        self._attr_name = "Monthly Sellable Energy"
        self._attr_unique_id = f"{entry_id}_monthly_sellable_energy"
        self.entity_id = "sensor.ems_monthly_sellable_energy"
        self._attr_icon = "mdi:transmission-tower-export"

        options = entry.options
        config = entry.data
        self._limit_enabled: bool = bool(options.get(
            CONF_LIMIT_EXPORT_TO_MONTHLY_PV,
            config.get(CONF_LIMIT_EXPORT_TO_MONTHLY_PV, DEFAULT_LIMIT_EXPORT_TO_MONTHLY_PV),
        ))
        self._pv_sensor_id: str | None = options.get(
            CONF_PV_TOTAL_PRODUCTION_SENSOR,
            config.get(CONF_PV_TOTAL_PRODUCTION_SENSOR),
        ) or None
        self._export_sensor_id: str | None = (
            options.get(CONF_MONTHLY_EXPORT_SENSOR, config.get(CONF_MONTHLY_EXPORT_SENSOR))
            or options.get(CONF_TOTAL_GRID_EXPORT, config.get(CONF_TOTAL_GRID_EXPORT))
            or None
        )
        try:
            self._safety_margin_kwh: float = max(
                0.0,
                float(options.get(
                    CONF_MONTHLY_EXPORT_SAFETY_MARGIN_KWH,
                    config.get(CONF_MONTHLY_EXPORT_SAFETY_MARGIN_KWH, DEFAULT_MONTHLY_EXPORT_SAFETY_MARGIN_KWH),
                )),
            )
        except (ValueError, TypeError):
            self._safety_margin_kwh = DEFAULT_MONTHLY_EXPORT_SAFETY_MARGIN_KWH

        self._current_month: str = dt_util.now().strftime("%Y-%m")
        self._channels: dict[str, dict[str, Any]] = {
            "pv": self._empty_channel(self._pv_sensor_id),
            "export": self._empty_channel(self._export_sensor_id),
        }

        self._monthly_pv_kwh: float | None = None
        self._monthly_export_kwh: float | None = None
        self._remaining_sellable_kwh: float | None = None
        self._fail_closed: bool = self._limit_enabled
        self._status: str = "initializing"

        self._last_write_ts: float = 0.0
        self._last_written_val: float | None = None
        self._last_bus_val: float | None = None
        self._last_bus_blocked: bool | None = None

    @staticmethod
    def _empty_channel(sensor_id: str | None) -> dict[str, Any]:
        return {
            "sensor_id": sensor_id,
            "current_val": None,
            "closed_hours_delta": None,
            "last_closed_state": None,
            "baseline_state": None,
            "baseline_source": "none",
            "last_valid_ts": None,
            "is_total_monthly": False,
            "pending_monthly_reset": False,
        }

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
    def native_value(self) -> float | None:
        """Return remaining sellable energy for the current calendar month (kWh)."""
        if self._remaining_sellable_kwh is None:
            return 0.0 if (self._limit_enabled and self._fail_closed) else None
        return round(self._remaining_sellable_kwh, 2)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return diagnostic monthly PV vs grid export accounting attributes."""
        pv_ch = self._channels["pv"]
        exp_ch = self._channels["export"]
        snap = self.get_budget_snapshot()
        return {
            "month": self._current_month,
            "limit_enabled": self._limit_enabled,
            "limit_reached": snap["limit_reached"],
            "fail_closed": snap["fail_closed"],
            "status": self._status,
            "monthly_pv_kwh": snap["monthly_pv_kwh"],
            "monthly_export_kwh": snap["monthly_export_kwh"],
            "safety_margin_kwh": round(self._safety_margin_kwh, 2),
            "raw_balance_kwh": (
                round(self._monthly_pv_kwh - self._monthly_export_kwh, 2)
                if (self._monthly_pv_kwh is not None and self._monthly_export_kwh is not None)
                else None
            ),
            "pv_sensor_id": self._pv_sensor_id,
            "pv_baseline_state": pv_ch["baseline_state"],
            "pv_baseline_source": pv_ch["baseline_source"],
            "export_sensor_id": self._export_sensor_id,
            "export_baseline_state": exp_ch["baseline_state"],
            "export_baseline_source": exp_ch["baseline_source"],
        }

    def get_budget_snapshot(self) -> dict[str, Any]:
        """Return thread-safe snapshot for DP and Scheduler."""
        rem = self._remaining_sellable_kwh
        fail_closed = self._fail_closed
        limit_reached = bool(
            self._limit_enabled
            and (fail_closed or rem is None or rem <= 0.0)
        )
        return {
            "month_key": self._current_month,
            "limit_enabled": self._limit_enabled,
            "fail_closed": fail_closed,
            "limit_reached": limit_reached,
            "status": self._status,
            "monthly_pv_kwh": round(self._monthly_pv_kwh, 2) if self._monthly_pv_kwh is not None else None,
            "monthly_export_kwh": round(self._monthly_export_kwh, 2) if self._monthly_export_kwh is not None else None,
            "remaining_kwh": round(rem, 2) if rem is not None else None,
            "safety_margin_kwh": round(self._safety_margin_kwh, 2),
        }

    def _read_sensor_float(self, sensor_id: str | None) -> tuple[float | None, bool]:
        """Read numeric value in kWh and detect state_class=='total'."""
        if not sensor_id or not self.hass:
            return None, False
        st = self.hass.states.get(sensor_id)
        if not st or st.state in (None, "unknown", "unavailable", ""):
            return None, False
        try:
            val = float(st.state)
        except (ValueError, TypeError):
            return None, False
        unit = (st.attributes.get("unit_of_measurement") or "").strip().lower()
        if unit == "wh":
            val = val / 1000.0
        elif unit == "mwh":
            val = val * 1000.0
        state_class = (st.attributes.get("state_class") or "").strip().lower()
        return val, (state_class == "total")

    def _compute_channel_month_kwh(self, key: str) -> float | None:
        """Compute current month accumulated energy for a channel in O(1)."""
        ch = self._channels[key]
        sensor_id = ch["sensor_id"]
        if not sensor_id:
            return None

        val, is_total = self._read_sensor_float(sensor_id)
        prev_val = ch["current_val"]
        if val is not None:
            now_local = dt_util.now()
            is_month_start_window = (now_local.day == 1 and now_local.hour == 0 and now_local.minute < 15)
            if ch.get("pending_monthly_reset", False) and not is_month_start_window:
                ch["pending_monthly_reset"] = False
            allow_total_reset = is_total and (ch.get("pending_monthly_reset", False) or is_month_start_window)
            if val <= 0.0:
                if allow_total_reset:
                    ch["pending_monthly_reset"] = False
                else:
                    ref_vals = [prev_val, ch["last_closed_state"], ch["baseline_state"]]
                    if any(r is not None and float(r) > 1.0 for r in ref_vals):
                        _LOGGER.warning(
                            "EMS Monthly Export: Ignoring transient %.4f reading for %s (refs=%s)",
                            val,
                            sensor_id,
                            ref_vals,
                        )
                        val = None
            elif ch.get("pending_monthly_reset", False) and prev_val is not None and val < float(prev_val) - 1.0:
                ch["pending_monthly_reset"] = False

        now_ts = time.monotonic()
        if val is not None:
            ch["current_val"] = val
            ch["last_valid_ts"] = now_ts
            ch["is_total_monthly"] = is_total
        else:
            # Allow brief <120s reconnect glitch; fail closed afterwards
            if ch["last_valid_ts"] is None or (now_ts - ch["last_valid_ts"]) > 120.0:
                return None
            val = ch["current_val"]
            if val is None:
                return None

        if ch["is_total_monthly"]:
            return max(0.0, float(val))

        closed_delta = ch["closed_hours_delta"]
        last_closed = ch["last_closed_state"]
        if closed_delta is not None and last_closed is not None:
            if val >= last_closed:
                live_delta = val - last_closed
            elif (last_closed - val) <= 0.1:
                live_delta = 0.0
            else:
                # Counter reset during current unclosed hour
                live_delta = max(0.0, val)
            return max(0.0, float(closed_delta) + live_delta)

        baseline = ch["baseline_state"]
        if baseline is not None:
            if val >= baseline:
                return max(0.0, val - baseline)
            if (baseline - val) <= 0.1:
                return 0.0
            # Counter reset without closed LTS
            return max(0.0, val)

        return None

    async def async_prepare(self) -> None:
        _st = self.hass.data.get(DOMAIN, {}).get(self._entry_id, {}).get("storage")
        if _st is not None and hasattr(_st, "limit_export_to_monthly_pv"):
            self._limit_enabled = bool(_st.limit_export_to_monthly_pv)
        """Initialize baselines from storage and HA long-term statistics."""
        await self.async_refresh_from_lts(save_fallback=True)
        self._recompute_balance(notify_bus=False)

    async def async_refresh_from_lts(self, save_fallback: bool = False) -> None:
        """Query HA recorder statistics for the 1st-of-month boundary & closed hours."""
        from .statistics import async_get_monthly_counter_stats

        now = dt_util.now()
        month_key = now.strftime("%Y-%m")
        self._current_month = month_key
        month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        storage = self.hass.data.get(DOMAIN, {}).get(self._entry_id, {}).get("storage")

        for key in ("pv", "export"):
            ch = self._channels[key]
            sensor_id = ch["sensor_id"]
            if not sensor_id:
                continue

            cur_val, is_total = self._read_sensor_float(sensor_id)
            if cur_val is not None:
                ch["current_val"] = cur_val
                ch["last_valid_ts"] = time.monotonic()
                ch["is_total_monthly"] = is_total
            if ch["is_total_monthly"]:
                ch["baseline_source"] = "direct_total"
                continue

            cached = storage.get_monthly_baseline(month_key, sensor_id) if storage else None
            lts = await async_get_monthly_counter_stats(self.hass, sensor_id, month_start)

            if lts is not None:
                lts_src = lts.get("baseline_source", "lts_partial_month")
                lts_base = lts.get("baseline_state")
                ch["closed_hours_delta"] = lts.get("closed_hours_delta")
                ch["last_closed_state"] = lts.get("last_closed_state")

                # Prefer exact rollover or lts_boundary over partial_month/fallback
                if cached and cached.get("source") == "rollover" and lts_src != "lts_boundary":
                    ch["baseline_state"] = cached["baseline_state"]
                    ch["baseline_source"] = "rollover"
                    ch["closed_hours_delta"] = None
                    ch["last_closed_state"] = None
                elif lts_src == "lts_boundary":
                    if lts_base is not None:
                        ch["baseline_state"] = lts_base
                    ch["baseline_source"] = "lts_boundary"
                    if storage and lts_base is not None and (not cached or cached.get("source") != "rollover"):
                        await storage.async_set_monthly_baseline(month_key, sensor_id, lts_base, "lts_boundary")
                elif cached and cached.get("source") in ("rollover", "lts_boundary"):
                    ch["baseline_state"] = cached["baseline_state"]
                    ch["baseline_source"] = cached["source"]
                else:
                    ch["baseline_state"] = lts_base
                    ch["baseline_source"] = lts_src
                    if storage and lts_base is not None and not cached:
                        await storage.async_set_monthly_baseline(month_key, sensor_id, lts_base, lts_src)
            elif cached:
                ch["baseline_state"] = float(cached["baseline_state"])
                ch["baseline_source"] = str(cached.get("source", "storage_cache"))
            elif save_fallback and ch["current_val"] is not None:
                ch["baseline_state"] = float(ch["current_val"])
                ch["baseline_source"] = "startup_fallback"
                if storage:
                    await storage.async_set_monthly_baseline(
                        month_key, sensor_id, ch["baseline_state"], "startup_fallback"
                    )

    def _recompute_balance(self, notify_bus: bool = True) -> None:
        """Recompute monthly PV, export, and remaining sellable budget."""
        if not self._pv_sensor_id or not self._export_sensor_id:
            self._monthly_pv_kwh = None
            self._monthly_export_kwh = None
            self._remaining_sellable_kwh = None
            self._fail_closed = self._limit_enabled
            self._status = "missing_sensor_config"
            return

        pv_m = self._compute_channel_month_kwh("pv")
        exp_m = self._compute_channel_month_kwh("export")
        self._monthly_pv_kwh = pv_m
        self._monthly_export_kwh = exp_m

        if pv_m is None or exp_m is None:
            self._remaining_sellable_kwh = 0.0 if self._limit_enabled else None
            self._fail_closed = self._limit_enabled
            self._status = "sensor_unavailable_or_no_baseline"
        else:
            rem = max(0.0, pv_m - exp_m - self._safety_margin_kwh)
            self._remaining_sellable_kwh = rem
            self._fail_closed = False
            self._status = "ok"

        if notify_bus and self.hass:
            cur_blocked = bool(self._limit_enabled and (self._fail_closed or (self._remaining_sellable_kwh or 0.0) <= 0.0))
            cur_val = self._remaining_sellable_kwh
            crossed_threshold = (self._last_bus_blocked is None) or (cur_blocked != self._last_bus_blocked)
            significant_delta = (
                self._limit_enabled
                and cur_val is not None
                and (self._last_bus_val is None or abs(cur_val - self._last_bus_val) >= 0.5)
            )
            if crossed_threshold or significant_delta:
                self._last_bus_blocked = cur_blocked
                self._last_bus_val = cur_val
                self.hass.bus.async_fire("ems_monthly_export_updated", self.get_budget_snapshot())

    async def async_added_to_hass(self) -> None:
        """Subscribe to counter state updates, hourly LTS sync, and midnight month rollover."""
        await super().async_added_to_hass()

        # Re-read live values in case source sensors became ready during HA startup
        needs_init = any(
            self._channels[k]["sensor_id"] and self._channels[k]["baseline_source"] in ("none", "startup_fallback")
            for k in ("pv", "export")
        )
        if needs_init:
            await self.async_refresh_from_lts(save_fallback=True)
        self._recompute_balance(notify_bus=False)
        self.async_write_ha_state()

        tracked = [s for s in (self._pv_sensor_id, self._export_sensor_id) if s]
        if tracked:
            self.async_on_remove(
                async_track_state_change_event(self.hass, tracked, self._async_counter_changed)
            )

        # Hourly LTS resync (at :01:00 after recorder writes closed hour stats)
        self.async_on_remove(
            async_track_time_change(self.hass, self._async_hourly_lts_sync, minute=1, second=0)
        )
        # Midnight check for 1st-of-month rollover
        self.async_on_remove(
            async_track_time_change(self.hass, self._async_midnight_check, hour=0, minute=0, second=0)
        )

    @callback
    def _async_counter_changed(self, event) -> None:
        """Handle live counter updates in O(1) with throttled state writes."""
        # Check if month rolled over cleanly before computing
        now_month = dt_util.now().strftime("%Y-%m")
        if now_month != self._current_month:
            self.hass.async_create_task(self._async_handle_month_rollover(now_month))
            return

        # If a channel had no baseline at startup, trigger async baseline resolution
        need_async = False
        for key in ("pv", "export"):
            ch = self._channels[key]
            if ch["sensor_id"] and ch["baseline_source"] == "none":
                need_async = True
                break

        prev_blocked = bool(self._limit_enabled and (self._fail_closed or (self._remaining_sellable_kwh or 0.0) <= 0.0))
        self._recompute_balance(notify_bus=True)
        new_blocked = bool(self._limit_enabled and (self._fail_closed or (self._remaining_sellable_kwh or 0.0) <= 0.0))

        now_ts = time.monotonic()
        val_now = self.native_value
        delta_ok = (
            val_now != self._last_written_val
            and (self._last_written_val is None or val_now is None or abs(val_now - self._last_written_val) >= 0.05)
        )
        if prev_blocked != new_blocked or delta_ok or (now_ts - self._last_write_ts >= 30.0):
            self._last_write_ts = now_ts
            self._last_written_val = val_now
            self.async_write_ha_state()

        if need_async:
            self.hass.async_create_task(self._async_hourly_lts_sync(dt_util.now()))

    async def _async_hourly_lts_sync(self, datetime_now) -> None:
        """Synchronize closed-hour sums with long-term statistics."""
        await self.async_refresh_from_lts(save_fallback=True)
        self._recompute_balance(notify_bus=True)
        self.async_write_ha_state()

    async def _async_midnight_check(self, datetime_now) -> None:
        """Detect 1st-of-month rollover at midnight."""
        now_month = dt_util.now().strftime("%Y-%m")
        if now_month != self._current_month:
            await self._async_handle_month_rollover(now_month)

    async def _async_handle_month_rollover(self, new_month: str) -> None:
        """Lock 00:00 counter snapshots as rollover baselines for the new calendar month."""
        storage = self.hass.data.get(DOMAIN, {}).get(self._entry_id, {}).get("storage")
        self._current_month = new_month
        for key in ("pv", "export"):
            ch = self._channels[key]
            sensor_id = ch["sensor_id"]
            if not sensor_id:
                continue
            val, is_total = self._read_sensor_float(sensor_id)
            snap_val = val if val is not None else ch["current_val"]
            ch["closed_hours_delta"] = None
            ch["last_closed_state"] = None
            if is_total:
                ch["is_total_monthly"] = True
                ch["baseline_source"] = "direct_total"
                ch["current_val"] = float(snap_val) if snap_val is not None else None
                ch["last_valid_ts"] = None
                ch["pending_monthly_reset"] = True
            elif snap_val is not None:
                ch["current_val"] = snap_val
                ch["baseline_state"] = float(snap_val)
                ch["baseline_source"] = "rollover"
                if storage:
                    await storage.async_set_monthly_baseline(new_month, sensor_id, float(snap_val), "rollover")
            else:
                ch["baseline_state"] = None
                ch["baseline_source"] = "none"

        self._recompute_balance(notify_bus=True)
        self.async_write_ha_state()
        ems_log(
            self.hass,
            _LOGGER,
            logging.INFO,
            f"EMS Monthly Export rollover to {new_month}: remaining={self._remaining_sellable_kwh} kWh",
        )


class EmsWeekdayPriceBaselineSensor(SensorEntity):
    """Diagnostic sensor exposing weekday price history medians used by cheap-day precharge."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "PLN/kWh"
    _attr_has_entity_name = True
    _attr_icon = "mdi:calendar-clock"

    def __init__(self, entry_id: str, device_name: str, entry: ConfigEntry) -> None:
        """Initialize the weekday price baseline sensor."""
        self._entry_id = entry_id
        self._device_name = device_name
        self._entry = entry
        self._attr_name = "Weekday Price Baseline"
        self._attr_unique_id = f"{entry_id}_weekday_price_baseline"
        self.entity_id = "sensor.ems_weekday_price_baseline"
        self._state: float | None = None
        self._attrs: dict[str, Any] = {}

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
    def native_value(self) -> float | None:
        """Return expected post-horizon minimum buy price (PLN/kWh)."""
        return self._state

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return per-weekday medians, sample counts, and precharge parameters."""
        return self._attrs

    async def async_added_to_hass(self) -> None:
        """Populate initial state from storage on startup and backfill missing history."""
        await super().async_added_to_hass()
        self.async_refresh_from_storage(write_state=False)
        self.hass.async_create_task(self._async_backfill_from_recorder())

    async def _async_backfill_from_recorder(self) -> None:
        """Backfill missing daily min buy prices from HA Recorder history."""
        entry_bus = self.hass.data.get(DOMAIN, {}).get(self._entry_id, {})
        storage = entry_bus.get("storage")
        if storage is None:
            return
        options = self._entry.options
        config = self._entry.data
        buy_mode = options.get(CONF_PRICE_BUY_MODE, config.get(CONF_PRICE_BUY_MODE, DEFAULT_PRICE_MODE))
        if buy_mode != PRICE_MODE_SENSOR:
            return
        price_buy_sensor_id = options.get(CONF_PRICE_BUY_SENSOR, config.get(CONF_PRICE_BUY_SENSOR))
        if not price_buy_sensor_id:
            return
        stats_days = int(getattr(storage, "price_stats_days", DEFAULT_PRICE_STATS_DAYS))
        if len(storage.price_history_by_date) >= max(7, stats_days - 2):
            return

        from datetime import date as _date
        from .statistics import async_get_daily_min_prices_from_history

        hist_map = await async_get_daily_min_prices_from_history(
            self.hass, price_buy_sensor_id, days=stats_days
        )
        if not hist_map:
            return

        added = 0
        for d_str, min_buy in hist_map.items():
            if d_str in storage.price_history_by_date:
                continue
            try:
                wd = _date.fromisoformat(d_str).weekday()
            except ValueError:
                continue
            storage.price_history_by_date[d_str] = {
                "weekday": wd,
                "min_buy": round(float(min_buy), 4),
            }
            added += 1

        if added > 0:
            await storage.async_save()
            self.async_refresh_from_storage(write_state=True)
            dp_sensor = entry_bus.get("dp_sensor")
            if dp_sensor is not None and hasattr(dp_sensor, "async_update_strategy"):
                self.hass.async_create_task(dp_sensor.async_update_strategy())

    def async_refresh_from_storage(self, write_state: bool = True) -> None:
        """Refresh state and attributes from storage and DP precharge snapshot."""
        entry_bus = self.hass.data.get(DOMAIN, {}).get(self._entry_id, {})
        storage = entry_bus.get("storage")
        snap = entry_bus.get("precharge_snapshot", {})
        options = self._entry.options
        config = self._entry.data

        stats_days = int(
            snap.get(
                "price_stats_days",
                options.get(CONF_PRICE_STATS_DAYS, config.get(CONF_PRICE_STATS_DAYS, DEFAULT_PRICE_STATS_DAYS)),
            )
        )
        enabled = bool(
            snap.get(
                "precharge_enabled",
                options.get(
                    CONF_CHEAP_DAY_PRECHARGE_ENABLED,
                    config.get(CONF_CHEAP_DAY_PRECHARGE_ENABLED, DEFAULT_CHEAP_DAY_PRECHARGE_ENABLED),
                ),
            )
        )
        min_saving = float(
            snap.get(
                "precharge_min_saving",
                options.get(CONF_PRECHARGE_MIN_SAVING, config.get(CONF_PRECHARGE_MIN_SAVING, DEFAULT_PRECHARGE_MIN_SAVING)),
            )
        )
        target_soc = float(
            snap.get(
                "precharge_target_soc",
                options.get(CONF_PRECHARGE_TARGET_SOC, config.get(CONF_PRECHARGE_TARGET_SOC, DEFAULT_PRECHARGE_TARGET_SOC)),
            )
        )

        now = dt_util.now()
        today_str = now.strftime("%Y-%m-%d")
        wd_names = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
        post_wds = [(now + timedelta(days=2)).weekday(), (now + timedelta(days=3)).weekday()]

        expected_val = snap.get("expected_post_horizon_buy")
        stats_info: dict[str, Any] = {
            "weekday_medians": {},
            "weekday_sample_counts": {},
            "recorded_dates_count": 0,
        }
        if storage is not None:
            stats_info = storage.get_weekday_price_stats(stats_days=stats_days, ref_date_str=today_str)
            if expected_val is None:
                expected_val = storage.get_expected_weekday_min_buy(
                    post_wds, stats_days=stats_days, ref_date_str=today_str
                )

        self._state = round(float(expected_val), 4) if expected_val is not None else None
        min_saving_pct = float(
            snap.get(
                "precharge_min_saving_pct",
                options.get(
                    CONF_PRECHARGE_MIN_SAVING_PCT,
                    config.get(CONF_PRECHARGE_MIN_SAVING_PCT, DEFAULT_PRECHARGE_MIN_SAVING_PCT),
                ),
            )
        )
        self._attrs = {
            "precharge_enabled": enabled,
            "precharge_min_saving": min_saving,
            "precharge_min_saving_pct": min_saving_pct,
            "precharge_threshold_mode": "percent",
            "historical_baseline_diagnostic_only": True,
            "applied_to_plan": False,
            "precharge_target_soc": target_soc,
            "precharge_max_buy_cost": (
                round(float(expected_val) - min_saving, 4) if expected_val is not None else None
            ),
            "price_stats_days": stats_days,
            "post_horizon_weekdays": snap.get("post_horizon_weekdays", [wd_names[w] for w in post_wds]),
            "weekday_medians": stats_info.get("weekday_medians", {}),
            "weekday_sample_counts": stats_info.get("weekday_sample_counts", {}),
            "recorded_dates_count": stats_info.get("recorded_dates_count", 0),
            "trend_factor": stats_info.get("trend_factor", 1.0),
        }
        if write_state and self.hass is not None:
            self.async_write_ha_state()


class EmsDaysSinceLastBalancingSensor(SensorEntity):
    """Diagnostic sensor showing days elapsed since the battery last reached >= 99% SOC."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "d"
    _attr_has_entity_name = True
    _attr_icon = "mdi:battery-clock-outline"

    def __init__(self, entry_id: str, device_name: str, entry: ConfigEntry) -> None:
        """Initialize the days since last balancing sensor."""
        self._entry_id = entry_id
        self._device_name = device_name
        self._entry = entry
        self._attr_name = "Days Since Last Balancing"
        self._attr_unique_id = f"{entry_id}_days_since_last_balancing"
        self.entity_id = "sensor.ems_days_since_last_balancing"
        self._state: float | None = None
        self._attrs: dict[str, Any] = {}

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
    def native_value(self) -> float | None:
        """Return days elapsed since last >= 99% SOC."""
        return self._state

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return last balancing date, achieved SOC, and interval settings."""
        return self._attrs

    async def async_added_to_hass(self) -> None:
        """Populate initial state from storage on startup."""
        await super().async_added_to_hass()
        self.async_refresh_from_storage(write_state=False)

    def async_refresh_from_storage(self, write_state: bool = True) -> None:
        """Refresh state and attributes from storage."""
        entry_bus = self.hass.data.get(DOMAIN, {}).get(self._entry_id, {})
        storage = entry_bus.get("storage")
        now = dt_util.now()

        days_elapsed: float | None = None
        last_ts: str | None = None
        last_soc: float | None = None
        interval_days = 14
        balancing_due = False
        winter_enabled = False

        if storage is not None:
            last_ts = getattr(storage, "last_full_soc_ts", None)
            last_soc = getattr(storage, "last_full_soc_value", None)
            interval_days = int(getattr(storage, "balancing_interval_days", 14))
            balancing_due = bool(storage.needs_balancing(now))
            winter_enabled = bool(getattr(storage, "winter_preservation_enabled", False))
            if last_ts:
                try:
                    prev_dt = datetime.fromisoformat(last_ts)
                    if prev_dt.tzinfo is None:
                        prev_dt = prev_dt.replace(tzinfo=now.tzinfo)
                    days_elapsed = round(max(0.0, (now - prev_dt).total_seconds() / 86400.0), 1)
                except (ValueError, TypeError):
                    days_elapsed = None

        self._state = days_elapsed
        self._attrs = {
            "last_full_soc_date": last_ts,
            "last_full_soc": last_soc,
            "balancing_interval_days": interval_days,
            "balancing_due": balancing_due,
            "winter_preservation_enabled": winter_enabled,
        }
        if write_state and self.hass is not None:
            self.async_write_ha_state()


class EmsApplianceBestTimeSensor(SensorEntity):
    """EMS sensor showing optimal start time for a household appliance cycle."""

    _attr_has_entity_name = True
    _attr_icon = "mdi:washing-machine"

    def __init__(self, entry_id: str, device_name: str, entry: ConfigEntry) -> None:
        """Initialize the appliance best time sensor."""
        self._entry_id = entry_id
        self._device_name = device_name
        self._entry = entry
        self._attr_name = "Appliance best start time"
        self._attr_unique_id = f"{entry_id}_appliance_best_time"
        self.entity_id = "sensor.ems_appliance_best_time"
        self._state: str = "Нет данных"
        self._attrs: dict[str, Any] = {}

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
    def native_value(self) -> str:
        """Return the optimal start recommendation."""
        return self._state

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return detailed window attributes."""
        return self._attrs

    async def async_added_to_hass(self) -> None:
        """Subscribe to DP sensor updates and cycle duration changes."""
        await super().async_added_to_hass()

        @callback
        def _handle_dp_update(event) -> None:
            self._recompute(write_state=True)

        @callback
        def _handle_cycle_update(event) -> None:
            self._recompute(write_state=True)

        self.async_on_remove(
            async_track_state_change_event(self.hass, ["sensor.dp"], _handle_dp_update)
        )
        self.async_on_remove(
            self.hass.bus.async_listen("ems_appliance_cycle_updated", _handle_cycle_update)
        )
        self._recompute(write_state=False)

    def _recompute(self, write_state: bool = True) -> None:
        """Recompute best appliance start window from sensor.dp schedule."""
        if self.hass is None:
            return
        entry_bus = self.hass.data.get(DOMAIN, {}).get(self._entry_id, {})
        storage = entry_bus.get("storage")
        cycle_hours = float(getattr(storage, "appliance_cycle_hours", 2.0)) if storage else 2.0
        max_horizon_hours = float(getattr(storage, "appliance_max_horizon_hours", 12)) if storage else 12.0

        dp_state = self.hass.states.get("sensor.dp")
        schedule = dp_state.attributes.get("schedule", []) if dp_state else []
        now = dt_util.now()
        res = find_best_appliance_window(
            schedule,
            cycle_hours=cycle_hours,
            now_minute=now.minute,
            max_horizon_hours=max_horizon_hours,
        )

        self._state = res["state"]
        self._attrs = {
            "cycle_hours": res["cycle_hours"],
            "max_horizon_hours": res["max_horizon_hours"],
            "start_time": res["start_time"],
            "end_time": res["end_time"],
            "start_hour": res["start_hour"],
            "delay_hours": res["delay_hours"],
            "avg_price": res["avg_price"],
            "current_price": res["current_price"],
            "savings_pct": res["savings_pct"],
            "reason": res["reason"],
            "top_windows": res["top_windows"],
        }
        if write_state:
            self.async_write_ha_state()
