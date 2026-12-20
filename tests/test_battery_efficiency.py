"""Regression tests for battery round-trip efficiency and weekly loss rate sensors."""
from __future__ import annotations

import asyncio
import math
import os
import sys
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from tests.test_stage1_bugfixes import _ensure_ha_stubs  # noqa: E402

_ensure_ha_stubs()

from custom_components.ems.const import DOMAIN  # noqa: E402
from custom_components.ems.sensor import (  # noqa: E402
    EmsConversionLossesTodaySensor,
    EmsRoundTripEfficiencySensor,
    EmsWeeklyLossRateSensor,
    _safe_weekly_rte,
)


def _state(value: str | float, entity_id: str = "sensor.test", **attrs) -> SimpleNamespace:
    return SimpleNamespace(
        entity_id=entity_id,
        state=str(value),
        attributes=attrs,
        last_updated=None,
    )


def _make_hass(states: dict[str, SimpleNamespace] | None = None) -> SimpleNamespace:
    store = states if states is not None else {}
    return SimpleNamespace(
        states=SimpleNamespace(get=lambda eid: store.get(eid)),
        data={DOMAIN: {}},
    )


def _make_sensors(
    states: dict[str, SimpleNamespace],
    *,
    fallback_capacity: float = 29.9,
    now_dt: datetime | None = None,
) -> tuple[EmsConversionLossesTodaySensor, EmsRoundTripEfficiencySensor, EmsWeeklyLossRateSensor, SimpleNamespace]:
    hass = _make_hass(states)
    conv = EmsConversionLossesTodaySensor(
        entry_id="test_entry",
        device_name="EMS",
        bat_soc_entity_id="sensor.bat_soc",
        bat_capacity_entity_id=None,
        fallback_capacity=fallback_capacity,
        price_buy_sensor_id=None,
        charge_sensor_id="sensor.bat_charge_today",
        discharge_sensor_id="sensor.bat_discharge_today",
        inverter_losses_sensor_id="sensor.inv_losses_today",
        fallback_min_soc=17.0,
        price_buy_fixed=0.98,
    )
    conv.hass = hass
    rte = EmsRoundTripEfficiencySensor("test_entry", "EMS", conv)
    rte.hass = hass
    weekly = EmsWeeklyLossRateSensor("test_entry", "EMS", conv)
    weekly.hass = hass
    conv.set_weekly_sensor(weekly)
    conv.async_write_ha_state = lambda: None
    rte.async_write_ha_state = lambda: None
    weekly.async_write_ha_state = lambda: None
    if now_dt is not None:
        conv._last_reset_day = now_dt.strftime("%Y-%m-%d")
    return conv, rte, weekly, hass


