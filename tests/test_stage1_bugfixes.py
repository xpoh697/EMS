"""Deterministic regression tests for Stage 1 bugfixes."""
from __future__ import annotations

import asyncio
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if project_root not in sys.path:
    sys.path.insert(0, project_root)


def _ensure_ha_stubs() -> None:
    """Idempotently populate minimal Home Assistant module stubs for isolated tests."""

    def _get_or_create_mod(name: str, is_pkg: bool = False) -> ModuleType:
        mod = sys.modules.get(name)
        if mod is None:
            mod = ModuleType(name)
            if is_pkg:
                mod.__path__ = []
            sys.modules[name] = mod
        elif is_pkg and not hasattr(mod, "__path__"):
            mod.__path__ = []
        return mod

    ha = _get_or_create_mod("homeassistant", is_pkg=True)

    ha_core = _get_or_create_mod("homeassistant.core")
    if not hasattr(ha_core, "HomeAssistant"):
        ha_core.HomeAssistant = type("HomeAssistant", (), {})
    if not hasattr(ha_core, "callback"):
        ha_core.callback = lambda f: f
    ha.core = ha_core

    ha_ce = _get_or_create_mod("homeassistant.config_entries")
    if not hasattr(ha_ce, "ConfigEntry"):
        ha_ce.ConfigEntry = type("ConfigEntry", (), {})

    ha_const = _get_or_create_mod("homeassistant.const")
    ha_const.ATTR_ENTITY_ID = getattr(ha_const, "ATTR_ENTITY_ID", "entity_id")
    ha_const.ATTR_TEMPERATURE = getattr(ha_const, "ATTR_TEMPERATURE", "temperature")
    ha_const.SERVICE_TURN_OFF = getattr(ha_const, "SERVICE_TURN_OFF", "turn_off")
    ha_const.SERVICE_TURN_ON = getattr(ha_const, "SERVICE_TURN_ON", "turn_on")
    ha_const.STATE_ON = getattr(ha_const, "STATE_ON", "on")
    ha_const.STATE_OFF = getattr(ha_const, "STATE_OFF", "off")
    if not hasattr(ha_const, "UnitOfEnergy"):
        ha_const.UnitOfEnergy = type("UnitOfEnergy", (), {"KILO_WATT_HOUR": "kWh"})

    ha_exc = _get_or_create_mod("homeassistant.exceptions")
    if not hasattr(ha_exc, "HomeAssistantError"):
        ha_exc.HomeAssistantError = type("HomeAssistantError", (Exception,), {})

    ha_util = _get_or_create_mod("homeassistant.util", is_pkg=True)
    dt_mod = _get_or_create_mod("homeassistant.util.dt")
    if not hasattr(dt_mod, "now"):
        dt_mod.now = lambda: datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
    if not hasattr(dt_mod, "as_local"):
        dt_mod.as_local = lambda d: d
    if not hasattr(dt_mod, "as_utc"):
        dt_mod.as_utc = lambda d: d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    if not hasattr(dt_mod, "parse_datetime"):
        dt_mod.parse_datetime = lambda s: datetime.fromisoformat(s)
    ha_util.dt = dt_mod

    ha_helpers = _get_or_create_mod("homeassistant.helpers", is_pkg=True)
    ha_event = _get_or_create_mod("homeassistant.helpers.event")
    for fn_name in (
        "async_track_state_change_event",
        "async_track_time_interval",
        "async_track_time_change",
        "async_call_later",
    ):
        if not hasattr(ha_event, fn_name):
            setattr(ha_event, fn_name, lambda *args, **kwargs: (lambda: None))
    ha_helpers.event = ha_event

    ha_storage = _get_or_create_mod("homeassistant.helpers.storage")
    if not hasattr(ha_storage, "Store"):
        ha_storage.Store = MagicMock()
    ha_helpers.storage = ha_storage

    ha_entity = _get_or_create_mod("homeassistant.helpers.entity")
    if not hasattr(ha_entity, "DeviceInfo"):
        ha_entity.DeviceInfo = dict

    ha_ep = _get_or_create_mod("homeassistant.helpers.entity_platform")
    if not hasattr(ha_ep, "AddEntitiesCallback"):
        ha_ep.AddEntitiesCallback = object

    ha_comp = _get_or_create_mod("homeassistant.components", is_pkg=True)
    ha_frontend = _get_or_create_mod("homeassistant.components.frontend")
    if not hasattr(ha_comp, "frontend"):
        ha_comp.frontend = ha_frontend

    ha_ws = _get_or_create_mod("homeassistant.components.websocket_api")
    if not hasattr(ha_ws, "websocket_command"):
        ha_ws.websocket_command = lambda *args, **kwargs: (lambda f: f)
    if not hasattr(ha_ws, "async_response"):
        ha_ws.async_response = lambda f: f
    if not hasattr(ha_comp, "websocket_api"):
        ha_comp.websocket_api = ha_ws

    ha_http = _get_or_create_mod("homeassistant.components.http")
    if not hasattr(ha_http, "HomeAssistantView"):
        ha_http.HomeAssistantView = type("HomeAssistantView", (), {})

    ha_switch = _get_or_create_mod("homeassistant.components.switch")
    ha_switch.DOMAIN = getattr(ha_switch, "DOMAIN", "switch")
    ha_climate = _get_or_create_mod("homeassistant.components.climate")
    ha_climate.DOMAIN = getattr(ha_climate, "DOMAIN", "climate")

    ha_sensor = _get_or_create_mod("homeassistant.components.sensor")
    if not hasattr(ha_sensor, "SensorEntity"):
        class _DummySensorEntity:
            async def async_added_to_hass(self) -> None:
                pass

            def async_on_remove(self, unsub) -> None:
                pass

            def async_write_ha_state(self) -> None:
                pass

        ha_sensor.SensorEntity = _DummySensorEntity
    if not hasattr(ha_sensor, "RestoreSensor"):
        class _DummyRestoreSensor(ha_sensor.SensorEntity):
            async def async_get_last_state(self):
                return None

        ha_sensor.RestoreSensor = _DummyRestoreSensor
    if not hasattr(ha_sensor, "SensorDeviceClass"):
        ha_sensor.SensorDeviceClass = type(
            "SensorDeviceClass", (), {"ENERGY": "energy", "MONETARY": "monetary"}
        )
    if not hasattr(ha_sensor, "SensorStateClass"):
        ha_sensor.SensorStateClass = type(
            "SensorStateClass",
            (),
            {
                "MEASUREMENT": "measurement",
                "TOTAL": "total",
                "TOTAL_INCREASING": "total_increasing",
            },
        )

    ha_rec = _get_or_create_mod("homeassistant.components.recorder", is_pkg=True)
    ha_rec_stats = _get_or_create_mod("homeassistant.components.recorder.statistics")
    if not hasattr(ha_rec_stats, "statistics_during_period"):
        ha_rec_stats.statistics_during_period = lambda *args, **kwargs: {}
    ha_rec.statistics = ha_rec_stats
    ha_comp.recorder = ha_rec


