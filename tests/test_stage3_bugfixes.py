"""Deterministic regression tests for Stage 3 bugfixes."""
from __future__ import annotations

import os
import re
import sys
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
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
    if not hasattr(ha_core, "ServiceCall"):
        ha_core.ServiceCall = type("ServiceCall", (), {})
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
        dt_mod.now = lambda: datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
    if not hasattr(dt_mod, "as_local"):
        dt_mod.as_local = lambda d: d
    if not hasattr(dt_mod, "as_utc"):
        dt_mod.as_utc = lambda d: d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    if not hasattr(dt_mod, "parse_datetime"):
        dt_mod.parse_datetime = lambda s: datetime.fromisoformat(s)
    ha_util.dt = dt_mod

    ha_helpers = _get_or_create_mod("homeassistant.helpers", is_pkg=True)
    ha_cv = _get_or_create_mod("homeassistant.helpers.config_validation")
    if not hasattr(ha_cv, "string"):
        ha_cv.string = str
    ha_helpers.config_validation = ha_cv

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


_ensure_ha_stubs()

from custom_components.ems.boiler_controller import BoilerController  # noqa: E402
from custom_components.ems.const import DOMAIN  # noqa: E402
from custom_components.ems.sensor import EmsDpSensor  # noqa: E402
from custom_components.ems.services import _get_entry_data  # noqa: E402


def _make_fake_hass(data: dict | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        states=SimpleNamespace(get=lambda eid: None),
        services=SimpleNamespace(async_call=AsyncMock()),
        bus=SimpleNamespace(
            async_fire=MagicMock(),
            async_listen=MagicMock(return_value=lambda: None),
        ),
        data=data if data is not None else {},
        config=SimpleNamespace(components=set()),
    )


