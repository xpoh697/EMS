"""Deterministic regression tests for Stage 2 bugfixes."""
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

            async def async_will_remove_from_hass(self) -> None:
                pass

            def async_on_remove(self, unsub) -> None:
                pass

            def async_write_ha_state(self) -> None:
                pass

        ha_sensor.SensorEntity = _DummySensorEntity
    elif not hasattr(ha_sensor.SensorEntity, "async_will_remove_from_hass"):
        async def _noop_remove(self) -> None:
            pass

        ha_sensor.SensorEntity.async_will_remove_from_hass = _noop_remove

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

from custom_components.ems.const import DOMAIN, PRICE_MODE_SENSOR  # noqa: E402
from custom_components.ems.dp_engine import (  # noqa: E402
    DPConfig,
    compute_top_off_power_w,
    run_unified_dp,
)
from custom_components.ems.sensor import (  # noqa: E402
    EmsDpSensor,
    EmsSchedulerSensor,
    _safe_float,
    _safe_int,
)
from custom_components.ems.statistics import _calculate_hourly_averages  # noqa: E402
from custom_components.ems.storage import EmsScheduleStorage  # noqa: E402
from custom_components.ems.utils import (  # noqa: E402
    map_dp_to_physical,
    parse_price_sensor,
    resolve_hourly_tariffs,
)


def _make_state(state: str, entity_id: str = "sensor.test", **attrs) -> SimpleNamespace:
    return SimpleNamespace(
        entity_id=entity_id,
        state=str(state),
        attributes=attrs,
        last_updated=None,
    )


def _make_fake_hass(states_map: dict[str, SimpleNamespace] | None = None) -> SimpleNamespace:
    states = states_map if states_map is not None else {}
    return SimpleNamespace(
        states=SimpleNamespace(get=lambda eid: states.get(eid)),
        services=SimpleNamespace(async_call=AsyncMock()),
        bus=SimpleNamespace(async_fire=MagicMock()),
        data={},
        config=SimpleNamespace(components=set()),
    )


