"""Unit tests for EMS Dynamic Programming (DP) engine scenario testing."""
import os
import sys
import unittest
from datetime import datetime, timezone
from types import ModuleType

# Add project root to sys.path
project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

# 1. Idempotent bootstrap of mock Home Assistant modules if not present
if "homeassistant" not in sys.modules:
    def _mkmod(name: str) -> ModuleType:
        m = ModuleType(name)
        m.__path__ = []
        sys.modules[name] = m
        return m

    ha = _mkmod("homeassistant")
    ha_core = _mkmod("homeassistant.core")
    ha_core.HomeAssistant = type("HomeAssistant", (), {})
    ha_core.callback = lambda f: f
    
    ha_ce = _mkmod("homeassistant.config_entries")
    ha_ce.ConfigEntry = type("ConfigEntry", (), {})
    
    ha_comp = _mkmod("homeassistant.components")
    ha_comp.frontend = type("frontend", (), {})
    ha_comp.websocket_api = ModuleType("websocket_api")
    ha_comp.websocket_api.websocket_command = lambda *args, **kwargs: (lambda f: f)
    ha_comp.websocket_api.async_response = lambda f: f
    sys.modules["homeassistant.components.websocket_api"] = ha_comp.websocket_api
    
    ha_http = _mkmod("homeassistant.components.http")
    ha_http.HomeAssistantView = type("HomeAssistantView", (), {})
    
    ha_util = _mkmod("homeassistant.util")
    dt = ModuleType("homeassistant.util.dt")
    dt.now = lambda: datetime.now(timezone.utc)
    ha_util.dt = dt
    sys.modules["homeassistant.util.dt"] = dt

from custom_components.ems.dp_engine import (
    run_unified_dp,
    DPConfig,
    ACT_SOL,
    ACT_DIS,
    ACT_PV_CHARGE,
    ACT_GRID_CHARGE,
    ACT_SELF_CONSUME,
    ACT_PAID_IMPORT,
)
from custom_components.ems.const import PRICE_MODE_FIXED, PRICE_MODE_SENSOR
from custom_components.ems.utils import resolve_hourly_tariffs


