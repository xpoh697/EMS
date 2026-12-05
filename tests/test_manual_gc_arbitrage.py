"""Regression tests: manual/planned GRID_CHARGE must block unprofitable DISCHARGE & SELF_CONSUME."""
import os
import sys
import unittest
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
    ha_util = _mkmod("homeassistant.util")
    dt_mod = ModuleType("homeassistant.util.dt")
    sys.modules["homeassistant.util.dt"] = dt_mod
    ha_util.dt = dt_mod

from custom_components.ems.dp_engine import DPConfig, run_unified_dp


class TestManualGridChargeArbitrage(unittest.TestCase):
    """Ensure manual/planned GRID_CHARGE blocks low-spread DISCHARGE and unprofitable SELF_CONSUME."""

    def test_manual_grid_charge_blocks_low_spread_discharge_and_cheap_self_consume(self):
        cfg = DPConfig(
            min_sell_price=0.05,
            min_discharge_price=1.50,
            battery_max_discharge_power=10000.0,
            battery_max_charge_power=10000.0,
            battery_min_soc=11,
            battery_capacity=30.0,
            battery_min_soc_evening=11.0,
            battery_min_soc_morning=11.0,
            min_arbitrage_profit=1.50,
            eta_charge=0.93,
            eta_discharge=0.93,
        )
        # 00..01: manual grid_charge at 1.15 (stored_cost ~ 1.38)
        # 06: 1.29, 07: 1.19 (both <= 1.38 -> must stay IDLE)
        # 17..18: sell 1.82 (spread < 1.50 -> no DISCHARGE)
        slots = []
        for h in range(24):
            if h < 6:
                buy, sell = 1.15, 0.95
            elif h == 6:
                buy, sell = 1.29, 1.09
            elif h == 7:
                buy, sell = 1.19, 0.99
            elif h in (17, 18):
                buy, sell = 2.02, 1.82
            else:
                buy, sell = 1.60, 1.40
            ov = "grid_charge:100.0" if h in (0, 1) else None
            slots.append({
                "date": "2026-12-06",
                "hour": h,
                "buy_price": buy,
                "sell_price": sell,
                "pv_kwh": 0.0,
                "consumption_kwh": 0.8,
                "ev_kwh": 0.0,
                "planned_boiler_kwh": 0.0,
                "override": ov,
            })

        _chg, dis_h, _pvc, sc_h, _pim, _stats = run_unified_dp(
            slots=slots,
            current_usable=10.0,
            usable_capacity=26.7,
            cycle_cost=0.05,
            terminal_value_per_kwh=1.20,
            min_end_usable=0.0,
            config=cfg,
            remaining_hour_fraction=1.0,
        )
        self.assertEqual(len(dis_h), 0, f"Expected no low-spread discharge, got {dis_h}")
        sc_hours = {s["hour"] for s in sc_h}
        self.assertNotIn(6, sc_hours, "Hour 06 (1.29 <= stored_cost) must stay IDLE")
        self.assertNotIn(7, sc_hours, "Hour 07 (1.19 <= stored_cost) must stay IDLE")
        self.assertIn(17, sc_hours, "Hour 17 (2.02 > stored_cost) should self-consume")

    def test_negative_price_ahead_unlocks_self_consume_after_planned_gc(self):
        cfg = DPConfig(
            min_sell_price=0.05,
            min_discharge_price=1.50,
            battery_max_discharge_power=10000.0,
            battery_max_charge_power=10000.0,
            battery_min_soc=11,
            battery_capacity=30.0,
            battery_min_soc_evening=11.0,
            battery_min_soc_morning=11.0,
            min_arbitrage_profit=1.50,
            eta_charge=0.93,
            eta_discharge=0.93,
        )
        slots = []
        for h in range(24):
            if h < 6:
                buy, sell = 1.15, 0.95
            elif h == 13:
                buy, sell = -0.20, -0.20
            else:
                buy, sell = 1.25, 1.05
            ov = "grid_charge:100.0" if h in (0, 1) else None
            slots.append({
                "date": "2026-12-06",
                "hour": h,
                "buy_price": buy,
                "sell_price": sell,
                "pv_kwh": 0.0,
                "consumption_kwh": 0.8,
                "ev_kwh": 0.0,
                "planned_boiler_kwh": 0.0,
                "override": ov,
            })

        _chg, _dis, _pvc, sc_h, _pim, _stats = run_unified_dp(
            slots=slots,
            current_usable=10.0,
            usable_capacity=26.7,
            cycle_cost=0.05,
            terminal_value_per_kwh=1.20,
            min_end_usable=0.0,
            config=cfg,
            remaining_hour_fraction=1.0,
        )
        sc_hours = {s["hour"] for s in sc_h}
        self.assertIn(7, sc_hours, "Hour 07 should unlock SELF_CONSUME when negative price (-0.20) is ahead")


if __name__ == "__main__":
    unittest.main()
