"""Temperature-aware hourly load forecast scaling (Season Manager) for EMS."""
from __future__ import annotations

import logging
from datetime import date, datetime
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

_LOGGER = logging.getLogger(__name__)

COMFORT_LOW_C = 10.0
COMFORT_HIGH_C = 24.0
COLD_PCT_PER_DEGREE = 0.01   # +1% per 1°C below 10°C (recuperator preheat / heat loss)
HEAT_PCT_PER_DEGREE = 0.02   # +2% per 1°C above 24°C (air conditioning)
MAX_COLD_STRESS = 0.30       # cap +30% (at -20°C)
MAX_HEAT_STRESS = 0.30       # cap +30% (at +39°C)
MIN_LOAD_FACTOR = 0.75
MAX_LOAD_FACTOR = 1.35


def thermal_stress_pct(temp_c: float | None) -> float:
    """Compute thermal load stress fraction (>= 0.0) outside the comfort band [10°C, 24°C]."""
    if temp_c is None:
        return 0.0
    t = float(temp_c)
    if t < COMFORT_LOW_C:
        return min(MAX_COLD_STRESS, (COMFORT_LOW_C - t) * COLD_PCT_PER_DEGREE)
    if t > COMFORT_HIGH_C:
        return min(MAX_HEAT_STRESS, (t - COMFORT_HIGH_C) * HEAT_PCT_PER_DEGREE)
    return 0.0


def compute_temp_load_factor(
    target_temp: float | None,
    hist_avg_temp: float | None,
) -> float:
    """Compute relative load multiplier comparing target temperature against historical average.

    Avoids double-counting sustained cold/heat already baked into P50/P85 history.
    """
    if target_temp is None or hist_avg_temp is None:
        return 1.0
    delta_stress = thermal_stress_pct(target_temp) - thermal_stress_pct(hist_avg_temp)
    factor = 1.0 + delta_stress
    return round(max(MIN_LOAD_FACTOR, min(MAX_LOAD_FACTOR, factor)), 4)


def _parse_iso_dt(raw: Any) -> datetime | None:
    """Parse datetime from string or datetime object safely."""
    if isinstance(raw, datetime):
        return raw
    s = str(raw)
    if hasattr(dt_util, "parse_datetime"):
        parsed = dt_util.parse_datetime(s)
        if parsed is not None:
            return parsed
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def extract_hourly_temps_from_forecasts(
    forecasts: list[dict[str, Any]],
    target_date: date,
    tzinfo: Any = None,
) -> dict[int, float]:
    """Extract per-hour temperatures {0..23: temp} for target_date from HA weather forecasts."""
    if not forecasts or not isinstance(forecasts, list):
        return {}

    by_hour: dict[int, list[float]] = {}
    for item in forecasts:
        if not isinstance(item, dict):
            continue
        dt_raw = item.get("datetime")
        if not dt_raw:
            continue
        dt_val = _parse_iso_dt(dt_raw)
        if dt_val is None:
            continue
        if dt_val.tzinfo is not None and tzinfo is not None:
            dt_val = dt_val.astimezone(tzinfo)
        if dt_val.date() != target_date:
            continue

        temp = item.get("temperature")
        if temp is None:
            continue
        try:
            by_hour.setdefault(dt_val.hour, []).append(float(temp))
        except (ValueError, TypeError):
            continue

    return {h: round(sum(vals) / len(vals), 2) for h, vals in by_hour.items() if vals}