_ensure_ha_stubs()

from custom_components.ems.boiler_controller import BoilerController  # noqa: E402
from custom_components.ems.boiler_dp_engine import run_boiler_dp  # noqa: E402
from custom_components.ems.dp_engine import DPConfig, run_unified_dp  # noqa: E402
from custom_components.ems.sensor import (  # noqa: E402
    EmsMonthlySellableEnergySensor,
    _compute_safe_counter_delta,
    _resolve_restored_local_date,
    _resolve_restored_reset_date,
)
from custom_components.ems.statistics import async_get_monthly_counter_stats  # noqa: E402


def _make_state(state: str, entity_id: str = "sensor.test", **attrs) -> SimpleNamespace:
    return SimpleNamespace(
        entity_id=entity_id,
        state=str(state),
        attributes=attrs,
        last_updated=None,
    )


def _make_fake_hass(states_map: dict[str, SimpleNamespace] | None = None) -> SimpleNamespace:
    states = states_map if states_map is not None else {}
    services = SimpleNamespace(async_call=AsyncMock())
    bus = SimpleNamespace(async_fire=MagicMock())
    created_tasks: list[asyncio.Task] = []

    def _create_task(coro):
        task = asyncio.get_running_loop().create_task(coro)
        created_tasks.append(task)
        return task

    return SimpleNamespace(
        states=SimpleNamespace(get=lambda eid: states.get(eid)),
        services=services,
        bus=bus,
        data={},
        config=SimpleNamespace(components=set()),
        async_create_task=_create_task,
        _created_tasks=created_tasks,
    )