class TestDPScenarios(unittest.TestCase):
    """Test suite covering DP engine operational and tariff scenarios."""

    def setUp(self):
        """Default battery configuration for tests."""
        self.capacity = 16.3  # kWh
        self.min_soc = 12     # %
        self.usable_capacity = self.capacity * ((100.0 - self.min_soc) / 100.0)  # 14.344 kWh
        self.config = DPConfig(
            min_sell_price=0.04,
            min_discharge_price=0.60,
            battery_max_discharge_power=6.6,
            battery_max_charge_power=6.6,
            battery_min_soc=self.min_soc,
            battery_capacity=self.capacity,
            min_energy_to_discharge=0.5,
            disable_discharge=False,
            battery_min_soc_evening=17.0,
            battery_min_soc_morning=12.0,
            min_arbitrage_profit=0.70,
            eta_charge=0.94,
            eta_discharge=0.94,
        )

    def _soc_to_usable(self, soc: float) -> float:
        return self.capacity * max(0.0, (soc - self.min_soc) / 100.0)

    def test_night_to_solar(self):
        """1. Ночь -> Солнце: ночью нет ложного слива, днем PV заряжает АКБ, излишки продаются."""
        # Full 24h horizon: night 00..05 (PV=0), midday 06..16 (strong PV up to 4.0), evening 17..22 (peak buy 1.50)
        slots = []
        for h in range(0, 6):
            slots.append({
                "date": "2026-09-07",
                "hour": h,
                "buy_price": 1.05,
                "sell_price": 0.85,
                "pv_kwh": 0.0,
                "consumption_kwh": 0.4,
                "ev_kwh": 0.0,
                "planned_boiler_kwh": 0.0,
            })
        for h in range(6, 17):
            pvs = [0.2, 1.0, 2.5, 3.5, 4.0, 4.0, 3.5, 2.5, 1.5, 0.8, 0.2]
            slots.append({
                "date": "2026-09-07",
                "hour": h,
                "buy_price": 1.20,
                "sell_price": 0.70,
                "pv_kwh": pvs[h - 6],
                "consumption_kwh": 0.5,
                "ev_kwh": 0.0,
                "planned_boiler_kwh": 0.0,
            })
        for h in range(17, 23):
            slots.append({
                "date": "2026-09-07",
                "hour": h,
                "buy_price": 1.50,
                "sell_price": 1.00,
                "pv_kwh": 0.0,
                "consumption_kwh": 0.6,
                "ev_kwh": 0.0,
                "planned_boiler_kwh": 0.0,
            })

        # Start with empty usable (12% SOC)
        chg, dis, pvc, sc, pim, summary = run_unified_dp(
            slots=slots,
            current_usable=0.0,
            usable_capacity=self.usable_capacity,
            cycle_cost=0.076,
            terminal_value_per_kwh=0.85,
            min_end_usable=0.0,
            config=self.config,
            remaining_hour_fraction=1.0,
        )

        # Invariant 1: In night hours (0..5), no false discharge to grid
        night_dis = [d for d in dis if d["hour"] < 6]
        self.assertEqual(len(night_dis), 0, "Battery should not discharge to grid at night with 0 usable")

        # Invariant 2: Midday hours must charge battery from solar
        pvc_hours = [p["hour"] for p in pvc]
        self.assertTrue(any(h in pvc_hours for h in (8, 9, 10, 11, 12, 13)), "PV charging must occur during solar surplus")

        # Invariant 3: Total solar charged must be significant
        total_pvc = sum(p["charge_kwh"] for p in pvc)
        self.assertGreater(total_pvc, 5.0, "Total PV charged energy should exceed 5 kWh across midday")

    def test_cloudy_morning_no_false_export(self):
        """2. Пасмурное утро: при low PV и отсутствии маржи экспорт в сеть строго 0, разрешен только SC."""
        slots = [
            {"date": "2026-09-06", "hour": 22, "buy_price": 1.21, "sell_price": 1.01, "pv_kwh": 0.0, "consumption_kwh": 0.5, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-06", "hour": 23, "buy_price": 1.15, "sell_price": 0.95, "pv_kwh": 0.0, "consumption_kwh": 0.5, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-07", "hour": 0,  "buy_price": 1.07, "sell_price": 0.87, "pv_kwh": 0.0, "consumption_kwh": 0.44, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-07", "hour": 1,  "buy_price": 1.02, "sell_price": 0.82, "pv_kwh": 0.0, "consumption_kwh": 0.44, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-07", "hour": 6,  "buy_price": 1.77, "sell_price": 1.14, "pv_kwh": 0.18, "consumption_kwh": 0.44, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-07", "hour": 7,  "buy_price": 1.80, "sell_price": 1.17, "pv_kwh": 0.30, "consumption_kwh": 0.44, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
        ]

        # Battery has 22% SOC at 22:00
        chg, dis, pvc, sc, pim, summary = run_unified_dp(
            slots=slots,
            current_usable=self._soc_to_usable(22.0),
            usable_capacity=self.usable_capacity,
            cycle_cost=0.076,
            terminal_value_per_kwh=0.85,
            min_end_usable=0.0,
            config=self.config,
            remaining_hour_fraction=1.0,
        )

        # Invariant 1: In morning pre-solar slot 06:00, NO export to grid
        dis_h6 = next((d for d in dis if d["hour"] == 6), None)
        if dis_h6:
            self.assertEqual(dis_h6.get("planned_export_kwh", 0.0), 0.0, "Morning pre-solar export must be 0")

        # Invariant 2: Home deficit in 06:00 is covered by SC
        sc_h6 = next((s for s in sc if s["hour"] == 6), None)
        self.assertIsNotNone(sc_h6, "06:00 should use self-consumption to save 1.77 PLN buy price")
        self.assertGreater(sc_h6["planned_energy_kwh"], 0.0)

        # Invariant 3: 23:00 must self-consume and not sit in IDLE
        sc_h23 = next((s for s in sc if s["hour"] == 23), None)
        self.assertIsNotNone(sc_h23, "23:00 should self-consume available energy instead of idling")

    def test_negative_prices(self):
        """3. Отрицательные цены: buy_price < 0 при PV > 0 вызывает PAID_IMPORT, низкий sell_price подавляет экспорт."""
        slots = [
            # Hour 0: normal
            {"date": "2026-09-07", "hour": 0, "buy_price": 0.80, "sell_price": 0.60, "pv_kwh": 0.0, "consumption_kwh": 0.5, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            # Hour 1: negative buy price (-0.15 PLN) with daytime PV generation
            {"date": "2026-09-07", "hour": 1, "buy_price": -0.15, "sell_price": -0.25, "pv_kwh": 1.0, "consumption_kwh": 0.6, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            # Hour 2: normal
            {"date": "2026-09-07", "hour": 2, "buy_price": 0.90, "sell_price": 0.70, "pv_kwh": 0.0, "consumption_kwh": 0.5, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
        ]

        from dataclasses import replace
        test_config = replace(self.config, min_arbitrage_profit=0.80)

        chg, dis, pvc, sc, pim, summary = run_unified_dp(
            slots=slots,
            current_usable=self._soc_to_usable(30.0),
            usable_capacity=self.usable_capacity,
            cycle_cost=0.076,
            terminal_value_per_kwh=0.85,
            min_end_usable=0.0,
            config=test_config,
            remaining_hour_fraction=1.0,
        )

        # Invariant 1: At 30% SOC with negative buy price, DP maximizes earnings via full GRID_CHARGE (getting paid per kWh)
        h1_chg = next((c for c in chg if c["hour"] == 1), None)
        self.assertIsNotNone(h1_chg, "Negative buy price with battery headroom must trigger GRID_CHARGE")
        self.assertAlmostEqual(h1_chg["planned_energy_kwh"], 6.6, delta=0.1)

        # Invariant 2: Sell price < min_sell_price (-0.25 < 0.04) must have 0 export
        h1_dis = next((d for d in dis if d["hour"] == 1), None)
        self.assertIsNone(h1_dis, "Negative sell price must never allow battery discharge export")

        # Invariant 3: When battery is already full (100% SOC), negative buy price + PV must trigger PAID_IMPORT
        _, dis_full, _, _, pim_full, _ = run_unified_dp(
            slots=slots,
            current_usable=self.usable_capacity,
            usable_capacity=self.usable_capacity,
            cycle_cost=0.076,
            terminal_value_per_kwh=0.85,
            min_end_usable=0.0,
            config=test_config,
            remaining_hour_fraction=1.0,
        )
        h1_pim = next((p for p in pim_full if p["hour"] == 1), None)
        self.assertIsNotNone(h1_pim, "Negative buy price with PV and full battery must trigger PAID_IMPORT")
        self.assertEqual(h1_pim["planned_grid_import_kwh"], 0.6)
        self.assertGreater(h1_pim["expected_revenue"], 0.0, "Paid import must yield positive revenue")

    def test_manual_overrides(self):
        """4. Ручной override: Two-pass DP строго уважает оверрайды grid_charge:100 и discharge:15."""
        slots = [
            {"date": "2026-09-07", "hour": 0, "buy_price": 1.0, "sell_price": 0.8, "pv_kwh": 0.0, "consumption_kwh": 0.5, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            # Override at hour 1: charge to 100%
            {"date": "2026-09-07", "hour": 1, "buy_price": 0.9, "sell_price": 0.7, "pv_kwh": 0.0, "consumption_kwh": 0.5, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0, "override": "grid_charge:100"},
            {"date": "2026-09-07", "hour": 2, "buy_price": 1.1, "sell_price": 0.9, "pv_kwh": 0.0, "consumption_kwh": 0.5, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            # Override at hour 3: discharge to 15%
            {"date": "2026-09-07", "hour": 3, "buy_price": 1.2, "sell_price": 1.0, "pv_kwh": 0.0, "consumption_kwh": 0.5, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0, "override": "discharge:15"},
        ]

        chg, dis, pvc, sc, pim, summary = run_unified_dp(
            slots=slots,
            current_usable=self._soc_to_usable(50.0),
            usable_capacity=self.usable_capacity,
            cycle_cost=0.076,
            terminal_value_per_kwh=0.85,
            min_end_usable=0.0,
            config=self.config,
            remaining_hour_fraction=1.0,
        )

        # Invariant 1: Hour 1 grid_charge:100 override must be scheduled with override=True
        chg_h1 = next((c for c in chg if c["hour"] == 1), None)
        self.assertIsNotNone(chg_h1, "Hour 1 grid_charge override must be present in charge_hours")
        self.assertTrue(chg_h1["override"], "Hour 1 charge entry must have override=True flag")
        self.assertGreater(chg_h1["planned_energy_kwh"], 5.0, "Hour 1 charge must draw substantial energy towards 100%")

        # Invariant 2: Hour 3 discharge:15 override must be scheduled with override=True
        dis_h3 = next((d for d in dis if d["hour"] == 3), None)
        self.assertIsNotNone(dis_h3, "Hour 3 discharge override must be present in discharge_hours")
        self.assertTrue(dis_h3["override"], "Hour 3 discharge entry must have override=True flag")
        self.assertGreater(dis_h3["planned_energy_kwh"], 5.0, "Hour 3 discharge must discharge substantial energy towards 15%")

    def test_manual_override_sale_pv_charges_battery_fully(self):
        """4b. Ручной override Normal (sale_pv): принудительный физический заряд от излишков PV без арбитражного удержания."""
        slots = [
            # Hour 9: override Normal, PV surplus 1.0 kWh
            {"date": "2026-09-10", "hour": 9, "buy_price": 1.25, "sell_price": 0.61, "pv_kwh": 1.5, "consumption_kwh": 0.5, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0, "override": "sale_pv"},
            # Hour 10: override Normal, PV surplus 2.12 kWh, sell_price is high (0.5219)
            {"date": "2026-09-10", "hour": 10, "buy_price": 0.7217, "sell_price": 0.5219, "pv_kwh": 2.68, "consumption_kwh": 0.56, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0, "override": "sale_pv"},
            # Hour 11: normal AI slot, cheaper sell price
            {"date": "2026-09-10", "hour": 11, "buy_price": 0.59, "sell_price": 0.39, "pv_kwh": 3.5, "consumption_kwh": 0.5, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
        ]

        chg, dis, pvc, sc, pim, summary = run_unified_dp(
            slots=slots,
            current_usable=self._soc_to_usable(30.0),
            usable_capacity=self.usable_capacity,
            cycle_cost=0.076,
            terminal_value_per_kwh=0.85,
            min_end_usable=0.0,
            config=self.config,
            remaining_hour_fraction=1.0,
        )

        pvc_h9 = next((p for p in pvc if p["hour"] == 9), None)
        self.assertIsNotNone(pvc_h9, "Hour 9 must have PV charge scheduled")
        self.assertTrue(pvc_h9.get("override"), "Hour 9 must be flagged as override")
        self.assertAlmostEqual(pvc_h9["charge_kwh"], 1.0, delta=0.15, msg="Hour 9 must absorb full 1.0 kWh surplus")

        pvc_h10 = next((p for p in pvc if p["hour"] == 10), None)
        self.assertIsNotNone(pvc_h10, "Hour 10 must have PV charge scheduled")
        self.assertTrue(pvc_h10.get("override"), "Hour 10 must be flagged as override")
        # Critical assertion: must NOT be reduced to 0.1 kWh due to high sell price!
        self.assertAlmostEqual(pvc_h10["charge_kwh"], 2.1, delta=0.15, msg="Hour 10 must absorb full ~2.1 kWh surplus despite high sell price")

        trajectory = summary.get("expected_trajectory", [])
        # Starting at 30.0%, after 1.0 kWh (+6.1% on 16.3kWh battery) -> ~36% (or ~41% usable)
        # after 2.1 kWh (+12.8%) -> ~49% (or ~54% usable)
        self.assertGreater(trajectory[2], 48.0, f"Expected SOC at 11:00 to exceed 48%, got {trajectory[2]}%")

    def test_soc_boundaries_and_transitions(self):
        """5. Границы SOC: вечерний минимум 17% в 22:00..05:00 и разблокировка утреннего 12% с 06:00."""
        slots = []
        # 21:00 to 07:00
        for h in range(21, 24):
            slots.append({"date": "2026-09-06", "hour": h, "buy_price": 1.2, "sell_price": 1.0, "pv_kwh": 0.0, "consumption_kwh": 0.5, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0})
        for h in range(0, 8):
            slots.append({"date": "2026-09-07", "hour": h, "buy_price": 1.1 if h < 6 else 1.8, "sell_price": 0.9 if h < 6 else 1.1, "pv_kwh": 0.0, "consumption_kwh": 0.5, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0})

        # Start with 25% SOC
        chg, dis, pvc, sc, pim, summary = run_unified_dp(
            slots=slots,
            current_usable=self._soc_to_usable(25.0),
            usable_capacity=self.usable_capacity,
            cycle_cost=0.076,
            terminal_value_per_kwh=0.85,
            min_end_usable=0.0,
            config=self.config,
            remaining_hour_fraction=1.0,
        )

        trajectory = summary["expected_trajectory"]

        # Invariant 1: In evening hours (slots 0..2, hours 21..23), SOC must NEVER breach evening min 17%
        for idx in range(3):
            soc_val = trajectory[idx]
            self.assertGreaterEqual(
                soc_val, 17.0 - 1e-3,
                f"Slot {idx} (hour {slots[idx]['hour']}) breached evening min SOC 17%: got {soc_val}%"
            )

        # Invariant 2: In morning hours (slots 3..10, hours 00..07), morning min SOC 12% is active
        for idx in range(3, len(trajectory)):
            soc_val = trajectory[idx]
            self.assertGreaterEqual(
                soc_val, 12.0 - 1e-3,
                f"Slot {idx} breached morning min SOC 12%: got {soc_val}%"
            )

        # Invariant 3: SOC never exceeds 100%
        for idx, soc_val in enumerate(trajectory):
            self.assertLessEqual(soc_val, 100.0 + 1e-3, f"Slot {idx} exceeded 100% capacity: got {soc_val}%")


    def test_no_premature_grid_discharge_in_pre_peak_hour(self):
        """7. Удержание IDLE в предпиковый час (18:00=1.68, 19:00=2.59, 20:00=2.43)."""
        slots = [
            {"date": "2026-09-11", "hour": 18, "buy_price": 1.95, "sell_price": 1.68, "pv_kwh": 0.0, "consumption_kwh": 0.0, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-11", "hour": 19, "buy_price": 2.90, "sell_price": 2.59, "pv_kwh": 0.0, "consumption_kwh": 0.0, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-11", "hour": 20, "buy_price": 2.75, "sell_price": 2.43, "pv_kwh": 0.0, "consumption_kwh": 0.0, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-11", "hour": 21, "buy_price": 1.20, "sell_price": 0.90, "pv_kwh": 0.0, "consumption_kwh": 0.0, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
        ]
        chg, dis, pvc, sc, pim, summary = run_unified_dp(
            slots=slots,
            current_usable=self._soc_to_usable(93.0),
            usable_capacity=self.usable_capacity,
            cycle_cost=0.076,
            terminal_value_per_kwh=0.85,
            min_end_usable=0.0,
            config=self.config,
            remaining_hour_fraction=1.0,
        )
        # В 18:00 разряда быть не должно (IDLE)
        dis_18 = next((d for d in dis if d["hour"] == 18), None)
        self.assertIsNone(dis_18, "Slot 18:00 must NOT discharge to grid")

        # В 19:00 и 20:00 разряд на пиковых ценах
        dis_19 = next((d for d in dis if d["hour"] == 19), None)
        self.assertIsNotNone(dis_19, "Slot 19:00 must discharge at peak price")
        self.assertGreater(dis_19["planned_energy_kwh"], 6.0)

        dis_20 = next((d for d in dis if d["hour"] == 20), None)
        self.assertIsNotNone(dis_20, "Slot 20:00 must discharge remaining energy")
        self.assertGreater(dis_20["planned_energy_kwh"], 5.0)

    def test_fractional_hour_pv_charge_near_boundary(self):
        """8. Не сбрасывать PV_CHARGE в SOL на последних минутах часа при sub-step излишке солнца."""
        slots = [
            {"date": "2026-09-12", "hour": 10, "buy_price": 0.77, "sell_price": 0.57, "pv_kwh": 2.0, "consumption_kwh": 0.5, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-12", "hour": 11, "buy_price": 0.63, "sell_price": 0.43, "pv_kwh": 3.0, "consumption_kwh": 0.5, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-12", "hour": 18, "buy_price": 1.80, "sell_price": 1.20, "pv_kwh": 0.0, "consumption_kwh": 1.0, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-12", "hour": 19, "buy_price": 2.20, "sell_price": 1.80, "pv_kwh": 0.0, "consumption_kwh": 1.0, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
        ]
        # Запуск на 58-й минуте (remaining_hour_fraction = 95 / 3600 = 0.0264)
        # Scaled pv_kwh ≈ 0.052, consumption ≈ 0.013 -> pv_surplus ≈ 0.039 kWh (< 0.1 step)
        chg, dis, pvc, sc, pim, summary = run_unified_dp(
            slots=slots,
            current_usable=self._soc_to_usable(32.0),
            usable_capacity=self.usable_capacity,
            cycle_cost=0.076,
            terminal_value_per_kwh=0.85,
            min_end_usable=0.0,
            config=self.config,
            remaining_hour_fraction=0.0264,
        )
        # Должен сохраниться PV_CHARGE для 10h, а не сброситься в SOL/solar_export
        pvc_10 = next((p for p in pvc if p["hour"] == 10), None)
        self.assertIsNotNone(pvc_10, "Hour 10 must retain PV_CHARGE even at minute 58 (remaining_hour_fraction=0.0264)")

    def test_cheap_daytime_grid_charge_allows_night_discharge(self):
        """9. Дешевая дневная энергия (0.68 PLN) закупается для вечера, не блокируя ночной разряд."""
        slots = [
            # Tonight: moderate prices (1.20 - 1.05 PLN)
            {"date": "2026-09-12", "hour": 21, "buy_price": 1.30, "sell_price": 1.10, "pv_kwh": 0.0, "consumption_kwh": 0.6, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-12", "hour": 22, "buy_price": 1.20, "sell_price": 1.00, "pv_kwh": 0.0, "consumption_kwh": 0.6, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-12", "hour": 23, "buy_price": 1.14, "sell_price": 0.94, "pv_kwh": 0.0, "consumption_kwh": 0.5, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            # Tomorrow daytime: cheap grid buy price (0.68 PLN) with low solar (1.5 kWh)
            {"date": "2026-09-13", "hour": 11, "buy_price": 0.68, "sell_price": 0.48, "pv_kwh": 1.5, "consumption_kwh": 1.5, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-13", "hour": 12, "buy_price": 0.68, "sell_price": 0.48, "pv_kwh": 1.5, "consumption_kwh": 0.7, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            # Tomorrow evening: peak price (1.44 PLN) with high consumption
            {"date": "2026-09-13", "hour": 20, "buy_price": 1.44, "sell_price": 1.24, "pv_kwh": 0.0, "consumption_kwh": 2.5, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
        ]
        # Start at 21:00 with 30% SOC
        chg, dis, pvc, sc, pim, summary = run_unified_dp(
            slots=slots,
            current_usable=self._soc_to_usable(30.0),
            usable_capacity=self.usable_capacity,
            cycle_cost=0.076,
            terminal_value_per_kwh=0.85,
            min_end_usable=0.0,
            config=self.config,
            remaining_hour_fraction=1.0,
        )
        # Hour 21 discharges to supply home/export, hour 22 self-consumes, not idling on grid!
        dis_or_sc_21 = next((s for s in (dis + sc) if s["hour"] == 21 and s["date"] == "2026-09-12"), None)
        self.assertIsNotNone(dis_or_sc_21, "Hour 21 must discharge/self-consume instead of idling on grid")

        # Tomorrow at 11:00, cheap grid charging (0.68 PLN) is scheduled
        gc_11 = next((s for s in chg if s["hour"] == 11 and s["date"] == "2026-09-13"), None)
        self.assertIsNotNone(gc_11, "Hour 11 tomorrow must grid charge at cheap price (0.68 PLN)")

    def test_night_self_consumption_protected_against_evening_export(self):
        """11. Защита ночного самопотребления: экспорт в сеть не опустошает АКБ, если энергия нужна дому ночью."""
        slots = [
            # Evening peak hours: high export price (1.35), home consumption 1.0 kWh
            {"date": "2026-09-12", "hour": 19, "buy_price": 1.55, "sell_price": 1.35, "pv_kwh": 0.0, "consumption_kwh": 1.0, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-12", "hour": 20, "buy_price": 1.50, "sell_price": 1.30, "pv_kwh": 0.0, "consumption_kwh": 0.8, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            # Night hours: buy price 1.20 - 1.05 PLN, home consumption 0.6 kWh/h
            {"date": "2026-09-12", "hour": 21, "buy_price": 1.30, "sell_price": 1.00, "pv_kwh": 0.0, "consumption_kwh": 0.6, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-12", "hour": 22, "buy_price": 1.20, "sell_price": 0.90, "pv_kwh": 0.0, "consumption_kwh": 0.6, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-12", "hour": 23, "buy_price": 1.15, "sell_price": 0.85, "pv_kwh": 0.0, "consumption_kwh": 0.5, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-13", "hour": 0, "buy_price": 1.10, "sell_price": 0.80, "pv_kwh": 0.0, "consumption_kwh": 0.5, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-13", "hour": 1, "buy_price": 1.05, "sell_price": 0.75, "pv_kwh": 0.0, "consumption_kwh": 0.5, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            # Morning solar arrives at hour 8
            {"date": "2026-09-13", "hour": 8, "buy_price": 0.80, "sell_price": 0.60, "pv_kwh": 1.5, "consumption_kwh": 0.5, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
        ]
        # Start at 19:00 with 60% SOC (around 7.8 kWh usable)
        chg, dis, pvc, sc, pim, summary = run_unified_dp(
            slots=slots,
            current_usable=self._soc_to_usable(60.0),
            usable_capacity=self.usable_capacity,
            cycle_cost=0.076,
            terminal_value_per_kwh=0.85,
            min_end_usable=0.0,
            config=self.config,
            remaining_hour_fraction=1.0,
        )
        # Night hours 22:00, 23:00, 00:00 must self-consume or discharge to cover home, NOT sit in IDLE!
        h22_act = next((s for s in sc + dis if s["hour"] == 22 and s["date"] == "2026-09-12"), None)
        sc_23 = next((s for s in sc if s["hour"] == 23 and s["date"] == "2026-09-12"), None)
        sc_00 = next((s for s in sc if s["hour"] == 0 and s["date"] == "2026-09-13"), None)
        self.assertIsNotNone(h22_act, "Hour 22 must cover home load, not idle on grid")
        self.assertIsNotNone(sc_23, "Hour 23 must self-consume, not idle on grid")
        self.assertIsNotNone(sc_00, "Hour 00 must self-consume, not idle on grid")

    def test_min_end_usable_in_daytime_grid_charge_prevents_night_idle(self):
        """12. Учет min_end_usable в дневной зарядке: дешевая сеть днем по 0.68 PLN покрывает конечный резерв, исключая ночной IDLE."""
        slots = [
            # Tonight: moderate night prices
            {"date": "2026-09-12", "hour": 22, "buy_price": 1.20, "sell_price": 0.90, "pv_kwh": 0.0, "consumption_kwh": 0.6, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-12", "hour": 23, "buy_price": 1.15, "sell_price": 0.85, "pv_kwh": 0.0, "consumption_kwh": 0.5, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-13", "hour": 2, "buy_price": 1.03, "sell_price": 0.83, "pv_kwh": 0.0, "consumption_kwh": 0.4, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-13", "hour": 4, "buy_price": 1.01, "sell_price": 0.81, "pv_kwh": 0.0, "consumption_kwh": 0.4, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-13", "hour": 5, "buy_price": 1.03, "sell_price": 0.83, "pv_kwh": 0.0, "consumption_kwh": 0.4, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            # Tomorrow daytime: cheap grid buy price (0.68 PLN)
            {"date": "2026-09-13", "hour": 11, "buy_price": 0.68, "sell_price": 0.48, "pv_kwh": 1.5, "consumption_kwh": 1.5, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-13", "hour": 13, "buy_price": 0.72, "sell_price": 0.52, "pv_kwh": 2.5, "consumption_kwh": 1.0, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            # Tomorrow evening: peak home buy price (sell stays below night SC break-even so evening doesn't starve night SC)
            {"date": "2026-09-13", "hour": 20, "buy_price": 1.44, "sell_price": 0.85, "pv_kwh": 0.0, "consumption_kwh": 1.0, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
        ]
        # Start at 22:00 with 45% SOC, with a required reserve min_end_usable = 3.0 kWh
        chg, dis, pvc, sc, pim, summary = run_unified_dp(
            slots=slots,
            current_usable=self._soc_to_usable(45.0),
            usable_capacity=self.usable_capacity,
            cycle_cost=0.076,
            terminal_value_per_kwh=0.85,
            min_end_usable=3.0,
            config=self.config,
            remaining_hour_fraction=1.0,
        )
        # Hours 02:00, 04:00, 05:00 must NOT be in IDLE: they must self-consume!
        sc_h2 = next((s for s in sc if s["hour"] == 2 and s["date"] == "2026-09-13"), None)
        sc_h4 = next((s for s in sc if s["hour"] == 4 and s["date"] == "2026-09-13"), None)
        self.assertIsNotNone(sc_h2, "Hour 02:00 must self-consume, not idle")
        self.assertIsNotNone(sc_h4, "Hour 04:00 must self-consume, not idle")

    def test_dual_min_soc_evening_17_morning_12(self):
        """13. Двойной порог SOC: вечерний лимит 17% удерживается до 00:00, а с 00:00 доразряжается до утреннего минимума 12%."""
        slots = []
        # Evening slots 21..23
        for h in (21, 22, 23):
            slots.append({"date": "2026-09-12", "hour": h, "buy_price": 1.20, "sell_price": 1.00, "pv_kwh": 0.0, "consumption_kwh": 0.5, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0})
        # Night slots 00..05
        for h in range(0, 6):
            slots.append({"date": "2026-09-13", "hour": h, "buy_price": 1.05, "sell_price": 0.85, "pv_kwh": 0.0, "consumption_kwh": 0.4, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0})
        # Morning slots 06..08 (before solar)
        for h in (6, 7, 8):
            slots.append({"date": "2026-09-13", "hour": h, "buy_price": 1.05 if h < 8 else 0.80, "sell_price": 0.85 if h < 8 else 0.60, "pv_kwh": 0.0 if h < 8 else 0.5, "consumption_kwh": 0.5, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0})

        # Start at 21:00 with 30% SOC
        chg, dis, pvc, sc, pim, summary = run_unified_dp(
            slots=slots,
            current_usable=self._soc_to_usable(30.0),
            usable_capacity=self.usable_capacity,
            cycle_cost=0.076,
            terminal_value_per_kwh=0.85,
            min_end_usable=0.0,
            config=self.config,
            remaining_hour_fraction=1.0,
        )

        trajectory = summary["expected_trajectory"]

        # Invariant 1: In evening hours (21h up to 23h), SOC never breaches evening min 17%
        for idx in range(3):
            soc_val = trajectory[idx]
            self.assertGreaterEqual(
                soc_val, 17.0 - 1e-3,
                f"Slot {idx} (hour {slots[idx]['hour']}) breached evening min SOC 17%: got {soc_val}%"
            )

        # Invariant 2: Starting from 00:00 (slots 3+), battery discharges below 17% down towards morning min 12%
        min_night_soc = min(trajectory[3:])
        self.assertLess(min_night_soc, 16.0, f"Night slots starting at 00:00 must discharge below 17%, min reached was {min_night_soc}%")
        self.assertGreaterEqual(min_night_soc, 12.0 - 1e-3, f"Morning min SOC 12% must not be breached: got {min_night_soc}%")

    def test_solar_headroom_reservation_and_subsequent_sale(self):
        """14. Резервирование места под бесплатное солнце и учет последующей дорогой продажи."""
        # Case A: 14:00, SOC 89%, free capacity 2.08 kWh. Upcoming solar at 15:00 is 1.31 kWh with sell_price 0.60 < buy_price 0.74.
        # Cheap solar must NOT be displaced by grid charging.
        slots_cheap_pv = [
            {"date": "2026-09-12", "hour": 14, "buy_price": 0.736, "sell_price": 0.536, "pv_kwh": 2.25, "consumption_kwh": 2.28, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-12", "hour": 15, "buy_price": 0.803, "sell_price": 0.603, "pv_kwh": 1.31, "consumption_kwh": 0.36, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-12", "hour": 16, "buy_price": 0.903, "sell_price": 0.703, "pv_kwh": 0.62, "consumption_kwh": 1.10, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-12", "hour": 19, "buy_price": 1.553, "sell_price": 1.353, "pv_kwh": 0.00, "consumption_kwh": 0.76, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
        ]
        chg_a, _, _, _, _, _ = run_unified_dp(
            slots=slots_cheap_pv,
            current_usable=self._soc_to_usable(89.0),
            usable_capacity=self.usable_capacity,
            cycle_cost=0.04,
            terminal_value_per_kwh=0.85,
            min_end_usable=2.0,
            config=self.config,
            remaining_hour_fraction=0.73,
        )
        chg_14 = next((s for s in chg_a if s["hour"] == 14), None)
        self.assertIsNone(chg_14, "Hour 14 must NOT charge from grid when cheap solar is coming")

        # Case B: Cheap night grid buy (0.30 PLN) with expensive daytime solar sale (0.75+ PLN).
        # Grid charge is allowed up to the volume of subsequent profitable sale.
        slots_expensive_pv = [
            {"date": "2026-09-13", "hour": 3, "buy_price": 0.30, "sell_price": 0.10, "pv_kwh": 0.0, "consumption_kwh": 0.4, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-13", "hour": 4, "buy_price": 0.30, "sell_price": 0.10, "pv_kwh": 0.0, "consumption_kwh": 0.4, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-13", "hour": 12, "buy_price": 0.90, "sell_price": 0.75, "pv_kwh": 5.0, "consumption_kwh": 0.5, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-13", "hour": 13, "buy_price": 0.90, "sell_price": 0.80, "pv_kwh": 4.0, "consumption_kwh": 0.5, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-13", "hour": 19, "buy_price": 1.50, "sell_price": 1.30, "pv_kwh": 0.0, "consumption_kwh": 0.8, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
        ]
        chg_b, _, _, _, _, _ = run_unified_dp(
            slots=slots_expensive_pv,
            current_usable=self.usable_capacity * 0.20,
            usable_capacity=self.usable_capacity,
            cycle_cost=0.04,
            terminal_value_per_kwh=0.85,
            min_end_usable=2.0,
            config=self.config,
            remaining_hour_fraction=1.0,
        )
        chg_hours = [s["hour"] for s in chg_b]
        self.assertTrue(3 in chg_hours or 4 in chg_hours, "Cheap night charge must be allowed for subsequent profitable solar sale")

    def test_full_power_discharge_at_peak_hour(self):
        """15. Полная мощность разряда на пике цен: 19:00 разряжается на максимуме (6.6 кВт), а 20:00 забирает остаток (1.2 кВт)."""
        slots = [
            {"date": "2026-09-12", "hour": 18, "buy_price": 1.316, "sell_price": 1.117, "pv_kwh": 0.05, "consumption_kwh": 0.66, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-12", "hour": 19, "buy_price": 1.553, "sell_price": 1.353, "pv_kwh": 0.00, "consumption_kwh": 0.66, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-12", "hour": 20, "buy_price": 1.502, "sell_price": 1.302, "pv_kwh": 0.00, "consumption_kwh": 0.73, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-12", "hour": 21, "buy_price": 1.307, "sell_price": 1.107, "pv_kwh": 0.00, "consumption_kwh": 0.62, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-12", "hour": 22, "buy_price": 1.195, "sell_price": 0.995, "pv_kwh": 0.00, "consumption_kwh": 0.64, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
        ]
        # Start at 18:00 with near-full battery (99.6% SOC)
        chg, dis, pvc, sc, pim, stats = run_unified_dp(
            slots=slots,
            current_usable=self._soc_to_usable(99.6),
            usable_capacity=self.usable_capacity,
            cycle_cost=0.04,
            terminal_value_per_kwh=0.85,
            min_end_usable=2.0,
            config=self.config,
            remaining_hour_fraction=1.0,
        )
        dis_19 = next((s for s in dis if s["hour"] == 19), None)
        self.assertIsNotNone(dis_19, "Hour 19 must discharge")
        self.assertAlmostEqual(dis_19["planned_battery_out_kwh"], 6.6, delta=0.05,
                               msg="Hour 19 must discharge at full power 6.6 kW, not artificially capped at 6.4 kW")

    def test_two_high_peaks_morning_and_evening_arbitrage(self):
        """16. Два высоких пика за сутки: утренний (07:00) и вечерний (19:00).
        - В 03:00 зарядка от сети заблокирована (min_arbitrage_profit = 0.70).
        - В 07:00 разряд идет на максимуме инвертора (6.6 кВт).
        - В 14:00-16:00 АКБ заряжается от дешевой дневной сети под вечерний пик.
        - В 19:00 разряд идет на максимуме инвертора (6.6 кВт).
        """
        config = DPConfig(
            min_sell_price=0.04,
            min_discharge_price=0.60,
            min_energy_to_discharge=0.50,
            battery_max_discharge_power=6.6,
            battery_max_charge_power=6.6,
            battery_min_soc=12.0,
            battery_min_soc_evening=17.0,
            battery_min_soc_morning=12.0,
            battery_capacity=16.3,
            disable_discharge=False,
            min_arbitrage_profit=0.70,
            eta_charge=0.95,
            eta_discharge=0.95,
        )

        slots = [
            {"date": "2026-09-14", "hour": 0, "buy_price": 1.22, "sell_price": 1.02, "pv_kwh": 0.0, "consumption_kwh": 0.45, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 1, "buy_price": 1.18, "sell_price": 0.98, "pv_kwh": 0.0, "consumption_kwh": 0.44, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 2, "buy_price": 1.16, "sell_price": 0.96, "pv_kwh": 0.0, "consumption_kwh": 0.44, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 3, "buy_price": 1.14, "sell_price": 0.94, "pv_kwh": 0.0, "consumption_kwh": 0.44, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 4, "buy_price": 1.17, "sell_price": 0.97, "pv_kwh": 0.0, "consumption_kwh": 0.44, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 5, "buy_price": 1.24, "sell_price": 1.04, "pv_kwh": 0.0, "consumption_kwh": 0.44, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 6, "buy_price": 2.13, "sell_price": 1.50, "pv_kwh": 0.02, "consumption_kwh": 0.46, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 7, "buy_price": 2.47, "sell_price": 1.84, "pv_kwh": 0.12, "consumption_kwh": 0.46, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 8, "buy_price": 2.19, "sell_price": 1.56, "pv_kwh": 0.33, "consumption_kwh": 0.50, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 9, "buy_price": 1.89, "sell_price": 1.26, "pv_kwh": 0.80, "consumption_kwh": 0.56, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 10, "buy_price": 1.08, "sell_price": 0.91, "pv_kwh": 1.35, "consumption_kwh": 0.60, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 11, "buy_price": 1.01, "sell_price": 0.84, "pv_kwh": 1.70, "consumption_kwh": 0.68, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 12, "buy_price": 0.94, "sell_price": 0.77, "pv_kwh": 1.68, "consumption_kwh": 0.62, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 13, "buy_price": 0.89, "sell_price": 0.72, "pv_kwh": 1.56, "consumption_kwh": 0.34, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 14, "buy_price": 0.87, "sell_price": 0.70, "pv_kwh": 1.47, "consumption_kwh": 0.48, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 15, "buy_price": 0.91, "sell_price": 0.74, "pv_kwh": 1.19, "consumption_kwh": 0.44, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 16, "buy_price": 1.00, "sell_price": 0.83, "pv_kwh": 0.71, "consumption_kwh": 0.38, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 17, "buy_price": 1.59, "sell_price": 1.06, "pv_kwh": 0.21, "consumption_kwh": 0.56, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 18, "buy_price": 2.10, "sell_price": 1.57, "pv_kwh": 0.03, "consumption_kwh": 0.48, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 19, "buy_price": 3.15, "sell_price": 2.61, "pv_kwh": 0.00, "consumption_kwh": 0.50, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 20, "buy_price": 2.98, "sell_price": 2.44, "pv_kwh": 0.00, "consumption_kwh": 0.76, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 21, "buy_price": 2.02, "sell_price": 1.48, "pv_kwh": 0.00, "consumption_kwh": 0.64, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 22, "buy_price": 1.27, "sell_price": 1.10, "pv_kwh": 0.00, "consumption_kwh": 0.54, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 23, "buy_price": 1.14, "sell_price": 0.97, "pv_kwh": 0.00, "consumption_kwh": 0.48, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
        ]

        # Start at midnight with 74.0% SOC
        start_soc = 74.0
        usable_capacity = 16.3 * ((100.0 - 12.0) / 100.0)
        current_usable = 16.3 * ((start_soc - 12.0) / 100.0)

        chg, dis, pvc, sc, pim, stats = run_unified_dp(
            slots=slots,
            current_usable=current_usable,
            usable_capacity=usable_capacity,
            cycle_cost=0.04,
            terminal_value_per_kwh=0.85,
            min_end_usable=2.0,
            config=config,
            remaining_hour_fraction=1.0,
        )

        chg_hours = [s["hour"] for s in chg]

        # 1. No charging during night hours 00:00-05:00
        self.assertFalse(any(h in chg_hours for h in range(6)),
                         f"Night hours 00:00-05:00 must NOT charge from grid, got chg_hours: {chg_hours}")

        # 2. Morning peak discharge at 07:00 on full power
        dis_7 = next((s for s in dis if s["hour"] == 7), None)
        self.assertIsNotNone(dis_7, "Morning peak hour 07:00 must discharge")
        self.assertAlmostEqual(dis_7["planned_battery_out_kwh"], 6.6, delta=0.05,
                               msg="Morning peak 07:00 must discharge at full power 6.6 kW")

        # 3. Daytime cheap grid charge (14:00-16:00)
        self.assertTrue(14 in chg_hours or 15 in chg_hours,
                        "Daytime cheap hours (14:00/15:00) must charge from grid for evening peak")

        # 4. Evening peak discharge at 19:00 on full power
        dis_19 = next((s for s in dis if s["hour"] == 19), None)
        self.assertIsNotNone(dis_19, "Evening peak hour 19:00 must discharge")
        self.assertAlmostEqual(dis_19["planned_battery_out_kwh"], 6.6, delta=0.05,
                               msg="Evening peak 19:00 must discharge at full power 6.6 kW")

    def test_grid_charge_min_power_and_no_peak_reserve_charge(self):
        """17. Защита от микрозаряда CV (<500 Вт) и блокировка закупки ночного резерва на пике."""
        # 16-hour scenario covering daytime cheap charge, evening peak, and night transition
        # At 17:00 buy=1.874 (pre-peak rise), battery is near 98.6% where CV limits power < 500W.
        # At 21:00 buy=2.371 (peak price), min_end_usable=3.5.
        slots = [
            {"date": "2026-09-14", "hour": 8, "buy_price": 2.187, "sell_price": 1.557, "pv_kwh": 0.0, "consumption_kwh": 0.3, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 9, "buy_price": 1.892, "sell_price": 1.262, "pv_kwh": 0.0, "consumption_kwh": 0.3, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 10, "buy_price": 1.275, "sell_price": 1.075, "pv_kwh": 0.3, "consumption_kwh": 0.3, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 11, "buy_price": 1.184, "sell_price": 0.984, "pv_kwh": 0.5, "consumption_kwh": 0.3, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 12, "buy_price": 1.108, "sell_price": 0.908, "pv_kwh": 0.5, "consumption_kwh": 0.3, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 13, "buy_price": 1.046, "sell_price": 0.846, "pv_kwh": 0.5, "consumption_kwh": 0.3, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 14, "buy_price": 1.020, "sell_price": 0.821, "pv_kwh": 0.5, "consumption_kwh": 0.3, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 15, "buy_price": 1.065, "sell_price": 0.865, "pv_kwh": 0.3, "consumption_kwh": 0.3, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 16, "buy_price": 1.174, "sell_price": 0.974, "pv_kwh": 0.1, "consumption_kwh": 0.3, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 17, "buy_price": 1.874, "sell_price": 1.243, "pv_kwh": 0.0, "consumption_kwh": 0.3, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 18, "buy_price": 2.476, "sell_price": 1.845, "pv_kwh": 0.0, "consumption_kwh": 0.3, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 19, "buy_price": 3.706, "sell_price": 3.075, "pv_kwh": 0.0, "consumption_kwh": 0.3, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 20, "buy_price": 3.502, "sell_price": 2.871, "pv_kwh": 0.0, "consumption_kwh": 0.3, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 21, "buy_price": 2.371, "sell_price": 1.741, "pv_kwh": 0.0, "consumption_kwh": 0.3, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 22, "buy_price": 1.491, "sell_price": 1.292, "pv_kwh": 0.0, "consumption_kwh": 0.3, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-09-14", "hour": 23, "buy_price": 1.335, "sell_price": 1.136, "pv_kwh": 0.0, "consumption_kwh": 0.3, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
        ]
        config = DPConfig(
            min_sell_price=0.0,
            min_discharge_price=1.20,
            battery_max_discharge_power=6.6,
            battery_max_charge_power=6.5,
            battery_min_soc=12,
            battery_capacity=12.0,
            min_energy_to_discharge=0.5,
            min_arbitrage_profit=0.70,
            eta_charge=0.95,
            eta_discharge=0.95,
        )
        chg, dis, pvc, sc, pim, stats = run_unified_dp(
            slots=slots,
            current_usable=2.88,  # 36.0% initial SOC
            usable_capacity=10.56,
            cycle_cost=0.076,
            terminal_value_per_kwh=0.85,
            min_end_usable=3.5,
            config=config,
            remaining_hour_fraction=1.0,
        )
        chg_hours = [c["hour"] for c in chg]

        # 1. Micro-charge at 17:00 (<0.5 kWh, power < 500W at rising tariff) must NOT be scheduled
        self.assertNotIn(17, chg_hours, "17:00 micro-charge in CV taper phase must be inhibited")

        # 2. Peak-price grid charge at 21:00 (2.371 PLN) to fulfill min_end_usable must NOT occur
        self.assertNotIn(21, chg_hours, "21:00 grid charge at peak price 2.371 PLN must be inhibited")

        # 3. Final reserve min_end_usable (>= 3.5 kWh usable) is satisfied by end of night
        self.assertGreaterEqual(stats.get("end_usable_kwh", 0.0), 3.40,
                                "Final usable energy at end of horizon must satisfy min_end_usable=3.5 kWh")

    def test_manifest_version_matches_const(self):
        """6. Синхронизация версий: const.py VERSION обязан совпадать с manifest.json."""
        import json
        manifest_path = os.path.join(project_root, "custom_components", "ems", "manifest.json")
        with open(manifest_path, encoding="utf-8") as f:
            manifest_ver = json.load(f)["version"]
        from custom_components.ems.const import VERSION
        self.assertEqual(
            VERSION,
            manifest_ver,
            f"const.py VERSION ({VERSION}) does not match manifest.json ({manifest_ver})"
        )


    def test_fractional_slot_discharge_not_downgraded(self):
        """End-of-hour fractional slot (remaining_hour_fraction < 1.0) must not be downgraded to self_consume if rate satisfies min_grid_exp."""
        fraction = 5.0 / 60.0  # 5 minutes left in the hour
        config = DPConfig(
            min_sell_price=0.04,
            min_discharge_price=0.60,
            battery_max_discharge_power=6.6,
            battery_max_charge_power=6.6,
            battery_min_soc=17,
            battery_capacity=15.0,
            min_energy_to_discharge=0.50,
        )
        slots = [
            {"date": "2026-09-14", "hour": 19, "buy_price": 3.7, "sell_price": 3.0, "pv_kwh": 0.0, "consumption_kwh": 0.04},
            {"date": "2026-09-14", "hour": 20, "buy_price": 3.5, "sell_price": 2.8, "pv_kwh": 0.0, "consumption_kwh": 0.76},
        ]
        usable_capacity = 15.0 * (1 - 0.17)
        current_usable = 15.0 * (0.53 - 0.17)

        chg_h, dis_h, pvc_h, sc_h, pim_h, stats = run_unified_dp(
            slots=slots,
            current_usable=current_usable,
            usable_capacity=usable_capacity,
            cycle_cost=0.08,
            terminal_value_per_kwh=1.2,
            min_end_usable=0.0,
            config=config,
            remaining_hour_fraction=fraction,
        )

        dis_hours = [h["hour"] for h in dis_h if h["date"] == "2026-09-14"]
        sc_hours = [h["hour"] for h in sc_h if h["date"] == "2026-09-14"]

        self.assertIn(19, dis_hours, f"Hour 19 was expected in discharge_hours, but dis_h={dis_h}, sc_h={sc_h}")
        self.assertNotIn(19, sc_hours, f"Hour 19 must NOT be downgraded to self_consume")

    def test_higher_future_sell_preempts_early_low_sell_export(self):
        """Early hour with lower sell price (18h @ 1.74 PLN) must not discharge to grid when higher sell prices exist (19h @ 2.76, 20h @ 1.87)."""
        slots = [
            {"date": "2026-09-15", "hour": 18, "buy_price": 2.37, "sell_price": 1.74, "pv_kwh": 0.04, "consumption_kwh": 0.50},
            {"date": "2026-09-15", "hour": 19, "buy_price": 3.39, "sell_price": 2.76, "pv_kwh": 0.0, "consumption_kwh": 0.76},
            {"date": "2026-09-15", "hour": 20, "buy_price": 2.50, "sell_price": 1.87, "pv_kwh": 0.0, "consumption_kwh": 0.52},
            {"date": "2026-09-15", "hour": 21, "buy_price": 1.85, "sell_price": 1.22, "pv_kwh": 0.0, "consumption_kwh": 0.52},
            {"date": "2026-09-15", "hour": 22, "buy_price": 1.30, "sell_price": 1.10, "pv_kwh": 0.0, "consumption_kwh": 0.56},
            {"date": "2026-09-15", "hour": 23, "buy_price": 1.17, "sell_price": 0.97, "pv_kwh": 0.0, "consumption_kwh": 0.50},
            {"date": "2026-09-16", "hour": 0, "buy_price": 1.10, "sell_price": 0.90, "pv_kwh": 0.0, "consumption_kwh": 0.40},
            {"date": "2026-09-16", "hour": 1, "buy_price": 1.06, "sell_price": 0.86, "pv_kwh": 0.0, "consumption_kwh": 0.40},
            {"date": "2026-09-16", "hour": 2, "buy_price": 1.04, "sell_price": 0.84, "pv_kwh": 0.0, "consumption_kwh": 0.40},
            {"date": "2026-09-16", "hour": 3, "buy_price": 1.03, "sell_price": 0.83, "pv_kwh": 0.0, "consumption_kwh": 0.40},
            {"date": "2026-09-16", "hour": 4, "buy_price": 1.03, "sell_price": 0.83, "pv_kwh": 0.0, "consumption_kwh": 0.40},
            {"date": "2026-09-16", "hour": 5, "buy_price": 1.06, "sell_price": 0.86, "pv_kwh": 0.0, "consumption_kwh": 0.40},
            {"date": "2026-09-16", "hour": 6, "buy_price": 1.25, "sell_price": 1.00, "pv_kwh": 0.20, "consumption_kwh": 0.40},
            {"date": "2026-09-16", "hour": 7, "buy_price": 1.50, "sell_price": 0.80, "pv_kwh": 1.50, "consumption_kwh": 0.50},
        ]
        config = DPConfig(
            min_sell_price=0.04,
            min_discharge_price=0.60,
            battery_max_discharge_power=6.6,
            battery_max_charge_power=6.6,
            battery_min_soc=12,
            battery_min_soc_evening=17.0,
            battery_min_soc_morning=12.0,
            battery_capacity=15.0,
            min_energy_to_discharge=0.50,
            min_arbitrage_profit=0.70,
            eta_charge=0.9,
            eta_discharge=0.9,
        )
        usable_capacity = 15.0 * (1.0 - 0.12)
        current_usable = usable_capacity

        chg, dis, pvc, sc, pim, stats = run_unified_dp(
            slots=slots,
            current_usable=current_usable,
            usable_capacity=usable_capacity,
            cycle_cost=0.08333333333333333,
            terminal_value_per_kwh=1.0,
            min_end_usable=0.0,
            config=config,
            remaining_hour_fraction=1.0,
        )

        dis_hours = [d["hour"] for d in dis if d["date"] == "2026-09-15"]
        sc_hours = [s["hour"] for s in sc if s["date"] == "2026-09-15"]

        # Invariant 1: Hour 18 (cheaper sell) must NOT discharge to grid when hours 19 and 20 are more lucrative
        self.assertNotIn(18, dis_hours, f"Hour 18 should not discharge to grid, but dis_hours={dis_hours}")
        self.assertIn(18, sc_hours, f"Hour 18 should be in self_consume to cover home load")

        # Invariant 2: Hours 19 and 20 (peak sell prices) MUST discharge to grid
        self.assertIn(19, dis_hours, f"Hour 19 (peak sell 2.76) must discharge to grid")
        self.assertIn(20, dis_hours, f"Hour 20 (sell 1.87) must discharge to grid")

        # Invariant 3: Hour 20 must sell deep down to evening min SOC (~20%), not get stuck at 42%
        dis_20 = next(d for d in dis if d["hour"] == 20 and d["date"] == "2026-09-15")
        end_soc_20 = config.battery_min_soc + (dis_20["expected_end_usable_kwh"] / config.battery_capacity * 100)
        self.assertLessEqual(end_soc_20, 22.0, f"Hour 20 must discharge down near evening min SOC, got {end_soc_20:.1f}%")
        self.assertGreater(dis_20["planned_energy_kwh"], 4.0, "Hour 20 must discharge at least 4.0 kWh")

    def test_manual_override_target_soc_respected_with_asymmetric_min_soc(self):
        """Test that manual override target SOC is exactly respected when evening min SOC != morning min SOC."""
        config = DPConfig(
            min_sell_price=0.04,
            min_discharge_price=0.6,
            battery_max_discharge_power=8.0,
            battery_max_charge_power=8.0,
            battery_min_soc=12,
            battery_capacity=16.83,
            min_energy_to_discharge=0.5,
            disable_discharge=False,
            battery_min_soc_evening=17.0,
            battery_min_soc_morning=12.0,
            min_arbitrage_profit=0.7,
            eta_charge=0.93,
            eta_discharge=0.93,
        )
        base_min_soc = 12.0
        current_usable = 16.83 * (68.0 - base_min_soc) / 100.0
        usable_capacity = 16.83 * (1 - base_min_soc / 100.0)

        slots = [
            {"date": "2026-09-15", "hour": 19, "buy_price": 3.388, "sell_price": 2.757, "pv_kwh": 0.0, "consumption_kwh": 0.19, "override": None},
            {"date": "2026-09-15", "hour": 20, "buy_price": 2.501, "sell_price": 1.871, "pv_kwh": 0.0, "consumption_kwh": 0.52, "override": "discharge:25.0"},
            {"date": "2026-09-15", "hour": 21, "buy_price": 1.849, "sell_price": 1.219, "pv_kwh": 0.0, "consumption_kwh": 0.52, "override": None},
        ]

        chg, dis, pvc, sc, pim, stats = run_unified_dp(
            slots=slots,
            current_usable=current_usable,
            usable_capacity=usable_capacity,
            cycle_cost=0.05,
            terminal_value_per_kwh=1.2,
            min_end_usable=2.0,
            config=config,
            remaining_hour_fraction=15.0 / 60.0,
        )

        dis_20 = next(d for d in dis if d["hour"] == 20)
        end_soc_20 = config.battery_min_soc + (dis_20["expected_end_usable_kwh"] / config.battery_capacity * 100.0)
        # Must be close to target 25.0%, NOT 20.0%!
        self.assertAlmostEqual(end_soc_20, 25.0, delta=0.5, msg=f"Override target 25.0% must be respected, got {end_soc_20:.2f}%")

    def test_dynamic_morning_min_soc_after_last_sell_hour(self):
        """After the last discharge hour, soc_limit should use morning min SOC (12%) not evening (17%).

        Scenario: hours 18-23 with discharge at 18 and 20, then idle at 21-23.
        The soc_limit for hour 20 discharge should use evening min (17%) because
        hour 20 IS the last sell hour. But self-consume at hour 21 should allow
        deeper discharge (morning limit 12%), as no more grid export remains.
        Also verifies that DPConfig.last_sell_hour_by_date is populated correctly.
        """
        config = DPConfig(
            min_sell_price=0.04,
            min_discharge_price=0.6,
            battery_max_discharge_power=8.0,
            battery_max_charge_power=8.0,
            battery_min_soc=12,
            battery_capacity=16.83,
            min_energy_to_discharge=0.0,
            disable_discharge=False,
            battery_min_soc_evening=17.0,
            battery_min_soc_morning=12.0,
            min_arbitrage_profit=0.0,
            eta_charge=0.93,
            eta_discharge=0.93,
        )
        base_min_soc = 12.0
        current_usable = 16.83 * (55.0 - base_min_soc) / 100.0
        usable_capacity = 16.83 * (1 - base_min_soc / 100.0)

        slots = [
            {"date": "2026-09-15", "hour": 18, "buy_price": 3.00, "sell_price": 1.74, "pv_kwh": 0.0, "consumption_kwh": 0.5},
            {"date": "2026-09-15", "hour": 19, "buy_price": 3.20, "sell_price": 2.50, "pv_kwh": 0.0, "consumption_kwh": 0.5},
            {"date": "2026-09-15", "hour": 20, "buy_price": 2.50, "sell_price": 1.87, "pv_kwh": 0.0, "consumption_kwh": 0.5},
            {"date": "2026-09-15", "hour": 21, "buy_price": 1.50, "sell_price": 0.90, "pv_kwh": 0.0, "consumption_kwh": 0.5},
            {"date": "2026-09-15", "hour": 22, "buy_price": 1.20, "sell_price": 0.60, "pv_kwh": 0.0, "consumption_kwh": 0.5},
            {"date": "2026-09-15", "hour": 23, "buy_price": 1.10, "sell_price": 0.50, "pv_kwh": 0.0, "consumption_kwh": 0.3},
        ]

        chg, dis, pvc, sc, pim, stats = run_unified_dp(
            slots=slots,
            current_usable=current_usable,
            usable_capacity=usable_capacity,
            cycle_cost=0.05,
            terminal_value_per_kwh=0.5,
            min_end_usable=0.5,
            config=config,
            remaining_hour_fraction=0.5,
        )

        # Verify last_sell_hour_by_date was returned in stats (without mutating config in-place)
        lsh = stats.get("last_sell_hour_by_date", {})
        self.assertIn("2026-09-15", lsh,
                       "stats['last_sell_hour_by_date'] should contain discharge date")
        config.last_sell_hour_by_date = lsh

        # Check that get_min_soc returns correctly for hours after last sell
        last_sell = config.last_sell_hour_by_date["2026-09-15"]
        # After last sell hour → morning limit (12%)
        self.assertEqual(config.get_min_soc(last_sell + 1, "2026-09-15"), 12.0,
                         f"Hour after last sell ({last_sell}) should use morning min SOC 12%")
        # At last sell hour → evening limit (17%)
        self.assertEqual(config.get_min_soc(last_sell, "2026-09-15"), 17.0,
                         f"Last sell hour ({last_sell}) should use evening min SOC 17%")
        # Morning hours still use morning limit
        self.assertEqual(config.get_min_soc(5, "2026-09-15"), 12.0,
                         "Morning hours (5) should always use morning min SOC 12%")
        # No date → old behavior
        self.assertEqual(config.get_min_soc(21), 17.0,
                         "Without date parameter, evening hours should use evening min SOC 17%")

        # Check soc_limit for discharge hours: any discharge at or before last sell should have
        # soc_limit >= evening min (17%), and discharge after would have morning min (12%)
        if dis:
            for d in dis:
                if d["hour"] <= last_sell:
                    self.assertGreaterEqual(d["soc_limit"], 12.0,
                                           f"Discharge at hour {d['hour']} soc_limit should be >= base 12%")

    def test_dynamic_morning_min_soc_when_dp_runs_at_21h_after_discharge_finished(self):
        """When current hour is 21:00+, previous discharge (at 20:00) is in the past and no longer in slots.
        Remaining slots today (21, 22, 23) must still use the morning min SOC (12%) since sales are done.
        """
        config = DPConfig(
            min_sell_price=0.04,
            min_discharge_price=0.6,
            battery_max_discharge_power=8.0,
            battery_max_charge_power=8.0,
            battery_min_soc=12,
            battery_capacity=16.83,
            min_energy_to_discharge=0.0,
            disable_discharge=False,
            battery_min_soc_evening=17.0,
            battery_min_soc_morning=12.0,
            min_arbitrage_profit=0.0,
            eta_charge=0.93,
            eta_discharge=0.93,
        )
        base_min_soc = 12.0
        current_usable = 16.83 * (18.0 - base_min_soc) / 100.0  # current SOC = 18.0%
        usable_capacity = 16.83 * (1 - base_min_soc / 100.0)

        # Slots starting at 21:00 today, then tomorrow
        slots = [
            {"date": "2026-09-15", "hour": 21, "buy_price": 1.85, "sell_price": 1.22, "pv_kwh": 0.0, "consumption_kwh": 2.0},
            {"date": "2026-09-15", "hour": 22, "buy_price": 1.30, "sell_price": 1.10, "pv_kwh": 0.0, "consumption_kwh": 0.6},
            {"date": "2026-09-15", "hour": 23, "buy_price": 1.17, "sell_price": 0.97, "pv_kwh": 0.0, "consumption_kwh": 0.5},
            {"date": "2026-09-16", "hour": 0, "buy_price": 1.10, "sell_price": 0.90, "pv_kwh": 0.0, "consumption_kwh": 0.5},
            {"date": "2026-09-16", "hour": 1, "buy_price": 1.06, "sell_price": 0.86, "pv_kwh": 0.0, "consumption_kwh": 0.4},
            {"date": "2026-09-16", "hour": 12, "buy_price": 0.50, "sell_price": 0.30, "pv_kwh": 4.0, "consumption_kwh": 0.5},
            {"date": "2026-09-16", "hour": 19, "buy_price": 2.90, "sell_price": 2.40, "pv_kwh": 0.0, "consumption_kwh": 0.5},
        ]

        chg, dis, pvc, sc, pim, stats = run_unified_dp(
            slots=slots,
            current_usable=current_usable,
            usable_capacity=usable_capacity,
            cycle_cost=0.05,
            terminal_value_per_kwh=0.5,
            min_end_usable=0.5,
            config=config,
            remaining_hour_fraction=1.0,
        )
        config.last_sell_hour_by_date = stats.get("last_sell_hour_by_date", {})

        # In DPConfig, today's date has no discharge slots in [12..23], so min SOC for hours 21, 22, 23
        # must be morning min SOC (12%), allowing battery to self-consume below 17%
        self.assertEqual(config.get_min_soc(21, "2026-09-15"), 12.0)
        self.assertEqual(config.get_min_soc(22, "2026-09-15"), 12.0)
        self.assertEqual(config.get_min_soc(23, "2026-09-15"), 12.0)
        # And before 12:00 it is also 12.0%
        self.assertEqual(config.get_min_soc(8, "2026-09-15"), 12.0)

    def test_evening_sell_not_withheld_for_cheaper_morning_dump(self):
        """Evening high-price discharge (20:00 @ 1.41 PLN) must not be capped to dump in morning (07:00 @ 1.15 PLN)."""
        config = DPConfig(
            min_sell_price=0.04,
            min_discharge_price=0.6,
            battery_max_discharge_power=6.6,
            battery_max_charge_power=6.6,
            battery_min_soc=12,
            battery_capacity=16.9,
            battery_min_soc_evening=17.0,
            battery_min_soc_morning=12.0,
            min_energy_to_discharge=0.5,
            min_arbitrage_profit=0.50,
            eta_charge=0.93,
            eta_discharge=0.93,
            last_sell_hour_by_date={"2026-09-16": 20, "2026-09-17": 20},
        )
        base_min_soc = 12.0
        current_usable = 16.9 * (99.0 - base_min_soc) / 100.0
        usable_capacity = 16.9 * (1 - base_min_soc / 100.0)

        slots = [
            {"date": "2026-09-16", "hour": 18, "buy_price": 1.92, "sell_price": 1.29, "pv_kwh": 0.04, "consumption_kwh": 0.40},
            {"date": "2026-09-16", "hour": 19, "buy_price": 2.20, "sell_price": 1.57, "pv_kwh": 0.00, "consumption_kwh": 0.51},
            {"date": "2026-09-16", "hour": 20, "buy_price": 2.04, "sell_price": 1.41, "pv_kwh": 0.00, "consumption_kwh": 0.53},
            {"date": "2026-09-16", "hour": 21, "buy_price": 1.80, "sell_price": 1.17, "pv_kwh": 0.00, "consumption_kwh": 0.55},
            {"date": "2026-09-16", "hour": 22, "buy_price": 1.23, "sell_price": 1.03, "pv_kwh": 0.00, "consumption_kwh": 0.21},
            {"date": "2026-09-16", "hour": 23, "buy_price": 1.10, "sell_price": 0.90, "pv_kwh": 0.00, "consumption_kwh": 0.49},
            {"date": "2026-09-17", "hour": 0, "buy_price": 1.12, "sell_price": 0.92, "pv_kwh": 0.00, "consumption_kwh": 0.60},
            {"date": "2026-09-17", "hour": 1, "buy_price": 1.10, "sell_price": 0.90, "pv_kwh": 0.00, "consumption_kwh": 0.41},
            {"date": "2026-09-17", "hour": 2, "buy_price": 1.05, "sell_price": 0.85, "pv_kwh": 0.00, "consumption_kwh": 0.43},
            {"date": "2026-09-17", "hour": 3, "buy_price": 1.03, "sell_price": 0.83, "pv_kwh": 0.00, "consumption_kwh": 0.45},
            {"date": "2026-09-17", "hour": 4, "buy_price": 1.02, "sell_price": 0.82, "pv_kwh": 0.00, "consumption_kwh": 0.43},
            {"date": "2026-09-17", "hour": 5, "buy_price": 1.09, "sell_price": 0.89, "pv_kwh": 0.00, "consumption_kwh": 0.40},
            {"date": "2026-09-17", "hour": 6, "buy_price": 1.71, "sell_price": 1.07, "pv_kwh": 0.02, "consumption_kwh": 0.47},
            {"date": "2026-09-17", "hour": 7, "buy_price": 1.78, "sell_price": 1.15, "pv_kwh": 0.15, "consumption_kwh": 0.68},
            {"date": "2026-09-17", "hour": 8, "buy_price": 1.69, "sell_price": 1.06, "pv_kwh": 0.51, "consumption_kwh": 0.45},
            {"date": "2026-09-17", "hour": 12, "buy_price": 0.67, "sell_price": 0.47, "pv_kwh": 1.85, "consumption_kwh": 0.48},
            {"date": "2026-09-17", "hour": 13, "buy_price": 0.65, "sell_price": 0.45, "pv_kwh": 1.88, "consumption_kwh": 0.75},
            {"date": "2026-09-17", "hour": 19, "buy_price": 2.40, "sell_price": 1.77, "pv_kwh": 0.00, "consumption_kwh": 0.56},
            {"date": "2026-09-17", "hour": 20, "buy_price": 2.15, "sell_price": 1.52, "pv_kwh": 0.00, "consumption_kwh": 0.73},
        ]

        chg, dis, pvc, sc, pim, stats = run_unified_dp(
            slots=slots,
            current_usable=current_usable,
            usable_capacity=usable_capacity,
            cycle_cost=0.074,
            terminal_value_per_kwh=0.628,
            min_end_usable=2.0,
            config=config,
            remaining_hour_fraction=1.0,
        )

        dis_map = {f"{d['date']}_{d['hour']}": d for d in dis}
        # 20:00 tonight should discharge significantly (at least 4.0 kWh), not capped at 2.1 kWh
        self.assertIn("2026-09-16_20", dis_map)
        self.assertGreater(dis_map["2026-09-16_20"]["planned_battery_out_kwh"], 4.0)
        # 07:00 tomorrow morning must NOT be a grid export discharge hour (price 1.15 vs 1.41 tonight)
        self.assertNotIn("2026-09-17_7", dis_map)

    def test_pre_peak_sell_not_throttled_to_cheaper_post_peak(self):
        """18:00 @ 1.32 PLN should discharge at full capacity and not be throttled to dump in 20:00 @ 1.26 PLN."""
        config = DPConfig(
            min_sell_price=0.04,
            min_discharge_price=0.6,
            battery_max_discharge_power=6.6,
            battery_max_charge_power=6.6,
            battery_min_soc=12,
            battery_capacity=16.9,
            battery_min_soc_evening=17.0,
            battery_min_soc_morning=12.0,
            min_energy_to_discharge=0.5,
            min_arbitrage_profit=0.50,
            eta_charge=0.93,
            eta_discharge=0.93,
            last_sell_hour_by_date={"2026-09-18": 20, "2026-09-19": 19},
        )
        base_min_soc = 12.0
        current_usable = 16.9 * (99.0 - base_min_soc) / 100.0  # 14.7 kWh
        usable_capacity = 16.9 * (1 - base_min_soc / 100.0)

        slots = [
            {"date": "2026-09-18", "hour": 16, "buy_price": 0.89, "sell_price": 0.69, "pv_kwh": 0.2, "consumption_kwh": 0.3},
            {"date": "2026-09-18", "hour": 17, "buy_price": 1.71, "sell_price": 1.08, "pv_kwh": 0.1, "consumption_kwh": 0.4},
            {"date": "2026-09-18", "hour": 18, "buy_price": 1.95, "sell_price": 1.32, "pv_kwh": 0.0, "consumption_kwh": 0.4},
            {"date": "2026-09-18", "hour": 19, "buy_price": 2.24, "sell_price": 1.61, "pv_kwh": 0.0, "consumption_kwh": 0.5},
            {"date": "2026-09-18", "hour": 20, "buy_price": 1.89, "sell_price": 1.26, "pv_kwh": 0.0, "consumption_kwh": 0.5},
            {"date": "2026-09-18", "hour": 21, "buy_price": 1.61, "sell_price": 0.98, "pv_kwh": 0.0, "consumption_kwh": 0.5},
            {"date": "2026-09-18", "hour": 22, "buy_price": 1.12, "sell_price": 0.92, "pv_kwh": 0.0, "consumption_kwh": 0.3},
            {"date": "2026-09-18", "hour": 23, "buy_price": 1.02, "sell_price": 0.82, "pv_kwh": 0.0, "consumption_kwh": 0.4},
            {"date": "2026-09-19", "hour": 0, "buy_price": 0.96, "sell_price": 0.76, "pv_kwh": 0.0, "consumption_kwh": 0.5},
            {"date": "2026-09-19", "hour": 1, "buy_price": 0.89, "sell_price": 0.69, "pv_kwh": 0.0, "consumption_kwh": 0.4},
            {"date": "2026-09-19", "hour": 2, "buy_price": 0.85, "sell_price": 0.65, "pv_kwh": 0.0, "consumption_kwh": 0.4},
            {"date": "2026-09-19", "hour": 3, "buy_price": 0.84, "sell_price": 0.64, "pv_kwh": 0.0, "consumption_kwh": 0.4},
            {"date": "2026-09-19", "hour": 4, "buy_price": 0.84, "sell_price": 0.64, "pv_kwh": 0.0, "consumption_kwh": 0.4},
            {"date": "2026-09-19", "hour": 5, "buy_price": 0.84, "sell_price": 0.64, "pv_kwh": 0.0, "consumption_kwh": 0.4},
            {"date": "2026-09-19", "hour": 6, "buy_price": 0.90, "sell_price": 0.70, "pv_kwh": 0.0, "consumption_kwh": 0.4},
            {"date": "2026-09-19", "hour": 7, "buy_price": 0.91, "sell_price": 0.71, "pv_kwh": 0.3, "consumption_kwh": 0.4},
            {"date": "2026-09-19", "hour": 8, "buy_price": 0.71, "sell_price": 0.51, "pv_kwh": 1.5, "consumption_kwh": 0.5},
            {"date": "2026-09-19", "hour": 11, "buy_price": 0.19, "sell_price": 0.00, "pv_kwh": 2.5, "consumption_kwh": 0.6},
            {"date": "2026-09-19", "hour": 18, "buy_price": 1.07, "sell_price": 0.87, "pv_kwh": 0.0, "consumption_kwh": 0.5},
            {"date": "2026-09-19", "hour": 19, "buy_price": 1.20, "sell_price": 1.00, "pv_kwh": 0.0, "consumption_kwh": 0.6},
        ]

        chg, dis, pvc, sc, pim, stats = run_unified_dp(
            slots=slots,
            current_usable=current_usable,
            usable_capacity=usable_capacity,
            cycle_cost=0.074,
            terminal_value_per_kwh=0.5,
            min_end_usable=2.0,
            config=config,
            remaining_hour_fraction=1.0,
        )

        dis_map = {f"{d['date']}_{d['hour']}": d for d in dis}
        # 18:00 must discharge strongly (> 5 kWh) at 1.32 PLN, not throttled to 2.2 kWh
        self.assertIn("2026-09-18_18", dis_map)
        self.assertGreater(dis_map["2026-09-18_18"]["planned_battery_out_kwh"], 5.0)
        # 19:00 must also discharge at max capacity
        self.assertIn("2026-09-18_19", dis_map)
        self.assertGreater(dis_map["2026-09-18_19"]["planned_battery_out_kwh"], 6.0)
        # 20:00 must NOT have discharge because 18:00 and 19:00 already took available capacity
        self.assertNotIn("2026-09-18_20", dis_map)

    def test_morning_pv_export_with_cheap_midday_grid_charge(self):
        """Morning solar export (08:00 @ 0.51 PLN) is chosen when midday grid (11:00 @ 0.19 PLN) is ultra-cheap."""
        config = DPConfig(
            min_sell_price=0.04,
            min_discharge_price=0.6,
            battery_max_discharge_power=6.6,
            battery_max_charge_power=6.6,
            battery_min_soc=12,
            battery_capacity=16.9,
            battery_min_soc_evening=17.0,
            battery_min_soc_morning=12.0,
            min_energy_to_discharge=0.5,
            min_arbitrage_profit=0.50,
            eta_charge=0.93,
            eta_discharge=0.93,
            last_sell_hour_by_date={"2026-09-19": 19},
        )
        base_min_soc = 12.0
        current_usable = 16.9 * (13.0 - base_min_soc) / 100.0  # start morning at 13% SOC
        usable_capacity = 16.9 * (1 - base_min_soc / 100.0)

        slots = [
            {"date": "2026-09-19", "hour": 7, "buy_price": 0.91, "sell_price": 0.71, "pv_kwh": 0.3, "consumption_kwh": 0.4},
            {"date": "2026-09-19", "hour": 8, "buy_price": 0.71, "sell_price": 0.51, "pv_kwh": 1.5, "consumption_kwh": 0.5},
            {"date": "2026-09-19", "hour": 9, "buy_price": 0.33, "sell_price": 0.13, "pv_kwh": 2.0, "consumption_kwh": 0.5},
            {"date": "2026-09-19", "hour": 10, "buy_price": 0.20, "sell_price": 0.00, "pv_kwh": 2.2, "consumption_kwh": 0.5},
            {"date": "2026-09-19", "hour": 11, "buy_price": 0.19, "sell_price": 0.00, "pv_kwh": 2.5, "consumption_kwh": 0.6},
            {"date": "2026-09-19", "hour": 12, "buy_price": 0.19, "sell_price": 0.00, "pv_kwh": 2.5, "consumption_kwh": 0.6},
            {"date": "2026-09-19", "hour": 13, "buy_price": 0.20, "sell_price": 0.00, "pv_kwh": 2.2, "consumption_kwh": 0.6},
            {"date": "2026-09-19", "hour": 14, "buy_price": 0.20, "sell_price": 0.00, "pv_kwh": 2.0, "consumption_kwh": 0.6},
            {"date": "2026-09-19", "hour": 15, "buy_price": 0.22, "sell_price": 0.02, "pv_kwh": 1.5, "consumption_kwh": 0.5},
            {"date": "2026-09-19", "hour": 16, "buy_price": 0.60, "sell_price": 0.40, "pv_kwh": 0.8, "consumption_kwh": 0.5},
            {"date": "2026-09-19", "hour": 17, "buy_price": 0.91, "sell_price": 0.71, "pv_kwh": 0.2, "consumption_kwh": 0.5},
            {"date": "2026-09-19", "hour": 18, "buy_price": 1.07, "sell_price": 0.87, "pv_kwh": 0.0, "consumption_kwh": 0.5},
            {"date": "2026-09-19", "hour": 19, "buy_price": 1.20, "sell_price": 1.00, "pv_kwh": 0.0, "consumption_kwh": 0.6},
        ]

        chg, dis, pvc, sc, pim, stats = run_unified_dp(
            slots=slots,
            current_usable=current_usable,
            usable_capacity=usable_capacity,
            cycle_cost=0.074,
            terminal_value_per_kwh=0.5,
            min_end_usable=2.0,
            config=config,
            remaining_hour_fraction=1.0,
        )

        pvc_hours = {p["hour"] for p in pvc}
        # 08:00 must NOT be in pvc (PV charge) because exporting PV (ACT_SOL) is more profitable
        self.assertNotIn(8, pvc_hours)
        # Midday must contain grid charging
        chg_hours = {c["hour"] for c in chg}
        self.assertTrue(any(h in (11, 12, 13, 14, 15) for h in chg_hours))


    def test_evening_discharge_not_blocked_by_night_home_reserve(self):
        """Evening high-price discharge must not be blocked by night home reservation."""
        capacity = 16.3
        min_soc = 12
        usable_capacity = capacity * ((100.0 - min_soc) / 100.0)
        # Battery at 90% SOC
        current_usable = capacity * ((90.0 - min_soc) / 100.0)

        config = DPConfig(
            min_sell_price=0.04,
            min_discharge_price=0.60,
            battery_max_discharge_power=6.6,
            battery_max_charge_power=6.6,
            battery_min_soc=min_soc,
            battery_capacity=capacity,
            min_energy_to_discharge=0.5,
            disable_discharge=False,
            battery_min_soc_evening=17.0,
            battery_min_soc_morning=12.0,
        )

        # Evening 19:00 has 1.24 PLN sell, night 20-06 has 0.5 kWh cons each, morning 07:00 has 1.34 PLN sell
        slots = [
            {"date": "2026-10-04", "hour": 19, "buy_price": 1.45, "sell_price": 1.24, "pv_kwh": 0.0, "consumption_kwh": 0.5},
        ]
        for h in range(20, 24):
            slots.append({"date": "2026-10-04", "hour": h, "buy_price": 1.05, "sell_price": 0.85, "pv_kwh": 0.0, "consumption_kwh": 0.5})
        for h in range(0, 7):
            slots.append({"date": "2026-10-05", "hour": h, "buy_price": 0.98, "sell_price": 0.78, "pv_kwh": 0.0, "consumption_kwh": 0.5})
        slots.append({"date": "2026-10-05", "hour": 7, "buy_price": 1.55, "sell_price": 1.34, "pv_kwh": 0.0, "consumption_kwh": 0.5})

        chg, dis, pvc, sc, pim, stats = run_unified_dp(
            slots=slots,
            current_usable=current_usable,
            usable_capacity=usable_capacity,
            cycle_cost=0.074,
            terminal_value_per_kwh=0.5,
            min_end_usable=0.0,
            config=config,
            remaining_hour_fraction=1.0,
        )

        dis_hours = [d["hour"] for d in dis]
        # 19:00 must be in discharge hours
        self.assertIn(19, dis_hours)



    def test_night_grid_charge_for_day_real_deficit(self):
        """27. Night grid charge covers physical day deficit when day is more expensive."""
        config = DPConfig(
            battery_capacity=16.3,
            battery_min_soc=20.0,
            battery_max_charge_power=6.6,
            battery_max_discharge_power=6.6,
            min_sell_price=0.04,
            min_arbitrage_profit=0.5,
            eta_charge=0.9327,
            eta_discharge=0.9327,
            min_discharge_price=0.6,
            min_energy_to_discharge=0.5,
            disable_discharge=False,
            battery_min_soc_evening=20.0,
            battery_min_soc_morning=20.0,
        )

        usable_capacity = 16.3 * 0.8 # 13.04 kWh
        # Start at 03:00 with 5.7 kWh usable (~47% SOC)
        current_usable = 5.7

        # Night hour 04:00 is 0.446 PLN.
        # Day 12:00 is 0.449 PLN.
        # Day 13:00 is 0.477 PLN.
        # Evening peak 18:00-20:00 is 1.05-1.07 PLN.
        # Low solar (total ~2.9 kWh), house consumption ~17 kWh.
        slots = [
            {"date": "2026-10-10", "hour": 3, "buy_price": 0.470, "sell_price": 0.270, "pv_kwh": 0.0, "consumption_kwh": 0.71},
            {"date": "2026-10-10", "hour": 4, "buy_price": 0.446, "sell_price": 0.246, "pv_kwh": 0.0, "consumption_kwh": 0.71},
            {"date": "2026-10-10", "hour": 5, "buy_price": 0.507, "sell_price": 0.307, "pv_kwh": 0.0, "consumption_kwh": 0.66},
            {"date": "2026-10-10", "hour": 6, "buy_price": 0.651, "sell_price": 0.451, "pv_kwh": 0.0, "consumption_kwh": 0.74},
            {"date": "2026-10-10", "hour": 7, "buy_price": 0.758, "sell_price": 0.558, "pv_kwh": 0.05, "consumption_kwh": 0.66},
            {"date": "2026-10-10", "hour": 8, "buy_price": 0.789, "sell_price": 0.589, "pv_kwh": 0.16, "consumption_kwh": 0.76},
            {"date": "2026-10-10", "hour": 9, "buy_price": 0.767, "sell_price": 0.567, "pv_kwh": 0.30, "consumption_kwh": 0.94},
            {"date": "2026-10-10", "hour": 10, "buy_price": 0.671, "sell_price": 0.471, "pv_kwh": 0.46, "consumption_kwh": 1.10},
            {"date": "2026-10-10", "hour": 11, "buy_price": 0.630, "sell_price": 0.430, "pv_kwh": 0.58, "consumption_kwh": 1.19},
            {"date": "2026-10-10", "hour": 12, "buy_price": 0.449, "sell_price": 0.249, "pv_kwh": 0.49, "consumption_kwh": 0.83},
            {"date": "2026-10-10", "hour": 13, "buy_price": 0.477, "sell_price": 0.277, "pv_kwh": 0.35, "consumption_kwh": 1.46},
            {"date": "2026-10-10", "hour": 14, "buy_price": 0.541, "sell_price": 0.341, "pv_kwh": 0.30, "consumption_kwh": 0.60},
            {"date": "2026-10-10", "hour": 15, "buy_price": 0.711, "sell_price": 0.511, "pv_kwh": 0.15, "consumption_kwh": 0.53},
            {"date": "2026-10-10", "hour": 16, "buy_price": 0.812, "sell_price": 0.612, "pv_kwh": 0.05, "consumption_kwh": 0.80},
            {"date": "2026-10-10", "hour": 17, "buy_price": 1.014, "sell_price": 0.814, "pv_kwh": 0.01, "consumption_kwh": 0.63},
            {"date": "2026-10-10", "hour": 18, "buy_price": 1.057, "sell_price": 0.857, "pv_kwh": 0.0, "consumption_kwh": 1.17},
            {"date": "2026-10-10", "hour": 19, "buy_price": 1.075, "sell_price": 0.875, "pv_kwh": 0.0, "consumption_kwh": 0.83},
            {"date": "2026-10-10", "hour": 20, "buy_price": 0.972, "sell_price": 0.772, "pv_kwh": 0.0, "consumption_kwh": 0.91},
            {"date": "2026-10-10", "hour": 21, "buy_price": 0.865, "sell_price": 0.665, "pv_kwh": 0.0, "consumption_kwh": 0.86},
            {"date": "2026-10-10", "hour": 22, "buy_price": 0.856, "sell_price": 0.657, "pv_kwh": 0.0, "consumption_kwh": 0.89},
            {"date": "2026-10-10", "hour": 23, "buy_price": 0.796, "sell_price": 0.597, "pv_kwh": 0.0, "consumption_kwh": 0.84},
        ]

        chg, dis, pvc, sc, pim, stats = run_unified_dp(
            slots=slots,
            current_usable=current_usable,
            usable_capacity=usable_capacity,
            cycle_cost=0.074,
            terminal_value_per_kwh=0.5,
            min_end_usable=0.0,
            config=config,
            remaining_hour_fraction=1.0,
        )

        chg_hours = [c["hour"] for c in chg]
        # Must charge at cheapest hour 04:00 AM
        self.assertIn(4, chg_hours, "Must schedule grid charging at cheapest night hour 04:00")
        # Must NOT charge at expensive hour 13:00
        self.assertNotIn(13, chg_hours, "Must NOT schedule grid charging at more expensive 13:00")



    def test_pv_charged_battery_exports_despite_high_min_arbitrage_profit(self):
        """High min_arbitrage_profit restricts grid-charge arbitrage, never blocking export of PV/existing energy."""
        config = DPConfig(
            min_sell_price=0.04,
            min_discharge_price=0.60,
            battery_max_discharge_power=6.6,
            battery_max_charge_power=6.6,
            battery_min_soc=12,
            battery_capacity=16.3,
            battery_min_soc_evening=17.0,
            battery_min_soc_morning=12.0,
            min_energy_to_discharge=0.5,
            min_arbitrage_profit=2.00,
            eta_charge=0.94,
            eta_discharge=0.94,
        )
        usable_capacity = 16.3 * (1.0 - 0.12)
        current_usable = 16.3 * (50.0 - 12.0) / 100.0

        slots = [
            {"date": "2026-11-17", "hour": 11, "buy_price": 0.70, "sell_price": 0.40, "pv_kwh": 5.0, "consumption_kwh": 0.5},
            {"date": "2026-11-17", "hour": 12, "buy_price": 0.70, "sell_price": 0.40, "pv_kwh": 4.0, "consumption_kwh": 0.5},
            {"date": "2026-11-17", "hour": 17, "buy_price": 2.47, "sell_price": 1.84, "pv_kwh": 0.0, "consumption_kwh": 0.6},
            {"date": "2026-11-17", "hour": 18, "buy_price": 2.29, "sell_price": 1.66, "pv_kwh": 0.0, "consumption_kwh": 0.6},
            {"date": "2026-11-18", "hour": 2,  "buy_price": 0.89, "sell_price": 0.69, "pv_kwh": 0.0, "consumption_kwh": 0.5},
        ]

        chg, dis, pvc, sc, pim, stats = run_unified_dp(
            slots=slots,
            current_usable=current_usable,
            usable_capacity=usable_capacity,
            cycle_cost=0.125,
            terminal_value_per_kwh=0.70,
            min_end_usable=1.0,
            config=config,
            remaining_hour_fraction=1.0,
        )

        # Grid arbitrage purchase must be blocked (spread 1.84 - 0.70 < 2.00)
        self.assertEqual(chg, [], f"Grid charge for arbitrage must be blocked at min_arbitrage_profit=2.00, got {chg}")
        # PV charge must fill the battery and peak export at 17:00 must run
        self.assertTrue(len(pvc) > 0, "PV surplus must charge the battery")
        dis_hours = [d["hour"] for d in dis]
        self.assertIn(17, dis_hours, f"Peak sell at 17:00 (1.84 PLN) must export PV-charged energy, got dis={dis}")



    def test_map_dp_to_physical_discharge_fallback_above_min_sell_price(self):
        """Discharge falling below min_discharge_price must map to sale_pv (NORMAL) when sell_price > min_sell_price."""
        from custom_components.ems.utils import map_dp_to_physical

        # 1. sell_price >= min_discharge_price -> sale_pv_bat
        mode, _ = map_dp_to_physical("discharge", sell_price=1.85, pv_kwh=0.0, min_sell_price=0.04, min_discharge_price=1.80, cheap_ahead=False)
        self.assertEqual(mode, "sale_pv_bat")

        # 2. sell_price < min_discharge_price, but > min_sell_price -> sale_pv (NOT stop_sale!)
        mode, _ = map_dp_to_physical("discharge", sell_price=1.66, pv_kwh=0.0, min_sell_price=0.04, min_discharge_price=1.80, cheap_ahead=False)
        self.assertEqual(mode, "sale_pv")

        # 3. sell_price <= min_sell_price -> stop_sale
        mode, _ = map_dp_to_physical("discharge", sell_price=0.02, pv_kwh=0.0, min_sell_price=0.04, min_discharge_price=1.80, cheap_ahead=False)
        self.assertEqual(mode, "stop_sale")



    def test_daily_export_budget_rerun_does_not_double_scale_forecast_or_slot0(self):
        """Daily budget cap re-run must not apply 0.85 forecast discount or remaining_hour_fraction twice."""
        config = DPConfig(
            min_sell_price=0.04,
            min_discharge_price=1.80,
            battery_max_discharge_power=9.0,
            battery_max_charge_power=11.0,
            battery_min_soc=11,
            battery_capacity=29.9,
            battery_min_soc_evening=17.0,
            battery_min_soc_morning=12.0,
            min_energy_to_discharge=0.5,
            min_arbitrage_profit=0.90,
            eta_charge=0.9338,
            eta_discharge=0.9338,
            tomorrow_is_forecast=True,
            max_daily_discharge_kwh=14.0,
            remaining_daily_discharge={"2026-11-18": 14.0, "2026-11-19": 14.0},
        )
        usable_capacity = 29.9 * (1.0 - 0.11)
        current_usable = 29.9 * (51.0 - 11.0) / 100.0

        slots = [
            {"date": "2026-11-18", "hour": 10, "buy_price": 2.50, "sell_price": 0.96, "pv_kwh": 0.04, "consumption_kwh": 0.50},
            {"date": "2026-11-18", "hour": 23, "buy_price": 0.93, "sell_price": 0.73, "pv_kwh": 0.00, "consumption_kwh": 0.51},
            {"date": "2026-11-19", "hour": 1,  "buy_price": 0.69, "sell_price": 0.49, "pv_kwh": 0.00, "consumption_kwh": 0.43, "override": "grid_charge:100.0"},
            {"date": "2026-11-19", "hour": 2,  "buy_price": 0.72, "sell_price": 0.52, "pv_kwh": 0.00, "consumption_kwh": 0.43, "override": "grid_charge:100.0"},
            {"date": "2026-11-19", "hour": 14, "buy_price": 1.94, "sell_price": 1.74, "pv_kwh": 0.05, "consumption_kwh": 0.43},
            # Raw sell 2.45 * 0.85 = 2.0825 (>= 1.80), while double-scaled 2.45 * 0.85^2 = 1.770 (< 1.80)
            {"date": "2026-11-19", "hour": 15, "buy_price": 3.08, "sell_price": 2.45, "pv_kwh": 0.01, "consumption_kwh": 0.36},
            # Raw sell 2.36 * 0.85 = 2.006 (>= 1.80), while double-scaled 2.36 * 0.85^2 = 1.705 (< 1.80)
            {"date": "2026-11-19", "hour": 16, "buy_price": 2.99, "sell_price": 2.36, "pv_kwh": 0.00, "consumption_kwh": 0.63},
            {"date": "2026-11-19", "hour": 17, "buy_price": 2.62, "sell_price": 1.99, "pv_kwh": 0.00, "consumption_kwh": 0.57},
        ]

        chg, dis, pvc, sc, pim, stats = run_unified_dp(
            slots=slots,
            current_usable=current_usable,
            usable_capacity=usable_capacity,
            cycle_cost=0.1254,
            terminal_value_per_kwh=0.82,
            min_end_usable=4.9,
            config=config,
            remaining_hour_fraction=0.5,
        )

        # Tomorrow 15:00 and 16:00 must remain above min_discharge_price (1.80) and discharge up to 14.0 kWh budget
        dis_19 = [d for d in dis if d["date"] == "2026-11-19"]
        self.assertTrue(len(dis_19) >= 2, f"Expected both 15:00 and 16:00 to discharge, got {dis_19}")
        self.assertAlmostEqual(sum(d["planned_energy_kwh"] for d in dis_19), 14.0, delta=0.15)
        # First slot (10:00) consumption must only be scaled once by remaining_hour_fraction=0.5 (0.25 kWh, not 0.125 kWh)
        sc_10 = next((s for s in sc if s["date"] == "2026-11-18" and s["hour"] == 10), None)
        self.assertIsNotNone(sc_10)
        self.assertAlmostEqual(sc_10["consumption_kwh"], 0.25, delta=0.01)


    def test_monthly_export_budget_across_today_and_tomorrow(self):
        """Monthly PV export cap must apply jointly across today and tomorrow when both are in the same month."""
        config = DPConfig(
            min_sell_price=0.20,
            min_discharge_price=1.50,
            battery_max_discharge_power=6.0,
            battery_max_charge_power=6.0,
            battery_min_soc=11,
            battery_capacity=29.9,
            battery_min_soc_evening=12.0,
            battery_min_soc_morning=12.0,
            min_energy_to_discharge=0.5,
            min_arbitrage_profit=0.20,
            eta_charge=0.95,
            eta_discharge=0.95,
            tomorrow_is_forecast=False,
            max_daily_discharge_kwh=14.0,
            remaining_daily_discharge={"2026-11-18": 14.0, "2026-11-19": 14.0},
            limit_export_to_monthly_pv=True,
            remaining_monthly_export={"2026-11": 8.0},
        )
        usable_capacity = 29.9 * (1.0 - 0.11)
        current_usable = 22.0

        slots = [
            {"date": "2026-11-18", "hour": 18, "buy_price": 2.40, "sell_price": 2.20, "pv_kwh": 0.0, "consumption_kwh": 0.5},
            {"date": "2026-11-18", "hour": 19, "buy_price": 2.80, "sell_price": 2.60, "pv_kwh": 0.0, "consumption_kwh": 0.5},
            {"date": "2026-11-18", "hour": 23, "buy_price": 0.80, "sell_price": 0.50, "pv_kwh": 0.0, "consumption_kwh": 0.4},
            {"date": "2026-11-19", "hour": 18, "buy_price": 2.60, "sell_price": 2.40, "pv_kwh": 0.0, "consumption_kwh": 0.5},
            {"date": "2026-11-19", "hour": 19, "buy_price": 3.00, "sell_price": 2.80, "pv_kwh": 0.0, "consumption_kwh": 0.5},
        ]

        chg, dis, pvc, sc, pim, stats = run_unified_dp(
            slots=slots,
            current_usable=current_usable,
            usable_capacity=usable_capacity,
            cycle_cost=0.10,
            terminal_value_per_kwh=0.70,
            min_end_usable=2.0,
            config=config,
            remaining_hour_fraction=1.0,
        )

        total_planned_export = sum(d["planned_export_kwh"] for d in dis)
        self.assertLessEqual(total_planned_export, 8.0 + 0.05)
        self.assertGreater(total_planned_export, 5.0)
        # Highest price slot (2026-11-19 19:00 @ 2.80) and second highest (2026-11-18 19:00 @ 2.60) should win over 2.20
        dis_keys = {(d["date"], d["hour"]) for d in dis}
        self.assertIn(("2026-11-19", 19), dis_keys)
        self.assertNotIn(("2026-11-18", 18), dis_keys)

    def test_monthly_export_zero_remaining_blocks_discharge_allows_self_consume(self):
        """When monthly PV export quota is 0.0 kWh, ACT_DIS must be blocked while self_consume still covers home load."""
        config = DPConfig(
            min_sell_price=0.20,
            min_discharge_price=1.50,
            battery_max_discharge_power=6.0,
            battery_max_charge_power=6.0,
            battery_min_soc=11,
            battery_capacity=29.9,
            battery_min_soc_evening=12.0,
            battery_min_soc_morning=12.0,
            min_energy_to_discharge=0.5,
            eta_charge=0.95,
            eta_discharge=0.95,
            max_daily_discharge_kwh=14.0,
            remaining_daily_discharge={"2026-11-18": 14.0},
            limit_export_to_monthly_pv=True,
            remaining_monthly_export={"2026-11": 0.0},
        )
        usable_capacity = 29.9 * (1.0 - 0.11)
        current_usable = 15.0

        slots = [
            {"date": "2026-11-18", "hour": 18, "buy_price": 3.00, "sell_price": 2.70, "pv_kwh": 0.0, "consumption_kwh": 0.8},
            {"date": "2026-11-18", "hour": 19, "buy_price": 2.90, "sell_price": 2.60, "pv_kwh": 0.0, "consumption_kwh": 0.8},
        ]

        chg, dis, pvc, sc, pim, stats = run_unified_dp(
            slots=slots,
            current_usable=current_usable,
            usable_capacity=usable_capacity,
            cycle_cost=0.10,
            terminal_value_per_kwh=0.70,
            min_end_usable=2.0,
            config=config,
            remaining_hour_fraction=1.0,
        )

        self.assertEqual(dis, [], f"Expected zero discharge slots when monthly quota=0, got {dis}")
        self.assertEqual(stats["planned_export_kwh"], 0.0)
        self.assertEqual(len(sc), 2)

    def test_monthly_export_month_boundary_nov30_to_dec01(self):
        """Crossing from Nov 30 (4 kWh remaining) to Dec 01 (0 kWh PV yet) must allow Nov 30 export and block Dec 01."""
        config = DPConfig(
            min_sell_price=0.20,
            min_discharge_price=1.50,
            battery_max_discharge_power=6.0,
            battery_max_charge_power=6.0,
            battery_min_soc=11,
            battery_capacity=29.9,
            battery_min_soc_evening=12.0,
            battery_min_soc_morning=12.0,
            min_energy_to_discharge=0.5,
            eta_charge=0.95,
            eta_discharge=0.95,
            max_daily_discharge_kwh=14.0,
            remaining_daily_discharge={"2026-11-30": 14.0, "2026-12-01": 14.0},
            limit_export_to_monthly_pv=True,
            remaining_monthly_export={"2026-11": 4.0, "2026-12": 0.0},
        )
        usable_capacity = 29.9 * (1.0 - 0.11)
        current_usable = 18.0

        slots = [
            {"date": "2026-11-30", "hour": 19, "buy_price": 2.90, "sell_price": 2.60, "pv_kwh": 0.0, "consumption_kwh": 0.5},
            {"date": "2026-11-30", "hour": 23, "buy_price": 0.80, "sell_price": 0.50, "pv_kwh": 0.0, "consumption_kwh": 0.5},
            {"date": "2026-12-01", "hour": 18, "buy_price": 3.20, "sell_price": 2.90, "pv_kwh": 0.0, "consumption_kwh": 0.5},
        ]

        chg, dis, pvc, sc, pim, stats = run_unified_dp(
            slots=slots,
            current_usable=current_usable,
            usable_capacity=usable_capacity,
            cycle_cost=0.10,
            terminal_value_per_kwh=0.70,
            min_end_usable=2.0,
            config=config,
            remaining_hour_fraction=1.0,
        )

        dis_nov = [d for d in dis if d["date"] == "2026-11-30"]
        dis_dec = [d for d in dis if d["date"] == "2026-12-01"]
        self.assertEqual(len(dis_nov), 1)
        self.assertLessEqual(dis_nov[0]["planned_export_kwh"], 4.0 + 0.05)
        self.assertEqual(dis_dec, [], f"Dec 01 export must stay 0 before PV is generated, got {dis_dec}")

    def test_monthly_export_joint_daily_and_monthly_caps_without_double_scaling(self):
        """Joint monthly+daily re-run must keep forecast discount (0.85) and slot[0] scaling exact."""
        config = DPConfig(
            min_sell_price=0.20,
            min_discharge_price=1.80,
            battery_max_discharge_power=6.6,
            battery_max_charge_power=6.6,
            battery_min_soc=11,
            battery_capacity=29.9,
            battery_min_soc_evening=12.0,
            battery_min_soc_morning=12.0,
            min_energy_to_discharge=0.5,
            eta_charge=0.9338,
            eta_discharge=0.9338,
            tomorrow_is_forecast=True,
            max_daily_discharge_kwh=14.0,
            remaining_daily_discharge={"2026-11-18": 14.0, "2026-11-19": 14.0},
            limit_export_to_monthly_pv=True,
            remaining_monthly_export={"2026-11": 5.0},
        )
        usable_capacity = 29.9 * (1.0 - 0.11)
        current_usable = 18.0

        slots = [
            {"date": "2026-11-18", "hour": 10, "buy_price": 2.50, "sell_price": 0.96, "pv_kwh": 0.04, "consumption_kwh": 0.50},
            {"date": "2026-11-19", "hour": 15, "buy_price": 3.08, "sell_price": 2.45, "pv_kwh": 0.00, "consumption_kwh": 0.40},
            {"date": "2026-11-19", "hour": 16, "buy_price": 2.99, "sell_price": 2.36, "pv_kwh": 0.00, "consumption_kwh": 0.40},
        ]

        chg, dis, pvc, sc, pim, stats = run_unified_dp(
            slots=slots,
            current_usable=current_usable,
            usable_capacity=usable_capacity,
            cycle_cost=0.12,
            terminal_value_per_kwh=0.80,
            min_end_usable=2.0,
            config=config,
            remaining_hour_fraction=0.5,
        )

        self.assertTrue(len(dis) >= 1)
        self.assertLessEqual(stats["planned_export_kwh"], 5.0 + 0.05)
        sc_10 = next((s for s in sc if s["date"] == "2026-11-18" and s["hour"] == 10), None)
        self.assertIsNotNone(sc_10)
        self.assertAlmostEqual(sc_10["consumption_kwh"], 0.25, delta=0.01)

    def test_compute_monthly_counter_from_stats_boundary_and_reset(self):
        """LTS monthly helper must read pre-month boundary state, handle mid-month reset via sum, and fallback cleanly."""
        from datetime import timezone
        from custom_components.ems.statistics import compute_monthly_counter_from_stats

        tz = timezone.utc
        month_start = datetime(2026, 11, 1, 0, 0, 0, tzinfo=tz)

        # Case 1: Boundary row on Oct 31 23:00 (end = Nov 01 00:00) + mid-month counter reset where `sum` still increments
        stats_rows = [
            {"start": datetime(2026, 10, 31, 22, 0, tzinfo=tz).timestamp(), "state": 1880.0, "sum": 500.0},
            {"start": datetime(2026, 10, 31, 23, 0, tzinfo=tz).timestamp(), "state": 1885.5, "sum": 505.5},
            {"start": datetime(2026, 11, 10, 12, 0, tzinfo=tz).timestamp(), "state": 1920.5, "sum": 540.5},
            # Inverter reset its lifetime state back to 10.0 while HA `sum` kept rising by +12.0 kWh
            {"start": datetime(2026, 11, 18, 10, 0, tzinfo=tz).timestamp(), "state": 10.0, "sum": 552.5},
        ]
        res = compute_monthly_counter_from_stats(stats_rows, month_start, tz)
        self.assertIsNotNone(res)
        self.assertEqual(res["baseline_source"], "lts_boundary")
        self.assertAlmostEqual(res["baseline_state"], 1885.5, delta=0.01)
        self.assertAlmostEqual(res["closed_hours_delta"], 47.0, delta=0.01)
        self.assertAlmostEqual(res["last_closed_state"], 10.0, delta=0.01)

        # Case 2: Partial month (no row prior to month_start)
        partial_rows = [
            {"start": datetime(2026, 11, 5, 10, 0, tzinfo=tz).timestamp(), "state": 1900.0, "sum": 520.0},
            {"start": datetime(2026, 11, 18, 10, 0, tzinfo=tz).timestamp(), "state": 1969.4, "sum": 589.4},
        ]
        res_partial = compute_monthly_counter_from_stats(partial_rows, month_start, tz)
        self.assertIsNotNone(res_partial)
        self.assertEqual(res_partial["baseline_source"], "lts_partial_month")
        self.assertAlmostEqual(res_partial["closed_hours_delta"], 69.4, delta=0.01)


    def test_no_expensive_evening_or_midday_grid_charge_before_cheaper_night(self):
        """Expensive midday/evening slots (13h @ 1.67, 14h @ 1.79, 21h @ 1.98) must not GRID_CHARGE when cheaper night (00h @ 1.30) follows."""
        config = DPConfig(
            min_sell_price=0.20,
            min_discharge_price=1.80,
            battery_max_discharge_power=9.0,
            battery_max_charge_power=11.0,
            battery_min_soc=12,
            battery_capacity=29.9,
            min_energy_to_discharge=0.5,
            battery_min_soc_evening=17.0,
            battery_min_soc_morning=12.0,
            min_arbitrage_profit=1.30,
            eta_charge=0.9338,
            eta_discharge=0.9338,
            tomorrow_is_forecast=True,
            max_daily_discharge_kwh=14.0,
            remaining_daily_discharge={"2026-11-24": 14.0, "2026-11-25": 14.0},
        )
        usable_capacity = 29.9 * 0.88
        current_usable = 13.46  # 57% SOC

        slots = [
            {"date": "2026-11-24", "hour": 13, "buy_price": 1.67, "sell_price": 1.47, "pv_kwh": 0.22, "consumption_kwh": 0.61},
            {"date": "2026-11-24", "hour": 14, "buy_price": 1.79, "sell_price": 1.59, "pv_kwh": 0.11, "consumption_kwh": 0.53},
            {"date": "2026-11-24", "hour": 16, "buy_price": 2.50, "sell_price": 1.87, "pv_kwh": 0.00, "consumption_kwh": 0.53},
            {"date": "2026-11-24", "hour": 19, "buy_price": 2.33, "sell_price": 1.70, "pv_kwh": 0.00, "consumption_kwh": 1.24},
            {"date": "2026-11-24", "hour": 21, "buy_price": 1.98, "sell_price": 1.35, "pv_kwh": 0.00, "consumption_kwh": 0.56},
            {"date": "2026-11-24", "hour": 22, "buy_price": 1.41, "sell_price": 1.21, "pv_kwh": 0.00, "consumption_kwh": 0.54},
            {"date": "2026-11-24", "hour": 23, "buy_price": 1.30, "sell_price": 1.10, "pv_kwh": 0.00, "consumption_kwh": 0.50},
            {"date": "2026-11-25", "hour": 0,  "buy_price": 1.30, "sell_price": 1.10, "pv_kwh": 0.00, "consumption_kwh": 0.50},
            {"date": "2026-11-25", "hour": 8,  "buy_price": 3.33, "sell_price": 2.70, "pv_kwh": 0.31, "consumption_kwh": 0.46},
            {"date": "2026-11-25", "hour": 15, "buy_price": 3.85, "sell_price": 3.22, "pv_kwh": 0.01, "consumption_kwh": 0.56},
            {"date": "2026-11-25", "hour": 19, "buy_price": 3.43, "sell_price": 2.80, "pv_kwh": 0.00, "consumption_kwh": 1.07},
        ]

        chg, dis, pvc, sc, pim, stats = run_unified_dp(
            slots=slots,
            current_usable=current_usable,
            usable_capacity=usable_capacity,
            cycle_cost=0.1254,
            terminal_value_per_kwh=1.4259,
            min_end_usable=3.81,
            config=config,
            remaining_hour_fraction=1.0,
        )

        chg_24 = [c for c in chg if c["date"] == "2026-11-24"]
        bad_hours = [c["hour"] for c in chg_24 if c["hour"] in (13, 14, 21)]
        self.assertEqual(bad_hours, [], f"Must NOT grid-charge at expensive 13h/14h/21h before cheaper night: got {chg_24}")




class _MockPriceState:
    """Minimal HA State stub for price parsing tests."""

    def __init__(self, entity_id: str, state: str, attributes: dict):
        self.entity_id = entity_id
        self.state = state
        self.attributes = attributes


class TestFixedTariffSupport(unittest.TestCase):
    """Tests for independent fixed/sensor buy & sell electricity tariff modes."""

    def setUp(self):
        from homeassistant.util import dt as dt_util

        self._orig_parse_datetime = getattr(dt_util, "parse_datetime", None)
        self._orig_as_local = getattr(dt_util, "as_local", None)
        if self._orig_parse_datetime is None:
            dt_util.parse_datetime = datetime.fromisoformat
        if self._orig_as_local is None:
            dt_util.as_local = lambda d: d

    def tearDown(self):
        from homeassistant.util import dt as dt_util

        if self._orig_parse_datetime is None and hasattr(dt_util, "parse_datetime"):
            delattr(dt_util, "parse_datetime")
        if self._orig_as_local is None and hasattr(dt_util, "as_local"):
            delattr(dt_util, "as_local")

    def _make_pstryk_state(self, entity_id: str, today_price: float | None, tomorrow_price: float | None):
        from datetime import timedelta
        from homeassistant.util import dt as dt_util

        today_date = dt_util.now().date()
        tomorrow_date = today_date + timedelta(days=1)
        attrs = {}
        if today_price is not None:
            attrs["price_today"] = [
                {"start": f"{today_date}T{h:02d}:00:00+00:00", "price": today_price}
                for h in range(24)
            ]
        if tomorrow_price is not None:
            attrs["price_tomorrow"] = [
                {"start": f"{tomorrow_date}T{h:02d}:00:00+00:00", "price": tomorrow_price}
                for h in range(24)
            ]
        return _MockPriceState(entity_id, str(today_price or 0.0), attrs)

    def _make_pradcast_state(self, entity_id: str, target_date, price_kwh: float):
        attrs = {
            "date": str(target_date),
            "prices": [{"hour": h, "price_kwh": price_kwh} for h in range(24)],
        }
        return _MockPriceState(entity_id, str(price_kwh), attrs)

    def test_both_fixed_with_zero_sell_ignores_pradcast_and_forecast_discount(self):
        from datetime import timedelta
        from homeassistant.util import dt as dt_util

        today = dt_util.now().date()
        tomorrow = today + timedelta(days=1)
        prad_td = self._make_pradcast_state("sensor.prad_today", today, 0.90)
        prad_tmr = self._make_pradcast_state("sensor.prad_tomorrow", tomorrow, 1.10)

        res = resolve_hourly_tariffs(
            buy_mode=PRICE_MODE_FIXED,
            buy_fixed=1.15,
            buy_state=None,
            sell_mode=PRICE_MODE_FIXED,
            sell_fixed=0.0,
            sell_state=None,
            prad_today_state=prad_td,
            prad_tomorrow_state=prad_tmr,
            distribution_fee_fallback=0.40,
        )

        self.assertEqual(res["buy_today"], [1.15] * 24)
        self.assertEqual(res["buy_tomorrow"], [1.15] * 24)
        self.assertEqual(res["sell_today"], [0.0] * 24)
        self.assertEqual(res["sell_tomorrow"], [0.0] * 24)
        self.assertTrue(res["price_tomorrow_has_data"])
        self.assertEqual(res["today_source"], "fixed")
        self.assertEqual(res["tomorrow_source"], "fixed")
        self.assertFalse(res["tomorrow_is_forecast"])

    def test_hybrid_fixed_buy_and_sensor_sell_with_pradcast_forecast(self):
        from datetime import timedelta
        from homeassistant.util import dt as dt_util

        today = dt_util.now().date()
        tomorrow = today + timedelta(days=1)
        sell_state = self._make_pstryk_state("sensor.pstryk_sell", today_price=0.80, tomorrow_price=None)
        prad_tmr = self._make_pradcast_state("sensor.prad_tomorrow", tomorrow, 1.00)

        res = resolve_hourly_tariffs(
            buy_mode=PRICE_MODE_FIXED,
            buy_fixed=1.20,
            buy_state=None,
            sell_mode=PRICE_MODE_SENSOR,
            sell_fixed=None,
            sell_state=sell_state,
            prad_today_state=None,
            prad_tomorrow_state=prad_tmr,
            distribution_fee_fallback=0.40,
        )

        # Fixed buy must remain untouched by PradCast tomorrow forecast
        self.assertEqual(res["buy_today"], [1.20] * 24)
        self.assertEqual(res["buy_tomorrow"], [1.20] * 24)
        # Sensor sell gets Pstryk today and PradCast * 1.23 tomorrow
        self.assertEqual(res["sell_today"], [0.80] * 24)
        self.assertEqual(res["sell_tomorrow"], [1.23] * 24)
        self.assertTrue(res["price_tomorrow_has_data"])
        self.assertEqual(res["tomorrow_source"], "pradcast_forecast")
        self.assertTrue(res["tomorrow_is_forecast"])

    def test_hybrid_sensor_buy_and_fixed_zero_sell_guards_missing_tomorrow(self):
        from datetime import timedelta
        from homeassistant.util import dt as dt_util

        today = dt_util.now().date()
        tomorrow = today + timedelta(days=1)

        # Case A: Buy sensor has today only (no tomorrow) -> must NOT mark tomorrow ready
        buy_today_only = self._make_pstryk_state("sensor.pstryk_buy", today_price=1.50, tomorrow_price=None)
        res_no_tmr = resolve_hourly_tariffs(
            buy_mode=PRICE_MODE_SENSOR,
            buy_fixed=None,
            buy_state=buy_today_only,
            sell_mode=PRICE_MODE_FIXED,
            sell_fixed=0.0,
            sell_state=None,
        )
        self.assertFalse(res_no_tmr["price_tomorrow_has_data"])
        self.assertEqual(res_no_tmr["sell_today"], [0.0] * 24)
        self.assertEqual(res_no_tmr["sell_tomorrow"], [0.0] * 24)

        # Case B: Buy sensor uses PradCast tomorrow while sell is fixed -> tomorrow ready, NO sell forecast discount
        prad_tmr = self._make_pradcast_state("sensor.prad_tomorrow", tomorrow, 1.00)
        res_with_prad = resolve_hourly_tariffs(
            buy_mode=PRICE_MODE_SENSOR,
            buy_fixed=None,
            buy_state=buy_today_only,
            sell_mode=PRICE_MODE_FIXED,
            sell_fixed=0.0,
            sell_state=None,
            prad_tomorrow_state=prad_tmr,
            distribution_fee_fallback=0.40,
        )
        self.assertTrue(res_with_prad["price_tomorrow_has_data"])
        self.assertEqual(res_with_prad["buy_tomorrow"], [1.63] * 24)
        self.assertEqual(res_with_prad["sell_tomorrow"], [0.0] * 24)
        self.assertFalse(res_with_prad["tomorrow_is_forecast"])

    def test_dp_fixed_buy_and_zero_sell_avoids_grid_charge_and_discharge(self):
        """With constant buy=1.20 and sell=0.00 across 48h, DP must neither grid-charge nor export."""
        config = DPConfig(
            min_sell_price=0.20,
            min_discharge_price=0.50,
            battery_max_discharge_power=5.0,
            battery_max_charge_power=5.0,
            battery_min_soc=15,
            battery_capacity=20.0,
            min_energy_to_discharge=0.5,
            battery_min_soc_evening=15.0,
            battery_min_soc_morning=15.0,
            min_arbitrage_profit=0.30,
            eta_charge=0.93,
            eta_discharge=0.93,
            tomorrow_is_forecast=False,
        )
        slots = []
        for day in ("2026-11-25", "2026-11-26"):
            for h in range(24):
                pv = 2.0 if 10 <= h <= 14 else 0.0
                slots.append({
                    "date": day,
                    "hour": h,
                    "buy_price": 1.20,
                    "sell_price": 0.0,
                    "pv_kwh": pv,
                    "consumption_kwh": 0.5,
                })

        chg, dis, pvc, sc, pim, stats = run_unified_dp(
            slots=slots,
            current_usable=8.0,
            usable_capacity=17.0,
            cycle_cost=0.10,
            terminal_value_per_kwh=1.20,
            min_end_usable=3.0,
            config=config,
            remaining_hour_fraction=1.0,
        )

        self.assertEqual(chg, [], f"Should never grid-charge on flat tariff, got {chg}")
        self.assertEqual(dis, [], f"Should never paid-discharge when sell=0.0, got {dis}")

    def test_dp_flat_tariff_low_soc_below_min_end_usable_stays_idle(self):
        """Even when current_usable < min_end_usable, flat buy=1.20 / sell=0.15 must NOT grid-charge."""
        config = DPConfig(
            min_sell_price=0.20,
            min_discharge_price=0.50,
            battery_max_discharge_power=6.5,
            battery_max_charge_power=6.5,
            battery_min_soc=15,
            battery_capacity=16.0,
            min_energy_to_discharge=0.5,
            battery_min_soc_evening=15.0,
            battery_min_soc_morning=15.0,
            min_arbitrage_profit=0.30,
            eta_charge=0.93,
            eta_discharge=0.93,
            tomorrow_is_forecast=False,
        )
        slots = []
        for day, start_h in (("2026-11-25", 9), ("2026-11-26", 0)):
            for h in range(start_h, 24):
                slots.append({
                    "date": day,
                    "hour": h,
                    "buy_price": 1.20,
                    "sell_price": 0.15,
                    "pv_kwh": 0.16 if h == 9 else 0.05,
                    "consumption_kwh": 0.40,
                })

        chg, dis, pvc, sc, pim, stats = run_unified_dp(
            slots=slots,
            current_usable=0.48,  # 18% SOC < 28% min_end_usable
            usable_capacity=13.6,
            cycle_cost=0.109375,
            terminal_value_per_kwh=1.309375,
            min_end_usable=2.08,  # 28% SOC reserve target
            config=config,
            remaining_hour_fraction=0.25,
        )

        self.assertEqual(chg, [], f"Flat tariff must stay idle/SOL instead of grid-charging for reserve, got {chg}")
        self.assertEqual(dis, [], f"Should not export when sell=0.15 < min_sell_price, got {dis}")

    def test_dp_flat_tariff_uses_pv_charged_energy_for_self_consumption(self):
        """On flat buy=1.20 / sell=0.15, battery must charge from PV surplus and then self-consume for house load."""
        config = DPConfig(
            min_sell_price=0.20,
            min_discharge_price=0.50,
            battery_max_discharge_power=6.5,
            battery_max_charge_power=6.5,
            battery_min_soc=15,
            battery_capacity=16.0,
            min_energy_to_discharge=0.5,
            battery_min_soc_evening=15.0,
            battery_min_soc_morning=15.0,
            min_arbitrage_profit=0.30,
            eta_charge=0.93,
            eta_discharge=0.93,
            tomorrow_is_forecast=False,
        )
        slots = [
            {"date": "2026-11-25", "hour": 10, "buy_price": 1.20, "sell_price": 0.15, "pv_kwh": 2.0, "consumption_kwh": 0.3},
            {"date": "2026-11-25", "hour": 11, "buy_price": 1.20, "sell_price": 0.15, "pv_kwh": 0.0, "consumption_kwh": 0.8},
            {"date": "2026-11-25", "hour": 12, "buy_price": 1.20, "sell_price": 0.15, "pv_kwh": 0.0, "consumption_kwh": 0.8},
            {"date": "2026-11-25", "hour": 13, "buy_price": 1.20, "sell_price": 0.15, "pv_kwh": 0.0, "consumption_kwh": 0.8},
        ]
        cycle_cost = 0.109375
        flat_terminal = max(config.min_sell_price, round(1.20 * config.eta_discharge - cycle_cost - 0.02, 4))

        chg, dis, pvc, sc, pim, stats = run_unified_dp(
            slots=slots,
            current_usable=1.12,  # 22% SOC
            usable_capacity=13.6,
            cycle_cost=cycle_cost,
            terminal_value_per_kwh=flat_terminal,
            min_end_usable=0.0,
            config=config,
            remaining_hour_fraction=1.0,
        )

        self.assertEqual(chg, [])
        self.assertEqual(dis, [])
        self.assertTrue(len(pvc) >= 1, f"Expected PV charge at 10h, got {pvc}")
        self.assertTrue(len(sc) >= 1, f"Expected self-consumption discharge in 11h-13h, got {sc}")

    def test_partial_slot0_does_not_starve_next_peak_hour_daily_budget(self):
        """At 15:54 (remaining_hour_fraction=0.10) with 6.84 kWh daily budget left, 16:00 must still sell remaining budget."""
        config = DPConfig(
            min_sell_price=0.10,
            min_discharge_price=1.80,
            battery_max_discharge_power=8.0,
            battery_max_charge_power=11.0,
            battery_min_soc=15,
            battery_capacity=29.9,
            min_energy_to_discharge=0.5,
            battery_min_soc_evening=15.0,
            battery_min_soc_morning=15.0,
            min_arbitrage_profit=1.0,
            eta_charge=0.93,
            eta_discharge=0.93,
            tomorrow_is_forecast=False,
            max_daily_discharge_kwh=14.0,
            remaining_daily_discharge={"2026-11-25": 6.84},
        )
        slots = [
            {"date": "2026-11-25", "hour": 15, "buy_price": 4.60, "sell_price": 3.973, "pv_kwh": 0.0, "consumption_kwh": 0.5},
            {"date": "2026-11-25", "hour": 16, "buy_price": 4.60, "sell_price": 3.970, "pv_kwh": 0.0, "consumption_kwh": 0.8},
            {"date": "2026-11-25", "hour": 17, "buy_price": 3.68, "sell_price": 3.050, "pv_kwh": 0.0, "consumption_kwh": 0.6},
            {"date": "2026-11-25", "hour": 20, "buy_price": 4.33, "sell_price": 3.700, "pv_kwh": 0.0, "consumption_kwh": 0.8},
            {"date": "2026-11-25", "hour": 23, "buy_price": 1.39, "sell_price": 1.190, "pv_kwh": 0.0, "consumption_kwh": 0.5},
        ]
        chg, dis, pvc, sc, pim, stats = run_unified_dp(
            slots=slots,
            current_usable=18.2,  # ~76% SOC
            usable_capacity=25.4,
            cycle_cost=0.10,
            terminal_value_per_kwh=1.49,
            min_end_usable=1.0,
            config=config,
            remaining_hour_fraction=0.10,
        )

        dis_hours = [d["hour"] for d in dis]
        self.assertIn(15, dis_hours, f"Expected 15h partial discharge, got {dis}")
        self.assertIn(16, dis_hours, f"Expected 16h to sell remaining daily budget (~6 kWh), got {dis}")

    def test_no_low_spread_discharge_before_subsequent_grid_charge(self):
        """Selling at 15:00 (2.10 PLN) and re-buying at 04:00 (1.335 PLN) has spread < min_arbitrage_profit=1.30 and must be blocked."""
        config = DPConfig(
            min_sell_price=0.04,
            min_discharge_price=1.80,
            battery_max_discharge_power=8.0,
            battery_max_charge_power=11.0,
            battery_min_soc=11,
            battery_capacity=29.9,
            min_energy_to_discharge=0.5,
            battery_min_soc_evening=17.0,
            battery_min_soc_morning=11.0,
            min_arbitrage_profit=1.30,
            eta_charge=0.9338,
            eta_discharge=0.9338,
            tomorrow_is_forecast=False,
        )
        slots = [
            {"date": "2026-11-26", "hour": 14, "buy_price": 2.14, "sell_price": 1.94, "pv_kwh": 0.06, "consumption_kwh": 0.43},
            {"date": "2026-11-26", "hour": 15, "buy_price": 2.73, "sell_price": 2.102, "pv_kwh": 0.01, "consumption_kwh": 0.37},
            {"date": "2026-11-26", "hour": 16, "buy_price": 2.63, "sell_price": 2.001, "pv_kwh": 0.00, "consumption_kwh": 0.64},
            {"date": "2026-11-26", "hour": 19, "buy_price": 2.54, "sell_price": 1.907, "pv_kwh": 0.00, "consumption_kwh": 1.10},
            {"date": "2026-11-26", "hour": 23, "buy_price": 1.344, "sell_price": 1.144, "pv_kwh": 0.00, "consumption_kwh": 0.56},
            {"date": "2026-11-27", "hour": 4, "buy_price": 1.335, "sell_price": 1.135, "pv_kwh": 0.00, "consumption_kwh": 0.51},
            {"date": "2026-11-27", "hour": 15, "buy_price": 2.80, "sell_price": 2.05, "pv_kwh": 0.00, "consumption_kwh": 1.50},
            {"date": "2026-11-27", "hour": 18, "buy_price": 2.70, "sell_price": 1.95, "pv_kwh": 0.00, "consumption_kwh": 2.00},
            {"date": "2026-11-27", "hour": 19, "buy_price": 2.60, "sell_price": 1.90, "pv_kwh": 0.00, "consumption_kwh": 2.00},
        ]
        chg, dis, pvc, sc, pim, stats = run_unified_dp(
            slots=slots,
            current_usable=12.0,  # ~51% SOC
            usable_capacity=26.6,
            cycle_cost=0.1254,
            terminal_value_per_kwh=1.46,
            min_end_usable=2.0,
            config=config,
            remaining_hour_fraction=1.0,
        )

        dis_26 = [d for d in dis if d["date"] == "2026-11-26"]
        self.assertEqual(dis_26, [], f"Must NOT sell on 2026-11-26 when replaced by 04h grid-charge with spread < 1.30, got {dis_26}")

    def test_no_low_spread_discharge_after_prior_grid_charge(self):
        """Charging at 03:00 (1.306 PLN) and selling at 08:00 (2.797 PLN) has spread 1.09 < 1.30 and must be blocked."""
        config = DPConfig(
            min_sell_price=0.04,
            min_discharge_price=1.80,
            battery_max_discharge_power=8.0,
            battery_max_charge_power=11.0,
            battery_min_soc=11,
            battery_capacity=29.9,
            min_energy_to_discharge=0.5,
            battery_min_soc_evening=17.0,
            battery_min_soc_morning=11.0,
            min_arbitrage_profit=1.30,
            eta_charge=0.9338,
            eta_discharge=0.9338,
            tomorrow_is_forecast=False,
        )
        slots = [
            {"date": "2026-11-27", "hour": 2, "buy_price": 1.318, "sell_price": 1.119, "pv_kwh": 0.0, "consumption_kwh": 0.46},
            {"date": "2026-11-27", "hour": 3, "buy_price": 1.306, "sell_price": 1.106, "pv_kwh": 0.0, "consumption_kwh": 0.57},
            {"date": "2026-11-27", "hour": 7, "buy_price": 3.038, "sell_price": 2.408, "pv_kwh": 0.04, "consumption_kwh": 0.76},
            {"date": "2026-11-27", "hour": 8, "buy_price": 3.427, "sell_price": 2.797, "pv_kwh": 0.19, "consumption_kwh": 0.51},
            {"date": "2026-11-27", "hour": 15, "buy_price": 2.587, "sell_price": 1.957, "pv_kwh": 0.01, "consumption_kwh": 1.50},
            {"date": "2026-11-27", "hour": 16, "buy_price": 2.624, "sell_price": 1.994, "pv_kwh": 0.00, "consumption_kwh": 1.50},
            {"date": "2026-11-27", "hour": 17, "buy_price": 2.629, "sell_price": 1.999, "pv_kwh": 0.00, "consumption_kwh": 1.50},
            {"date": "2026-11-27", "hour": 18, "buy_price": 2.566, "sell_price": 1.935, "pv_kwh": 0.00, "consumption_kwh": 1.50},
        ]
        chg, dis, pvc, sc, pim, stats = run_unified_dp(
            slots=slots,
            current_usable=7.0,
            usable_capacity=26.6,
            cycle_cost=0.1254,
            terminal_value_per_kwh=1.43,
            min_end_usable=2.0,
            config=config,
            remaining_hour_fraction=1.0,
        )

        self.assertEqual(dis, [], f"Must NOT sell at 08:00 (2.797) after 03:00 grid-charge (1.306) when spread < 1.30, got {dis}")


    def test_substep_pv_deficit_at_expensive_hour_uses_self_consume(self):
        """Sub-step PV deficit (e.g. 0.04 kWh at 11:00 @ 2.67 PLN) must stay in SELF_CONSUME, not IDLE."""
        cfg = DPConfig(
            battery_capacity=29.8,
            battery_min_soc=11.0,
            battery_min_soc_evening=17.0,
            battery_min_soc_morning=11.0,
            battery_max_charge_power=6.6,
            battery_max_discharge_power=6.6,
            min_sell_price=0.04,
            min_discharge_price=1.80,
            min_arbitrage_profit=1.30,
            eta_charge=0.9338,
            eta_discharge=0.9338,
        )
        buys = [1.43, 1.39, 1.32, 1.306, 1.31, 1.43, 2.38, 3.04, 3.427, 3.23, 2.78, 2.67, 2.67, 2.53, 2.38, 2.59, 2.62, 2.63, 2.57, 2.43, 2.28, 2.14, 1.56, 1.37]
        sells = [1.23, 1.19, 1.12, 1.106, 1.11, 1.23, 1.75, 2.41, 2.797, 2.60, 2.15, 2.04, 2.04, 2.33, 2.18, 1.96, 1.99, 2.00, 1.94, 1.79, 1.65, 1.51, 1.36, 1.17]
        slots = [
            {
                "date": "2026-11-27",
                "hour": h,
                "buy_price": buys[h],
                "sell_price": sells[h],
                "pv_kwh": (0.36 if h == 11 else (0.20 if 8 <= h <= 13 else 0.0)),
                "consumption_kwh": (0.40 if h == 11 else 0.55),
                "ev_kwh": 0.0,
                "planned_boiler_kwh": 0.0,
            }
            for h in range(24)
        ]
        chg, dis, pvc, sc, pim, summary = run_unified_dp(
            slots=slots,
            current_usable=29.8 * (0.36 - 0.11),
            usable_capacity=29.8 * 0.89,
            cycle_cost=0.1254,
            terminal_value_per_kwh=1.50,
            min_end_usable=29.8 * (0.27 - 0.11),
            config=cfg,
        )
        sc_hours = {s["hour"] for s in sc}
        self.assertIn(11, sc_hours, "Hour 11 (pv=0.36, cons=0.40, buy=2.67) must use SELF_CONSUME, not IDLE")


    def test_cheap_day_precharge_charges_for_upcoming_weekdays_and_allows_monday_self_consume(self):
        """Sunday cheap buy (0.80) precharges toward target SOC for Tue/Wed without blocking Monday self-consume."""
        cfg = DPConfig(
            battery_capacity=29.8,
            battery_min_soc=11.0,
            battery_min_soc_evening=17.0,
            battery_min_soc_morning=11.0,
            battery_max_charge_power=6.6,
            battery_max_discharge_power=6.6,
            min_sell_price=0.04,
            min_discharge_price=1.80,
            min_arbitrage_profit=1.30,
            eta_charge=0.9338,
            eta_discharge=0.9338,
            precharge_target_usable=29.8 * (0.95 - 0.11),
            precharge_max_buy_cost=1.20,  # e.g. Tue/Wed expected min buy 1.45 - 0.25 saving
        )
        # Sunday 14:00..23:00 (14:00 is cheapest @ 0.80) + Monday 00:00..23:00
        slots = []
        for h in range(14, 24):
            buy = 0.80 if h == 14 else 1.05
            slots.append({
                "date": "2026-11-29",
                "hour": h,
                "buy_price": buy,
                "sell_price": buy - 0.20,
                "pv_kwh": 0.0,
                "consumption_kwh": 0.50,
                "ev_kwh": 0.0,
                "planned_boiler_kwh": 0.0,
            })
        for h in range(0, 24):
            buy = 1.07 if h < 6 or h >= 22 else 2.50
            sell = 0.87 if h < 6 or h >= 22 else 1.90
            slots.append({
                "date": "2026-11-30",
                "hour": h,
                "buy_price": buy,
                "sell_price": sell,
                "pv_kwh": 0.0,
                "consumption_kwh": 0.50,
                "ev_kwh": 0.0,
                "planned_boiler_kwh": 0.0,
            })

        chg, dis, pvc, sc, pim, summary = run_unified_dp(
            slots=slots,
            current_usable=29.8 * (0.30 - 0.11),
            usable_capacity=29.8 * 0.89,
            cycle_cost=0.1254,
            terminal_value_per_kwh=1.45 * 0.9338,
            min_end_usable=3.0,
            config=cfg,
        )
        # Must precharge significantly at Sunday 14:00 (0.80 PLN), way beyond Monday-only deficit
        chg_14 = next((c for c in chg if c["date"] == "2026-11-29" and c["hour"] == 14), None)
        self.assertIsNotNone(chg_14)
        self.assertGreater(chg_14["planned_energy_kwh"], 6.0)
        # Must NOT block Monday daytime self-consumption (06:00..21:00 @ 2.50 PLN)
        mon_sc_hours = {s["hour"] for s in sc if s["date"] == "2026-11-30"}
        self.assertIn(12, mon_sc_hours)
        self.assertIn(18, mon_sc_hours)
        # Must NOT dump to grid below min_arbitrage_profit=1.30
        self.assertEqual(dis, [])

    def test_storage_weekday_price_history_median(self):
        """EmsScheduleStorage records confirmed daily min buy and computes conservative weekday median."""
        import sys
        import types
        from unittest.mock import MagicMock, patch
        ha_helpers = types.ModuleType("homeassistant.helpers")
        ha_storage = types.ModuleType("homeassistant.helpers.storage")
        ha_storage.Store = MagicMock()
        with patch.dict(sys.modules, {"homeassistant.helpers": ha_helpers, "homeassistant.helpers.storage": ha_storage}):
            from custom_components.ems.storage import EmsScheduleStorage

        st = EmsScheduleStorage(MagicMock(), "test_entry")
        # Record 3 Tuesdays (weekday=1) and 3 Wednesdays (weekday=2)
        self.assertTrue(st.record_daily_min_price("2026-11-10", [1.25] * 24))
        self.assertTrue(st.record_daily_min_price("2026-11-17", [1.35] * 24))
        self.assertTrue(st.record_daily_min_price("2026-11-24", [1.30] * 24))
        self.assertTrue(st.record_daily_min_price("2026-11-11", [1.40] * 24))
        self.assertTrue(st.record_daily_min_price("2026-11-18", [1.45] * 24))
        self.assertTrue(st.record_daily_min_price("2026-11-25", [1.50] * 24))
        # Idempotent re-record returns False
        self.assertFalse(st.record_daily_min_price("2026-11-24", [1.30] * 24))

        # Median of Tue=[1.25, 1.30, 1.35]=1.30, Wed=[1.40, 1.45, 1.50]=1.45 -> min=1.30
        exp = st.get_expected_weekday_min_buy([1, 2], stats_days=28, ref_date_str="2026-11-29")
        self.assertEqual(exp, 1.30)
        stats = st.get_weekday_price_stats(stats_days=28, ref_date_str="2026-11-29")
        self.assertEqual(stats["weekday_medians"]["Tue"], 1.30)
        self.assertEqual(stats["weekday_medians"]["Wed"], 1.45)
        self.assertEqual(stats["weekday_sample_counts"]["Tue"], 3)
        self.assertEqual(stats["recorded_dates_count"], 6)


    def test_prior_grid_charge_price_blocks_low_spread_discharge_after_charge_finished(self):
        """Even after GRID_CHARGE slot passed into history, prior_grid_charge_buy_price blocks low-spread export."""
        cfg = DPConfig(
            battery_capacity=29.8,
            battery_min_soc=11.0,
            battery_min_soc_evening=17.0,
            battery_min_soc_morning=11.0,
            battery_max_charge_power=6.6,
            battery_max_discharge_power=6.6,
            min_sell_price=0.04,
            min_discharge_price=1.80,
            min_arbitrage_profit=2.00,
            eta_charge=0.9338,
            eta_discharge=0.9338,
            prior_grid_charge_buy_price=0.80,
        )
        buys = [1.07, 1.09, 1.07, 1.10, 1.13, 1.06, 2.03, 2.30, 2.42, 2.28, 2.15, 2.10, 2.14, 1.87, 2.08, 2.52, 2.49, 2.51, 2.45, 2.43, 2.61, 2.16, 1.44, 1.29]
        sells = [0.87, 0.89, 0.87, 0.90, 0.93, 0.86, 1.40, 1.67, 1.79, 1.65, 1.52, 1.47, 1.51, 1.67, 1.88, 1.89, 1.86, 1.88, 1.82, 1.80, 1.98, 1.53, 1.24, 1.09]
        slots = [
            {
                "date": "2026-11-30",
                "hour": h,
                "buy_price": buys[h],
                "sell_price": sells[h],
                "pv_kwh": 0.0,
                "consumption_kwh": 0.55,
                "ev_kwh": 0.0,
                "planned_boiler_kwh": 0.0,
            }
            for h in range(24)
        ]
        chg, dis, pvc, sc, pim, summary = run_unified_dp(
            slots=slots,
            current_usable=29.8 * (0.98 - 0.11),
            usable_capacity=29.8 * 0.89,
            cycle_cost=0.1254,
            terminal_value_per_kwh=1.10,
            min_end_usable=3.0,
            config=cfg,
        )
        self.assertEqual(dis, [], "Prior grid-charge @ 0.80 must block sell @ 1.89/1.98 when min_arbitrage_profit=2.00")


    def test_weighted_grid_charge_price_updates_by_soc_delta(self):
        """Weighted-average grid-charge price must account for SOC delta in both directions."""
        import sys
        import types
        from datetime import datetime, timezone
        from unittest.mock import MagicMock, patch
        ha_helpers = types.ModuleType("homeassistant.helpers")
        ha_storage = types.ModuleType("homeassistant.helpers.storage")
        ha_storage.Store = MagicMock()
        with patch.dict(sys.modules, {"homeassistant.helpers": ha_helpers, "homeassistant.helpers.storage": ha_storage}):
            from custom_components.ems.storage import EmsScheduleStorage

        st = EmsScheduleStorage(MagicMock(), "test_entry")
        t0 = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
        t1 = datetime(2026, 11, 29, 14, 0, tzinfo=timezone.utc)
        t2 = datetime(2026, 11, 29, 15, 0, tzinfo=timezone.utc)

        # 80% charged above min_soc=11% (to 91%) @ 2.00 PLN
        st.update_grid_charge_price(True, 2.00, 91.0, 11.0, t0)
        self.assertEqual(st.last_grid_charge_price, 2.00)
        # +1% charged (to 92%) @ 0.50 PLN -> (80*2.00 + 1*0.50)/81 = 1.9815
        st.update_grid_charge_price(True, 0.50, 92.0, 11.0, t1)
        self.assertAlmostEqual(st.last_grid_charge_price, 1.9815, places=4)
        # Discharge down to min_soc+1% resets tracked price
        st.update_grid_charge_price(False, None, 12.0, 11.0, t2)
        self.assertIsNone(st.last_grid_charge_price)


    def test_no_self_consume_when_grid_buy_below_stored_gc_cost(self):
        """With prior_grid_charge_buy_price=0.80 (stored cost ~1.04), evening buy=0.88..1.01 must stay IDLE."""
        cfg = DPConfig(
            battery_capacity=29.8,
            battery_min_soc=11.0,
            battery_min_soc_evening=17.0,
            battery_min_soc_morning=11.0,
            battery_max_charge_power=6.6,
            battery_max_discharge_power=6.6,
            min_sell_price=0.04,
            min_discharge_price=1.80,
            min_arbitrage_profit=2.00,
            eta_charge=0.9338,
            eta_discharge=0.9338,
            prior_grid_charge_buy_price=0.80,
        )
        slots = [
            {"date": "2026-11-29", "hour": 19, "buy_price": 0.88, "sell_price": 0.68, "pv_kwh": 0.0, "consumption_kwh": 0.8, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-11-29", "hour": 20, "buy_price": 0.95, "sell_price": 0.75, "pv_kwh": 0.0, "consumption_kwh": 0.8, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-11-29", "hour": 22, "buy_price": 1.01, "sell_price": 0.81, "pv_kwh": 0.0, "consumption_kwh": 0.8, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-11-30", "hour": 8, "buy_price": 2.42, "sell_price": 1.79, "pv_kwh": 0.0, "consumption_kwh": 0.8, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
        ]
        chg, dis, pvc, sc, pim, summary = run_unified_dp(
            slots=slots,
            current_usable=29.8 * (0.98 - 0.11),
            usable_capacity=29.8 * 0.89,
            cycle_cost=0.1254,
            terminal_value_per_kwh=1.00,
            min_end_usable=3.0,
            config=cfg,
        )
        sc_hours = {(s["date"], s["hour"]) for s in sc}
        self.assertNotIn(("2026-11-29", 19), sc_hours)
        self.assertNotIn(("2026-11-29", 20), sc_hours)
        self.assertNotIn(("2026-11-29", 22), sc_hours)
        self.assertIn(("2026-11-30", 8), sc_hours)


    def test_self_consume_unlocks_before_negative_buy_even_with_prior_gc(self):
        """With prior_grid_charge=0.80, upcoming negative buy (-0.20) must unlock SELF_CONSUME at 0.88 to free space."""
        cfg = DPConfig(
            battery_capacity=29.8,
            battery_min_soc=11.0,
            battery_min_soc_evening=17.0,
            battery_min_soc_morning=11.0,
            battery_max_charge_power=6.6,
            battery_max_discharge_power=6.6,
            min_sell_price=0.04,
            min_discharge_price=1.80,
            min_arbitrage_profit=2.00,
            eta_charge=0.9338,
            eta_discharge=0.9338,
            prior_grid_charge_buy_price=0.80,
        )
        slots = [
            {"date": "2026-11-29", "hour": 19, "buy_price": 0.88, "sell_price": 0.68, "pv_kwh": 0.0, "consumption_kwh": 1.0, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-11-29", "hour": 20, "buy_price": -0.20, "sell_price": -0.30, "pv_kwh": 0.0, "consumption_kwh": 0.5, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-11-30", "hour": 8, "buy_price": 2.42, "sell_price": 1.79, "pv_kwh": 0.0, "consumption_kwh": 0.8, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
        ]
        chg, dis, pvc, sc, pim, summary = run_unified_dp(
            slots=slots,
            current_usable=29.8 * (0.98 - 0.11),
            usable_capacity=29.8 * 0.89,
            cycle_cost=0.1254,
            terminal_value_per_kwh=1.00,
            min_end_usable=3.0,
            config=cfg,
        )
        sc_hours = {(s["date"], s["hour"]) for s in sc}
        self.assertIn(("2026-11-29", 19), sc_hours, "Hour 19 @ 0.88 must self-consume to free space for -0.20 at hour 20")

    def test_self_consume_stays_idle_when_future_delta_below_losses(self):
        """With prior=0.80 and future_min=0.70 (stored_cost=0.928), hour 19 @ 0.88 must still stay IDLE."""
        cfg = DPConfig(
            battery_capacity=29.8,
            battery_min_soc=11.0,
            battery_min_soc_evening=17.0,
            battery_min_soc_morning=11.0,
            battery_max_charge_power=6.6,
            battery_max_discharge_power=6.6,
            min_sell_price=0.04,
            min_discharge_price=1.80,
            min_arbitrage_profit=2.00,
            eta_charge=0.9338,
            eta_discharge=0.9338,
            prior_grid_charge_buy_price=0.80,
        )
        slots = [
            {"date": "2026-11-29", "hour": 19, "buy_price": 0.88, "sell_price": 0.68, "pv_kwh": 0.0, "consumption_kwh": 1.0, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-11-29", "hour": 20, "buy_price": 0.70, "sell_price": 0.50, "pv_kwh": 0.0, "consumption_kwh": 0.5, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-11-30", "hour": 8, "buy_price": 2.42, "sell_price": 1.79, "pv_kwh": 0.0, "consumption_kwh": 0.8, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
        ]
        chg, dis, pvc, sc, pim, summary = run_unified_dp(
            slots=slots,
            current_usable=29.8 * (0.98 - 0.11),
            usable_capacity=29.8 * 0.89,
            cycle_cost=0.1254,
            terminal_value_per_kwh=1.00,
            min_end_usable=3.0,
            config=cfg,
        )
        sc_hours = {(s["date"], s["hour"]) for s in sc}
        self.assertNotIn(("2026-11-29", 19), sc_hours, "Hour 19 @ 0.88 <= future stored cost 0.928 must stay IDLE")


    def test_zero_pv_deficit_with_solar_at_expensive_hour_uses_self_consume(self):
        """When pv == cons (0.47 == 0.47) during an expensive hour (1.87 PLN), keep NORMAL (SELF_CONSUME), not IDLE."""
        cfg = DPConfig(
            battery_capacity=29.8,
            battery_min_soc=11.0,
            battery_min_soc_evening=17.0,
            battery_min_soc_morning=11.0,
            battery_max_charge_power=6.6,
            battery_max_discharge_power=6.6,
            min_sell_price=0.04,
            min_discharge_price=1.80,
            min_arbitrage_profit=2.00,
            eta_charge=0.9338,
            eta_discharge=0.9338,
            prior_grid_charge_buy_price=0.80,
        )
        slots = [
            {"date": "2026-11-30", "hour": 13, "buy_price": 1.871, "sell_price": 1.671, "pv_kwh": 0.47, "consumption_kwh": 0.47, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-11-30", "hour": 14, "buy_price": 2.079, "sell_price": 1.879, "pv_kwh": 0.13, "consumption_kwh": 0.41, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
        ]
        chg, dis, pvc, sc, pim, summary = run_unified_dp(
            slots=slots,
            current_usable=29.8 * (0.85 - 0.11),
            usable_capacity=29.8 * 0.89,
            cycle_cost=0.1254,
            terminal_value_per_kwh=1.00,
            min_end_usable=3.0,
            config=cfg,
        )
        sc_hours = {s["hour"] for s in sc}
        self.assertIn(13, sc_hours, "Hour 13 (pv=0.47, cons=0.47, buy=1.871) must stay in SELF_CONSUME (NORMAL)")


    def test_near_zero_pv_surplus_at_expensive_hour_uses_self_consume(self):
        """When pv=0.61, cons=0.60 (+0.01 kWh micro-surplus) at 13:00 @ 1.506 PLN, keep NORMAL, not IDLE."""
        cfg = DPConfig(
            battery_capacity=29.8,
            battery_min_soc=11.0,
            battery_min_soc_evening=17.0,
            battery_min_soc_morning=11.0,
            battery_max_charge_power=6.6,
            battery_max_discharge_power=6.6,
            min_sell_price=0.04,
            min_discharge_price=1.80,
            min_arbitrage_profit=2.00,
            eta_charge=0.9338,
            eta_discharge=0.9338,
            prior_grid_charge_buy_price=0.80,
        )
        slots = [
            {"date": "2026-12-01", "hour": 13, "buy_price": 1.506, "sell_price": 1.110, "pv_kwh": 0.61, "consumption_kwh": 0.60, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-12-01", "hour": 14, "buy_price": 2.240, "sell_price": 1.734, "pv_kwh": 0.20, "consumption_kwh": 0.56, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
        ]
        chg, dis, pvc, sc, pim, summary = run_unified_dp(
            slots=slots,
            current_usable=29.8 * (0.49 - 0.11),
            usable_capacity=29.8 * 0.89,
            cycle_cost=0.1254,
            terminal_value_per_kwh=1.00,
            min_end_usable=3.0,
            config=cfg,
        )
        sc_hours = {s["hour"] for s in sc}
        pvc_hours = {p["hour"] for p in pvc}
        self.assertTrue(13 in sc_hours or 13 in pvc_hours, "Hour 13 (pv=0.61, cons=0.60, buy=1.506) must be NORMAL, not IDLE")


    def test_pv_surplus_stored_and_sold_at_peak_despite_prior_grid_charge(self):
        """Solar PV surplus (09:00-12:00 @ 1.00-1.60) should charge battery and sell at 15:00 @ 2.34 even with prior_gc=0.80."""
        cfg = DPConfig(
            battery_capacity=29.8,
            battery_min_soc=11.0,
            battery_min_soc_evening=17.0,
            battery_min_soc_morning=11.0,
            battery_max_charge_power=6.6,
            battery_max_discharge_power=6.6,
            min_sell_price=0.04,
            min_discharge_price=1.80,
            min_arbitrage_profit=2.00,
            eta_charge=0.9338,
            eta_discharge=0.9338,
            prior_grid_charge_buy_price=0.80,
        )
        slots = [
            {"date": "2026-12-01", "hour": 9, "buy_price": 2.25, "sell_price": 1.62, "pv_kwh": 0.72, "consumption_kwh": 0.53, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-12-01", "hour": 10, "buy_price": 2.03, "sell_price": 1.19, "pv_kwh": 1.03, "consumption_kwh": 0.50, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-12-01", "hour": 11, "buy_price": 1.94, "sell_price": 1.12, "pv_kwh": 1.20, "consumption_kwh": 0.46, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-12-01", "hour": 12, "buy_price": 1.80, "sell_price": 0.99, "pv_kwh": 1.06, "consumption_kwh": 0.61, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-12-01", "hour": 15, "buy_price": 2.97, "sell_price": 2.34, "pv_kwh": 0.0, "consumption_kwh": 0.40, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
        ] + [
            {"date": "2026-12-01", "hour": h, "buy_price": 2.60, "sell_price": 1.90, "pv_kwh": 0.0, "consumption_kwh": 0.85, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0}
            for h in range(16, 24)
        ]
        chg, dis, pvc, sc, pim, summary = run_unified_dp(
            slots=slots,
            current_usable=29.8 * (0.49 - 0.11),
            usable_capacity=29.8 * 0.89,
            cycle_cost=0.1254,
            terminal_value_per_kwh=1.00,
            min_end_usable=3.0,
            config=cfg,
        )
        pvc_hours = {p["hour"] for p in pvc}
        dis_15 = next((d for d in dis if d["hour"] == 15), None)
        self.assertTrue(len(pvc_hours) >= 2, f"Expected PV_CHARGE in morning/midday, got {pvc_hours}")
        self.assertIsNotNone(dis_15, "Expected 15:00 @ 2.34 to export the stored solar surplus")
        self.assertLessEqual(dis_15["planned_export_kwh"], 2.1, "Export at 15:00 must be capped to solar surplus, not grid-charged reserve")


    def test_extract_daily_min_prices_from_stats_groups_by_date(self):
        """Recorder hourly stats extraction groups past dates (>=12h) and skips today."""
        from datetime import timezone
        from custom_components.ems.statistics import _extract_daily_min_prices_from_stats

        # 2026-11-28 (14 hours) + 2026-11-29 (10 hours -> skipped) + 2026-11-30 (today -> skipped)
        rows = [
            {"start": 1795824000 + h * 3600, "min": 0.90 + (0.05 if h != 3 else -0.15)}
            for h in range(14)
        ] + [
            {"start": 1795910400 + h * 3600, "mean": 0.80}
            for h in range(10)
        ] + [
            {"start": 1795996800 + h * 3600, "min": 1.10}
            for h in range(14)
        ]
        res = _extract_daily_min_prices_from_stats(rows, timezone.utc, "2026-11-30")
        self.assertEqual(res, {"2026-11-28": 0.75})


    def test_winter_preservation_charges_to_storage_soc_on_flat_tariff(self):
        """On flat tariff (buy=1.20, sell=0.15), preservation_floor_usable=50% charges from 20% to 50%."""
        cfg = DPConfig(
            battery_capacity=16.3,
            battery_min_soc=12.0,
            battery_min_soc_evening=50.0,
            battery_min_soc_morning=50.0,
            battery_max_charge_power=6.6,
            battery_max_discharge_power=6.6,
            min_sell_price=0.04,
            min_discharge_price=0.60,
            min_arbitrage_profit=0.70,
            eta_charge=0.94,
            eta_discharge=0.94,
            preservation_floor_usable=16.3 * (0.50 - 0.12),
        )
        slots = [
            {"date": "2026-12-03", "hour": h, "buy_price": 1.20, "sell_price": 0.15, "pv_kwh": 0.0, "consumption_kwh": 0.5, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0}
            for h in range(24)
        ]
        chg, dis, pvc, sc, pim, summary = run_unified_dp(
            slots=slots,
            current_usable=16.3 * (0.20 - 0.12),
            usable_capacity=16.3 * 0.88,
            cycle_cost=0.076,
            terminal_value_per_kwh=1.276,
            min_end_usable=0.0,
            config=cfg,
        )
        self.assertGreater(summary["planned_grid_charge_kwh"], 4.0)
        self.assertGreaterEqual(summary["end_usable_kwh"], 16.3 * (0.50 - 0.12) - 0.15)
        self.assertEqual(dis, [])

    def test_winter_preservation_balancing_timer_and_reset(self):
        """EmsScheduleStorage tracks last_full_soc_ts and triggers balancing after interval expires."""
        import sys
        import types
        from datetime import datetime, timedelta, timezone
        from unittest.mock import MagicMock, patch
        ha_helpers = types.ModuleType("homeassistant.helpers")
        ha_storage = types.ModuleType("homeassistant.helpers.storage")
        ha_storage.Store = MagicMock()
        with patch.dict(sys.modules, {"homeassistant.helpers": ha_helpers, "homeassistant.helpers.storage": ha_storage}):
            from custom_components.ems.storage import EmsScheduleStorage

        st = EmsScheduleStorage(MagicMock(), "test_entry")
        st.balancing_interval_days = 14
        t0 = datetime(2026, 12, 1, 3, 0, tzinfo=timezone.utc)
        self.assertTrue(st.needs_balancing(t0))
        self.assertTrue(st.update_last_full_soc(99.2, t0))
        self.assertEqual(st.last_full_soc_value, 99.2)
        self.assertTrue(st.update_last_full_soc(100.0, t0 + timedelta(minutes=10)))
        self.assertEqual(st.last_full_soc_value, 100.0)
        self.assertFalse(st.needs_balancing(t0 + timedelta(days=5)))
        self.assertTrue(st.needs_balancing(t0 + timedelta(days=15)))


    def test_winter_preservation_balancing_reaches_100_without_95_cutoff(self):
        """Balancing mode (preservation_floor_usable=usable_capacity) must charge consecutively to 100% without 95% cutoff."""
        cfg = DPConfig(
            battery_capacity=16.3,
            battery_min_soc=12.0,
            battery_min_soc_evening=50.0,
            battery_min_soc_morning=50.0,
            battery_max_charge_power=6.6,
            battery_max_discharge_power=6.6,
            min_sell_price=0.04,
            min_discharge_price=0.60,
            min_arbitrage_profit=0.70,
            eta_charge=0.94,
            eta_discharge=0.94,
            preservation_floor_usable=16.3 * 0.88,
        )
        slots = [
            {"date": "2026-12-03", "hour": h, "buy_price": 1.20, "sell_price": 0.15, "pv_kwh": 0.0, "consumption_kwh": 0.4, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0}
            for h in range(10, 20)
        ]
        chg, dis, pvc, sc, pim, summary = run_unified_dp(
            slots=slots,
            current_usable=16.3 * (0.50 - 0.12),
            usable_capacity=16.3 * 0.88,
            cycle_cost=0.076,
            terminal_value_per_kwh=1.276,
            min_end_usable=0.0,
            config=cfg,
        )
        self.assertGreaterEqual(summary["end_usable_kwh"], 16.3 * 0.88 - 0.15)
        chg_hours = [c["hour"] for c in chg]
        self.assertEqual(chg_hours[:2], [10, 11], f"Balancing charge should run consecutively from earliest slots, got {chg_hours}")


    def test_winter_preservation_37_slots_charges_first_slot_without_shifting(self):
        """With 37 flat-tariff slots and preservation_floor_usable > 0, slot 1 must strictly beat slot 2 (no hourly shift)."""
        cfg = DPConfig(
            battery_capacity=16.6,
            battery_min_soc=12.0,
            battery_min_soc_evening=17.0,
            battery_min_soc_morning=12.0,
            battery_max_charge_power=6.5,
            battery_max_discharge_power=6.498,
            min_sell_price=0.10,
            min_discharge_price=0.60,
            min_arbitrage_profit=1.00,
            eta_charge=0.93,
            eta_discharge=0.93,
            preservation_floor_usable=16.6 * 0.88,
        )
        slots = [
            {"date": "2026-12-03" if i < 24 else "2026-12-04", "hour": i % 24, "buy_price": 1.20, "sell_price": 0.15, "pv_kwh": 0.05 if 9 <= (i % 24) <= 15 else 0.0, "consumption_kwh": 0.4, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0}
            for i in range(37)
        ]
        chg, dis, pvc, sc, pim, summary = run_unified_dp(
            slots=slots,
            current_usable=16.6 * (0.20 - 0.12),
            usable_capacity=16.6 * 0.88,
            cycle_cost=0.076,
            terminal_value_per_kwh=1.276,
            min_end_usable=0.0,
            config=cfg,
        )
        chg_hours = [c["hour"] for c in chg]
        self.assertEqual(chg_hours[:3], [0, 1, 2], f"Expected immediate charge at [0, 1, 2], got {chg_hours}")


    def test_winter_preservation_discharges_excess_above_floor_after_balancing(self):
        """After balancing (SOC=100%, prior_gc=1.20), excess above storage_target_soc (50%) must discharge via SELF_CONSUME and hold 50%."""
        cfg = DPConfig(
            battery_capacity=16.6,
            battery_min_soc=12.0,
            battery_min_soc_evening=17.0,
            battery_min_soc_morning=12.0,
            battery_max_charge_power=6.5,
            battery_max_discharge_power=6.498,
            min_sell_price=0.10,
            min_discharge_price=0.60,
            min_arbitrage_profit=1.00,
            eta_charge=0.93,
            eta_discharge=0.93,
            prior_grid_charge_buy_price=1.20,
            preservation_floor_usable=16.6 * (0.50 - 0.12),
        )
        slots = [
            {"date": "2026-12-03", "hour": h, "buy_price": 1.20, "sell_price": 0.15, "pv_kwh": 0.0, "consumption_kwh": 1.0, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0}
            for h in range(8, 22)
        ]
        chg, dis, pvc, sc, pim, summary = run_unified_dp(
            slots=slots,
            current_usable=16.6 * 0.88,
            usable_capacity=16.6 * 0.88,
            cycle_cost=0.076,
            terminal_value_per_kwh=1.276,
            min_end_usable=0.0,
            config=cfg,
        )
        self.assertGreater(len(sc), 0, "Expected SELF_CONSUME to discharge excess above 50% floor")
        self.assertAlmostEqual(summary["end_usable_kwh"], 16.6 * (0.50 - 0.12), delta=0.25)

    def test_winter_preservation_balancing_prefers_night_slots(self):
        """During daytime (15:00) on flat tariff, balancing to 100% must schedule in night hours (00:00-05:59)."""
        cfg = DPConfig(
            battery_capacity=16.6,
            battery_min_soc=12.0,
            battery_min_soc_evening=17.0,
            battery_min_soc_morning=12.0,
            battery_max_charge_power=6.5,
            battery_max_discharge_power=6.498,
            min_sell_price=0.10,
            min_discharge_price=0.60,
            min_arbitrage_profit=1.00,
            eta_charge=0.93,
            eta_discharge=0.93,
            preservation_floor_usable=16.6 * 0.88,
        )
        slots = [
            {"date": "2026-12-03" if i < 9 else "2026-12-04", "hour": (15 + i) % 24, "buy_price": 1.20, "sell_price": 0.15, "pv_kwh": 0.0, "consumption_kwh": 0.4, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0}
            for i in range(24)
        ]
        chg, dis, pvc, sc, pim, summary = run_unified_dp(
            slots=slots,
            current_usable=16.6 * (0.50 - 0.12),
            usable_capacity=16.6 * 0.88,
            cycle_cost=0.076,
            terminal_value_per_kwh=1.276,
            min_end_usable=0.0,
            config=cfg,
        )
        chg_hours = [c["hour"] for c in chg]
        self.assertTrue(all(0 <= h < 6 for h in chg_hours), f"Expected balancing charge in night hours 00-05, got {chg_hours}")
        self.assertEqual(chg_hours[:2], [0, 1], f"Expected balancing charge to start at 00:00, got {chg_hours}")

    def test_grid_charge_rebalance_prioritizes_cheaper_earlier_slot(self):
        """When 03:00 is cheapest, 02:00 (0.768) must still fill to max power before 04:00 (0.779)."""
        cfg = DPConfig(
            battery_capacity=30.0,
            battery_min_soc=11.0,
            battery_max_charge_power=12.0,
            battery_max_discharge_power=8.5,
            min_sell_price=0.10,
            min_discharge_price=1.00,
            min_arbitrage_profit=2.50,
            min_energy_to_discharge=0.5,
            eta_charge=0.93,
            eta_discharge=0.93,
        )
        prices = [
            0.910, 0.817, 0.768, 0.743, 0.779, 0.845,
            1.440, 1.340, 1.270, 1.290, 1.290, 1.340,
            1.290, 0.909, 0.991, 1.614, 1.600, 1.530,
            1.480, 1.540, 1.540, 1.419, 1.245, 1.182,
        ]
        slots = [
            {
                "date": "2026-12-08",
                "hour": h,
                "buy_price": prices[h],
                "sell_price": max(0.10, prices[h] - 0.60),
                "pv_kwh": 0.0,
                "consumption_kwh": 1.6 if h >= 6 else 1.0,
                "ev_kwh": 0.0,
                "planned_boiler_kwh": 0.0,
            }
            for h in range(24)
        ]
        chg, dis, pvc, sc, pim, summary = run_unified_dp(
            slots=slots,
            current_usable=0.0,
            usable_capacity=26.6,
            cycle_cost=0.05,
            terminal_value_per_kwh=1.17,
            min_end_usable=0.0,
            config=cfg,
        )
        by_hour = {c["hour"]: c["planned_energy_kwh"] for c in chg}
        self.assertGreaterEqual(by_hour.get(2, 0.0), 11.9, f"Expected 02:00 (~0.768) to charge near 12 kWh, got {by_hour}")
        self.assertGreaterEqual(by_hour.get(3, 0.0), 11.9, f"Expected 03:00 (~0.743) to charge near 12 kWh, got {by_hour}")
        self.assertLessEqual(by_hour.get(4, 0.0), 3.0, f"Expected 04:00 (~0.779) to only take remainder <= 3 kWh, got {by_hour}")

    def test_rebalance_respects_override_and_min_energy_threshold(self):
        """Rebalancer must not cross override slots or leave donor below min_energy_to_discharge."""
        from custom_components.ems.dp_engine import (
            ACT_GRID_CHARGE,
            ACT_SOL,
            _rebalance_grid_charge_sequence,
        )

        cfg = DPConfig(
            battery_capacity=20.0,
            battery_min_soc=10.0,
            battery_max_charge_power=5.0,
            battery_max_discharge_power=5.0,
            min_sell_price=0.10,
            min_discharge_price=1.00,
            min_energy_to_discharge=0.5,
        )
        slots = [
            {"date": "2026-12-08", "hour": 0, "buy_price": 0.60, "pv_kwh": 0.0, "consumption_kwh": 0.5, "override": False},
            {"date": "2026-12-08", "hour": 1, "buy_price": 0.90, "pv_kwh": 0.0, "consumption_kwh": 0.5, "override": True},
            {"date": "2026-12-08", "hour": 2, "buy_price": 0.70, "pv_kwh": 0.0, "consumption_kwh": 0.5, "override": False},
            {"date": "2026-12-08", "hour": 3, "buy_price": 0.80, "pv_kwh": 0.0, "consumption_kwh": 0.5, "override": False},
        ]
        types = [ACT_SOL, ACT_GRID_CHARGE, ACT_GRID_CHARGE, ACT_GRID_CHARGE]
        amounts = [0.0, 2.0, 4.7, 0.8]
        cvcc = [1.0] * 181

        moved = _rebalance_grid_charge_sequence(
            scaled_slots=slots,
            types_by_slot=types,
            amounts_by_slot=amounts,
            current_usable=0.0,
            usable_capacity=18.0,
            energy_step=0.1,
            cvcc_multipliers=cvcc,
            remaining_hour_fraction=1.0,
            config=cfg,
        )
        self.assertEqual(moved, 1)
        self.assertAlmostEqual(amounts[0], 0.0, places=4)
        self.assertAlmostEqual(amounts[1], 2.0, places=4)
        self.assertAlmostEqual(amounts[2], 5.0, places=4)
        self.assertAlmostEqual(amounts[3], 0.5, places=4)

    def test_rebalance_respects_cvcc_limit_on_intermediate_slot(self):
        """Rebalancer must not push an intermediate slot above its CVCC charge limit at higher SOC."""
        from custom_components.ems.dp_engine import (
            ACT_GRID_CHARGE,
            _rebalance_grid_charge_sequence,
            get_cvcc_charge_multiplier,
        )

        cfg = DPConfig(
            battery_capacity=10.0,
            battery_min_soc=0.0,
            battery_max_charge_power=2.0,
            battery_max_discharge_power=2.0,
            min_sell_price=0.10,
            min_discharge_price=1.00,
            min_energy_to_discharge=0.5,
        )
        slots = [
            {"date": "2026-12-08", "hour": 2, "buy_price": 0.70, "pv_kwh": 0.0, "consumption_kwh": 0.5},
            {"date": "2026-12-08", "hour": 3, "buy_price": 0.65, "pv_kwh": 0.0, "consumption_kwh": 0.5},
            {"date": "2026-12-08", "hour": 4, "buy_price": 0.80, "pv_kwh": 0.0, "consumption_kwh": 0.5},
        ]
        types = [ACT_GRID_CHARGE, ACT_GRID_CHARGE, ACT_GRID_CHARGE]
        amounts = [0.5, 1.9, 1.0]
        cvcc = [get_cvcc_charge_multiplier(min(100.0, (i * 0.1) / 10.0 * 100.0)) for i in range(101)]

        _rebalance_grid_charge_sequence(
            scaled_slots=slots,
            types_by_slot=types,
            amounts_by_slot=amounts,
            current_usable=7.5,
            usable_capacity=10.0,
            energy_step=0.1,
            cvcc_multipliers=cvcc,
            remaining_hour_fraction=1.0,
            config=cfg,
        )
        u_after_2 = 7.5 + amounts[0]
        max_pwr_3 = cfg.battery_max_charge_power * get_cvcc_charge_multiplier(u_after_2 / 10.0 * 100.0)
        self.assertLessEqual(amounts[1], max_pwr_3 + 1e-6)

    def test_compute_top_off_power_w_with_and_without_bms_ccl(self):
        """Top-off power respects live BMS CCL cap (including balancing taper) and falls back cleanly."""
        from custom_components.ems.dp_engine import compute_top_off_power_w

        # No BMS CCL configured -> enforces 3500W floor up to bat_max_charge_power
        self.assertEqual(compute_top_off_power_w(1200.0, 12000.0, None), 3500.0)
        self.assertEqual(compute_top_off_power_w(5000.0, 12000.0, None), 5000.0)
        self.assertEqual(compute_top_off_power_w(1200.0, 3000.0, None), 3000.0)

        # Live BMS CCL = 68A * 55.2V = 3753.6W -> caps at 3753.6W instead of 12000W
        self.assertAlmostEqual(compute_top_off_power_w(6000.0, 12000.0, 3753.6), 3753.6)
        self.assertAlmostEqual(compute_top_off_power_w(1200.0, 12000.0, 3753.6), 3500.0)

        # Live BMS CCL tapered to 15A * 55.2V = 828W during balancing -> does not force 3500W
        self.assertAlmostEqual(compute_top_off_power_w(500.0, 12000.0, 828.0), 828.0)
        self.assertAlmostEqual(compute_top_off_power_w(4000.0, 12000.0, 828.0), 828.0)

    def test_prior_grid_charge_buy_price_blocks_low_spread_discharge(self):
        """With prior_grid_charge_buy_price=0.743 and min_arbitrage_profit=3.0, sell=3.137 must not DISCHARGE."""
        cfg = DPConfig(
            battery_capacity=30.0,
            battery_min_soc=10.0,
            battery_max_charge_power=12.0,
            battery_max_discharge_power=8.5,
            min_sell_price=0.04,
            min_discharge_price=1.80,
            min_arbitrage_profit=3.00,
            min_energy_to_discharge=0.5,
            eta_charge=0.93,
            eta_discharge=0.93,
            prior_grid_charge_buy_price=0.743,
        )
        slots = [
            {
                "date": "2026-12-09",
                "hour": h,
                "buy_price": 3.767 if h == 17 else 2.20,
                "sell_price": 3.137 if h == 17 else 1.50,
                "pv_kwh": 0.0,
                "consumption_kwh": 1.0,
                "ev_kwh": 0.0,
                "planned_boiler_kwh": 0.0,
            }
            for h in range(24)
        ]
        chg, dis, pvc, sc, pim, summary = run_unified_dp(
            slots=slots,
            current_usable=26.0,
            usable_capacity=27.0,
            cycle_cost=0.05,
            terminal_value_per_kwh=1.15,
            min_end_usable=0.0,
            config=cfg,
        )
        self.assertEqual(dis, [], f"Expected DISCHARGE to be blocked when spread < 3.0, got {dis}")

    def test_night_gc_cap_accounts_for_eta_discharge_so_evening_self_consumes(self):
        """sum_day_home_def must divide by eta_discharge so 21:00 (1.419) can self-consume and recharge at 02:00 (1.033)."""
        cfg = DPConfig(
            battery_capacity=30.0,
            battery_min_soc=10.0,
            battery_max_charge_power=12.0,
            battery_max_discharge_power=8.5,
            min_sell_price=0.04,
            min_discharge_price=1.80,
            min_arbitrage_profit=3.00,
            min_energy_to_discharge=0.5,
            eta_charge=0.9284,
            eta_discharge=0.9284,
        )
        # 21:00 today (buy=1.419), 22..23 today (1.245, 1.182), 00..05 tomorrow (1.033..1.088), 06..22 tomorrow (1.77..3.77, 22h=1.420)
        slots = [
            {"date": "2026-12-08", "hour": 21, "buy_price": 1.419, "sell_price": 0.788, "pv_kwh": 0.0, "consumption_kwh": 1.06, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-12-08", "hour": 22, "buy_price": 1.245, "sell_price": 1.046, "pv_kwh": 0.0, "consumption_kwh": 1.00, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-12-08", "hour": 23, "buy_price": 1.182, "sell_price": 0.982, "pv_kwh": 0.0, "consumption_kwh": 1.20, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-12-09", "hour": 0, "buy_price": 1.088, "sell_price": 0.888, "pv_kwh": 0.0, "consumption_kwh": 1.07, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-12-09", "hour": 1, "buy_price": 1.073, "sell_price": 0.873, "pv_kwh": 0.0, "consumption_kwh": 0.80, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-12-09", "hour": 2, "buy_price": 1.033, "sell_price": 0.833, "pv_kwh": 0.0, "consumption_kwh": 0.83, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-12-09", "hour": 3, "buy_price": 1.036, "sell_price": 0.836, "pv_kwh": 0.0, "consumption_kwh": 1.04, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-12-09", "hour": 4, "buy_price": 1.049, "sell_price": 0.849, "pv_kwh": 0.0, "consumption_kwh": 1.18, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
            {"date": "2026-12-09", "hour": 5, "buy_price": 1.039, "sell_price": 0.839, "pv_kwh": 0.0, "consumption_kwh": 0.97, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0},
        ]
        tmr_prices = [1.771, 2.312, 2.380, 2.328, 2.223, 2.176, 2.400, 2.583, 2.678, 3.297, 3.580, 3.767, 3.294, 3.373, 2.992, 2.203, 1.420]
        tmr_cons = [1.11, 1.21, 0.87, 0.91, 1.15, 0.89, 0.82, 0.82, 0.99, 0.90, 1.00, 0.98, 1.25, 1.96, 1.53, 1.08, 1.02]
        for idx, (bp, c) in enumerate(zip(tmr_prices, tmr_cons)):
            slots.append({
                "date": "2026-12-09",
                "hour": 6 + idx,
                "buy_price": bp,
                "sell_price": max(0.10, bp - 0.60),
                "pv_kwh": 0.0,
                "consumption_kwh": c,
                "ev_kwh": 0.0,
                "planned_boiler_kwh": 0.0,
            })
        slots.append({"date": "2026-12-09", "hour": 23, "buy_price": 1.185, "sell_price": 0.985, "pv_kwh": 0.0, "consumption_kwh": 1.21, "ev_kwh": 0.0, "planned_boiler_kwh": 0.0})

        # Start at 21:00 with exactly enough DC energy for tomorrow 06..22 (~19.4 kWh)
        chg, dis, pvc, sc, pim, summary = run_unified_dp(
            slots=slots,
            current_usable=19.4,
            usable_capacity=27.0,
            cycle_cost=0.125,
            terminal_value_per_kwh=1.1579,
            min_end_usable=0.0,
            config=cfg,
        )
        sc_21 = [s for s in sc if s["date"] == "2026-12-08" and s["hour"] == 21]
        gc_02 = [c for c in chg if c["date"] == "2026-12-09" and c["hour"] == 2]
        self.assertTrue(sc_21, f"Expected 2026-12-08 21:00 to self_consume, got sc={[ (s['date'], s['hour']) for s in sc ]}")
        self.assertTrue(gc_02, f"Expected 2026-12-09 02:00 to grid_charge, got chg={chg}")

    def test_find_best_appliance_window_adapts_to_cycle_duration(self):
        """Changing cycle_hours shifts the optimal window when a short dip is followed by a spike."""
        from custom_components.ems.dp_engine import find_best_appliance_window

        # 20:00..21:00 is very cheap for 2h (0.50, 0.50), then 22..23 spike (2.50, 2.50),
        # while 01..04 is steadily cheap for 4h (0.70, 0.70, 0.70, 0.70).
        schedule = [
            {"date": "2026-12-09", "hour": 20, "buy_price": 0.50, "sell_price": 0.30, "pv_kwh": 0.0, "consumption_kwh": 0.8, "curtailed_pv_kwh": 0.0, "action": "idle", "expected_soc": 50.0},
            {"date": "2026-12-09", "hour": 21, "buy_price": 0.50, "sell_price": 0.30, "pv_kwh": 0.0, "consumption_kwh": 0.8, "curtailed_pv_kwh": 0.0, "action": "idle", "expected_soc": 50.0},
            {"date": "2026-12-09", "hour": 22, "buy_price": 2.50, "sell_price": 1.80, "pv_kwh": 0.0, "consumption_kwh": 0.8, "curtailed_pv_kwh": 0.0, "action": "discharge", "expected_soc": 40.0},
            {"date": "2026-12-09", "hour": 23, "buy_price": 2.50, "sell_price": 1.80, "pv_kwh": 0.0, "consumption_kwh": 0.8, "curtailed_pv_kwh": 0.0, "action": "idle", "expected_soc": 40.0},
            {"date": "2026-12-10", "hour": 0, "buy_price": 1.20, "sell_price": 0.90, "pv_kwh": 0.0, "consumption_kwh": 0.8, "curtailed_pv_kwh": 0.0, "action": "idle", "expected_soc": 40.0},
            {"date": "2026-12-10", "hour": 1, "buy_price": 0.70, "sell_price": 0.50, "pv_kwh": 0.0, "consumption_kwh": 0.8, "curtailed_pv_kwh": 0.0, "action": "grid_charge", "expected_soc": 50.0},
            {"date": "2026-12-10", "hour": 2, "buy_price": 0.70, "sell_price": 0.50, "pv_kwh": 0.0, "consumption_kwh": 0.8, "curtailed_pv_kwh": 0.0, "action": "grid_charge", "expected_soc": 65.0},
            {"date": "2026-12-10", "hour": 3, "buy_price": 0.70, "sell_price": 0.50, "pv_kwh": 0.0, "consumption_kwh": 0.8, "curtailed_pv_kwh": 0.0, "action": "grid_charge", "expected_soc": 80.0},
            {"date": "2026-12-10", "hour": 4, "buy_price": 0.70, "sell_price": 0.50, "pv_kwh": 0.0, "consumption_kwh": 0.8, "curtailed_pv_kwh": 0.0, "action": "grid_charge", "expected_soc": 95.0},
        ]

        res_2h = find_best_appliance_window(schedule, cycle_hours=2.0, now_minute=0)
        self.assertEqual(res_2h["start_hour"], 20)
        self.assertEqual(res_2h["delay_hours"], 0)
        self.assertAlmostEqual(res_2h["avg_price"], 0.50)

        res_4h = find_best_appliance_window(schedule, cycle_hours=4.0, now_minute=0)
        self.assertEqual(res_4h["start_hour"], 1)
        self.assertEqual(res_4h["delay_hours"], 5)
        self.assertAlmostEqual(res_4h["avg_price"], 0.70)

        # Curtailed PV window beats even 0.50 grid buy
        schedule[4]["curtailed_pv_kwh"] = 1.5
        schedule[5]["curtailed_pv_kwh"] = 1.5
        res_pv = find_best_appliance_window(schedule, cycle_hours=2.0, now_minute=0)
        self.assertEqual(res_pv["start_hour"], 0)
        self.assertEqual(res_pv["reason"], "Излишек солнца")
        self.assertAlmostEqual(res_pv["avg_price"], 0.0)

    def test_find_best_appliance_window_respects_max_horizon_hours(self):
        """max_horizon_hours=12 must exclude cheaper windows far ahead (e.g. 25h) and pick tonight."""
        from custom_components.ems.dp_engine import find_best_appliance_window

        schedule = []
        # 21:00..23:00 (expensive 1.80), 00:00..05:00 (1.15), 06:00..21:00 (1.50), 22:00..23:00 (0.90 - 25h ahead!)
        for idx in range(28):
            h = (21 + idx) % 24
            d = "2026-12-09" if idx < 3 else ("2026-12-10" if idx < 27 else "2026-12-11")
            if idx < 3:
                bp = 1.80
            elif idx <= 8:
                bp = 1.15
            elif idx < 25:
                bp = 1.50
            else:
                bp = 0.90
            schedule.append({
                "date": d,
                "hour": h,
                "buy_price": bp,
                "sell_price": 0.50,
                "pv_kwh": 0.0,
                "consumption_kwh": 0.8,
                "curtailed_pv_kwh": 0.0,
                "action": "idle",
                "expected_soc": 50.0,
            })

        res_12h = find_best_appliance_window(schedule, cycle_hours=2.0, now_minute=5, max_horizon_hours=12.0)
        self.assertLessEqual(res_12h["delay_hours"], 9)
        self.assertAlmostEqual(res_12h["avg_price"], 1.15)

        res_30h = find_best_appliance_window(schedule, cycle_hours=2.0, now_minute=5, max_horizon_hours=30.0)
        self.assertGreaterEqual(res_30h["delay_hours"], 25)
        self.assertAlmostEqual(res_30h["avg_price"], 0.90)

        # Fallback to k=0 when max_horizon_hours < cycle_hours
        res_tight = find_best_appliance_window(schedule, cycle_hours=3.0, now_minute=5, max_horizon_hours=2.0)
        self.assertEqual(res_tight["delay_hours"], 0)

    def test_is_pv_snow_auto_clear_thresholds(self):
        """Auto-clear triggers strictly above 500 W (handling both W and kW units)."""
        from custom_components.ems.dp_engine import is_pv_snow_auto_clear

        self.assertFalse(is_pv_snow_auto_clear(None, "W"))
        self.assertFalse(is_pv_snow_auto_clear("unavailable", "W"))
        self.assertFalse(is_pv_snow_auto_clear("500", "W"))
        self.assertTrue(is_pv_snow_auto_clear("501", "W"))
        self.assertFalse(is_pv_snow_auto_clear("0.45", "kW"))
        self.assertTrue(is_pv_snow_auto_clear("0.55", "kW"))

    def test_compute_charge_buffer_kwh_and_dp_integration(self):
        """Charge buffer scales with daily expensive demand, caps at feasible headroom, skips flat/solar days, and raises night charge."""
        from custom_components.ems.dp_engine import compute_charge_buffer_kwh

        slots = [
            {
                "date": "2026-12-16",
                "hour": h,
                "buy_price": 0.70 if h < 6 else 1.50,
                "sell_price": 0.40,
                "pv_kwh": 0.0,
                "consumption_kwh": 1.0,
                "ev_kwh": 0.0,
                "planned_boiler_kwh": 0.0,
            }
            for h in range(24)
        ]
        # 18 expensive hours (6..23) at 1.0 kWh / 0.90 eta_d = 20.0 kWh DC demand
        buf_20 = compute_charge_buffer_kwh(
            slots=slots,
            target_date="2026-12-16",
            charge_buffer_pct=20.0,
            usable_capacity=27.0,
            eta_charge=0.90,
            eta_discharge=0.90,
            cycle_cost=0.05,
        )
        self.assertAlmostEqual(buf_20, 4.0, delta=0.05)

        # Headroom cap: usable_capacity=22.0 -> max_feasible = 22.0 - 20.0 = 2.0 kWh
        buf_capped = compute_charge_buffer_kwh(
            slots=slots,
            target_date="2026-12-16",
            charge_buffer_pct=20.0,
            usable_capacity=22.0,
            eta_charge=0.90,
            eta_discharge=0.90,
            cycle_cost=0.05,
        )
        self.assertAlmostEqual(buf_capped, 2.0, delta=0.05)

        # Flat tariff -> 0.0
        flat_slots = [{**s, "buy_price": 1.00} for s in slots]
        self.assertEqual(
            compute_charge_buffer_kwh(flat_slots, "2026-12-16", 20.0, 27.0, 0.90, 0.90, 0.05),
            0.0,
        )

        # Solar-covered day -> 0.0
        solar_slots = [{**s, "pv_kwh": 3.0 if 9 <= s["hour"] <= 16 else 0.0} for s in slots]
        self.assertEqual(
            compute_charge_buffer_kwh(solar_slots, "2026-12-16", 20.0, 27.0, 0.90, 0.90, 0.05),
            0.0,
        )

        # End-to-end DP integration: passing buf_20 as min_end_usable charges ~4 kWh extra at night
        cfg = DPConfig(
            battery_capacity=30.0,
            battery_min_soc=10.0,
            battery_max_charge_power=12.0,
            battery_max_discharge_power=8.5,
            min_sell_price=0.04,
            min_discharge_price=1.80,
            min_arbitrage_profit=3.0,
            min_energy_to_discharge=0.5,
            eta_charge=0.90,
            eta_discharge=0.90,
        )
        _, _, _, _, _, sum_no_buf = run_unified_dp(
            slots=slots, current_usable=0.0, usable_capacity=27.0,
            cycle_cost=0.05, terminal_value_per_kwh=0.75, min_end_usable=0.0, config=cfg,
        )
        _, _, _, _, _, sum_with_buf = run_unified_dp(
            slots=slots, current_usable=0.0, usable_capacity=27.0,
            cycle_cost=0.05, terminal_value_per_kwh=0.75, min_end_usable=buf_20, config=cfg,
        )
        self.assertGreaterEqual(sum_with_buf["end_usable_kwh"], buf_20 - 0.2)
        self.assertGreater(sum_with_buf["planned_grid_charge_kwh"], sum_no_buf["planned_grid_charge_kwh"] + 3.5)

    def test_charge_buffer_and_snow_auto_clear_edge_cases(self):
        """Boundary values and invalid inputs for compute_charge_buffer_kwh and is_pv_snow_auto_clear."""
        from custom_components.ems.dp_engine import (
            compute_charge_buffer_kwh,
            is_pv_snow_auto_clear,
        )

        # is_pv_snow_auto_clear: invalid / unavailable / negative / Cyrillic kW
        for bad in (None, "", "unavailable", "unknown", "not_a_number", "-500"):
            self.assertFalse(is_pv_snow_auto_clear(bad, "W"))
        self.assertTrue(is_pv_snow_auto_clear("0.55", "кВт"))
        self.assertFalse(is_pv_snow_auto_clear("0.45", "кВт"))

        # compute_charge_buffer_kwh: empty slots, non-positive pct/capacity
        self.assertEqual(compute_charge_buffer_kwh([], "2026-12-16", 20.0, 27.0, 0.9, 0.9, 0.05), 0.0)
        sample_slots = [
            {"date": "2026-12-16", "hour": 0, "buy_price": 0.50, "pv_kwh": 0.0, "consumption_kwh": 1.0},
            {"date": "2026-12-16", "hour": 1, "buy_price": 2.00, "pv_kwh": 0.0, "consumption_kwh": 10.0},
        ]
        self.assertEqual(compute_charge_buffer_kwh(sample_slots, "2026-12-16", 0.0, 27.0, 0.9, 0.9, 0.05), 0.0)
        self.assertEqual(compute_charge_buffer_kwh(sample_slots, "2026-12-16", -10.0, 27.0, 0.9, 0.9, 0.05), 0.0)
        self.assertEqual(compute_charge_buffer_kwh(sample_slots, "2026-12-16", 20.0, 0.0, 0.9, 0.9, 0.05), 0.0)

        # Target date with no matching slots -> 0.0
        self.assertEqual(compute_charge_buffer_kwh(sample_slots, "2026-12-17", 20.0, 27.0, 0.9, 0.9, 0.05), 0.0)

        # usable_capacity < net_grid_demand_dc -> 0.0 (no negative buffer)
        self.assertEqual(compute_charge_buffer_kwh(sample_slots, "2026-12-16", 20.0, 5.0, 0.9, 0.9, 0.05), 0.0)

        # charge_buffer_pct > 50 is clamped to 50%, and eta <= 0 falls back to 1.0 without ZeroDivisionError
        buf_clamped = compute_charge_buffer_kwh(sample_slots, "2026-12-16", 100.0, 50.0, 0.0, 0.0, 0.05)
        self.assertAlmostEqual(buf_clamped, 5.0, delta=0.01)

    def test_precharge_pct_dec23_24_midnight_rollover_keeps_cheap_charge(self):
        """Dec 24 05:00 cheap charge (0.324 PLN) stays active after midnight when Dec 25 forecast arrives."""
        from custom_components.ems.dp_engine import _compute_precharge_cap

        cfg = DPConfig(
            battery_capacity=27.4,
            battery_min_soc=12,
            battery_min_soc_evening=12.0,
            battery_min_soc_morning=12.0,
            battery_max_charge_power=12.0,
            battery_max_discharge_power=12.0,
            min_sell_price=0.04,
            min_discharge_price=1.80,
            min_arbitrage_profit=0.50,
            eta_charge=0.932,
            eta_discharge=0.932,
            precharge_target_usable=27.4 * (1.0 - 0.12),
            precharge_min_saving_pct=10.0,
            # No historical post-horizon cap (precharge_max_buy_cost=0.0)
        )
        # Simulated Dec 24 05:00..23:00 (observed pattern from incident) + Dec 25 00:00..23:00 forecast
        dec24_buy = [
            0.324, 0.347, 0.354, 0.501, 0.713, 0.740, 0.768, 0.782, 0.807,
            0.848, 0.913, 0.972, 0.972, 0.946, 0.921, 0.929, 0.917, 0.930, 0.904,
        ]
        slots = [
            {
                "date": "2026-12-24",
                "hour": 5 + i,
                "buy_price": p,
                "sell_price": max(0.0, p - 0.20),
                "pv_kwh": 0.0,
                "consumption_kwh": 1.0,
            }
            for i, p in enumerate(dec24_buy)
        ]
        slots.extend([
            {
                "date": "2026-12-25",
                "hour": h,
                "buy_price": 0.83 + 0.015 * h,
                "sell_price": 0.63 + 0.015 * h,
                "pv_kwh": 0.0,
                "consumption_kwh": 1.0,
            }
            for h in range(24)
        ])

        # At 05:00 (slot_idx=1), stored cost = 0.324 / (0.932^2) + 0.125 = 0.498; +10% = 0.548.
        # Expensive hours 09:00..23:00 (15h) + Dec 25 easily qualify.
        cap = _compute_precharge_cap(
            buy_price=0.324,
            usable_energy=0.0,
            usable_capacity=27.4 * 0.88,
            cycle_cost=0.125,
            scaled_slots=slots,
            slot_idx=1,
            config=cfg,
        )
        self.assertGreater(cap, 15.0)

        chg, _, _, _, _, _ = run_unified_dp(
            slots=slots,
            current_usable=0.0,
            usable_capacity=27.4 * 0.88,
            cycle_cost=0.125,
            terminal_value_per_kwh=0.324 + 0.125,
            min_end_usable=0.0,
            config=cfg,
        )
        chg_05 = next((c for c in chg if c["date"] == "2026-12-24" and c["hour"] == 5), None)
        self.assertIsNotNone(chg_05)
        self.assertGreater(chg_05["planned_energy_kwh"], 8.0)

    def test_precharge_pct_two_cycles_not_blocked_by_later_cheaper_slot(self):
        """A cheaper future slot AFTER an expensive deficit must not block precharge before that deficit."""
        from custom_components.ems.dp_engine import _compute_precharge_cap

        cfg = DPConfig(
            battery_capacity=27.0,
            battery_min_soc=10,
            battery_max_charge_power=6.0,
            battery_max_discharge_power=6.0,
            min_sell_price=0.04,
            min_discharge_price=2.0,
            min_arbitrage_profit=0.50,
            eta_charge=0.95,
            eta_discharge=0.95,
            precharge_target_usable=24.0,
            precharge_min_saving_pct=10.0,
        )
        # Slot 0: 0.30 PLN -> Day 1 expensive (12 kWh AC) -> Cheaper slot 0.25 (only 6 kWh cap) -> Day 2 expensive (12 kWh AC)
        slots = [
            {"date": "2026-12-24", "hour": 0, "buy_price": 0.30, "sell_price": 0.10, "pv_kwh": 0.0, "consumption_kwh": 0.0},
            {"date": "2026-12-24", "hour": 1, "buy_price": 1.20, "sell_price": 1.00, "pv_kwh": 0.0, "consumption_kwh": 6.0},
            {"date": "2026-12-24", "hour": 2, "buy_price": 1.20, "sell_price": 1.00, "pv_kwh": 0.0, "consumption_kwh": 6.0},
            {"date": "2026-12-24", "hour": 3, "buy_price": 0.25, "sell_price": 0.05, "pv_kwh": 0.0, "consumption_kwh": 0.0},
            {"date": "2026-12-24", "hour": 4, "buy_price": 1.20, "sell_price": 1.00, "pv_kwh": 0.0, "consumption_kwh": 6.0},
            {"date": "2026-12-24", "hour": 5, "buy_price": 1.20, "sell_price": 1.00, "pv_kwh": 0.0, "consumption_kwh": 6.0},
        ]
        cap = _compute_precharge_cap(
            buy_price=0.30,
            usable_energy=0.0,
            usable_capacity=24.3,
            cycle_cost=0.10,
            scaled_slots=slots,
            slot_idx=1,
            config=cfg,
        )
        # Must cover Day 1 (~12.63 kWh DC) plus uncovered part of Day 2 (~6.63 kWh DC) -> ~19.26 kWh
        self.assertGreater(cap, 18.0)

    def test_precharge_pct_threshold_zero_and_negative_prices(self):
        """Percentage saving blocks marginal charge, allows profitable charge, and handles 0/negative prices."""
        from custom_components.ems.dp_engine import _compute_precharge_cap

        cfg = DPConfig(
            battery_capacity=20.0,
            battery_min_soc=10,
            battery_max_charge_power=6.0,
            battery_max_discharge_power=6.0,
            min_sell_price=0.0,
            min_discharge_price=2.0,
            min_arbitrage_profit=0.50,
            eta_charge=0.90,
            eta_discharge=0.90,
            precharge_target_usable=18.0,
            precharge_min_saving_pct=10.0,
        )
        # eff_stored_cost at buy=0.81 = 0.81/0.81 + 0.10 = 1.10; +10% = 1.21
        marginal_slots = [
            {"date": "2026-12-24", "hour": 0, "buy_price": 0.81, "sell_price": 0.50, "pv_kwh": 0.0, "consumption_kwh": 0.0},
            {"date": "2026-12-24", "hour": 1, "buy_price": 1.18, "sell_price": 0.90, "pv_kwh": 0.0, "consumption_kwh": 5.0},
        ]
        self.assertEqual(
            _compute_precharge_cap(0.81, 0.0, 18.0, 0.10, marginal_slots, 1, cfg),
            0.0,
        )
        profitable_slots = [
            {"date": "2026-12-24", "hour": 0, "buy_price": 0.81, "sell_price": 0.50, "pv_kwh": 0.0, "consumption_kwh": 0.0},
            {"date": "2026-12-24", "hour": 1, "buy_price": 1.25, "sell_price": 0.95, "pv_kwh": 0.0, "consumption_kwh": 5.0},
        ]
        self.assertGreater(
            _compute_precharge_cap(0.81, 0.0, 18.0, 0.10, profitable_slots, 1, cfg),
            5.0,
        )
        # Zero buy price: no ZeroDivisionError, allows covering future positive demand
        zero_slots = [
            {"date": "2026-12-24", "hour": 0, "buy_price": 0.0, "sell_price": 0.0, "pv_kwh": 0.0, "consumption_kwh": 0.0},
            {"date": "2026-12-24", "hour": 1, "buy_price": 0.50, "sell_price": 0.30, "pv_kwh": 0.0, "consumption_kwh": 4.0},
        ]
        self.assertGreater(
            _compute_precharge_cap(0.0, 0.0, 18.0, 0.10, zero_slots, 1, cfg),
            4.0,
        )
        # Negative buy price: no ZeroDivisionError, handles sign correctly
        neg_slots = [
            {"date": "2026-12-24", "hour": 0, "buy_price": -0.20, "sell_price": 0.0, "pv_kwh": 0.0, "consumption_kwh": 0.0},
            {"date": "2026-12-24", "hour": 1, "buy_price": 0.50, "sell_price": 0.30, "pv_kwh": 0.0, "consumption_kwh": 4.0},
        ]
        self.assertGreater(
            _compute_precharge_cap(-0.20, 0.0, 18.0, 0.10, neg_slots, 1, cfg),
            4.0,
        )

    def test_precharge_pct_storage_and_number_migration(self):
        """Legacy precharge_min_saving=0.25 PLN must NOT become 0.25%; number entity keeps id and uses %."""
        import asyncio
        import sys
        import types
        from unittest.mock import MagicMock, patch

        ha_helpers = types.ModuleType("homeassistant.helpers")
        ha_storage = types.ModuleType("homeassistant.helpers.storage")
        ha_storage.Store = MagicMock()
        ha_entity = types.ModuleType("homeassistant.helpers.entity")
        ha_entity.DeviceInfo = MagicMock()
        ha_entity_platform = types.ModuleType("homeassistant.helpers.entity_platform")
        ha_entity_platform.AddEntitiesCallback = object
        ha_number = types.ModuleType("homeassistant.components.number")
        ha_number.NumberEntity = type("NumberEntity", (), {})
        ha_number.NumberMode = types.SimpleNamespace(BOX="box")

        with patch.dict(
            sys.modules,
            {
                "homeassistant.helpers": ha_helpers,
                "homeassistant.helpers.storage": ha_storage,
                "homeassistant.helpers.entity": ha_entity,
                "homeassistant.helpers.entity_platform": ha_entity_platform,
                "homeassistant.components.number": ha_number,
            },
        ):
            from custom_components.ems.number import EmsPrechargeMinSavingNumber
            from custom_components.ems.storage import EmsScheduleStorage

        num = EmsPrechargeMinSavingNumber("entry_1", "EMS", object())
        self.assertEqual(num.entity_id, "number.ems_precharge_min_saving")
        self.assertEqual(num._attr_native_unit_of_measurement, "%")
        self.assertEqual(num._storage_field, "precharge_min_saving_pct")
        self.assertEqual(num._default_value, 10.0)

        class _FakeStore:
            def __init__(self, data):
                self._data = data
            async def async_load(self):
                return self._data
            async def async_save(self, data):
                self._data = data

        class _FakeEntry:
            data = {"precharge_min_saving": 0.25}
            options = {}

        st = EmsScheduleStorage(None, "entry_1")
        st._store = _FakeStore({"precharge_min_saving": 0.25})
        asyncio.run(st.async_load(_FakeEntry()))
        self.assertEqual(st.precharge_min_saving, 0.25)
        self.assertEqual(st.precharge_min_saving_pct, 10.0)


if __name__ == "__main__":
    unittest.main()