class TestStage2Bugfixes(unittest.IsolatedAsyncioTestCase):
    """Focused deterministic regression tests for Stage 2 fixes."""

    # 1. storage.py: synced_options sync & async_save lock + snapshot copy
    async def test_storage_synced_options_applies_changed_and_preserves_unchanged_runtime(self):
        hass = _make_fake_hass()
        fake_store = SimpleNamespace(
            async_load=AsyncMock(
                return_value={
                    "synced_options": {
                        "max_daily_discharge_kwh": 5.0,
                        "cheap_day_precharge_enabled": False,
                        "price_stats_days": 28,
                    },
                    # Runtime values differ from synced_options
                    "max_daily_discharge_kwh": 8.5,
                    "cheap_day_precharge_enabled": True,
                    "price_stats_days": 14,
                }
            ),
            async_save=AsyncMock(),
        )
        entry = SimpleNamespace(
            data={},
            options={
                "max_daily_discharge_kwh": 12.0,  # Changed vs synced_options (5.0)
                "cheap_day_precharge_enabled": False,  # Unchanged vs synced_options (False)
                "price_stats_days": 28,  # Unchanged vs synced_options (28)
            },
        )
        with patch("custom_components.ems.storage.Store", return_value=fake_store):
            storage = EmsScheduleStorage(hass, "entry_sync")
            await storage.async_load(entry)

        # Changed option overrides stored runtime value; unchanged options preserve runtime values
        self.assertEqual(storage.max_daily_discharge_kwh, 12.0)
        self.assertTrue(storage.cheap_day_precharge_enabled)
        self.assertEqual(storage.price_stats_days, 14)
        self.assertEqual(
            storage._synced_options["max_daily_discharge_kwh"],
            12.0,
        )

    async def test_storage_async_save_uses_lock_and_snapshot_copy(self):
        hass = _make_fake_hass()
        saved_payloads: list[dict] = []
        in_flight = 0
        max_concurrent = 0

        with patch("custom_components.ems.storage.Store") as mock_store_cls:
            storage = EmsScheduleStorage(hass, "entry_lock")

            async def _fake_async_save(payload: dict) -> None:
                nonlocal in_flight, max_concurrent
                in_flight += 1
                max_concurrent = max(max_concurrent, in_flight)
                # Mutate live storage structures while save is awaiting I/O
                storage._overrides["2026-12-15"]["10"] = "mutated_after_snapshot"
                storage.monthly_baselines["2026-12"]["pv"]["val"] = 999.0
                await asyncio.sleep(0.01)
                saved_payloads.append(payload)
                in_flight -= 1

            mock_store_cls.return_value = SimpleNamespace(
                async_load=AsyncMock(return_value=None),
                async_save=_fake_async_save,
            )
            storage._store = mock_store_cls.return_value
            storage._overrides = {"2026-12-15": {"10": "discharge"}}
            storage.monthly_baselines = {"2026-12": {"pv": {"val": 10.0}}}

            await asyncio.gather(storage.async_save(), storage.async_save())

        self.assertEqual(max_concurrent, 1)
        self.assertEqual(len(saved_payloads), 2)
        # First save snapshot must not see the in-flight mutation of live dicts
        self.assertEqual(saved_payloads[0]["overrides"]["2026-12-15"]["10"], "discharge")
        self.assertEqual(saved_payloads[0]["monthly_baselines"]["2026-12"]["pv"]["val"], 10.0)

    # 2. dp_engine.py: compute_top_off_power_w, downgrades, fractional slot
    def test_compute_top_off_power_w_respects_zero_bms_ccl(self):
        self.assertEqual(
            compute_top_off_power_w(
                requested_w=4000.0,
                bat_max_charge_power=6000.0,
                bms_ccl_max_w=0.0,
            ),
            0.0,
        )
        self.assertEqual(
            compute_top_off_power_w(
                requested_w=4000.0,
                bat_max_charge_power=6000.0,
                bms_ccl_max_w=1500.0,
            ),
            1500.0,
        )
        self.assertEqual(
            compute_top_off_power_w(
                requested_w=1000.0,
                bat_max_charge_power=6000.0,
                bms_ccl_max_w=None,
            ),
            3500.0,
        )

    def test_dp_downgrade_dis_to_self_consume_caps_amount(self):
        cfg = DPConfig(
            min_sell_price=0.05,
            min_discharge_price=1.0,
            battery_max_discharge_power=5.0,
            battery_max_charge_power=5.0,
            battery_min_soc=12,
            battery_capacity=10.0,
            min_energy_to_discharge=2.0,
            battery_min_soc_evening=12.0,
            battery_min_soc_morning=12.0,
            eta_charge=0.95,
            eta_discharge=0.80,
        )
        slots = [
            {
                "date": "2026-12-15",
                "hour": 14,
                "buy_price": 2.50,
                "sell_price": 2.00,
                "pv_kwh": 0.0,
                "consumption_kwh": 1.0,
                "ev_kwh": 0.0,
                "planned_boiler_kwh": 0.0,
            }
        ]
        _, dis_h, _, sc_h, _, _ = run_unified_dp(
            slots=slots,
            current_usable=2.0,
            usable_capacity=8.8,
            cycle_cost=0.05,
            terminal_value_per_kwh=0.10,
            min_end_usable=0.0,
            config=cfg,
        )
        # DP picks ACT_DIS(2.0 kWh), battery_to_grid=1.0 < min_energy_to_discharge(2.0)
        # -> downgraded to ACT_SELF_CONSUME capped at home_deficit / eta_d = 1.0 / 0.8 = 1.25 kWh
        self.assertEqual(dis_h, [])
        self.assertEqual(len(sc_h), 1)
        self.assertAlmostEqual(sc_h[0]["planned_energy_kwh"], 1.25, places=2)

    def test_dp_downgrade_grid_charge_to_pv_charge_caps_amount(self):
        cfg = DPConfig(
            min_sell_price=0.05,
            min_discharge_price=2.0,
            battery_max_discharge_power=5.0,
            battery_max_charge_power=5.0,
            battery_min_soc=12,
            battery_capacity=10.0,
            min_energy_to_discharge=0.5,
            battery_min_soc_evening=12.0,
            battery_min_soc_morning=12.0,
            eta_charge=0.95,
            eta_discharge=0.95,
        )
        # avail_cap = 8.8 - 7.6 = 1.2 kWh, pv_surplus = 1.0 kWh, soc = 88% < 95%.
        # DP picks ACT_GRID_CHARGE(1.2 kWh), net_grid = 0.2 < 0.25 -> downgraded to ACT_PV_CHARGE(1.0 kWh)
        slots = [
            {
                "date": "2026-12-15",
                "hour": 11,
                "buy_price": 0.05,
                "sell_price": 0.01,
                "pv_kwh": 1.0,
                "consumption_kwh": 0.0,
                "ev_kwh": 0.0,
                "planned_boiler_kwh": 0.0,
            },
            {
                "date": "2026-12-15",
                "hour": 12,
                "buy_price": 2.00,
                "sell_price": 0.01,
                "pv_kwh": 0.0,
                "consumption_kwh": 1.5,
                "ev_kwh": 0.0,
                "planned_boiler_kwh": 0.0,
            },
        ]
        gc_h, _, pvc_h, _, _, _ = run_unified_dp(
            slots=slots,
            current_usable=7.6,
            usable_capacity=8.8,
            cycle_cost=0.05,
            terminal_value_per_kwh=0.50,
            min_end_usable=0.0,
            config=cfg,
        )
        self.assertEqual(gc_h, [])
        self.assertEqual(len(pvc_h), 1)
        self.assertAlmostEqual(pvc_h[0]["charge_kwh"], 1.0, places=2)

    def test_dp_fractional_slot_preserves_valid_grid_charge(self):
        cfg = DPConfig(
            min_sell_price=0.05,
            min_discharge_price=2.0,
            battery_max_discharge_power=5.0,
            battery_max_charge_power=2.0,
            battery_min_soc=12,
            battery_capacity=10.0,
            min_energy_to_discharge=0.5,
            battery_min_soc_evening=12.0,
            battery_min_soc_morning=12.0,
            eta_charge=0.95,
            eta_discharge=0.95,
        )
        slots = [
            {
                "date": "2026-12-15",
                "hour": 10,
                "buy_price": 0.05,
                "sell_price": 0.01,
                "pv_kwh": 0.0,
                "consumption_kwh": 0.0,
                "ev_kwh": 0.0,
                "planned_boiler_kwh": 0.0,
            },
            {
                "date": "2026-12-15",
                "hour": 11,
                "buy_price": 2.00,
                "sell_price": 0.01,
                "pv_kwh": 0.0,
                "consumption_kwh": 2.0,
                "ev_kwh": 0.0,
                "planned_boiler_kwh": 0.0,
            },
        ]
        # remaining_hour_fraction = 0.1 -> max slot charge = 0.2 kWh (< 0.25 raw),
        # but effective_net_grid = 0.2 / 0.1 = 2.0 >= 0.25 -> must NOT downgrade ACT_GRID_CHARGE
        gc_h, _, _, _, _, _ = run_unified_dp(
            slots=slots,
            current_usable=0.0,
            usable_capacity=8.8,
            cycle_cost=0.05,
            terminal_value_per_kwh=0.50,
            min_end_usable=0.0,
            config=cfg,
            remaining_hour_fraction=0.1,
        )
        self.assertEqual(len(gc_h), 1)
        self.assertEqual(gc_h[0]["hour"], 10)
        self.assertAlmostEqual(gc_h[0]["planned_energy_kwh"], 0.2, places=2)

    # 3. utils.py: PradCast parsing resilience, map_dp_to_physical boundary, midnight rollover
    def test_parse_price_sensor_pradcast_ignores_invalid_entries(self):
        now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
        st = _make_state(
            "ok",
            "sensor.pradcast_today",
            date="2026-12-15",
            prices=[
                {"hour": "not_an_int", "price_kwh": 0.5},
                {"hour": -1, "price_kwh": 0.5},
                {"hour": 24, "price_kwh": 0.5},
                {"hour": 3, "price_kwh": "bad_float"},
                {"hour": 4, "price_kwh": None, "price": "bad_mwh"},
                "not_a_dict",
                {"hour": 5, "price_kwh": 0.42},
            ],
        )
        with patch("homeassistant.util.dt.now", return_value=now):
            today, tomorrow, today_ok, tomorrow_ok = parse_price_sensor(st)

        self.assertTrue(today_ok)
        self.assertFalse(tomorrow_ok)
        self.assertAlmostEqual(today[5], 0.42, places=6)
        self.assertEqual(today[3], 0.0)
        self.assertEqual(today[4], 0.0)
        self.assertEqual(tomorrow, [0.0] * 24)

    def test_map_dp_to_physical_equal_sell_and_min_sell_not_stop_sale(self):
        mode, _ = map_dp_to_physical(
            action="self_consume",
            sell_price=0.25,
            pv_kwh=1.0,
            min_sell_price=0.25,
            min_discharge_price=1.0,
            cheap_ahead=False,
        )
        self.assertEqual(mode, "sale_pv")

        mode_export, _ = map_dp_to_physical(
            action="solar_export",
            sell_price=0.25,
            pv_kwh=1.0,
            min_sell_price=0.25,
            min_discharge_price=1.0,
            cheap_ahead=False,
        )
        self.assertEqual(mode_export, "sale_pv_no_bat")

    def test_resolve_hourly_tariffs_midnight_rollover_sets_buy_today_has_data(self):
        now = datetime(2026, 12, 16, 0, 0, 10, tzinfo=timezone.utc)
        empty_buy = _make_state("0.0", "sensor.buy_price")
        empty_sell = _make_state("0.0", "sensor.sell_price")
        prev_buy_tmr = [0.65] * 24

        with patch("homeassistant.util.dt.now", return_value=now):
            res = resolve_hourly_tariffs(
                buy_mode=PRICE_MODE_SENSOR,
                buy_fixed=None,
                buy_state=empty_buy,
                sell_mode=PRICE_MODE_SENSOR,
                sell_fixed=None,
                sell_state=empty_sell,
                prev_buy_tomorrow=prev_buy_tmr,
            )

        self.assertTrue(res["buy_today_has_data"])
        self.assertTrue(res["buy_rollover_used"])
        self.assertEqual(res["buy_today"], prev_buy_tmr)
        self.assertEqual(res["today_source"], "pstryk")

    # 4. statistics.py: _calculate_hourly_averages converts tz-aware datetime
    def test_calculate_hourly_averages_converts_tz_aware_datetime(self):
        local_tz = timezone(timedelta(hours=2))
        # 2026-12-15 23:00 UTC (Tuesday, hour 23) == 2026-12-16 01:00+02:00 (Wednesday, hour 1)
        stats_list = [
            {"start": datetime(2026, 12, 15, 22, 0, tzinfo=timezone.utc), "sum": 10.0},
            {"start": datetime(2026, 12, 15, 23, 0, tzinfo=timezone.utc), "sum": 13.5},
        ]
        avgs = _calculate_hourly_averages(stats_list, local_tz)
        self.assertIsNotNone(avgs)
        self.assertIn(2, avgs)  # Wednesday
        self.assertAlmostEqual(avgs[2][1], 3.5, places=4)
        self.assertNotIn(1, avgs)  # Not Tuesday hour 23 UTC

    # 5. EmsSchedulerSensor: OffGrid priority over bat_emergency, attribute-only guard, _safe_float/_safe_int
    def test_scheduler_offgrid_overrides_bat_emergency_and_zeroes_power(self):
        now = datetime(2026, 12, 15, 14, 15, tzinfo=timezone.utc)
        dp_schedule = [
            {
                "date": "2026-12-15",
                "hour": 14,
                "action": "discharge",
                "physical_mode": "sale_pv_bat",
                "energy_kwh": 2.0,
                "buy_price": 1.0,
                "sell_price": 1.5,
                "pv_kwh": 0.0,
                "consumption_kwh": 1.0,
                "soc": 5.0,
            }
        ]
        states = {
            "sensor.bat_soc": _make_state("5.0", "sensor.bat_soc"),
            "sensor.dp": _make_state("discharge", "sensor.dp", schedule=dp_schedule),
        }
        hass = _make_fake_hass(states)
        storage = SimpleNamespace(
            get_overrides=lambda: {},
            min_bat_soc_evening=15.0,
            min_bat_soc_morning=15.0,
            min_sell_price=0.1,
            min_discharge_price=0.5,
            last_override_change=None,
            max_daily_discharge_kwh=0.0,
        )
        hass.data[DOMAIN] = {"entry_og": {"storage": storage}}
        entry = SimpleNamespace(
            data={
                "battery_soc_entity": "sensor.bat_soc",
                "bat_soc_emergency": 10.0,
                "battery_capacity": 10.0,
                "battery_min_soc": 12.0,
                "battery_max_discharge_power": 5.0,
                "battery_max_charge_power": 5.0,
            },
            options={},
        )
        scheduler = EmsSchedulerSensor("entry_og", "EMS", entry)
        scheduler.hass = hass
        scheduler._grid_outage = True
        scheduler._grid_outage_start = now.isoformat()

        with patch("homeassistant.util.dt.now", return_value=now):
            self.assertEqual(scheduler.native_value, "OffGrid")
            attrs = scheduler.extra_state_attributes

        self.assertEqual(attrs["raw_mode"], "OffGrid")
        self.assertEqual(attrs["active_override"], "OffGrid")
        self.assertEqual(attrs["power"], 0.0)
        self.assertEqual(attrs["amps"], 0.0)
        self.assertEqual(attrs["current_plan"][0]["action"], "OffGrid")
        self.assertEqual(attrs["current_plan"][0]["physical_mode"], "OffGrid")
        self.assertEqual(attrs["current_plan"][0]["power_w"], 0.0)
        self.assertEqual(attrs["current_plan"][0]["current_a"], 0.0)

    async def test_scheduler_grid_changed_ignores_attribute_only_on_event(self):
        hass = _make_fake_hass()
        entry = SimpleNamespace(data={}, options={})
        scheduler = EmsSchedulerSensor("entry_grid", "EMS", entry)
        scheduler.hass = hass
        scheduler._grid_sensor_id = "binary_sensor.grid"
        scheduler._grid_outage = True
        existing_canceler = MagicMock()
        scheduler._grid_recovery_timer_canceler = existing_canceler

        attr_only_event = SimpleNamespace(
            data={
                "old_state": _make_state("on", "binary_sensor.grid", voltage=230),
                "new_state": _make_state("on", "binary_sensor.grid", voltage=231),
            }
        )
        with patch("custom_components.ems.sensor.async_call_later") as mock_call_later:
            await scheduler._async_grid_changed(attr_only_event)

        existing_canceler.assert_not_called()
        mock_call_later.assert_not_called()
        self.assertIs(scheduler._grid_recovery_timer_canceler, existing_canceler)

    def test_safe_float_and_safe_int_edge_cases(self):
        self.assertIsNone(_safe_float(None))
        self.assertEqual(_safe_float(None, default=1.5), 1.5)
        self.assertEqual(_safe_float("unavailable", default=-1.0), -1.0)
        self.assertAlmostEqual(_safe_float("12.34"), 12.34, places=4)

        self.assertIsNone(_safe_int(None))
        self.assertEqual(_safe_int(None, default=7), 7)
        self.assertEqual(_safe_int("bad", default=0), 0)
        self.assertEqual(_safe_int("3.14", default=-1), -1)
        self.assertEqual(_safe_int("42"), 42)

    # 6. EmsDpSensor / EmsSchedulerSensor: async_will_remove_from_hass cancels pending timers
    async def test_will_remove_from_hass_cancels_dp_and_scheduler_timers(self):
        entry = SimpleNamespace(data={}, options={})

        dp_sensor = EmsDpSensor("entry_rm", "EMS", entry)
        midnight_unsub = MagicMock()
        dp_sensor._midnight_timer_unsub = midnight_unsub
        await dp_sensor.async_will_remove_from_hass()
        midnight_unsub.assert_called_once()
        self.assertIsNone(dp_sensor._midnight_timer_unsub)

        scheduler = EmsSchedulerSensor("entry_rm", "EMS", entry)
        recovery_unsub = MagicMock()
        scheduler._grid_recovery_timer_canceler = recovery_unsub
        await scheduler.async_will_remove_from_hass()
        recovery_unsub.assert_called_once()
        self.assertIsNone(scheduler._grid_recovery_timer_canceler)


if __name__ == "__main__":
    unittest.main()
