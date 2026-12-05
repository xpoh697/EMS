"""Unit tests for Season Manager hourly temperature load scaling."""
import os
import sys
import unittest
from datetime import date, datetime, timezone
from types import ModuleType

project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

if "homeassistant" not in sys.modules:
    def _mkmod(name: str) -> ModuleType:
        m = ModuleType(name)
        m.__path__ = []
        sys.modules[name] = m
        return m

    _mkmod("homeassistant")
    ha_core = _mkmod("homeassistant.core")
    ha_core.HomeAssistant = type("HomeAssistant", (), {})
    ha_core.callback = lambda f: f

    ha_util = _mkmod("homeassistant.util")
    dt_mod = ModuleType("homeassistant.util.dt")
    dt_mod.now = lambda: datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
    dt_mod.parse_datetime = lambda s: datetime.fromisoformat(s)
    sys.modules["homeassistant.util.dt"] = dt_mod
    ha_util.dt = dt_mod

from custom_components.ems.season_manager import (
    compute_hourly_temp_load_factors,
    compute_temp_load_factor,
    extract_hourly_temps_from_forecasts,
    extract_tomorrow_temp_from_forecasts,
    thermal_stress_pct,
)


class TestSeasonManager(unittest.TestCase):
    """Tests for hourly relative temperature load scaling and forecast extraction."""

    def test_thermal_stress_comfort_cold_and_heat(self):
        self.assertEqual(thermal_stress_pct(15.0), 0.0)
        self.assertEqual(thermal_stress_pct(10.0), 0.0)
        self.assertEqual(thermal_stress_pct(24.0), 0.0)
        # Below 10C: +1% per degree
        self.assertAlmostEqual(thermal_stress_pct(0.0), 0.10, places=4)
        self.assertAlmostEqual(thermal_stress_pct(-10.0), 0.20, places=4)
        self.assertAlmostEqual(thermal_stress_pct(-30.0), 0.30, places=4)  # capped
        # Above 24C: +2% per degree
        self.assertAlmostEqual(thermal_stress_pct(30.0), 0.12, places=4)

    def test_relative_load_factor_avoids_double_counting(self):
        # Sustained freeze (-10C hist, -10C target) -> 1.00
        self.assertEqual(compute_temp_load_factor(-10.0, -10.0), 1.0)
        # Sudden drop (+5C hist [stress 0.05] -> -5C target [stress 0.15]) -> 1.10
        self.assertAlmostEqual(compute_temp_load_factor(-5.0, 5.0), 1.10, places=4)
        # Sudden thaw (-5C hist [stress 0.15] -> +5C target [stress 0.05]) -> 0.90
        self.assertAlmostEqual(compute_temp_load_factor(5.0, -5.0), 0.90, places=4)
        # Heatwave (+20C hist -> +32C target) -> 1.16
        self.assertAlmostEqual(compute_temp_load_factor(32.0, 20.0), 1.16, places=4)
        self.assertEqual(compute_temp_load_factor(None, 5.0), 1.0)
        self.assertEqual(compute_temp_load_factor(-10.0, None), 1.0)

    def test_hourly_day_plus10_night_minus10_scaling(self):
        # Historical hours all ~ +2C (stress 0.08)
        hist_by_hour = {h: 2.0 for h in range(24)}
        # Forecast: night (0..5) = -10C (stress 0.20 -> factor 1.12), day (12..15) = +10C (stress 0.0 -> factor 0.92)
        fcst_by_hour = {h: (-10.0 if h < 6 else 10.0) for h in range(24)}

        factors = compute_hourly_temp_load_factors(fcst_by_hour, hist_by_hour)
        self.assertEqual(len(factors), 24)
        self.assertAlmostEqual(factors[3], 1.12, places=4)
        self.assertAlmostEqual(factors[13], 0.92, places=4)

    def test_extract_hourly_and_daily_forecasts(self):
        tomorrow = date(2026, 12, 4)
        hourly = [
            {"datetime": "2026-12-03T23:00:00+00:00", "temperature": 2.0},
            {"datetime": "2026-12-04T06:00:00+00:00", "temperature": -4.0},
            {"datetime": "2026-12-04T14:00:00+00:00", "temperature": 0.0},
            {"datetime": "2026-12-05T06:00:00+00:00", "temperature": 10.0},
        ]
        h_map = extract_hourly_temps_from_forecasts(hourly, tomorrow, timezone.utc)
        self.assertEqual(h_map, {6: -4.0, 14: 0.0})
        self.assertAlmostEqual(
            extract_tomorrow_temp_from_forecasts(hourly, tomorrow, timezone.utc),
            -2.0,
            places=2,
        )


if __name__ == "__main__":
    unittest.main()
