"""Unit tests for weekly price trend adjustment in EmsScheduleStorage."""
import os
import sys
import types
import unittest
from datetime import date, timedelta
from unittest.mock import MagicMock, patch

project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if project_root not in sys.path:
    sys.path.insert(0, project_root)


def _load_storage_cls():
    ha_helpers = types.ModuleType("homeassistant.helpers")
    ha_storage = types.ModuleType("homeassistant.helpers.storage")
    ha_storage.Store = MagicMock()
    with patch.dict(sys.modules, {"homeassistant.helpers": ha_helpers, "homeassistant.helpers.storage": ha_storage}):
        from custom_components.ems.storage import EmsScheduleStorage
    return EmsScheduleStorage


class TestWeekdayPriceTrend(unittest.TestCase):
    """Tests for normalized weekly trend factor on Weekday Price Baseline."""

    def test_rising_week_increases_expected_baseline(self):
        EmsScheduleStorage = _load_storage_cls()
        st = EmsScheduleStorage(MagicMock(), "test_entry")

        # 3 earlier weeks: Mon..Sun all around 1.00 (Sun = 0.50)
        start = date(2026, 11, 9)  # Monday
        for w in range(3):
            for d in range(7):
                dt = start + timedelta(days=w * 7 + d)
                base_p = 0.50 if d == 6 else 1.00
                st.record_daily_min_price(dt.isoformat(), [base_p] * 24)

        # Current week (Mon..Sat): prices jumped +30% across the board
        cur_mon = start + timedelta(days=21)  # 2026-11-30
        for d in range(6):
            dt = cur_mon + timedelta(days=d)
            st.record_daily_min_price(dt.isoformat(), [1.30] * 24)

        tf = st.get_weekly_price_trend_factor(stats_days=28, ref_date_str="2026-12-06")
        self.assertGreater(tf, 1.20)
        exp = st.get_expected_weekday_min_buy([1, 2], stats_days=28, ref_date_str="2026-12-06")
        self.assertGreater(exp, 1.20)

    def test_today_and_confirmed_tomorrow_included_in_trend(self):
        EmsScheduleStorage = _load_storage_cls()
        st = EmsScheduleStorage(MagicMock(), "test_entry")

        # 3 earlier weeks: Mon..Fri = 1.00, Sat = 0.70, Sun = 0.40
        start = date(2026, 11, 9)
        for w in range(3):
            for d in range(7):
                dt = start + timedelta(days=w * 7 + d)
                base_p = 0.40 if d == 6 else (0.70 if d == 5 else 1.00)
                st.record_daily_min_price(dt.isoformat(), [base_p] * 24)

        # Thu, Fri ~1.15, Sat (today) = 1.33 (~1.9x), Sun (tomorrow) = 1.15 (~2.87x)
        st.record_daily_min_price("2026-12-03", [1.15] * 24)
        st.record_daily_min_price("2026-12-04", [1.15] * 24)
        st.record_daily_min_price("2026-12-05", [1.33] * 24)
        st.record_daily_min_price("2026-12-06", [1.15] * 24)

        # On Saturday 2026-12-05, last 4 known days are Thu(1.15), Fri(1.15), Sat(1.90), Sun(2.875)
        # Median of [1.15, 1.15, 1.90, 2.875] = 1.525 -> > 1.40!
        tf = st.get_weekly_price_trend_factor(stats_days=28, ref_date_str="2026-12-05")
        self.assertGreater(tf, 1.45)
        self.assertLessEqual(tf, 1.80)

    def test_stable_week_stays_at_1_0(self):
        EmsScheduleStorage = _load_storage_cls()
        st = EmsScheduleStorage(MagicMock(), "test_entry")

        start = date(2026, 11, 9)
        for w in range(4):
            for d in range(7):
                dt = start + timedelta(days=w * 7 + d)
                base_p = 0.50 if d == 6 else 1.00
                st.record_daily_min_price(dt.isoformat(), [base_p] * 24)

        tf = st.get_weekly_price_trend_factor(stats_days=28, ref_date_str="2026-12-07")
        self.assertEqual(tf, 1.0)
        exp = st.get_expected_weekday_min_buy([1, 2], stats_days=28, ref_date_str="2026-12-07")
        self.assertEqual(exp, 1.0)


if __name__ == "__main__":
    unittest.main()