def _make_controller(states_map: dict[str, SimpleNamespace] | None = None) -> tuple[BoilerController, SimpleNamespace]:
    hass = _make_fake_hass(states_map)
    config = {
        "elec_boiler_heater": "switch.elec_heater",
        "circulation_pump": "switch.boiler_pump",
        "bypass_valve": "switch.bypass_valve",
        "gas_boiler_climate": "climate.gas_boiler",
        "elec_boiler_temp": "sensor.t_elec",
        "gas_boiler_temp": "sensor.t_gas",
        "elec_boiler_max_temp": 65.0,
        "gas_boiler_max_temp": 50.0,
        "thermostat_set_temp": 40.0,
    }
    ctrl = BoilerController(hass, config)
    return ctrl, hass


class TestStage1Bugfixes(unittest.IsolatedAsyncioTestCase):
    """Focused deterministic regression tests for Stage 1 fixes."""

    # 1. BoilerController._state_power_to_watts
    def test_state_power_to_watts_units(self):
        self.assertEqual(
            BoilerController._state_power_to_watts(_make_state("45", unit_of_measurement="W")),
            45.0,
        )
        self.assertEqual(
            BoilerController._state_power_to_watts(_make_state("2.5", unit_of_measurement="kW")),
            2500.0,
        )
        self.assertEqual(
            BoilerController._state_power_to_watts(_make_state("2.5", unit_of_measurement="кВт")),
            2500.0,
        )
        self.assertIsNone(BoilerController._state_power_to_watts(_make_state("unavailable", unit_of_measurement="W")))
        self.assertIsNone(BoilerController._state_power_to_watts(None))

    # 2. ELEC_PUMP hysteresis: stays ON at t_elec >= setpoint until t_elec <= setpoint - 10.0
    async def test_elec_pump_no_chatter_above_setpoint(self):
        states = {
            "sensor.boiler_dp": _make_state(
                "ELEC_PUMP",
                "sensor.boiler_dp",
                recommended_bypass="ON",
                schedule=[{"temp_elec_end": 65.0, "temp_gas_end": 50.0}],
            ),
            "sensor.t_elec": _make_state("63.0", "sensor.t_elec"),
            "sensor.t_gas": _make_state("40.0", "sensor.t_gas"),
            "switch.bypass_valve": _make_state("on", "switch.bypass_valve"),
            "switch.elec_heater": _make_state("off", "switch.elec_heater"),
            "switch.boiler_pump": _make_state("off", "switch.boiler_pump"),
            "climate.gas_boiler": _make_state("off", "climate.gas_boiler"),
        }
        ctrl, hass = _make_controller(states)
        ctrl.current_mode = "Auto"

        # 63.0 >= 65.0 - 2.0 -> starts pumping
        await ctrl._async_set_boiler_mode("ELEC_PUMP", "ON", expected_mode="auto")
        self.assertTrue(ctrl._elec_pump_pumping)
        pump_calls = [c for c in hass.services.async_call.call_args_list if c.args[2].get("entity_id") == "switch.boiler_pump"]
        self.assertEqual(pump_calls[-1].args[:2], ("switch", "turn_on"))

        # Update mock state to ON, raise temp to >= setpoint (66.0 >= 65.0)
        states["switch.boiler_pump"] = _make_state("on", "switch.boiler_pump")
        states["sensor.t_elec"] = _make_state("66.0", "sensor.t_elec")
        hass.services.async_call.reset_mock()

        await ctrl._async_set_boiler_mode("ELEC_PUMP", "ON", expected_mode="auto")
        self.assertTrue(ctrl._elec_pump_pumping)
        pump_calls = [c for c in hass.services.async_call.call_args_list if c.args[2].get("entity_id") == "switch.boiler_pump"]
        self.assertEqual(pump_calls, [])

        # Cools to 56.0 (> 65.0 - 10.0 = 55.0) -> still pumping
        states["sensor.t_elec"] = _make_state("56.0", "sensor.t_elec")
        await ctrl._async_set_boiler_mode("ELEC_PUMP", "ON", expected_mode="auto")
        self.assertTrue(ctrl._elec_pump_pumping)

        # Cools to 55.0 (<= setpoint - 10.0) -> stops pumping and turns pump OFF
        states["sensor.t_elec"] = _make_state("55.0", "sensor.t_elec")
        await ctrl._async_set_boiler_mode("ELEC_PUMP", "ON", expected_mode="auto")
        self.assertFalse(ctrl._elec_pump_pumping)
        pump_calls = [c for c in hass.services.async_call.call_args_list if c.args[2].get("entity_id") == "switch.boiler_pump"]
        self.assertEqual(pump_calls[-1].args[:2], ("switch", "turn_off"))

    # 3. manual_idle only controls bypass_valve and never turns off heater/gas/pump
    async def test_manual_idle_controls_only_bypass_valve(self):
        states = {
            "switch.bypass_valve": _make_state("off", "switch.bypass_valve"),
            "switch.elec_heater": _make_state("on", "switch.elec_heater"),
            "switch.boiler_pump": _make_state("on", "switch.boiler_pump"),
            "climate.gas_boiler": _make_state("heat", "climate.gas_boiler"),
        }
        ctrl, hass = _make_controller(states)
        ctrl.current_mode = "Manual"
        ctrl._manual_heating_active = False

        await ctrl._async_set_boiler_mode("IDLE", "ON", expected_mode="manual_idle")

        self.assertEqual(len(hass.services.async_call.call_args_list), 1)
        domain, service, data = hass.services.async_call.call_args_list[0].args
        self.assertEqual((domain, service, data), ("switch", "turn_on", {"entity_id": "switch.bypass_valve"}))

    # 4. Manual <-> Auto transitions
    async def test_manual_to_auto_resets_manual_state_and_cancels_pump_only_task(self):
        ctrl, hass = _make_controller()
        ctrl.current_mode = "Manual"
        ctrl._manual_heating_active = True
        ctrl._manual_pump_dump_active = True
        pump_task = asyncio.create_task(asyncio.sleep(60))
        ctrl._pump_only_task = pump_task
        ctrl._async_apply_current_dp_plan = AsyncMock()

        await ctrl.async_set_system_mode("Auto")
        await asyncio.sleep(0)

        self.assertEqual(ctrl.current_mode, "Auto")
        self.assertFalse(ctrl._manual_heating_active)
        self.assertFalse(ctrl._manual_pump_dump_active)
        self.assertIsNone(ctrl._pump_only_task)
        self.assertTrue(pump_task.cancelled())
        ctrl._async_apply_current_dp_plan.assert_awaited_once()

    async def test_auto_to_manual_turns_off_pump_unless_cwu_active(self):
        states = {"switch.boiler_pump": _make_state("on", "switch.boiler_pump")}
        ctrl, hass = _make_controller(states)
        ctrl.current_mode = "Auto"
        ctrl._cwu_active = False

        await ctrl.async_set_system_mode("Manual")
        pump_calls = [c for c in hass.services.async_call.call_args_list if c.args[2].get("entity_id") == "switch.boiler_pump"]
        self.assertEqual(len(pump_calls), 1)
        self.assertEqual(pump_calls[0].args[:2], ("switch", "turn_off"))

        # With CWU active, Auto -> Manual must keep pump running
        ctrl2, hass2 = _make_controller(states)
        ctrl2.current_mode = "Auto"
        ctrl2._cwu_active = True
        await ctrl2.async_set_system_mode("Manual")
        pump_calls2 = [c for c in hass2.services.async_call.call_args_list if c.args[2].get("entity_id") == "switch.boiler_pump"]
        self.assertEqual(pump_calls2, [])

    # 5. boiler_dp_engine.run_boiler_dp: allocated_free_slots get effective_tariff = 0.0
    def test_boiler_dp_allocated_free_slots_zero_effective_tariff(self):
        cal_data = {
            "gas_only": {"efficiency_c_per_m3": 10.0},
            "gas_with_pump": {"efficiency_c_per_m3": 10.0},
            "elec_only": {"efficiency_c_per_kwh": 20.0},
            "elec_with_pump": {"efficiency_c_per_kwh": 5.0, "heater_power_kw": 2.5},
            "standby_losses": {"gas": {}, "elec": {}},
        }
        slots = [
            {
                "date": "2026-12-15",
                "hour": 12,
                "buy_price": 2.0,
                "sell_price": 1.0,
                "physical_mode": "stop_sale",
                "expected_soc": 85.0,  # < 90.0 so slot enters allocated_free_slots
                "pv_kwh": 5.0,
                "consumption_kwh": 1.0,
                "action": "idle",
                "actual_planned_boiler_kwh": 2.0,  # adjusted_soc reaches 100%
            }
        ]
        current_action, schedule, _ = run_boiler_dp(
            slots=slots,
            t_gas_start=35.0,
            t_elec_start=50.0,
            bypass_start=False,
            t_min=40.0,
            t_max_elec=52.0,
            t_max_gas=50.0,
            vol_elec=100.0,
            vol_gas=100.0,
            gas_cost_m3=3.0,
            cal_data=cal_data,
            bat_capacity=5.12,
        )
        self.assertEqual(slots[0]["effective_tariff"], 0.0)
        self.assertEqual(current_action, "ELEC_PUMP")
        self.assertEqual(schedule[0]["mode"], "ELEC_PUMP")

    # 6. dp_engine.py: ACT_SELF_CONSUME post-processing with prior_grid_charge_buy_price uses idx safely
    def test_dp_postproc_self_consume_with_prior_gc_price(self):
        cfg = DPConfig(
            min_sell_price=0.05,
            min_discharge_price=2.0,
            battery_max_discharge_power=6.0,
            battery_max_charge_power=6.0,
            battery_min_soc=12,
            battery_capacity=10.0,
            min_energy_to_discharge=0.5,
            battery_min_soc_evening=12.0,
            battery_min_soc_morning=12.0,
            min_arbitrage_profit=0.50,
            eta_charge=0.94,
            eta_discharge=0.94,
            prior_grid_charge_buy_price=0.40,
        )
        # Slot 0 has sub-step deficit 0.05 kWh (< energy_step=0.1) so DP keeps ACT_SOL,
        # and post-processing upgrades it to ACT_SELF_CONSUME using scaled_slots[idx + 1:].
        slots = [
            {
                "date": "2026-12-15",
                "hour": 10,
                "buy_price": 1.50,
                "sell_price": 0.20,
                "pv_kwh": 0.0,
                "consumption_kwh": 0.05,
                "ev_kwh": 0.0,
                "planned_boiler_kwh": 0.0,
            },
            {
                "date": "2026-12-15",
                "hour": 11,
                "buy_price": 0.80,
                "sell_price": 0.20,
                "pv_kwh": 0.0,
                "consumption_kwh": 0.0,
                "ev_kwh": 0.0,
                "planned_boiler_kwh": 0.0,
            },
        ]
        gc_h, _, _, sc_h, _, _ = run_unified_dp(
            slots=slots,
            current_usable=4.0,
            usable_capacity=8.8,
            cycle_cost=0.05,
            terminal_value_per_kwh=0.30,
            min_end_usable=0.0,
            config=cfg,
        )
        self.assertEqual(gc_h, [])
        self.assertEqual(len(sc_h), 1)
        self.assertEqual(sc_h[0]["hour"], 10)
        self.assertAlmostEqual(sc_h[0]["planned_energy_kwh"], round(0.05 / 0.94, 2), places=2)

    # 7. _compute_safe_counter_delta: 0-drop and > max_step_kwh jump guards
    def test_compute_safe_counter_delta_guards(self):
        # Transient drop to 0.0 from > 1.0 -> ignored, baseline preserved
        self.assertEqual(
            _compute_safe_counter_delta(None, "sensor.energy", 0.0, 15.0, max_step_kwh=30.0),
            (None, 15.0, False),
        )
        # Anomalous jump > max_step_kwh -> no delta added, baseline advanced
        self.assertEqual(
            _compute_safe_counter_delta(None, "sensor.energy", 55.0, 15.0, max_step_kwh=30.0),
            (None, 55.0, True),
        )
        # Normal increment -> valid delta returned
        self.assertEqual(
            _compute_safe_counter_delta(None, "sensor.energy", 17.5, 15.0, max_step_kwh=30.0),
            (2.5, 17.5, True),
        )

    # 8. Restored date helpers & EmsMonthlySellableEnergySensor monthly reset / mid-month 0.0 filter
    def test_resolve_restored_dates_and_monthly_sellable_reset(self):
        now = datetime(2026, 12, 15, 14, 0, tzinfo=timezone.utc)

        st_date = SimpleNamespace(attributes={"last_date": "2026-12-14"}, last_updated=None)
        self.assertEqual(_resolve_restored_local_date(st_date, now), "2026-12-14")

        st_legacy_stale = SimpleNamespace(attributes={"last_day": 14}, last_updated=None)
        self.assertEqual(_resolve_restored_local_date(st_legacy_stale, now), "__stale_day__")

        st_reset = SimpleNamespace(attributes={"last_reset_day": "2026-12-15"}, last_updated=None)
        self.assertEqual(_resolve_restored_reset_date(st_reset, now), "2026-12-15")

        st_reset_stale = SimpleNamespace(attributes={"last_reset_day": 1}, last_updated=None)
        self.assertEqual(_resolve_restored_reset_date(st_reset_stale, now), "__stale_day__")

    async def test_monthly_sellable_midmonth_zero_filtered_and_first_of_month_reset(self):
        states = {
            "sensor.pv_total": _make_state("25.0", "sensor.pv_total", unit_of_measurement="kWh", state_class="total"),
            "sensor.export_total": _make_state("10.0", "sensor.export_total", unit_of_measurement="kWh", state_class="total"),
        }
        hass = _make_fake_hass(states)
        entry = SimpleNamespace(
            data={
                "limit_export_to_monthly_pv": True,
                "pv_total_production_sensor": "sensor.pv_total",
                "monthly_export_sensor": "sensor.export_total",
                "monthly_export_safety_margin_kwh": 0.0,
            },
            options={},
        )
        sensor = EmsMonthlySellableEnergySensor("entry1", "EMS", entry)
        sensor.hass = hass

        with patch("homeassistant.util.dt.now", return_value=datetime(2026, 12, 15, 14, 0, tzinfo=timezone.utc)):
            sensor._current_month = "2026-12"
            self.assertEqual(sensor._compute_channel_month_kwh("pv"), 25.0)

            # Mid-month transient 0.0 must be filtered out and keep previous 25.0
            states["sensor.pv_total"] = _make_state("0.0", "sensor.pv_total", unit_of_measurement="kWh", state_class="total")
            self.assertEqual(sensor._compute_channel_month_kwh("pv"), 25.0)

        # 1st of month rollover sets pending_monthly_reset=True for is_total=True channels
        states["sensor.pv_total"] = _make_state("25.0", "sensor.pv_total", unit_of_measurement="kWh", state_class="total")
        with patch("homeassistant.util.dt.now", return_value=datetime(2027, 1, 1, 0, 0, tzinfo=timezone.utc)):
            await sensor._async_handle_month_rollover("2027-01")
            self.assertTrue(sensor._channels["pv"]["pending_monthly_reset"])
            self.assertTrue(sensor._channels["export"]["pending_monthly_reset"])

            # Sensor resets to 0.0 on the 1st -> accepted and clears pending_monthly_reset
            states["sensor.pv_total"] = _make_state("0.0", "sensor.pv_total", unit_of_measurement="kWh", state_class="total")
            self.assertEqual(sensor._compute_channel_month_kwh("pv"), 0.0)
            self.assertFalse(sensor._channels["pv"]["pending_monthly_reset"])

    # 9. statistics.async_get_monthly_counter_stats passes units={"energy": "kWh"}
    async def test_async_get_monthly_counter_stats_passes_energy_kwh_unit(self):
        month_start = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
        now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
        sensor_id = "sensor.pv_total"
        fake_stats = {
            sensor_id: [
                {"start": (month_start - timedelta(hours=1)).timestamp(), "sum": 100.0, "state": 100.0},
                {"start": month_start.timestamp(), "sum": 100.0, "state": 100.0},
                {"start": (month_start + timedelta(hours=1)).timestamp(), "sum": 102.5, "state": 102.5},
            ]
        }
        spy_stats = MagicMock(return_value=fake_stats)

        async def _exec(fn, *args):
            return fn(*args)

        hass = SimpleNamespace(
            config=SimpleNamespace(components={"recorder"}),
            data={},
            async_add_executor_job=_exec,
        )

        with (
            patch("homeassistant.components.recorder.statistics.statistics_during_period", spy_stats),
            patch("homeassistant.util.dt.now", return_value=now),
        ):
            res = await async_get_monthly_counter_stats(hass, sensor_id, month_start)

        self.assertIsNotNone(res)
        spy_stats.assert_called_once()
        self.assertEqual(spy_stats.call_args.args[5], {"energy": "kWh"})


if __name__ == "__main__":
    unittest.main()