class TestStage3Bugfixes(unittest.IsolatedAsyncioTestCase):
    """Focused deterministic regression tests for Stage 3 fixes."""

    # 1. services._get_entry_data safety checks
    def test_get_entry_data_handles_missing_non_dict_unloaded_and_valid(self):
        # Missing DOMAIN
        hass_empty = _make_fake_hass({})
        self.assertIsNone(_get_entry_data(hass_empty, "entry_1"))

        # DOMAIN value is not a dict
        hass_bad_domain = _make_fake_hass({DOMAIN: ["invalid"]})
        self.assertIsNone(_get_entry_data(hass_bad_domain, "entry_1"))

        # entry_id points to non-dict (e.g. "debug": True) or is unloaded/missing
        payload = {"storage": object()}
        hass = _make_fake_hass(
            {
                DOMAIN: {
                    "debug": True,
                    "entry_valid": payload,
                }
            }
        )
        self.assertIsNone(_get_entry_data(hass, "debug"))
        self.assertIsNone(_get_entry_data(hass, "entry_unloaded"))
        self.assertIs(_get_entry_data(hass, "entry_valid"), payload)

    # 2. EmsDpSensor registration and guarded cleanup of "dp_sensor"
    async def test_dp_sensor_registers_and_only_removes_self(self):
        entry = SimpleNamespace(data={}, options={})
        hass = _make_fake_hass({})

        sensor_old = EmsDpSensor("entry_dp", "EMS", entry)
        sensor_old.hass = hass
        sensor_old.async_update_strategy = AsyncMock()

        with (
            patch("custom_components.ems.sensor.async_track_time_change", return_value=lambda: None),
            patch("custom_components.ems.sensor.async_track_state_change_event", return_value=lambda: None),
        ):
            await sensor_old.async_added_to_hass()

        self.assertIs(hass.data[DOMAIN]["entry_dp"]["dp_sensor"], sensor_old)

        # Removing when dp_sensor points to a newer instance must NOT clobber the newer one
        sensor_new = EmsDpSensor("entry_dp", "EMS", entry)
        sensor_new.hass = hass
        hass.data[DOMAIN]["entry_dp"]["dp_sensor"] = sensor_new

        await sensor_old.async_will_remove_from_hass()
        self.assertIs(hass.data[DOMAIN]["entry_dp"]["dp_sensor"], sensor_new)

        # Removing the currently registered instance deletes "dp_sensor"
        await sensor_new.async_will_remove_from_hass()
        self.assertNotIn("dp_sensor", hass.data[DOMAIN]["entry_dp"])

    # 3. BoilerController DHW EMA idempotency, :02d / legacy keys, numeric sorting, midnight date
    def test_finalize_dhw_hour_ema_runs_once_per_hour_and_recognizes_legacy_keys(self):
        hass = _make_fake_hass()
        with patch("custom_components.ems.boiler_controller.Store", return_value=MagicMock()):
            ctrl = BoilerController(hass, {})

        target_day = date(2026, 12, 16)  # weekday() == 2 (Wednesday)
        weekday_key = str(target_day.weekday())
        ctrl._dhw_daily_profiles = {weekday_key: [0.0] * 24}
        ctrl._dhw_hourly_profile = [0.0] * 24
        ctrl._dhw_hourly_profile[9] = 3.5  # 3.5 / 0.035 = 100.0 L -> EMA = 0.15 * 100 = 15.0

        ctrl._finalize_dhw_hour_ema(target_day, 9)
        expected_ema = round(0.15 * (3.5 / 0.035), 1)
        self.assertAlmostEqual(ctrl._dhw_daily_profiles[weekday_key][9], expected_ema, places=4)
        self.assertIn("2026-12-16:09", ctrl._dhw_ema_finalized_hours)

        # Calling again for the same hour must be a no-op even if hourly profile changed
        ctrl._dhw_hourly_profile[9] = 14.0
        ctrl._finalize_dhw_hour_ema(target_day, 9)
        self.assertAlmostEqual(ctrl._dhw_daily_profiles[weekday_key][9], expected_ema, places=4)

        # Legacy unpadded key ("YYYY-MM-DD:H") already present prevents re-finalization
        ctrl._dhw_ema_finalized_hours.add("2026-12-16:5")
        ctrl._dhw_daily_profiles[weekday_key][5] = 42.0
        ctrl._dhw_hourly_profile[5] = 7.0
        ctrl._finalize_dhw_hour_ema(target_day, 5)
        self.assertEqual(ctrl._dhw_daily_profiles[weekday_key][5], 42.0)

    def test_dhw_finalized_hours_trimming_uses_numeric_hour_order(self):
        hass = _make_fake_hass()
        with patch("custom_components.ems.boiler_controller.Store", return_value=MagicMock()):
            ctrl = BoilerController(hass, {})

        # Build explicit 49 keys starting at 2026-12-15:9 (legacy hour 9) through 2026-12-17:09
        # to directly verify :09 sorts BEFORE :10 (not lexicographically after "10").
        ordered_49 = (
            ["2026-12-15:9"]  # legacy hour 9 -> must be considered oldest and evicted!
            + [f"2026-12-15:{h:02d}" for h in range(10, 24)]
            + [f"2026-12-16:{h:02d}" for h in range(24)]
            + [f"2026-12-17:{h:02d}" for h in range(10)]
        )
        self.assertEqual(len(ordered_49), 49)
        ctrl._dhw_ema_finalized_hours = set(ordered_49)

        # _build_water_stats_data trims to last 48 numerically sorted keys
        payload = ctrl._build_water_stats_data()
        kept = payload["dhw_ema_finalized_hours"]
        self.assertEqual(len(kept), 48)
        self.assertNotIn("2026-12-15:9", kept)
        self.assertIn("2026-12-15:10", kept)
        self.assertEqual(kept[0], "2026-12-15:10")
        self.assertEqual(kept[-1], "2026-12-17:09")

        # _finalize_dhw_hour_ema also trims >48 using numeric hour sorting
        ctrl._dhw_ema_finalized_hours = set(ordered_49)
        ctrl._finalize_dhw_hour_ema(date(2026, 12, 17), 10)
        self.assertEqual(len(ctrl._dhw_ema_finalized_hours), 48)
        self.assertNotIn("2026-12-15:9", ctrl._dhw_ema_finalized_hours)
        self.assertNotIn("2026-12-15:10", ctrl._dhw_ema_finalized_hours)
        self.assertIn("2026-12-15:11", ctrl._dhw_ema_finalized_hours)
        self.assertIn("2026-12-17:10", ctrl._dhw_ema_finalized_hours)

    def test_build_water_stats_data_preserves_water_stats_date_after_midnight(self):
        hass = _make_fake_hass()
        with patch("custom_components.ems.boiler_controller.Store", return_value=MagicMock()):
            ctrl = BoilerController(hass, {})

        ctrl._water_stats_date = date(2026, 12, 16)
        ctrl._water_stats_hour = 23
        ctrl._today_hot_water_liters = 85.0

        # Delayed async_delay_save callback fires after midnight on 2026-12-17 00:00:04
        after_midnight = datetime(2026, 12, 17, 0, 0, 4, tzinfo=timezone.utc)
        with patch("homeassistant.util.dt.now", return_value=after_midnight):
            payload = ctrl._build_water_stats_data()

        self.assertEqual(payload["date"], "2026-12-16")
        self.assertEqual(payload["water_stats_hour"], 23)
        self.assertEqual(payload["today_hot_water_liters"], 85.0)

    async def test_async_load_water_stats_normalizes_keys_and_finalizes_previous_day(self):
        hass = _make_fake_hass()
        saved_dhw = [0.0] * 24
        saved_dhw[22] = 0.7  # 0.7 / 0.035 = 20.0 L -> EMA = 0.15 * 20 = 3.0
        fake_store = SimpleNamespace(
            async_load=AsyncMock(
                return_value={
                    "date": "2026-12-16",
                    "water_stats_hour": 22,
                    "today_cold_water_liters": 120.0,
                    "today_hot_water_liters": 40.0,
                    "dhw_daily_profiles": {},
                    "dhw_hourly_profile": saved_dhw,
                    "dhw_ema_finalized_hours": ["2026-12-16:8", "2026-12-16:10"],
                }
            )
        )
        with patch("custom_components.ems.boiler_controller.Store", return_value=fake_store):
            ctrl = BoilerController(hass, {})

        now = datetime(2026, 12, 17, 8, 15, tzinfo=timezone.utc)
        with patch("homeassistant.util.dt.now", return_value=now):
            await ctrl._async_load_water_stats()

        # Legacy key normalized to :02d, and previous day's hour 22 finalized once
        self.assertIn("2026-12-16:08", ctrl._dhw_ema_finalized_hours)
        self.assertIn("2026-12-16:10", ctrl._dhw_ema_finalized_hours)
        self.assertIn("2026-12-16:22", ctrl._dhw_ema_finalized_hours)
        self.assertNotIn("2026-12-16:8", ctrl._dhw_ema_finalized_hours)
        wednesday = str(date(2026, 12, 16).weekday())
        self.assertAlmostEqual(ctrl._dhw_daily_profiles[wednesday][22], 3.0, places=4)
        # New day counters reset to today
        self.assertEqual(ctrl._water_stats_date, date(2026, 12, 17))
        self.assertEqual(ctrl._water_stats_hour, 8)
        self.assertEqual(ctrl._today_cold_water_liters, 0.0)
        self.assertEqual(ctrl._today_hot_water_liters, 0.0)

    # 4. boiler-card.js static regressions
    def test_boiler_card_js_static_regressions(self):
        card_path = Path(project_root) / "custom_components" / "ems" / "www" / "boiler-card.js"
        content = card_path.read_text(encoding="utf-8")

        self.assertNotIn("return None;", content)

        match = re.search(
            r"_renderError\s*\([^)]*\)\s*\{(?P<body>[\s\S]*?)\n\s*\}",
            content,
        )
        self.assertIsNotNone(match, "_renderError method must exist in boiler-card.js")
        body = match.group("body")
        self.assertIn(".textContent", body)
        self.assertNotIn("${msg", body)


if __name__ == "__main__":
    unittest.main()
