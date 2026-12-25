"""Storage helper for EMS schedules and manual overrides."""
from __future__ import annotations

import asyncio
import copy
import logging
import statistics
from datetime import date, timedelta
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
STORAGE_KEY = "ems_schedule_{entry_id}"


class EmsScheduleStorage:
    """Manages storage of manual overrides and schedule for EMS."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        """Initialize the storage helper."""
        self.hass = hass
        self.entry_id = entry_id
        self._store = Store(hass, STORAGE_VERSION, STORAGE_KEY.format(entry_id=entry_id))
        self._save_lock = asyncio.Lock()
        self._synced_options: dict[str, Any] = {}
        self._overrides: dict[str, dict[str, str]] = {}  # date -> hour -> action (inverter)
        self._boiler_overrides: dict[str, dict[str, str]] = {}  # date -> hour -> boiler mode
        self.last_override_change: str | None = None
        self.min_bat_soc_evening: float = 15.0
        self.min_bat_soc_morning: float = 15.0
        self.min_sell_price: float = 0.0
        self.min_discharge_price: float = 0.0
        self.min_energy_to_discharge: float = 0.0
        self.boiler_heating_start_hour: float = 0.0
        self.boiler_heating_end_hour: float = 23.0
        self.boiler_auto_temp_limit: float = 60.0
        self.min_arbitrage_profit: float = 0.0
        self.max_daily_discharge_kwh: float = 0.0
        self.cheap_day_precharge_enabled: bool = False
        self.limit_export_to_monthly_pv: bool = False
        self.winter_preservation_enabled: bool = False
        self.end_horizon_reserve_enabled: bool = True
        self.pv_under_snow: bool = False
        self.storage_target_soc: float = 50.0
        self.balancing_interval_days: int = 14
        self.appliance_cycle_hours: float = 2.0
        self.appliance_max_horizon_hours: int = 12
        self.charge_buffer_pct: float = 0.0
        self.last_full_soc_ts: str | None = None
        self.last_full_soc_value: float | None = None
        self.precharge_min_saving: float = 0.25
        self.precharge_min_saving_pct: float = 10.0
        self.precharge_target_soc: float = 95.0
        self.price_stats_days: int = 28
        self.last_grid_charge_price: float | None = None
        self.last_grid_charge_ts: str | None = None
        self.last_grid_charge_soc: float | None = None
        self.monthly_baselines: dict[str, dict[str, dict[str, Any]]] = {}
        self.price_history_by_date: dict[str, dict[str, Any]] = {}

    @property
    def min_bat_soc(self) -> float:
        """Get minimum battery SOC based on current hour."""
        hour = dt_util.now().hour
        if 0 <= hour < 10:
            return self.min_bat_soc_morning
        return self.min_bat_soc_evening

    @min_bat_soc.setter
    def min_bat_soc(self, value: float) -> None:
        """Legacy setter for min_bat_soc."""
        self.min_bat_soc_evening = value
        self.min_bat_soc_morning = value

    async def async_load(self, entry: ConfigEntry | None = None) -> None:
        """Load data from JSON storage."""
        data = await self._store.async_load()
        
        # Fallbacks from config entry if available (migration of settings)
        fallback_min_bat_soc_evening = 15.0
        fallback_min_bat_soc_morning = 15.0
        fallback_min_sell_price = 0.0
        fallback_min_discharge_price = 0.0
        fallback_min_energy_to_discharge = 0.0
        if entry is not None:
            from .const import (
                CONF_MIN_BAT_SOC,
                CONF_MIN_BAT_SOC_EVENING,
                CONF_MIN_BAT_SOC_MORNING,
                CONF_MIN_SELL_PRICE,
                CONF_MIN_DISCHARGE_PRICE,
                CONF_MIN_ENERGY_TO_DISCHARGE,
                DEFAULT_MIN_BAT_SOC_EVENING,
                DEFAULT_MIN_BAT_SOC_MORNING,
                DEFAULT_MIN_SELL_PRICE,
                DEFAULT_MIN_DISCHARGE_PRICE,
                DEFAULT_MIN_ENERGY_TO_DISCHARGE,
            )
            old_soc = entry.options.get(CONF_MIN_BAT_SOC, entry.data.get(CONF_MIN_BAT_SOC, 15.0))
            fallback_min_bat_soc_evening = entry.options.get(
                CONF_MIN_BAT_SOC_EVENING, entry.data.get(CONF_MIN_BAT_SOC_EVENING, old_soc)
            )
            fallback_min_bat_soc_morning = entry.options.get(
                CONF_MIN_BAT_SOC_MORNING, entry.data.get(CONF_MIN_BAT_SOC_MORNING, old_soc)
            )
            fallback_min_sell_price = entry.options.get(
                CONF_MIN_SELL_PRICE, entry.data.get(CONF_MIN_SELL_PRICE, DEFAULT_MIN_SELL_PRICE)
            )
            fallback_min_discharge_price = entry.options.get(
                CONF_MIN_DISCHARGE_PRICE, entry.data.get(CONF_MIN_DISCHARGE_PRICE, DEFAULT_MIN_DISCHARGE_PRICE)
            )
            fallback_min_energy_to_discharge = entry.options.get(
                CONF_MIN_ENERGY_TO_DISCHARGE, entry.data.get(CONF_MIN_ENERGY_TO_DISCHARGE, DEFAULT_MIN_ENERGY_TO_DISCHARGE)
            )

        if data is None:
            self._overrides = {}
            self._boiler_overrides = {}
            self._synced_options = {}
            self.last_override_change = None
            self.min_bat_soc_evening = fallback_min_bat_soc_evening
            self.min_bat_soc_morning = fallback_min_bat_soc_morning
            self.min_sell_price = fallback_min_sell_price
            self.min_discharge_price = fallback_min_discharge_price
            self.min_energy_to_discharge = fallback_min_energy_to_discharge
            self.boiler_heating_start_hour = 0.0
            self.boiler_heating_end_hour = 23.0
            self.boiler_auto_temp_limit = 60.0
            self.min_arbitrage_profit = 0.0

            def _init_opt_field(key: str, caster: Any, default: Any) -> Any:
                if entry is not None and (key in entry.options or key in entry.data):
                    raw_val = entry.options[key] if key in entry.options else entry.data[key]
                    try:
                        val = caster(raw_val)
                    except (ValueError, TypeError):
                        val = default
                    self._synced_options[key] = val
                    return val
                return default

            self.max_daily_discharge_kwh = _init_opt_field("max_daily_discharge_kwh", float, 0.0)
            self.monthly_baselines = {}
            self.price_history_by_date = {}
            self.cheap_day_precharge_enabled = _init_opt_field("cheap_day_precharge_enabled", bool, False)
            self.limit_export_to_monthly_pv = _init_opt_field("limit_export_to_monthly_pv", bool, False)
            self.precharge_min_saving = _init_opt_field("precharge_min_saving", float, 0.25)
            self.precharge_min_saving_pct = _init_opt_field("precharge_min_saving_pct", float, 10.0)
            self.precharge_target_soc = _init_opt_field("precharge_target_soc", float, 95.0)
            self.price_stats_days = _init_opt_field("price_stats_days", int, 28)
            self.last_grid_charge_price = None
            self.last_grid_charge_ts = None
            self.last_grid_charge_soc = None
            self.winter_preservation_enabled = False
            self.end_horizon_reserve_enabled = True
            self.storage_target_soc = 50.0
            self.balancing_interval_days = 14
            self.last_full_soc_ts = None
            self.last_full_soc_value = None
        else:
            self._overrides = data.get("overrides", {})
            self._boiler_overrides = data.get("boiler_overrides", {})
            raw_synced = data.get("synced_options")
            raw_synced = raw_synced if isinstance(raw_synced, dict) else {}
            self._synced_options = {}
            self.last_override_change = data.get("last_override_change")
            
            old_soc_in_json = data.get("min_bat_soc")
            fallback_evening_from_json = old_soc_in_json if old_soc_in_json is not None else fallback_min_bat_soc_evening
            fallback_morning_from_json = old_soc_in_json if old_soc_in_json is not None else fallback_min_bat_soc_morning
            
            self.min_bat_soc_evening = data.get("min_bat_soc_evening", fallback_evening_from_json)
            self.min_bat_soc_morning = data.get("min_bat_soc_morning", fallback_morning_from_json)
            self.min_sell_price = data.get("min_sell_price", fallback_min_sell_price)
            try:
                self.min_discharge_price = float(data.get("min_discharge_price", fallback_min_discharge_price))
            except (ValueError, TypeError):
                self.min_discharge_price = fallback_min_discharge_price
            self.min_energy_to_discharge = data.get("min_energy_to_discharge", fallback_min_energy_to_discharge)
            self.boiler_heating_start_hour = float(data.get("boiler_heating_start_hour", 0.0))
            self.boiler_heating_end_hour = float(data.get("boiler_heating_end_hour", 23.0))
            self.boiler_auto_temp_limit = float(data.get("boiler_auto_temp_limit", 60.0))

            def _resolve_opt_backed_field(key: str, caster: Any, default: Any) -> Any:
                entry_val: Any = None
                has_entry = False
                if entry is not None and (key in entry.options or key in entry.data):
                    raw_ev = entry.options[key] if key in entry.options else entry.data[key]
                    try:
                        entry_val = caster(raw_ev)
                        has_entry = True
                    except (ValueError, TypeError):
                        has_entry = False

                data_val: Any = None
                has_data = False
                if key in data and data[key] is not None:
                    try:
                        data_val = caster(data[key])
                        has_data = True
                    except (ValueError, TypeError):
                        has_data = False

                if has_entry:
                    self._synced_options[key] = entry_val
                    if key in raw_synced:
                        try:
                            synced_val = caster(raw_synced[key])
                            options_changed = entry_val != synced_val
                        except (ValueError, TypeError):
                            options_changed = True
                        if options_changed:
                            return entry_val
                        return data_val if has_data else entry_val
                    # First load after introducing synced_options: apply Options Flow value if set in entry.options
                    if entry is not None and key in entry.options:
                        return entry_val
                    return data_val if has_data else entry_val

                return data_val if has_data else default

            try:
                self.min_arbitrage_profit = float(data.get("min_arbitrage_profit", 0.0))
            except (ValueError, TypeError):
                self.min_arbitrage_profit = 0.0
            self.max_daily_discharge_kwh = _resolve_opt_backed_field("max_daily_discharge_kwh", float, 0.0)
            raw_mb = data.get("monthly_baselines", {})
            self.monthly_baselines = raw_mb if isinstance(raw_mb, dict) else {}
            raw_ph = data.get("price_history_by_date", {})
            self.price_history_by_date = raw_ph if isinstance(raw_ph, dict) else {}
            self.cheap_day_precharge_enabled = _resolve_opt_backed_field("cheap_day_precharge_enabled", bool, False)
            self.limit_export_to_monthly_pv = _resolve_opt_backed_field("limit_export_to_monthly_pv", bool, False)
            self.precharge_min_saving = _resolve_opt_backed_field("precharge_min_saving", float, 0.25)
            self.precharge_min_saving_pct = _resolve_opt_backed_field("precharge_min_saving_pct", float, 10.0)
            self.precharge_target_soc = _resolve_opt_backed_field("precharge_target_soc", float, 95.0)
            self.price_stats_days = _resolve_opt_backed_field("price_stats_days", int, 28)
            raw_lgc_p = data.get("last_grid_charge_price")
            try:
                self.last_grid_charge_price = float(raw_lgc_p) if raw_lgc_p is not None else None
            except (ValueError, TypeError):
                self.last_grid_charge_price = None
            raw_lgc_ts = data.get("last_grid_charge_ts")
            self.last_grid_charge_ts = str(raw_lgc_ts) if raw_lgc_ts else None
            raw_lgc_soc = data.get("last_grid_charge_soc")
            try:
                self.last_grid_charge_soc = float(raw_lgc_soc) if raw_lgc_soc is not None else None
            except (ValueError, TypeError):
                self.last_grid_charge_soc = None
            self.winter_preservation_enabled = bool(data.get("winter_preservation_enabled", False))
            self.end_horizon_reserve_enabled = bool(data.get("end_horizon_reserve_enabled", True))
            self.pv_under_snow = bool(data.get("pv_under_snow", False))
            try:
                self.storage_target_soc = float(data.get("storage_target_soc", 50.0))
                self.balancing_interval_days = int(data.get("balancing_interval_days", 14))
                self.appliance_cycle_hours = float(data.get("appliance_cycle_hours", 2.0))
                self.appliance_max_horizon_hours = int(data.get("appliance_max_horizon_hours", 12))
                self.charge_buffer_pct = float(data.get("charge_buffer_pct", 0.0))
            except (ValueError, TypeError):
                self.storage_target_soc = 50.0
                self.balancing_interval_days = 14
                self.appliance_cycle_hours = 2.0
                self.appliance_max_horizon_hours = 12
                self.charge_buffer_pct = 0.0
            raw_lfs = data.get("last_full_soc_ts")
            self.last_full_soc_ts = str(raw_lfs) if raw_lfs else None
            raw_lfv = data.get("last_full_soc_value")
            try:
                self.last_full_soc_value = float(raw_lfv) if raw_lfv is not None else None
            except (ValueError, TypeError):
                self.last_full_soc_value = None
        _LOGGER.debug(
            "EMS Schedule Storage loaded: %d dates with overrides for entry %s",
            len(self._overrides),
            self.entry_id,
        )

    async def async_save(self) -> None:
        """Save data to JSON storage safely with serialized snapshot."""
        async with self._save_lock:
            payload = {
                "overrides": copy.deepcopy(self._overrides),
                "boiler_overrides": copy.deepcopy(self._boiler_overrides),
                "synced_options": copy.deepcopy(self._synced_options),
                "last_override_change": self.last_override_change,
                "min_bat_soc": self.min_bat_soc,
                "min_bat_soc_evening": self.min_bat_soc_evening,
                "min_bat_soc_morning": self.min_bat_soc_morning,
                "min_sell_price": self.min_sell_price,
                "min_discharge_price": self.min_discharge_price,
                "min_energy_to_discharge": self.min_energy_to_discharge,
                "boiler_heating_start_hour": self.boiler_heating_start_hour,
                "boiler_heating_end_hour": self.boiler_heating_end_hour,
                "boiler_auto_temp_limit": self.boiler_auto_temp_limit,
                "min_arbitrage_profit": self.min_arbitrage_profit,
                "max_daily_discharge_kwh": self.max_daily_discharge_kwh,
                "monthly_baselines": copy.deepcopy(self.monthly_baselines),
                "price_history_by_date": copy.deepcopy(self.price_history_by_date),
                "cheap_day_precharge_enabled": self.cheap_day_precharge_enabled,
                "limit_export_to_monthly_pv": self.limit_export_to_monthly_pv,
                "precharge_min_saving": self.precharge_min_saving,
                "precharge_min_saving_pct": self.precharge_min_saving_pct,
                "precharge_target_soc": self.precharge_target_soc,
                "price_stats_days": self.price_stats_days,
                "last_grid_charge_price": self.last_grid_charge_price,
                "last_grid_charge_ts": self.last_grid_charge_ts,
                "last_grid_charge_soc": self.last_grid_charge_soc,
                "winter_preservation_enabled": self.winter_preservation_enabled,
                "end_horizon_reserve_enabled": self.end_horizon_reserve_enabled,
                "pv_under_snow": self.pv_under_snow,
                "storage_target_soc": self.storage_target_soc,
                "balancing_interval_days": self.balancing_interval_days,
                "appliance_cycle_hours": self.appliance_cycle_hours,
                "appliance_max_horizon_hours": self.appliance_max_horizon_hours,
                "charge_buffer_pct": self.charge_buffer_pct,
                "last_full_soc_ts": self.last_full_soc_ts,
                "last_full_soc_value": self.last_full_soc_value,
            }
            await self._store.async_save(payload)

    def update_last_full_soc(self, current_soc: float, now_dt: Any) -> bool:
        """Record timestamp and SOC when battery reaches >= 99% SOC (throttled to 1h unless SOC increases)."""
        cur = round(float(current_soc), 1)
        if cur < 99.0:
            return False
        if self.last_full_soc_ts:
            try:
                from datetime import datetime
                prev_dt = datetime.fromisoformat(self.last_full_soc_ts)
                if (now_dt - prev_dt).total_seconds() < 3600:
                    if self.last_full_soc_value is None or cur > self.last_full_soc_value:
                        self.last_full_soc_value = cur
                        return True
                    return False
            except (ValueError, TypeError):
                pass
        self.last_full_soc_ts = now_dt.isoformat()
        self.last_full_soc_value = cur
        return True

    def needs_balancing(self, now_dt: Any) -> bool:
        """Return True if battery has not reached >= 99% within balancing_interval_days."""
        days = int(getattr(self, "balancing_interval_days", 14))
        if days <= 0:
            return False
        if not self.last_full_soc_ts:
            return True
        try:
            from datetime import datetime
            prev_dt = datetime.fromisoformat(self.last_full_soc_ts)
            return (now_dt - prev_dt).total_seconds() >= (days * 86400)
        except (ValueError, TypeError):
            return True

    def update_grid_charge_price(
        self,
        is_grid_charging_now: bool,
        current_buy_price: float | None,
        current_soc: float,
        min_soc: float,
        now_dt: Any,
    ) -> bool:
        """Track weighted-average buy price of active grid-charged energy by SOC delta."""
        changed = False
        cur_soc = float(current_soc)
        floor_soc = float(min_soc)

        if cur_soc <= (floor_soc + 2.0):
            if (
                self.last_grid_charge_price is not None
                or self.last_grid_charge_ts is not None
                or self.last_grid_charge_soc is not None
            ):
                self.last_grid_charge_price = None
                self.last_grid_charge_ts = None
                self.last_grid_charge_soc = None
                changed = True
        elif self.last_grid_charge_ts:
            try:
                from datetime import datetime
                prev_dt = datetime.fromisoformat(self.last_grid_charge_ts)
                if (now_dt - prev_dt).total_seconds() > 72 * 3600:
                    self.last_grid_charge_price = None
                    self.last_grid_charge_ts = None
                    self.last_grid_charge_soc = None
                    changed = True
            except (ValueError, TypeError):
                pass

        # Track discharge drawdown so subsequent re-charges weight only remaining energy
        if (
            self.last_grid_charge_price is not None
            and self.last_grid_charge_soc is not None
            and cur_soc < self.last_grid_charge_soc
        ):
            self.last_grid_charge_soc = round(cur_soc, 2)
            changed = True

        if is_grid_charging_now and current_buy_price is not None:
            p = round(float(current_buy_price), 4)
            new_ts = now_dt.isoformat()
            if self.last_grid_charge_price is None:
                self.last_grid_charge_price = p
                self.last_grid_charge_soc = round(cur_soc, 2)
                self.last_grid_charge_ts = new_ts
                changed = True
            else:
                prev_soc = self.last_grid_charge_soc if self.last_grid_charge_soc is not None else cur_soc
                delta_soc = max(0.0, cur_soc - prev_soc)
                if delta_soc > 0.05:
                    prev_weight = max(0.0, prev_soc - floor_soc)
                    total_w = prev_weight + delta_soc
                    new_p = round((prev_weight * self.last_grid_charge_price + delta_soc * p) / total_w, 4) if total_w > 0 else p
                    self.last_grid_charge_price = new_p
                    self.last_grid_charge_soc = round(cur_soc, 2)
                    self.last_grid_charge_ts = new_ts
                    changed = True

        return changed

    def record_daily_min_price(
        self,
        date_str: str,
        hourly_buy_prices: list[float],
        max_keep_days: int = 90,
    ) -> bool:
        """Record confirmed daily minimum buy price with weekday (0=Mon..6=Sun).

        Returns True if stored history changed and should be persisted.
        """
        if not date_str or not hourly_buy_prices:
            return False
        try:
            ref_date = date.fromisoformat(date_str)
        except ValueError:
            return False
        valid = [float(p) for p in hourly_buy_prices if p is not None]
        if len(valid) < 12:
            return False
        min_buy = round(min(valid), 4)
        weekday = ref_date.weekday()
        existing = self.price_history_by_date.get(date_str)
        if (
            isinstance(existing, dict)
            and existing.get("weekday") == weekday
            and existing.get("min_buy") == min_buy
        ):
            return False
        self.price_history_by_date[date_str] = {
            "weekday": weekday,
            "min_buy": min_buy,
        }
        cutoff = (ref_date - timedelta(days=max(90, int(max_keep_days)))).isoformat()
        stale = [d for d in self.price_history_by_date if d < cutoff]
        for d in stale:
            self.price_history_by_date.pop(d, None)
        return True

    def get_expected_weekday_min_buy(
        self,
        target_weekdays: list[int],
        stats_days: int = 28,
        ref_date_str: str | None = None,
    ) -> float | None:
        """Return conservative (min of per-weekday medians) expected min buy price."""
        if not self.price_history_by_date or not target_weekdays:
            return None
        try:
            ref_date = date.fromisoformat(ref_date_str) if ref_date_str else dt_util.now().date()
        except ValueError:
            ref_date = dt_util.now().date()
        cutoff = (ref_date - timedelta(days=max(1, int(stats_days)))).isoformat()
        ref_iso = ref_date.isoformat()

        by_wd: dict[int, list[float]] = {wd: [] for wd in target_weekdays}
        for d_str, entry in self.price_history_by_date.items():
            if not isinstance(entry, dict) or d_str < cutoff or d_str >= ref_iso:
                continue
            wd = entry.get("weekday")
            val = entry.get("min_buy")
            if wd in by_wd and isinstance(val, (int, float)):
                by_wd[wd].append(float(val))

        medians = [statistics.median(vals) for vals in by_wd.values() if vals]
        if not medians:
            return None
        base_expected = min(medians)
        trend_factor = self.get_weekly_price_trend_factor(stats_days=stats_days, ref_date_str=ref_date_str)
        return round(base_expected * trend_factor, 4)

    def get_weekday_price_stats(
        self,
        stats_days: int = 28,
        ref_date_str: str | None = None,
    ) -> dict[str, Any]:
        """Return per-weekday median min buy prices and sample counts for diagnostics."""
        wd_names = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
        try:
            ref_date = date.fromisoformat(ref_date_str) if ref_date_str else dt_util.now().date()
        except ValueError:
            ref_date = dt_util.now().date()
        cutoff = (ref_date - timedelta(days=max(1, int(stats_days)))).isoformat()
        ref_iso = ref_date.isoformat()

        by_wd: dict[int, list[float]] = {wd: [] for wd in range(7)}
        for d_str, entry in self.price_history_by_date.items():
            if not isinstance(entry, dict) or d_str < cutoff or d_str >= ref_iso:
                continue
            wd = entry.get("weekday")
            val = entry.get("min_buy")
            if wd in by_wd and isinstance(val, (int, float)):
                by_wd[wd].append(float(val))

        medians = {
            wd_names[wd]: (round(statistics.median(by_wd[wd]), 4) if by_wd[wd] else None)
            for wd in range(7)
        }
        counts = {wd_names[wd]: len(by_wd[wd]) for wd in range(7)}
        trend_factor = self.get_weekly_price_trend_factor(stats_days=stats_days, ref_date_str=ref_date_str)
        return {
            "weekday_medians": medians,
            "weekday_sample_counts": counts,
            "recorded_dates_count": len(self.price_history_by_date),
            "trend_factor": trend_factor,
        }

    def get_weekly_price_trend_factor(
        self,
        stats_days: int = 28,
        ref_date_str: str | None = None,
        recent_days: int = 4,
    ) -> float:
        """Compute normalized recent price trend vs 28d per-weekday medians.

        Considers the last `recent_days` known dates up to `ref_date + 1` (including
        today and confirmed tomorrow if already recorded), computes
        `min_buy_d / median_28d(weekday_d)` and takes the median ratio.
        Returns 1.0 if fewer than 3 recent valid days exist or change is < 5%.
        """
        if not self.price_history_by_date:
            return 1.0
        try:
            ref_date = date.fromisoformat(ref_date_str) if ref_date_str else dt_util.now().date()
        except ValueError:
            ref_date = dt_util.now().date()

        cutoff = (ref_date - timedelta(days=max(1, int(stats_days)))).isoformat()
        fresh_cutoff = (ref_date - timedelta(days=7)).isoformat()
        ref_iso = ref_date.isoformat()
        max_iso = (ref_date + timedelta(days=1)).isoformat()

        by_wd: dict[int, list[float]] = {wd: [] for wd in range(7)}
        recent_entries: list[tuple[str, int, float]] = []
        for d_str, entry in self.price_history_by_date.items():
            if not isinstance(entry, dict) or d_str < cutoff or d_str > max_iso:
                continue
            wd = entry.get("weekday")
            val = entry.get("min_buy")
            if wd in by_wd and isinstance(val, (int, float)):
                fval = float(val)
                if d_str < ref_iso:
                    by_wd[wd].append(fval)
                if d_str >= fresh_cutoff and fval >= 0.0:
                    recent_entries.append((d_str, wd, fval))

        recent_entries.sort(key=lambda x: x[0])
        ratios: list[float] = []
        for _d_str, wd, fval in recent_entries[-max(1, int(recent_days)):]:
            wd_vals = by_wd.get(wd, [])
            if len(wd_vals) < 2:
                continue
            med = float(statistics.median(wd_vals))
            if med <= 0.05:
                continue
            ratios.append(fval / med)

        if len(ratios) < 3:
            return 1.0

        raw_factor = float(statistics.median(ratios))
        if abs(raw_factor - 1.0) < 0.05:
            return 1.0
        return round(max(0.75, min(1.80, raw_factor)), 4)

    def get_overrides(self) -> dict[str, dict[str, str]]:
        """Return all manual overrides."""
        import copy
        return copy.deepcopy(self._overrides)

    def get_hour_override(self, date_str: str, hour: int) -> str | None:
        """Get override action for a specific hour."""
        return self._overrides.get(date_str, {}).get(str(hour))

    async def async_set_override(self, date_str: str, hour: int, action: str) -> None:
        """Set a manual override for a specific hour."""
        if date_str not in self._overrides:
            self._overrides[date_str] = {}
        self._overrides[date_str][str(hour)] = action
        self.last_override_change = dt_util.now().isoformat()
        await self.async_save()
        _LOGGER.info("EMS Override set: %s hour %d -> %s", date_str, hour, action)

    async def async_clear_override(self, date_str: str, hour: int) -> None:
        """Clear a manual override for a specific hour."""
        if date_str in self._overrides and str(hour) in self._overrides[date_str]:
            del self._overrides[date_str][str(hour)]
            if not self._overrides[date_str]:
                del self._overrides[date_str]
            self.last_override_change = dt_util.now().isoformat()
            await self.async_save()
            _LOGGER.info("EMS Override cleared: %s hour %d", date_str, hour)

    async def async_clear_all_overrides(self) -> None:
        """Clear all manual overrides."""
        self._overrides = {}
        self.last_override_change = dt_util.now().isoformat()
        await self.async_save()
        _LOGGER.info("EMS All manual overrides cleared")

    # ── Boiler mode overrides ────────────────────────────────────────────────

    def get_boiler_overrides(self) -> dict[str, dict[str, str]]:
        """Return all boiler mode overrides (date -> hour_str -> mode)."""
        import copy
        return copy.deepcopy(self._boiler_overrides)

    def get_boiler_hour_override(self, date_str: str, hour: int) -> str | None:
        """Get boiler override mode for a specific hour, or None if not set."""
        return self._boiler_overrides.get(date_str, {}).get(str(hour))

    async def async_set_boiler_override(self, date_str: str, hour: int, mode: str) -> None:
        """Set a boiler mode override for a specific hour."""
        if date_str not in self._boiler_overrides:
            self._boiler_overrides[date_str] = {}
        self._boiler_overrides[date_str][str(hour)] = mode
        self.last_override_change = dt_util.now().isoformat()
        await self.async_save()
        _LOGGER.info("EMS Boiler Override set: %s hour %d -> %s", date_str, hour, mode)

    async def async_clear_boiler_override(self, date_str: str, hour: int) -> None:
        """Clear a boiler mode override for a specific hour."""
        if date_str in self._boiler_overrides and str(hour) in self._boiler_overrides[date_str]:
            del self._boiler_overrides[date_str][str(hour)]
            if not self._boiler_overrides[date_str]:
                del self._boiler_overrides[date_str]
            self.last_override_change = dt_util.now().isoformat()
            await self.async_save()
            _LOGGER.info("EMS Boiler Override cleared: %s hour %d", date_str, hour)

    async def async_clear_all_boiler_overrides(self) -> None:
        """Clear all boiler mode overrides."""
        self._boiler_overrides = {}
        self.last_override_change = dt_util.now().isoformat()
        await self.async_save()
        _LOGGER.info("EMS All boiler overrides cleared")

    def cleanup_old_dates(self, today_str: str) -> None:
        """Remove overrides older than today."""
        dates_to_remove = []
        for d_str in self._overrides:
            if d_str < today_str:
                dates_to_remove.append(d_str)
        for d_str in dates_to_remove:
            del self._overrides[d_str]
        # Also clean boiler overrides
        boiler_dates_to_remove = [d for d in self._boiler_overrides if d < today_str]
        for d_str in boiler_dates_to_remove:
            del self._boiler_overrides[d_str]
        if dates_to_remove or boiler_dates_to_remove:
            self.hass.async_create_task(self.async_save())
            _LOGGER.debug("EMS Cleaned up old overrides: %s, boiler: %s", dates_to_remove, boiler_dates_to_remove)

    def get_monthly_baseline(self, month_key: str, sensor_id: str) -> dict[str, Any] | None:
        """Return cached baseline metadata for a calendar month and sensor."""
        month_map = self.monthly_baselines.get(month_key)
        if not isinstance(month_map, dict):
            return None
        rec = month_map.get(sensor_id)
        return dict(rec) if isinstance(rec, dict) else None

    async def async_set_monthly_baseline(
        self,
        month_key: str,
        sensor_id: str,
        baseline_state: float,
        source: str,
        extra: dict[str, Any] | None = None,
    ) -> None:
        """Persist monthly counter baseline and keep only the latest 3 months."""
        month_map = self.monthly_baselines.setdefault(month_key, {})
        record: dict[str, Any] = {
            "baseline_state": float(baseline_state),
            "source": source,
            "updated_at": dt_util.now().isoformat(),
        }
        if extra:
            record.update(extra)
        month_map[sensor_id] = record
        keys_sorted = sorted(self.monthly_baselines.keys())
        if len(keys_sorted) > 3:
            for old_key in keys_sorted[:-3]:
                del self.monthly_baselines[old_key]
        await self.async_save()



# ---------------------------------------------------------------------------
# Calibration coefficient persistent storage
# ---------------------------------------------------------------------------

CALIBRATION_STORAGE_VERSION = 1
CALIBRATION_STORAGE_KEY = "ems_calibration_{entry_id}"

from .const import STANDBY_LOSSES_PRESETS

_CALIBRATION_DEFAULTS: dict = {
    "gas_only":       {"efficiency_c_per_m3": 0.0, "last_calibrated": None},
    "gas_with_pump":  {"efficiency_c_per_m3": 0.0, "last_calibrated": None},
    "elec_only":      {"efficiency_c_per_kwh": 0.0, "heater_power_kw": 2.5, "last_calibrated": None},
    "elec_with_pump": {"efficiency_c_per_kwh": 0.0, "heater_power_kw": 2.5, "last_calibrated": None},
    "standby_losses": {
        "gas":  {k: {"value": v, "updated_at": None} for k, v in STANDBY_LOSSES_PRESETS["gas"].items()},
        "elec": {k: {"value": v, "updated_at": None} for k, v in STANDBY_LOSSES_PRESETS["elec"].items()},
        "last_calibrated": None,
    },
}


class EmsCalibrationStore:
    """Persistent JSON storage for boiler calibration coefficients.

    Uses homeassistant.helpers.storage.Store so data is written immediately
    to disk on every update — immune to hot config-entry reloads that cause
    RestoreSensor to return stale values.
    """

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self.hass = hass
        self.entry_id = entry_id
        self._store = Store(
            hass,
            CALIBRATION_STORAGE_VERSION,
            CALIBRATION_STORAGE_KEY.format(entry_id=entry_id),
        )
        self._save_lock = asyncio.Lock()
        self._data: dict = {}

    async def async_load(self) -> None:
        """Load calibration coefficients from JSON file (or use defaults)."""
        raw = await self._store.async_load()
        import copy
        if raw is None:
            self._data = copy.deepcopy(_CALIBRATION_DEFAULTS)
            _LOGGER.debug("EMS CalibrationStore: no saved data found, using defaults.")
        else:
            # Merge stored values into defaults so new keys are always present
            self._data = copy.deepcopy(_CALIBRATION_DEFAULTS)
            for key in _CALIBRATION_DEFAULTS:
                if key in raw:
                    self._data[key].update(raw[key])
            _LOGGER.debug("EMS CalibrationStore loaded for entry %s.", self.entry_id)

    async def async_save(self) -> None:
        """Persist calibration coefficients to disk safely."""
        async with self._save_lock:
            await self._store.async_save(copy.deepcopy(self._data))

    def get_all(self) -> dict:
        """Return a shallow copy of all stored calibration data."""
        import copy
        return copy.deepcopy(self._data)

    def reset(self, reset_type: str = "all") -> None:
        """Reset calibration data to defaults in memory."""
        import copy
        defaults = copy.deepcopy(_CALIBRATION_DEFAULTS)
        if reset_type == "all":
            self._data = defaults
        elif reset_type == "heating":
            for key in ["gas_only", "gas_with_pump", "elec_only", "elec_with_pump"]:
                if key in defaults:
                    self._data[key] = defaults[key]
        elif reset_type == "standby":
            if "standby_losses" in defaults:
                self._data["standby_losses"] = defaults["standby_losses"]

    def update_phase(self, phase: str, data: dict) -> None:
        """Update coefficients for a specific phase in memory (call async_save to persist).

        For 'standby_losses', performs a nested merge into gas/elec sub-dicts so that
        a partial bracket update does not overwrite the remaining brackets.
        """
        if phase not in self._data:
            _LOGGER.warning("EmsCalibrationStore: unknown phase '%s', skipping.", phase)
            return

        if phase == "standby_losses":
            # Nested merge: only update the brackets that are explicitly passed
            for boiler in ("gas", "elec"):
                if boiler in data and isinstance(data[boiler], dict):
                    self._data[phase].setdefault(boiler, {})
                    self._data[phase][boiler].update(data[boiler])
            if "last_calibrated" in data:
                self._data[phase]["last_calibrated"] = data["last_calibrated"]
        else:
            self._data[phase].update(data)