def extract_tomorrow_temp_from_forecasts(
    forecasts: list[dict[str, Any]],
    tomorrow_date: date,
    tzinfo: Any = None,
) -> float | None:
    """Extract average temperature for tomorrow_date from HA weather forecast items."""
    if not forecasts or not isinstance(forecasts, list):
        return None

    temps: list[float] = []
    for item in forecasts:
        if not isinstance(item, dict):
            continue
        dt_raw = item.get("datetime")
        if not dt_raw:
            continue
        dt_val = _parse_iso_dt(dt_raw)
        if dt_val is None:
            continue
        if dt_val.tzinfo is not None and tzinfo is not None:
            dt_val = dt_val.astimezone(tzinfo)
        if dt_val.date() != tomorrow_date:
            continue

        temp = item.get("temperature")
        templow = item.get("templow")
        if temp is not None and templow is not None:
            try:
                temps.append((float(temp) + float(templow)) / 2.0)
                continue
            except (ValueError, TypeError):
                pass
        if temp is not None:
            try:
                temps.append(float(temp))
            except (ValueError, TypeError):
                continue

    if not temps:
        return None
    return round(sum(temps) / len(temps), 2)


def compute_hourly_temp_load_factors(
    forecast_by_hour: dict[int, float] | None,
    hist_by_hour: dict[int, float] | None,
    fallback_temp: float | None = None,
    fallback_hist: float | None = None,
) -> list[float]:
    """Compute 24 hourly load multipliers comparing each hour's forecast to its historical average."""
    fcst = forecast_by_hour or {}
    hist = hist_by_hour or {}
    factors: list[float] = []
    for h in range(24):
        t_fcst = fcst.get(h, fallback_temp)
        t_hist = hist.get(h, fallback_hist)
        factors.append(compute_temp_load_factor(t_fcst, t_hist))
    return factors


async def async_fetch_hourly_forecast_temps(
    hass: HomeAssistant,
    weather_entity: str | None,
    target_dates: list[date],
) -> tuple[dict[date, dict[int, float]], dict[date, float | None]]:
    """Fetch hourly forecast temperatures and daily fallback averages for target_dates."""
    hourly_out: dict[date, dict[int, float]] = {d: {} for d in target_dates}
    daily_out: dict[date, float | None] = {d: None for d in target_dates}
    if not weather_entity:
        return hourly_out, daily_out

    tzinfo = dt_util.now().tzinfo
    try:
        resp = await hass.services.async_call(
            "weather",
            "get_forecasts",
            {"entity_id": weather_entity, "type": "hourly"},
            blocking=True,
            return_response=True,
        )
        if isinstance(resp, dict):
            entity_data = resp.get(weather_entity, {})
            forecasts = entity_data.get("forecast", []) if isinstance(entity_data, dict) else []
            for d in target_dates:
                h_map = extract_hourly_temps_from_forecasts(forecasts, d, tzinfo)
                hourly_out[d] = h_map
                if h_map:
                    daily_out[d] = round(sum(h_map.values()) / len(h_map), 2)
    except Exception as err:
        _LOGGER.debug("SeasonManager: hourly weather.get_forecasts failed for %s: %s", weather_entity, err)

    missing_dates = [d for d in target_dates if daily_out[d] is None]
    if missing_dates:
        try:
            resp = await hass.services.async_call(
                "weather",
                "get_forecasts",
                {"entity_id": weather_entity, "type": "daily"},
                blocking=True,
                return_response=True,
            )
            if isinstance(resp, dict):
                entity_data = resp.get(weather_entity, {})
                forecasts = entity_data.get("forecast", []) if isinstance(entity_data, dict) else []
                for d in missing_dates:
                    daily_out[d] = extract_tomorrow_temp_from_forecasts(forecasts, d, tzinfo)
        except Exception as err:
            _LOGGER.debug("SeasonManager: daily weather.get_forecasts failed for %s: %s", weather_entity, err)

    return hourly_out, daily_out


async def async_fetch_tomorrow_forecast_temp(
    hass: HomeAssistant,
    weather_entity: str | None,
    tomorrow_date: date,
) -> float | None:
    """Fetch tomorrow's expected average temperature from a HA weather entity."""
    _, daily_out = await async_fetch_hourly_forecast_temps(hass, weather_entity, [tomorrow_date])
    return daily_out.get(tomorrow_date)