class TestBatteryEfficiencySensors(unittest.TestCase):
    def test_dec20_charge_only_morning_no_halving_and_partial_fallback(self) -> None:
        """Charge-only morning (20.3 kWh charge, 0.4 kWh discharge) must not report 70.2% RTE."""
        now_dt = datetime(2026, 12, 20, 8, 36, tzinfo=timezone.utc)
        states = {
            "sensor.bat_soc": _state(76.0, "sensor.bat_soc"),
            "sensor.bat_charge_today": _state(20.3, "sensor.bat_charge_today"),
            "sensor.bat_discharge_today": _state(0.4, "sensor.bat_discharge_today"),
            "sensor.inv_losses_today": _state(1.8, "sensor.inv_losses_today"),
        }
        conv, rte, weekly, _ = _make_sensors(states, now_dt=now_dt)
        conv._midnight_soc = 17.0
        weekly._weekly_loss_pct = 13.8
        weekly._weekly_rte_pct = 86.2

        with patch("custom_components.ems.sensor.dt_util.now", return_value=now_dt):
            conv._calculate_losses()

        # cycle_base = max(0.5, 20.3, 0.4) = 20.3 (NOT 10.35!)
        self.assertAlmostEqual(conv._stored_delta_kwh, 17.641, places=3)
        self.assertAlmostEqual(conv._raw_battery_losses_kwh, 2.259, places=3)
        self.assertAlmostEqual(conv._battery_losses_kwh, 2.259, places=3)
        self.assertAlmostEqual(conv._inverter_losses_kwh, 0.828, places=3)
        self.assertAlmostEqual(conv._battery_losses_pct, 11.1, places=1)
        self.assertAlmostEqual(conv._inverter_losses_pct, 4.1, places=1)
        self.assertAlmostEqual(conv._total_losses_pct, 15.2, places=1)
        self.assertTrue(conv._partial_cycle)
        # RTE falls back to weekly RTE rather than showing half-cycle residual as full RTE
        self.assertAlmostEqual(rte.native_value, 86.2, places=1)
        self.assertEqual(rte.extra_state_attributes["source"], "weekly_fallback")
        self.assertAlmostEqual(rte.extra_state_attributes["daily_loss_estimate_pct"], 15.2, places=1)

    def test_full_cycle_day_reports_daily_rte(self) -> None:
        """A day with both charge >= 1.0 and discharge >= 1.0 reports daily cycle RTE."""
        now_dt = datetime(2026, 12, 13, 23, 55, tzinfo=timezone.utc)
        states = {
            "sensor.bat_soc": _state(51.0, "sensor.bat_soc"),
            "sensor.bat_charge_today": _state(17.6, "sensor.bat_charge_today"),
            "sensor.bat_discharge_today": _state(15.7, "sensor.bat_discharge_today"),
        }
        conv, rte, weekly, _ = _make_sensors(states, now_dt=now_dt)
        conv._midnight_soc = 53.0
        weekly._weekly_rte_pct = 86.0

        with patch("custom_components.ems.sensor.dt_util.now", return_value=now_dt):
            conv._calculate_losses()

        # raw_bat = 17.6 - 15.7 - (-0.598) = 2.498; inv = 33.3 * 0.04 = 1.332; base = 17.6
        self.assertFalse(conv._partial_cycle)
        self.assertAlmostEqual(conv._battery_losses_pct, 14.2, places=1)
        self.assertAlmostEqual(conv._inverter_losses_pct, 7.6, places=1)
        self.assertAlmostEqual(conv._total_losses_pct, 21.8, places=1)
        self.assertAlmostEqual(rte.native_value, 78.2, places=1)
        self.assertEqual(rte.extra_state_attributes["source"], "daily_cycle")

    def test_discharge_only_day_uses_discharge_as_base_and_preserves_signed_raw_loss(self) -> None:
        """Dec 18 discharge-only day (0.5 charge, 12.7 discharge, dSoC -37%) keeps negative raw_bat."""
        now_dt = datetime(2026, 12, 18, 23, 55, tzinfo=timezone.utc)
        states = {
            "sensor.bat_soc": _state(44.0, "sensor.bat_soc"),
            "sensor.bat_charge_today": _state(0.5, "sensor.bat_charge_today"),
            "sensor.bat_discharge_today": _state(12.7, "sensor.bat_discharge_today"),
        }
        conv, rte, weekly, _ = _make_sensors(states, now_dt=now_dt)
        conv._midnight_soc = 81.0
        weekly._weekly_rte_pct = 86.2

        with patch("custom_components.ems.sensor.dt_util.now", return_value=now_dt):
            conv._calculate_losses()

        # stored_delta = -37% * 29.9 = -11.063; raw_bat = 0.5 - 12.7 - (-11.063) = -1.137 kWh
        self.assertAlmostEqual(conv._raw_battery_losses_kwh, -1.137, places=3)
        # Daily display clamps at 2.5% * 13.2 = 0.330, divided by cycle_base=12.7 (NOT 6.6!)
        self.assertAlmostEqual(conv._battery_losses_kwh, 0.33, places=3)
        self.assertAlmostEqual(conv._battery_losses_pct, 2.6, places=1)
        self.assertAlmostEqual(conv._inverter_losses_pct, 4.2, places=1)
        self.assertTrue(conv._partial_cycle)
        self.assertAlmostEqual(rte.native_value, 86.2, places=1)

    def test_weekly_v2_signed_balance_eliminates_jensen_bias(self) -> None:
        """Signed 7-day rolling balance lets Dec 18 negative residual offset Dec 17 positive residual."""
        _, _, weekly, hass = _make_sensors({})
        days = [
            ("2026-12-13", 17.6, 15.7, 2.498, 1.332, 3.830),
            ("2026-12-14", 15.3, 24.6, 0.866, 1.596, 2.594),
            ("2026-12-15", 12.4, 14.1, 0.393, 1.060, 1.723),
            ("2026-12-16", 20.7, 13.0, 0.823, 1.348, 2.191),
            ("2026-12-17", 29.2, 12.3, 2.548, 1.660, 4.208),
            ("2026-12-18", 0.5, 12.7, -1.137, 0.528, 0.858),
            ("2026-12-19", 0.6, 8.6, 0.073, 0.368, 0.598),
        ]
        for dt, c, d, raw_bat, inv, tot in days:
            weekly.record_day(
                dt,
                max(c, d),
                tot,
                charge_kwh=c,
                discharge_kwh=d,
                raw_battery_losses_kwh=raw_bat,
                inverter_losses_kwh=inv,
            )

        # sum_c=96.3, sum_d=101.0 -> base=101.0; sum_raw_bat=6.064 (6.0%); sum_inv=7.892 (7.8%); tot=13.8%
        self.assertAlmostEqual(weekly.native_value, 13.8, places=1)
        self.assertAlmostEqual(weekly.extra_state_attributes["weekly_efficiency_pct"], 86.2, places=1)
        self.assertAlmostEqual(weekly.extra_state_attributes["dc_battery_loss_pct_7d"], 6.0, places=1)
        self.assertAlmostEqual(weekly.extra_state_attributes["inverter_loss_pct_7d"], 7.8, places=1)
        self.assertEqual(weekly.extra_state_attributes["valid_days_count"], 7)
        self.assertEqual(weekly.extra_state_attributes["v2_days_count"], 7)
        self.assertAlmostEqual(hass.data[DOMAIN]["weekly_round_trip_efficiency"], 0.862, places=3)

    def test_midnight_stale_counters_and_double_midnight_idempotency(self) -> None:
        """Duplicate midnight must not overwrite Dec 16 with 9.048 kWh, and stale counters must read 0."""
        t_before = datetime(2026, 12, 16, 23, 59, 50, tzinfo=timezone.utc)
        t_mid = datetime(2026, 12, 17, 0, 0, 0, tzinfo=timezone.utc)
        t_mid_dup = datetime(2026, 12, 17, 0, 0, 1, tzinfo=timezone.utc)
        t_after_reset = datetime(2026, 12, 17, 0, 2, 45, tzinfo=timezone.utc)
        states = {
            "sensor.bat_soc": _state(33.0, "sensor.bat_soc"),
            "sensor.bat_charge_today": _state(20.7, "sensor.bat_charge_today"),
            "sensor.bat_discharge_today": _state(13.0, "sensor.bat_discharge_today"),
        }
        conv, rte, weekly, _ = _make_sensors(states, now_dt=t_before)
        conv._midnight_soc = 10.0

        with patch("custom_components.ems.sensor.dt_util.now", return_value=t_before):
            conv._calculate_losses()
        self.assertAlmostEqual(conv._total_losses_kwh, 2.191, places=3)

        # First midnight transition commits Dec 16 and arms stale baselines
        with patch("custom_components.ems.sensor.dt_util.now", return_value=t_mid):
            conv._handle_midnight(t_mid)

        self.assertEqual(len(weekly._history_7d), 1)
        self.assertEqual(weekly._history_7d[0]["date"], "2026-12-16")
        self.assertAlmostEqual(weekly._history_7d[0]["losses_kwh"], 2.191, places=3)
        # While inverter still reports yesterday's 20.7 / 13.0, effective today values are 0.0 (no 50% dip!)
        self.assertAlmostEqual(conv._charge_today_kwh, 0.0, places=3)
        self.assertAlmostEqual(conv._discharge_today_kwh, 0.0, places=3)
        self.assertAlmostEqual(conv._total_losses_kwh, 0.0, places=3)
        self.assertTrue(conv.extra_state_attributes["awaiting_counter_reset"])
        self.assertGreaterEqual(rte.native_value, 80.0)

        # Second midnight attempt (even forcing record_day directly) cannot overwrite Dec 16
        with patch("custom_components.ems.sensor.dt_util.now", return_value=t_mid_dup):
            conv._handle_midnight(t_mid_dup)
            weekly.record_day(
                "2026-12-16",
                20.7,
                9.048,
                charge_kwh=20.7,
                discharge_kwh=13.0,
                raw_battery_losses_kwh=7.7,
                inverter_losses_kwh=1.348,
            )
        self.assertAlmostEqual(weekly._history_7d[0]["losses_kwh"], 2.191, places=3)

        # Once inverter resets to 0.0, stale baselines clear automatically
        states["sensor.bat_charge_today"] = _state(0.0, "sensor.bat_charge_today")
        states["sensor.bat_discharge_today"] = _state(0.0, "sensor.bat_discharge_today")
        with patch("custom_components.ems.sensor.dt_util.now", return_value=t_after_reset):
            conv._calculate_losses()
        self.assertFalse(conv.extra_state_attributes["awaiting_counter_reset"])
        self.assertIsNone(conv._stale_charge_baseline)
        self.assertIsNone(conv._stale_discharge_baseline)

    def test_unreset_counter_multi_day_delta_uses_raw_baseline(self) -> None:
        """If inverter never resets, day-2 midnight must arm baseline at raw reading (35.0), not delta (14.3)."""
        d1_end = datetime(2026, 12, 16, 23, 59, tzinfo=timezone.utc)
        d2_mid = datetime(2026, 12, 17, 0, 0, tzinfo=timezone.utc)
        d2_end = datetime(2026, 12, 17, 23, 59, tzinfo=timezone.utc)
        d3_mid = datetime(2026, 12, 18, 0, 0, tzinfo=timezone.utc)
        states = {
            "sensor.bat_soc": _state(50.0, "sensor.bat_soc"),
            "sensor.bat_charge_today": _state(20.7, "sensor.bat_charge_today"),
            "sensor.bat_discharge_today": _state(0.0, "sensor.bat_discharge_today"),
        }
        conv, _, _, _ = _make_sensors(states, now_dt=d1_end)
        with patch("custom_components.ems.sensor.dt_util.now", return_value=d1_end):
            conv._calculate_losses()
        with patch("custom_components.ems.sensor.dt_util.now", return_value=d2_mid):
            conv._handle_midnight(d2_mid)
        self.assertAlmostEqual(conv._stale_charge_baseline, 20.7, places=3)

        # Inverter continues incrementing without resetting: 20.7 -> 35.0
        states["sensor.bat_charge_today"] = _state(35.0, "sensor.bat_charge_today")
        with patch("custom_components.ems.sensor.dt_util.now", return_value=d2_end):
            conv._calculate_losses()
        self.assertAlmostEqual(conv._charge_today_kwh, 14.3, places=3)

        with patch("custom_components.ems.sensor.dt_util.now", return_value=d3_mid):
            conv._handle_midnight(d3_mid)
        self.assertAlmostEqual(conv._stale_charge_baseline, 35.0, places=3)
        self.assertAlmostEqual(conv._charge_today_kwh, 0.0, places=3)

    def test_restored_midnight_soc_above_90_is_preserved(self) -> None:
        """Valid midnight_soc >= 90% must not be discarded or overwritten."""
        now_dt = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)
        states = {
            "sensor.bat_soc": _state(98.0, "sensor.bat_soc"),
            "sensor.bat_charge_today": _state(6.0, "sensor.bat_charge_today"),
            "sensor.bat_discharge_today": _state(2.0, "sensor.bat_discharge_today"),
        }
        conv, _, _, _ = _make_sensors(states, now_dt=now_dt)

        async def _fake_last_state():
            return SimpleNamespace(
                state="1.0",
                attributes={
                    "last_reset_day": "2026-12-20",
                    "midnight_soc": 95.0,
                    "round_trip_efficiency_pct": 86.5,
                },
                last_updated=now_dt,
            )

        conv.async_get_last_state = _fake_last_state
        with patch("custom_components.ems.sensor.dt_util.now", return_value=now_dt):
            asyncio.run(conv.async_added_to_hass())

        self.assertAlmostEqual(conv._midnight_soc, 95.0, places=1)

    def test_restart_right_after_midnight_arms_stale_baseline_from_last_state(self) -> None:
        """Restart at 00:02 before inverter reset preserves yesterday's counters as stale baseline."""
        now_dt = datetime(2026, 12, 17, 0, 2, tzinfo=timezone.utc)
        states = {
            "sensor.bat_soc": _state(33.0, "sensor.bat_soc"),
            "sensor.bat_charge_today": _state(20.7, "sensor.bat_charge_today"),
            "sensor.bat_discharge_today": _state(13.0, "sensor.bat_discharge_today"),
        }
        conv, _, _, _ = _make_sensors(states, now_dt=now_dt)

        async def _fake_last_state():
            return SimpleNamespace(
                state="2.191",
                attributes={
                    "last_reset_day": "2026-12-16",
                    "battery_charge_today_kwh": 20.7,
                    "battery_discharge_today_kwh": 13.0,
                    "midnight_soc": 10.0,
                    "round_trip_efficiency_pct": 87.0,
                },
                last_updated=datetime(2026, 12, 16, 23, 59, tzinfo=timezone.utc),
            )

        conv.async_get_last_state = _fake_last_state
        with patch("custom_components.ems.sensor.dt_util.now", return_value=now_dt):
            asyncio.run(conv.async_added_to_hass())

        self.assertAlmostEqual(conv._stale_charge_baseline, 20.7, places=3)
        self.assertAlmostEqual(conv._stale_discharge_baseline, 13.0, places=3)
        self.assertAlmostEqual(conv._charge_today_kwh, 0.0, places=3)
        self.assertAlmostEqual(conv._total_losses_kwh, 0.0, places=3)

    def test_legacy_v1_outlier_excluded_from_both_numerator_and_denominator_and_warns_once(self) -> None:
        """Corrupt Dec 16 (43.7%) is excluded completely and warning is logged only once."""
        _, _, weekly, _ = _make_sensors({})
        weekly._history_7d = [
            {"date": "2026-12-13", "input_kwh": 17.6, "losses_kwh": 3.83, "loss_pct": 21.8},
            {"date": "2026-12-14", "input_kwh": 19.95, "losses_kwh": 2.594, "loss_pct": 13.0},
            {"date": "2026-12-15", "input_kwh": 13.25, "losses_kwh": 1.723, "loss_pct": 13.0},
            {"date": "2026-12-16", "input_kwh": 20.7, "losses_kwh": 9.048, "loss_pct": 43.7},
            {"date": "2026-12-17", "input_kwh": 29.2, "losses_kwh": 4.208, "loss_pct": 14.4},
            {"date": "2026-12-18", "input_kwh": 6.6, "losses_kwh": 0.858, "loss_pct": 13.0},
            {"date": "2026-12-19", "input_kwh": 4.6, "losses_kwh": 0.598, "loss_pct": 13.0},
        ]
        with self.assertLogs("custom_components.ems.sensor", level="WARNING") as cm:
            weekly._recalculate_weekly()
            weekly._recalculate_weekly()
        self.assertEqual(len([m for m in cm.output if "2026-12-16" in m]), 1)
        self.assertAlmostEqual(weekly._total_input_7d_kwh, 91.2, places=3)
        self.assertAlmostEqual(weekly._total_losses_7d_kwh, 13.811, places=3)
        self.assertAlmostEqual(weekly.native_value, 15.1, places=1)
        self.assertEqual(weekly.extra_state_attributes["valid_days_count"], 6)

    def test_mixed_v1_and_v2_transition(self) -> None:
        """Mixed legacy v1 + new v2 history computes finite bounded weekly loss without crashing."""
        _, _, weekly, _ = _make_sensors({})
        weekly._history_7d = [
            {"date": "2026-12-14", "input_kwh": 19.95, "losses_kwh": 2.594, "loss_pct": 13.0},
            {"date": "2026-12-15", "input_kwh": 13.25, "losses_kwh": 1.723, "loss_pct": 13.0},
        ]
        weekly.record_day(
            "2026-12-17",
            29.2,
            4.208,
            charge_kwh=29.2,
            discharge_kwh=12.3,
            raw_battery_losses_kwh=2.548,
            inverter_losses_kwh=1.660,
        )
        weekly.record_day(
            "2026-12-18",
            12.7,
            0.858,
            charge_kwh=0.5,
            discharge_kwh=12.7,
            raw_battery_losses_kwh=-1.137,
            inverter_losses_kwh=0.528,
        )
        # v1: in=33.2, loss=4.317
        # v2: c=29.7, d=25.0 -> in=29.7; raw_bat=1.411 vs floor=54.7*0.025=1.3675 -> bat=1.411; inv=2.188 -> loss=3.599
        # total: 7.916 / 62.9 = 12.6%
        self.assertAlmostEqual(weekly.native_value, 12.6, places=1)
        self.assertEqual(weekly.extra_state_attributes["v2_days_count"], 2)
        self.assertEqual(weekly.extra_state_attributes["valid_days_count"], 4)

    def test_nan_inf_and_invalid_capacity_guards(self) -> None:
        """NaN/Inf/zero capacity must not produce NaN or bogus stored_delta."""
        now_dt = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
        states = {
            "sensor.bat_soc": _state("nan", "sensor.bat_soc"),
            "sensor.bat_charge_today": _state("inf", "sensor.bat_charge_today"),
            "sensor.bat_discharge_today": _state("-5.0", "sensor.bat_discharge_today"),
        }
        conv, rte, weekly, hass = _make_sensors(states, fallback_capacity=0.0, now_dt=now_dt)
        with patch("custom_components.ems.sensor.dt_util.now", return_value=now_dt):
            conv._calculate_losses()

        self.assertTrue(math.isfinite(conv._total_losses_kwh))
        self.assertFalse(conv._stored_delta_valid)
        self.assertEqual(conv._charge_today_kwh, 0.0)
        self.assertEqual(conv._discharge_today_kwh, 0.0)
        self.assertTrue(math.isfinite(rte.native_value))

        # _safe_weekly_rte must reject NaN and clamp >99% efficiency to 0.99
        states["sensor.ems_battery_weekly_loss_rate"] = _state("nan", "sensor.ems_battery_weekly_loss_rate")
        self.assertAlmostEqual(_safe_weekly_rte(hass), 0.865, places=3)
        states["sensor.ems_battery_weekly_loss_rate"] = _state("0.0", "sensor.ems_battery_weekly_loss_rate")
        self.assertAlmostEqual(_safe_weekly_rte(hass), 0.99, places=3)
        states["sensor.ems_battery_weekly_loss_rate"] = _state("-10.0", "sensor.ems_battery_weekly_loss_rate")
        self.assertAlmostEqual(_safe_weekly_rte(hass), 0.865, places=3)
        states["sensor.ems_battery_weekly_loss_rate"] = _state("14.0", "sensor.ems_battery_weekly_loss_rate")
        self.assertAlmostEqual(_safe_weekly_rte(hass), 0.86, places=3)

        # Zero throughput weekly recalculation keeps finite default
        weekly._history_7d = []
        weekly._recalculate_weekly()
        self.assertAlmostEqual(weekly.native_value, 13.5, places=1)
        self.assertAlmostEqual(weekly.extra_state_attributes["weekly_efficiency_pct"], 86.5, places=1)

    def test_late_daytime_restart_does_not_arm_stale_baseline_or_record_stale_date(self) -> None:
        """Restart at 09:00 after downtime must not subtract morning 20.3 kWh charge or write stale dates."""
        now_dt = datetime(2026, 12, 20, 9, 0, tzinfo=timezone.utc)
        states = {
            "sensor.bat_soc": _state(76.0, "sensor.bat_soc"),
            "sensor.bat_charge_today": _state(20.3, "sensor.bat_charge_today"),
            "sensor.bat_discharge_today": _state(0.4, "sensor.bat_discharge_today"),
        }
        conv, _, weekly, _ = _make_sensors(states, now_dt=now_dt)
        conv._last_reset_day = "2026-12-17"  # 3-day gap
        conv._charge_today_kwh = 5.0  # Simulate pre-existing stale value

        with patch("custom_components.ems.sensor.dt_util.now", return_value=now_dt):
            conv._handle_midnight(now_dt)

        self.assertEqual(weekly._history_7d, [])
        self.assertIsNone(conv._stale_charge_baseline)
        self.assertIsNone(conv._stale_discharge_baseline)
        self.assertAlmostEqual(conv._charge_today_kwh, 20.3, places=3)

    def test_domain_fallback_used_when_weekly_sensor_rte_invalid_and_none_domain_safe(self) -> None:
        """Domain RTE (fraction) is used if weekly sensor is invalid; hass.data[DOMAIN]=None is safe."""
        now_dt = datetime(2026, 12, 20, 8, 36, tzinfo=timezone.utc)
        states = {
            "sensor.bat_soc": _state(76.0, "sensor.bat_soc"),
            "sensor.bat_charge_today": _state(20.3, "sensor.bat_charge_today"),
            "sensor.bat_discharge_today": _state(0.4, "sensor.bat_discharge_today"),
        }
        conv, rte, weekly, hass = _make_sensors(states, now_dt=now_dt)
        weekly._weekly_rte_pct = float("nan")
        hass.data[DOMAIN]["weekly_round_trip_efficiency"] = 0.881

        with patch("custom_components.ems.sensor.dt_util.now", return_value=now_dt):
            conv._calculate_losses()
        self.assertAlmostEqual(rte.native_value, 88.1, places=1)

        hass.data[DOMAIN] = None
        self.assertAlmostEqual(_safe_weekly_rte(hass), 0.865, places=3)

    def test_stale_counter_ignores_small_dip_and_clears_on_real_reset(self) -> None:
        """Small glitch 20.7 -> 20.5 must not clear baseline; real reset to 0.0 must clear it."""
        now_dt = datetime(2026, 12, 17, 0, 1, tzinfo=timezone.utc)
        states = {
            "sensor.bat_soc": _state(33.0, "sensor.bat_soc"),
            "sensor.bat_charge_today": _state(20.5, "sensor.bat_charge_today"),
            "sensor.bat_discharge_today": _state(0.0, "sensor.bat_discharge_today"),
        }
        conv, _, _, _ = _make_sensors(states, now_dt=now_dt)
        conv._stale_charge_baseline = 20.7

        with patch("custom_components.ems.sensor.dt_util.now", return_value=now_dt):
            conv._calculate_losses()
        self.assertAlmostEqual(conv._stale_charge_baseline, 20.7, places=3)
        self.assertAlmostEqual(conv._charge_today_kwh, 0.0, places=3)

        states["sensor.bat_charge_today"] = _state(0.0, "sensor.bat_charge_today")
        with patch("custom_components.ems.sensor.dt_util.now", return_value=now_dt):
            conv._calculate_losses()
        self.assertIsNone(conv._stale_charge_baseline)

    def test_weekly_restore_deduplicates_and_survives_corrupt_entries(self) -> None:
        """Restore must deduplicate dates (keep-last), drop invalid entries, and handle bad payloads."""
        _, _, weekly, _ = _make_sensors({})

        async def _fake_last_state():
            return SimpleNamespace(
                state="14.0",
                attributes={
                    "daily_history": [
                        {"date": "2026-12-14", "input_kwh": 20.0, "losses_kwh": 4.0, "loss_pct": 20.0},
                        {"date": "2026-12-14", "input_kwh": 20.0, "losses_kwh": 2.6, "loss_pct": 13.0},
                        {"date": "2026-12-15", "schema_version": 99, "input_kwh": "bad", "losses_kwh": "bad"},
                        "not_a_dict",
                    ]
                },
                last_updated=None,
            )

        weekly.async_get_last_state = _fake_last_state
        asyncio.run(weekly.async_added_to_hass())

        self.assertEqual(len(weekly._history_7d), 2)
        dec14 = [d for d in weekly._history_7d if d["date"] == "2026-12-14"][0]
        self.assertAlmostEqual(dec14["losses_kwh"], 2.6, places=3)
        self.assertAlmostEqual(weekly.native_value, 13.0, places=1)
        self.assertEqual(weekly.extra_state_attributes["valid_days_count"], 1)

        # Non-numeric inputs to record_day must not raise
        weekly.record_day("2026-12-16", "bad", "bad")  # type: ignore[arg-type]
        weekly.record_day(
            "2026-12-16",
            10.0,
            1.3,
            charge_kwh="bad",  # type: ignore[arg-type]
            discharge_kwh=10.0,
            raw_battery_losses_kwh=0.5,
            inverter_losses_kwh=0.8,
        )
        self.assertEqual(len(weekly._history_7d), 2)

    def test_boundaries_and_rte_attribute_contract(self) -> None:
        """Lock down bool rejection, range clamps, 00:15/00:16 window, 8-day trim, and RTE attrs."""
        states = {"sensor.ems_battery_weekly_loss_rate": SimpleNamespace(state=True, attributes={})}
        hass = _make_hass(states)
        self.assertAlmostEqual(_safe_weekly_rte(hass), 0.865, places=3)
        states["sensor.ems_battery_weekly_loss_rate"] = _state(50.0)
        self.assertAlmostEqual(_safe_weekly_rte(hass), 0.50, places=3)
        states["sensor.ems_battery_weekly_loss_rate"] = _state(50.1)
        self.assertAlmostEqual(_safe_weekly_rte(hass), 0.865, places=3)
        states["sensor.ems_battery_weekly_loss_rate"] = _state(-0.1)
        self.assertAlmostEqual(_safe_weekly_rte(hass), 0.865, places=3)
        hass.data[DOMAIN]["weekly_round_trip_efficiency"] = True
        self.assertAlmostEqual(_safe_weekly_rte(hass), 0.865, places=3)

        # 00:15 arms stale baseline, 00:16 does not
        s_map = {
            "sensor.bat_soc": _state(50.0),
            "sensor.bat_charge_today": _state(10.0),
            "sensor.bat_discharge_today": _state(0.0),
        }
        conv15, rte15, weekly15, _ = _make_sensors(s_map, now_dt=datetime(2026, 12, 16, 23, 59, tzinfo=timezone.utc))
        with patch("custom_components.ems.sensor.dt_util.now", return_value=datetime(2026, 12, 17, 0, 15, tzinfo=timezone.utc)):
            conv15._handle_midnight(None)
        self.assertAlmostEqual(conv15._stale_charge_baseline, 10.0, places=3)

        # Exact half (5.0 == 10.0 * 0.5) does NOT clear baseline; 4.99 clears it
        s_map["sensor.bat_charge_today"] = _state(5.0)
        with patch("custom_components.ems.sensor.dt_util.now", return_value=datetime(2026, 12, 17, 0, 15, tzinfo=timezone.utc)):
            conv15._calculate_losses()
        self.assertAlmostEqual(conv15._stale_charge_baseline, 10.0, places=3)
        s_map["sensor.bat_charge_today"] = _state(4.99)
        with patch("custom_components.ems.sensor.dt_util.now", return_value=datetime(2026, 12, 17, 0, 15, tzinfo=timezone.utc)):
            conv15._calculate_losses()
        self.assertIsNone(conv15._stale_charge_baseline)

        conv16, _, _, _ = _make_sensors(s_map, now_dt=datetime(2026, 12, 16, 23, 59, tzinfo=timezone.utc))
        with patch("custom_components.ems.sensor.dt_util.now", return_value=datetime(2026, 12, 17, 0, 16, tzinfo=timezone.utc)):
            conv16._handle_midnight(None)
        self.assertIsNone(conv16._stale_charge_baseline)

        # 8+ days inserted out of order keep newest 7 sorted
        for day in (9, 1, 8, 3, 7, 2, 6, 4, 5):
            weekly15.record_day(
                f"2026-12-{day:02d}",
                10.0,
                1.3,
                charge_kwh=10.0,
                discharge_kwh=10.0,
                raw_battery_losses_kwh=0.5,
                inverter_losses_kwh=0.8,
            )
        self.assertEqual([d["date"] for d in weekly15._history_7d], [f"2026-12-{d:02d}" for d in range(3, 10)])

        # RTE attribute contract
        required = {
            "source",
            "measurement_boundary",
            "partial_cycle",
            "daily_loss_estimate_pct",
            "battery_losses_pct",
            "inverter_ac_losses_pct",
            "charge_today_kwh",
            "discharge_today_kwh",
            "awaiting_counter_reset",
        }
        attrs = rte15.extra_state_attributes
        self.assertTrue(required.issubset(set(attrs)))
        self.assertEqual(attrs["measurement_boundary"], "ac_to_ac_modeled")


if __name__ == "__main__":
    unittest.main()
