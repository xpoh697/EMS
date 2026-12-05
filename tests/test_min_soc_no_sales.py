"""Regression tests for DPConfig.get_min_soc when no sales are planned."""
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

from custom_components.ems.dp_engine import DPConfig


class TestMinSocNoSales(unittest.TestCase):
    """Verify evening min_soc drops to morning min_soc when Pass 1 resolves zero sales."""

    def test_get_min_soc_with_sales_resolved_empty(self):
        cfg = DPConfig(
            min_sell_price=0.5,
            min_discharge_price=2.0,
            battery_max_discharge_power=10000.0,
            battery_max_charge_power=10000.0,
            battery_min_soc=11,
            battery_capacity=30.0,
            battery_min_soc_evening=17.0,
            battery_min_soc_morning=11.0,
            last_sell_hour_by_date={},
            sales_resolved=False,
        )
        # Before Pass 1 (sales_resolved=False), afternoon/evening uses min_ev
        self.assertEqual(cfg.get_min_soc(21, "2026-12-04"), 17.0)
        self.assertEqual(cfg.get_min_soc(21), 17.0)

        # After Pass 1 with no sales (sales_resolved=True, last_sell_hour_by_date={}),
        # known date falls back to morning min_soc (11.0%)
        cfg.sales_resolved = True
        self.assertEqual(cfg.get_min_soc(21, "2026-12-04"), 11.0)
        self.assertEqual(cfg.get_min_soc(14, "2026-12-04"), 11.0)


if __name__ == "__main__":
    unittest.main()
