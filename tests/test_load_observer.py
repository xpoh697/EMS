"""Unit tests for Load Observer P50/P85 profiling in statistics.py."""
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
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
    sys.modules["homeassistant.util.dt"] = dt_mod
    ha_util.dt = dt_mod

from custom_components.ems.statistics import (
    MAX_VALID_HOURLY_KWH,
    calculate_load_profiles_from_stats,
    calculate_percentile,
)


class TestLoadObserverProfiles(unittest.TestCase):
    """Tests for P50/P85 percentile calculations, outlier filtering, and workday/weekend splits."""

    def test_calculate_percentile_interpolation(self):
        vals = [1.0, 2.0, 3.0, 4.0, 10.0]
        self.assertAlmostEqual(calculate_percentile(vals, 50.0), 3.0, places=4)
        # k = 4 * 0.85 = 3.4 -> 4.0 * 0.6 + 10.0 * 0.4 = 6.4
        self.assertAlmostEqual(calculate_percentile(vals, 85.0), 6.4, places=4)
        self.assertEqual(calculate_percentile([], 50.0), 0.0)

    def test_workday_vs_weekend_and_outlier_filtering(self):
        # Build hourly cumulative sum entries across 5 workdays and 2 weekend days
        tz = timezone.utc
        stats = []
        cum_sum = 100.0
        # Start Sunday 2026-11-29 17:00 so step to 18:00 is Monday? Wait:
        # 2026-11-30 is Monday (weekday=0) .. 2026-12-04 is Friday (weekday=4)
        # 2026-12-05 is Saturday (weekday=5), 2026-12-06 is Sunday (weekday=6)
        workday_18_deltas = [1.0, 1.1, 1.2, 1.3, 50.0]  # 50.0 > MAX_VALID_HOURLY_KWH -> filtered!
        weekend_18_deltas = [2.5, 3.5]

        # Add baseline point at 17:00 and target point at 18:00 for each day
        for idx, delta in enumerate(workday_18_deltas):
            day = datetime(2026, 11, 30, 17, 0, tzinfo=tz) + timedelta(days=idx)
            stats.append({"start": day.timestamp(), "sum": cum_sum})
            cum_sum += delta
            stats.append({"start": (day + timedelta(hours=1)).timestamp(), "sum": cum_sum})

        for idx, delta in enumerate(weekend_18_deltas):
            day = datetime(2026, 12, 5, 17, 0, tzinfo=tz) + timedelta(days=idx)
            stats.append({"start": day.timestamp(), "sum": cum_sum})
            cum_sum += delta
            stats.append({"start": (day + timedelta(hours=1)).timestamp(), "sum": cum_sum})

        # Add a negative reset delta at hour 19 on Monday (should be ignored)
        mon_19 = datetime(2026, 11, 30, 19, 0, tzinfo=tz)
        stats.append({"start": mon_19.timestamp(), "sum": 10.0})

        profiles = calculate_load_profiles_from_stats(stats, tz, max_valid_kwh=MAX_VALID_HOURLY_KWH)
        self.assertIsNotNone(profiles)

        # Workday hour 18: valid deltas [1.0, 1.1, 1.2, 1.3] (50.0 filtered)
        self.assertAlmostEqual(profiles["p50_workday"][18], 1.15, places=4)
        # P85 on [1.0, 1.1, 1.2, 1.3]: k = 3 * 0.85 = 2.55 -> 1.2*0.45 + 1.3*0.55 = 1.255
        self.assertAlmostEqual(profiles["p85_workday"][18], 1.255, places=4)

        # Weekend hour 18: [2.5, 3.5] -> P50=3.0, P85=3.35
        self.assertAlmostEqual(profiles["p50_weekend"][18], 3.0, places=4)
        self.assertAlmostEqual(profiles["p85_weekend"][18], 3.35, places=4)

    def test_empty_weekend_falls_back_to_all_pool(self):
        tz = timezone.utc
        # Only Monday data for hour 10
        mon_9 = datetime(2026, 11, 30, 9, 0, tzinfo=tz)
        mon_10 = datetime(2026, 11, 30, 10, 0, tzinfo=tz)
        stats = [
            {"start": mon_9.timestamp(), "sum": 10.0},
            {"start": mon_10.timestamp(), "sum": 12.0},
        ]
        profiles = calculate_load_profiles_from_stats(stats, tz)
        self.assertIsNotNone(profiles)
        self.assertAlmostEqual(profiles["p50_workday"][10], 2.0, places=4)
        self.assertAlmostEqual(profiles["p50_weekend"][10], 2.0, places=4)


if __name__ == "__main__":
    unittest.main()
