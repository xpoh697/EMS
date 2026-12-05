"""Regression test: manual GRID_CHARGE override must be accounted for in min_arbitrage_profit."""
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
    """Ensure manual GRID_CHARGE overrides block low-spread DISCHARGE below min_arbitrage_profit."""

    def test_manual_grid_charge_blocks_low_spread_discharge(self):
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
        # Hour 0..1: manual grid_charge at 1.15; Hour 17..18: sell at 1.82 (spread < 1.50)
        slots = []
        for h in range(24):
            buy = 1.15 if h < 6 else (2.02 if h in (17, 18) else 1.50)
            sell = 0.95 if h < 6 else (1.82 if h in (17, 18) else 1.30)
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

        _chg, dis_h, _pvc, _sc, _pim, _stats = run_unified_dp(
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


if __name__ == "__main__":
    unittest.main()
