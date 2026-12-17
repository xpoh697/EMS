import datetime
import logging
import asyncio
from homeassistant.core import HomeAssistant
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_interval,
    async_track_time_change,
)
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.const import ATTR_ENTITY_ID, ATTR_TEMPERATURE, SERVICE_TURN_OFF, SERVICE_TURN_ON, STATE_ON, STATE_OFF
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from homeassistant.helpers.storage import Store
from .const import (
    CONF_CALIBRATION_TYPE,
    CONF_WATER_FLOW_SENSOR,
    CONF_TOTAL_WATER_METER_SENSOR,
    CONF_PEOPLE_HOME_SENSOR,
    CONF_BOILER_WARM_DIFF,
    DEFAULT_BOILER_WARM_DIFF,
    CONF_CWU_REQUEST_ENTITY,
    CONF_CWU_SETPOINT_ENTITY,
    CONF_HW_CIRCULATION_PUMP,
    CONF_HW_CIRCULATION_RETURN_TEMP,
    CONF_THERMOSTAT_SET_TEMP,
    DEFAULT_THERMOSTAT_SET_TEMP,
    CONF_BAT_SOC_ENTITY,
)

_LOGGER = logging.getLogger(__name__)

class BoilerController:
    def __init__(self, hass: HomeAssistant, config: dict):
        self.hass = hass
        self.config = config
        self.entry_id = None
        self._water_store = Store(hass, 1, "ems_water_stats")
        self._water_save_pending = False
        self._today_cold_water_liters = 0.0
        self._today_hot_water_liters = 0.0
        self._dhw_daily_profiles = {}
        self._dhw_hourly_profile = [0.0] * 24
        self._cold_hourly_profile = [0.0] * 24
        self._water_stats_date = None
        self._water_stats_hour = None
        self._dhw_ema_finalized_hours = set()
        self._overnight_state: dict = {}
        self._overnight_pending: dict = {}
        
        self.elec_heater = config.get("elec_boiler_heater")
        self.pump = config.get("circulation_pump")
        self.bypass_valve = config.get("bypass_valve")
        
        self.cwu_request_entity = config.get(CONF_CWU_REQUEST_ENTITY)
        self.cwu_setpoint_entity = config.get(CONF_CWU_SETPOINT_ENTITY)
        self.hw_circulation_pump = config.get(CONF_HW_CIRCULATION_PUMP)
        self.hw_circulation_return_temp = config.get(CONF_HW_CIRCULATION_RETURN_TEMP)
        self._cwu_active = False
        self._cwu_timeout_unsub = None
        
        self._turned_on_by_ems = {}
        self._first_run = True
        
        # Calibration elements
        self.gas_climate = config.get("gas_boiler_climate")
        self.gas_meter = config.get("gas_boiler_meter")
        self.elec_energy = config.get("elec_boiler_energy")
        self.elec_temp = config.get("elec_boiler_temp")
        self.elec_power = config.get("elec_boiler_power")
        
        # Sensor reference (will be registered by sensor.py)
        self.calibration_sensor = None
        self._calibration_task = None
        
        # Mode property, will be updated by EmsBoilerModeSelect
        self.current_mode = "Auto"
        self._startup_mode_pending = False
        self._actuation_lock = asyncio.Lock()
        
        # Флаги программной отсечки нагрева и перекачки тепла
        self._elec_cutoff_active = False
        self._gas_cutoff_active = False
        self._gas_heating_delayed = False
        self._t_max_elec = None
        self._t_max_gas = None
        
        # Флаги ручного цикла нагрева
        self._manual_heating_active = False
        self._manual_heating_mode = "GAS"
        self._manual_heating_setpoint = 50.0
        self._manual_pump_dump_active = False
        self._pump_only_task = None
        self._warm_boiler_bypass_active = False
        self._elec_pump_pumping = False
        self._last_pump_mode = None
        
        # Capacity and cost settings
        self.gas_capacity = config.get("gas_boiler_capacity", 100)
        self.elec_capacity = config.get("elec_boiler_capacity", 100)
        self.gas_cost_m3 = config.get("gas_cost_m3", 0.0)
        self.people_home_sensor = config.get(CONF_PEOPLE_HOME_SENSOR)
        
        # EMA solar deficit variables to protect home battery
        self._solar_deficit_cutoff = False
        self._avg_pv = None
        self._avg_load = None

        # Listeners and background tasks cleanup tracking
        self._unsub_listeners = []
        self._background_tasks = set()

    def _create_task(self, coro):
        """Create and track a background task."""
        task = self.hass.async_create_task(coro)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return task

    @property
    def storage(self):
        if not hasattr(self, "entry_id") or not self.entry_id:
            return None
        from .const import DOMAIN
        entry_data = self.hass.data.get(DOMAIN, {}).get(self.entry_id)
        return entry_data.get("storage") if entry_data else None
        
    async def async_setup(self):
        """Регистрация безопасных слушателей событий и таймеров калибровки."""
        self._is_applying_dp_plan = False
        await self._async_load_water_stats()
        await self._async_restore_stats_from_history()

        # 2. Защита от ручного включения отключена

        # 3. Следим за изменениями планировщика DP для автоматического управления
        self._unsub_listeners.append(
            async_track_state_change_event(
                self.hass,
                ["sensor.boiler_dp"],
                self._async_dp_plan_changed
            )
        )

        # 4. Следим за переключением режима Auto/Manual
        self._unsub_listeners.append(
            async_track_state_change_event(
                self.hass,
                ["select.ems_boiler_mode"],
                self._async_system_mode_changed
            )
        )

        # 4a. Следим за изменением сенсора присутствия
        if self.people_home_sensor:
            self._unsub_listeners.append(
                async_track_state_change_event(
                    self.hass,
                    [self.people_home_sensor],
                    self._async_people_home_changed
                )
            )

        # 4b. Следим за запросом CWU, уставкой и обраткой ГВС
        cwu_entities = []
        if self.cwu_request_entity:
            cwu_entities.append(self.cwu_request_entity)
        if self.cwu_setpoint_entity:
            cwu_entities.append(self.cwu_setpoint_entity)
        if self.hw_circulation_return_temp:
            cwu_entities.append(self.hw_circulation_return_temp)

        if cwu_entities:
            self._unsub_listeners.append(
                async_track_state_change_event(
                    self.hass,
                    cwu_entities,
                    self._async_cwu_state_changed
                )
            )

        # 5. Следим за изменением температуры для работы программного термостата и перекачки
        temp_entities = []
        if self.elec_temp:
            temp_entities.append(self.elec_temp)
        if self.gas_climate:
            temp_entities.append(self.gas_climate)
            
        if temp_entities:
            self._unsub_listeners.append(
                async_track_state_change_event(
                    self.hass,
                    temp_entities,
                    self._async_temp_changed
                )
            )

        # Применяем план при старте только если select.ems_boiler_mode уже доступен в состоянии HA;
        # иначе ждём восстановления RestoreEntity в EmsBoilerModeSelect.async_added_to_hass().
        mode_state = self.hass.states.get("select.ems_boiler_mode")
        if mode_state and mode_state.state in ("Auto", "Manual"):
            self.current_mode = mode_state.state
            self._startup_mode_pending = False
            if self.current_mode.lower() == "auto":
                self._create_task(self._async_apply_current_dp_plan())
        else:
            self._startup_mode_pending = True
        
        # 3. Throttling вычислений стоимости (раз в 2 минуты)
        self._unsub_listeners.append(
            async_track_time_interval(
                self.hass,
                self._async_calculate_costs,
                datetime.timedelta(minutes=2)
            )
        )
        
        # 4. Polling ночного мониторинга охлаждения (каждую минуту)
        self._unsub_listeners.append(
            async_track_time_interval(
                self.hass,
                self._async_overnight_poll,
                datetime.timedelta(minutes=1)
            )
        )
        
        # 5. Регистрация старта/завершения ночного теста (01:00 и 05:00)
        self._unsub_listeners.append(
            async_track_time_change(
                self.hass,
                self._async_overnight_start,
                hour=1,
                minute=0,
                second=0
            )
        )
        self._unsub_listeners.append(
            async_track_time_change(
                self.hass,
                self._async_overnight_end,
                hour=5,
                minute=0,
                second=0
            )
        )
        
        # 6. Регистрация периодического опроса дефицита солнца (каждые 10 секунд)
        self._unsub_listeners.append(
            async_track_time_interval(
                self.hass,
                self._async_solar_deficit_monitor,
                datetime.timedelta(seconds=10)
            )
        )

    async def async_shutdown(self) -> None:
        """Безопасная остановка контроллера: снятие слушателей, отмена тасок, fail-safe сброс."""
        _LOGGER.info(
            "BoilerController: shutting down, cancelling %d listeners and %d tasks...",
            len(self._unsub_listeners),
            len(self._background_tasks),
        )

        # 1. Снимаем все зарегистрированные слушатели событий и таймеры
        while self._unsub_listeners:
            unsub = self._unsub_listeners.pop()
            try:
                unsub()
            except Exception as err:
                _LOGGER.warning("Error unsubscribing listener during shutdown: %s", err)

        # 2. Безопасный сброс активного нагрева при калибровке (если была в процессе)
        if hasattr(self, "_calibration_task") and self._calibration_task and not self._calibration_task.done():
            try:
                await self._actuate_heating("elec", turn_on=False)
                await self._actuate_heating("gas", turn_on=False)
            except Exception as err:
                _LOGGER.warning("BoilerController: error turning off calibration heating during shutdown: %s", err)

        # 3. Отменяем активные фоновые задачи и таймеры
        self._cancel_pump_only_timer()
        self._cancel_cwu_timeout()
        tasks_to_cancel = [t for t in self._background_tasks if not t.done()]
        if hasattr(self, "_calibration_task") and self._calibration_task and not self._calibration_task.done():
            tasks_to_cancel.append(self._calibration_task)

        for task in tasks_to_cancel:
            task.cancel()

        if tasks_to_cancel:
            try:
                await asyncio.wait_for(asyncio.gather(*tasks_to_cancel, return_exceptions=True), timeout=3.0)
            except asyncio.TimeoutError:
                _LOGGER.warning("BoilerController: timeout waiting for background tasks cancellation")
            except Exception as err:
                _LOGGER.warning("BoilerController: error during task cancellation: %s", err)

        # 4. Сбрасываем/завершаем отложенное сохранение статистики воды
        if hasattr(self, "_water_store") and self._water_store is not None:
            if getattr(self, "_water_save_pending", False) and callable(getattr(self._water_store, "async_save", None)):
                try:
                    res = self._water_store.async_save(self._build_water_stats_data())
                    if asyncio.iscoroutine(res):
                        await res
                except Exception as err:
                    _LOGGER.debug("BoilerController: error flushing water store during shutdown: %s", err)
            if callable(getattr(self._water_store, "_async_cleanup_delay_save", None)):
                try:
                    self._water_store._async_cleanup_delay_save()
                except Exception as err:
                    _LOGGER.debug("BoilerController: error cleaning up delayed water save: %s", err)
            if hasattr(self._water_store, "_write_data"):
                self._water_store._write_data = None
            self._water_save_pending = False

        self._background_tasks.clear()
        self._calibration_task = None
        self._pump_only_task = None
        _LOGGER.info("BoilerController: shutdown completed successfully.")

    def _cancel_cwu_timeout(self) -> None:
        """Cancel pending 600s CWU watchdog timer if scheduled."""
        unsub = getattr(self, "_cwu_timeout_unsub", None)
        if unsub is not None:
            try:
                unsub()
            except Exception:
                pass
            self._cwu_timeout_unsub = None

    def _cancel_pump_only_timer(self) -> None:
        """Cancel pending manual PUMP_ONLY auto-stop timer if not running inside it."""
        task = getattr(self, "_pump_only_task", None)
        if task is not None:
            try:
                cur_task = asyncio.current_task()
            except RuntimeError:
                cur_task = None
            if not task.done() and task is not cur_task:
                task.cancel()
            self._pump_only_task = None

    def _resolve_startup_mode_if_ready(self) -> bool:
        """Resolve deferred startup mode from select.ems_boiler_mode if still pending."""
        if not getattr(self, "_startup_mode_pending", False):
            return True
        mode_state = self.hass.states.get("select.ems_boiler_mode")
        if mode_state and mode_state.state in ("Auto", "Manual"):
            self.current_mode = mode_state.state
            self._startup_mode_pending = False
            return True
        return False

    def _is_active_calibration(self) -> bool:
        """Return True when an active heating calibration phase is running."""
        if not self.calibration_sensor:
            return False
        cal_state = getattr(self.calibration_sensor, "native_value", None)
        return cal_state not in ("idle", "overnight_loss", None, "unknown", "unavailable")

    def _is_bypass_open(self) -> bool:
        """Return True if bypass valve is unconfigured or currently open (STATE_ON)."""
        if not self.bypass_valve:
            return True
        vstate = self.hass.states.get(self.bypass_valve)
        return vstate is not None and vstate.state == STATE_ON

    def _should_keep_pump_active_outside_cwu(self) -> bool:
        """Return True if manual heating, Auto DP, or calibration needs the loading pump."""
        if self._is_active_calibration():
            cal_phase = str(getattr(self.calibration_sensor, "native_value", "") or "")
            if "pump" in cal_phase:
                return True
        if self.current_mode.lower() == "manual" and self._manual_heating_active:
            if self._manual_heating_mode in ("GAS_PUMP", "PUMP_ONLY"):
                return True
            if self._manual_heating_mode == "ELEC_PUMP" and self._manual_pump_dump_active:
                return True
        if self.current_mode.lower() == "auto":
            applied_mode = str(getattr(self, "_last_pump_mode", "") or "").upper()
            if applied_mode:
                if applied_mode == "ELEC_PUMP":
                    return bool(self._elec_pump_pumping)
                return "PUMP" in applied_mode
            dp_state = self.hass.states.get("sensor.boiler_dp")
            curr_mode = dp_state.state.upper() if dp_state and dp_state.state else "IDLE"
            if "GAS" in curr_mode and getattr(self, "_gas_heating_delayed", False):
                return False
            if curr_mode == "ELEC_PUMP":
                return bool(self._elec_pump_pumping)
            if "PUMP" in curr_mode:
                return True
        return False

    @staticmethod
    def _state_power_to_watts(state) -> float | None:
        """Convert power entity state to Watts using unit_of_measurement."""
        if not state or state.state in (None, "unknown", "unavailable"):
            return None
        try:
            val = float(state.state)
        except (ValueError, TypeError):
            return None
        unit = str(state.attributes.get("unit_of_measurement") or "").strip().lower()
        return val * 1000.0 if unit in ("kw", "квт") else val
        
    def _update_cutoff_states(self):
        """Обновление флагов отсечки нагрева и перекачки с учетом гистерезиса и режима Fail-Safe."""
        if self.current_mode.lower() != "auto":
            self._elec_cutoff_active = False
            self._gas_cutoff_active = False
            self._solar_deficit_cutoff = False
            return

        # Получаем плановые целевые температуры из расписания DP для текущего часа
        dp_t_max_elec = None
        dp_t_max_gas = None
        dp_state = self.hass.states.get("sensor.boiler_dp")
        if dp_state and self.current_mode.lower() == "auto":
            schedule = dp_state.attributes.get("schedule", [])
            if schedule:
                override_temp = schedule[0].get("override_target_temp")
                if override_temp is not None:
                    dp_t_max_elec = float(override_temp)
                else:
                    dp_t_max_elec = schedule[0].get("temp_elec_end")
                dp_t_max_gas = schedule[0].get("temp_gas_end")

        # 1. Электробойлер
        t_elec = self._get_elec_temp()
        t_max_elec = dp_t_max_elec
        storage = self.storage
        if t_max_elec is None:
            t_max_elec = float(self.config.get("elec_boiler_max_temp", 70.0))
            if storage and self.current_mode.lower() == "auto":
                t_max_elec = min(t_max_elec, float(getattr(storage, "boiler_auto_temp_limit", 60.0)))
        self._t_max_elec = t_max_elec
        hysteresis = 5.0
        
        has_override = False
        if dp_state and self.current_mode.lower() == "auto":
            schedule = dp_state.attributes.get("schedule", [])
            if schedule and len(schedule) > 0:
                has_override = bool(schedule[0].get("override_mode"))

        if t_elec is None:
            mode = dp_state.state.upper() if dp_state else "IDLE"
            if "ELEC" in mode and self.current_mode.lower() == "auto":
                if not self._elec_cutoff_active:
                    _LOGGER.warning("EMS Boiler Controller: Temperature sensor for electric boiler is unavailable during active heating. Activating safety cutoff.")
                self._elec_cutoff_active = True
        else:
            # Общая остановка при достижении setpoint или дефиците солнца (дефицит игнорируется при ручном оверайде)
            if t_elec >= t_max_elec:
                if not self._elec_cutoff_active:
                    _LOGGER.info("EMS Boiler Controller: Electric boiler reached setpoint (%.1f >= %.1f). Stopping heating.", t_elec, t_max_elec)
                self._elec_cutoff_active = True
            elif self._solar_deficit_cutoff and not has_override:
                self._elec_cutoff_active = True
            elif t_elec < t_max_elec - hysteresis:
                if self._elec_cutoff_active:
                    _LOGGER.info("EMS Boiler Controller: Electric boiler cooled below hysteresis (%.1f < %.1f). Resuming heating.", t_elec, t_max_elec - hysteresis)
                self._elec_cutoff_active = False

        # 2. Газовый котел
        t_gas = self._get_gas_temp()
        t_max_gas = dp_t_max_gas
        if t_max_gas is None:
            t_max_gas = float(self.config.get("gas_boiler_max_temp", 50.0))
            if storage and self.current_mode.lower() == "auto":
                t_max_gas = min(t_max_gas, float(getattr(storage, "boiler_auto_temp_limit", 60.0)))
        self._t_max_gas = t_max_gas
        
        if t_gas is None:
            mode = dp_state.state.upper() if dp_state else "IDLE"
            if "GAS" in mode and self.current_mode.lower() == "auto":
                if not self._gas_cutoff_active:
                    _LOGGER.warning("EMS Boiler Controller: Temperature sensor for gas boiler is unavailable during active heating. Activating safety cutoff.")
                self._gas_cutoff_active = True
        else:
            if t_gas >= t_max_gas:
                if not self._gas_cutoff_active:
                    _LOGGER.info("EMS Boiler Controller: Gas boiler reached max temperature (%.1f >= %.1f). Activating cutoff.", t_gas, t_max_gas)
                self._gas_cutoff_active = True
            elif t_gas < t_max_gas - hysteresis:
                if self._gas_cutoff_active:
                    _LOGGER.info("EMS Boiler Controller: Gas boiler cooled below hysteresis (%.1f < %.1f). Deactivating cutoff.", t_gas, t_max_gas - hysteresis)
                self._gas_cutoff_active = False

    async def _async_pump_only_timer(self):
        """Auto stop manual PUMP_ONLY mode after 15 minutes."""
        try:
            await asyncio.sleep(900)
            if self._manual_heating_active and self._manual_heating_mode == "PUMP_ONLY":
                _LOGGER.info("EMS Boiler Controller: Manual PUMP_ONLY timeout reached. Stopping.")
                await self.async_stop_manual_heating()
        except asyncio.CancelledError:
            return

    async def _async_temp_changed(self, event):
        """Обработка изменения температуры бойлеров."""
        old_state = event.data.get("old_state")
        new_state = event.data.get("new_state")
        if not new_state:
            return

        entity_id = event.data.get("entity_id")
        temp_changed = False

        if entity_id == self.elec_temp:
            old_val = old_state.state if old_state else None
            new_val = new_state.state
            if old_val != new_val:
                try:
                    if old_val is not None and old_val not in ("unknown", "unavailable"):
                        old_f = float(old_val)
                    else:
                        old_f = None
                    if new_val not in ("unknown", "unavailable"):
                        new_f = float(new_val)
                        if old_f != new_f:
                            temp_changed = True
                    else:
                        temp_changed = True
                except (ValueError, TypeError):
                    temp_changed = True
        elif entity_id == self.gas_climate:
            old_temp = old_state.attributes.get("current_temperature") if old_state else None
            new_temp = new_state.attributes.get("current_temperature")
            if old_temp != new_temp:
                temp_changed = True

        if not temp_changed:
            return

        if not self._resolve_startup_mode_if_ready():
            return

        if self._is_active_calibration():
            return

        if self.current_mode.lower() == "auto":
            await self._async_apply_current_dp_plan()
        elif self.current_mode.lower() == "manual" and self._manual_heating_active:
            await self._async_apply_manual_heating()
        elif self.current_mode.lower() == "manual" and not self._manual_heating_active:
            # Manual mode, no active heating cycle — still manage bypass by T_elec.
            # Without this, the bypass stays locked in its last Auto-mode state
            # (e.g., OFF from a NO PATH fallback), isolating a hot electric boiler.
            t_elec_idle = self._get_elec_temp()
            t_min_idle = float(self.config.get("thermostat_set_temp", 40.0))
            warm_diff_idle = float(self.config.get(CONF_BOILER_WARM_DIFF, DEFAULT_BOILER_WARM_DIFF))
            idle_bypass = "ON" if (t_elec_idle is not None and t_elec_idle >= (t_min_idle - warm_diff_idle)) else "OFF"
            await self._async_set_boiler_mode("IDLE", idle_bypass, expected_mode="manual_idle")

    async def async_start_manual_heating(self, mode: str, setpoint: float):
        """Запуск ручного цикла нагрева с жесткой валидацией на бэкенде."""
        if self.current_mode.lower() != "manual":
            raise HomeAssistantError("Cannot start manual heating: system mode is not Manual.")
        if self._is_active_calibration():
            raise HomeAssistantError("Cannot start manual heating: boiler calibration is active.")

        valid_modes = ["GAS", "GAS_PUMP", "ELEC", "ELEC_PUMP", "PUMP_ONLY"]
        if mode not in valid_modes:
            raise HomeAssistantError(f"Invalid manual heating mode: {mode}")

        # Валидация сетпоинта: минимум t_min, максимум по настроенным максимумам котлов
        t_min = float(self.config.get("thermostat_set_temp", 45.0))
        if "GAS" in mode:
            t_max = float(self.config.get("gas_boiler_max_temp", 50.0))
        else:
            t_max = float(self.config.get("elec_boiler_max_temp", 70.0))

        val_setpoint = float(setpoint)
        if val_setpoint < t_min or val_setpoint > t_max:
            raise HomeAssistantError(
                f"Setpoint {val_setpoint:.1f}°C is out of bounds [{t_min:.1f} - {t_max:.1f}] for mode {mode}."
            )

        async with self._actuation_lock:
            if self.current_mode.lower() != "manual":
                raise HomeAssistantError("Cannot start manual heating: system mode is not Manual.")
            if self._is_active_calibration():
                raise HomeAssistantError("Cannot start manual heating: boiler calibration is active.")

            self._cancel_pump_only_timer()
            self._manual_heating_active = True
            self._manual_heating_mode = mode
            self._manual_heating_setpoint = val_setpoint
            self._manual_pump_dump_active = False

            _LOGGER.info("EMS Boiler Controller: Starting manual heating cycle. Mode: %s, Setpoint: %.1f°C", mode, val_setpoint)

            # Trigger immediate actuation inside lock
            await self._async_apply_manual_heating_unlocked()

        self.hass.bus.async_fire("ems_manual_heating_updated")

        if mode == "PUMP_ONLY" and self._manual_heating_active:
            self._pump_only_task = self._create_task(self._async_pump_only_timer())

    async def _async_stop_manual_heating_unlocked(self):
        """Остановка ручного цикла нагрева и принудительное отключение нагревателей (без захвата лока)."""
        self._cancel_pump_only_timer()
        if not self._manual_heating_active:
            return

        self._manual_heating_active = False
        self._manual_pump_dump_active = False
        _LOGGER.info("EMS Boiler Controller: Stopping manual heating cycle.")

        self._is_applying_dp_plan = True
        try:
            if self.elec_heater:
                try:
                    await self.hass.services.async_call(
                        SWITCH_DOMAIN,
                        SERVICE_TURN_OFF,
                        {ATTR_ENTITY_ID: self.elec_heater}
                    )
                except Exception as ex:
                    _LOGGER.error("Error turning off electric heater during manual stop: %s", ex)
                finally:
                    self._turned_on_by_ems[self.elec_heater] = False
            if self.gas_climate:
                try:
                    await self.hass.services.async_call(
                        CLIMATE_DOMAIN,
                        "set_hvac_mode",
                        {ATTR_ENTITY_ID: self.gas_climate, "hvac_mode": "off"}
                    )
                except Exception as ex:
                    _LOGGER.error("Error turning off gas climate during manual stop: %s", ex)
                finally:
                    self._turned_on_by_ems[self.gas_climate] = False
            if self.pump:
                try:
                    await self.hass.services.async_call(
                        SWITCH_DOMAIN,
                        SERVICE_TURN_OFF,
                        {ATTR_ENTITY_ID: self.pump}
                    )
                except Exception as ex:
                    _LOGGER.error("Error turning off circulation pump during manual stop: %s", ex)
                finally:
                    self._turned_on_by_ems[self.pump] = False
        finally:
            self._is_applying_dp_plan = False

        self.hass.bus.async_fire("ems_manual_heating_updated")

    async def async_stop_manual_heating(self):
        """Остановка ручного цикла нагрева и принудительное отключение нагревателей."""
        async with self._actuation_lock:
            await self._async_stop_manual_heating_unlocked()

    async def _async_apply_manual_heating(self):
        """Выполнение ручного цикла нагрева в зависимости от выбранного режима."""
        async with self._actuation_lock:
            await self._async_apply_manual_heating_unlocked()

    async def _async_apply_manual_heating_unlocked(self):
        """Выполнение ручного цикла нагрева (без захвата лока)."""
        if self._is_active_calibration():
            return

        if not self._manual_heating_active:
            return

        if self.current_mode.lower() != "manual":
            self._manual_heating_active = False
            self._manual_pump_dump_active = False
            self._cancel_pump_only_timer()
            return

        mode = self._manual_heating_mode
        setpoint = self._manual_heating_setpoint

        # 1. Проверяем достижение целевой температуры
        if "GAS" in mode:
            temp = self._get_gas_temp()
        else:
            temp = self._get_elec_temp()

        if temp is not None and temp >= setpoint:
            _LOGGER.info("EMS Boiler Controller: Manual heating cycle complete (%.1f >= %.1f). Stopping.", temp, setpoint)
            await self._async_stop_manual_heating_unlocked()
            return

        # Fail-Safe при потере связи
        if temp is None:
            _LOGGER.warning("EMS Boiler Controller: Temperature sensor is unavailable during manual heating. Safety shutdown.")
            await self._async_stop_manual_heating_unlocked()
            return

        self._is_applying_dp_plan = True
        try:
            # 2. Управление байпасом: GAS -> OFF (закрыт), остальные -> ON (открыт)
            target_bypass = "OFF" if mode == "GAS" else "ON"
            if self.bypass_valve:
                valve_domain = self.bypass_valve.split(".")[0]
                target_service = SERVICE_TURN_ON if target_bypass == "ON" else SERVICE_TURN_OFF
                target_state = STATE_ON if target_bypass == "ON" else STATE_OFF
                await self._async_control_actuator(
                    self.bypass_valve,
                    valve_domain,
                    target_service,
                    target_state,
                    "EMS Boiler Controller (Manual Bypass)"
                )

            # 3. Управление ТЭНом: ELEC/ELEC_PUMP -> ON, остальные -> OFF
            target_heater_state = STATE_ON if "ELEC" in mode else STATE_OFF
            target_heater_service = SERVICE_TURN_ON if target_heater_state == STATE_ON else SERVICE_TURN_OFF
            if self.elec_heater:
                await self._async_control_actuator(
                    self.elec_heater,
                    SWITCH_DOMAIN,
                    target_heater_service,
                    target_heater_state,
                    "EMS Boiler Controller (Manual Electric Heater)"
                )

            # 4. Управление газом: GAS/GAS_PUMP -> heat, остальные -> off
            target_hvac = "heat" if "GAS" in mode else "off"
            if self.gas_climate:
                await self._async_control_actuator(
                    self.gas_climate,
                    CLIMATE_DOMAIN,
                    "set_hvac_mode",
                    target_hvac,
                    "EMS Boiler Controller (Manual Gas Climate)",
                    service_data={ATTR_ENTITY_ID: self.gas_climate, "hvac_mode": target_hvac}
                )
                if target_hvac == "heat":
                    current_gas = self.hass.states.get(self.gas_climate)
                    current_target_temp = current_gas.attributes.get("temperature") if current_gas else None
                    if current_target_temp != setpoint:
                        await self.hass.services.async_call(
                            CLIMATE_DOMAIN,
                            "set_temperature",
                            {ATTR_ENTITY_ID: self.gas_climate, ATTR_TEMPERATURE: setpoint}
                        )

            # 5. Управление насосом перекачки:
            # - GAS -> OFF
            # - GAS_PUMP -> ON (постоянно)
            # - ELEC -> OFF
            # - ELEC_PUMP -> периодическая перекачка по порогам setpoint - 5 и setpoint - 10
            if self.pump:
                if mode == "GAS":
                    target_pump_state_logical = False
                elif mode in ("GAS_PUMP", "PUMP_ONLY"):
                    target_pump_state_logical = True
                elif mode == "ELEC":
                    target_pump_state_logical = False
                elif mode == "ELEC_PUMP":
                    t_pump_on = setpoint - 5.0
                    t_pump_off = setpoint - 10.0
                    if temp >= t_pump_on:
                        self._manual_pump_dump_active = True
                    elif temp < t_pump_off:
                        self._manual_pump_dump_active = False
                    target_pump_state_logical = self._manual_pump_dump_active
                else:
                    target_pump_state_logical = False

                target_pump_service = SERVICE_TURN_ON if target_pump_state_logical else SERVICE_TURN_OFF
                target_pump_state = STATE_ON if target_pump_state_logical else STATE_OFF
                await self._async_control_actuator(
                    self.pump,
                    SWITCH_DOMAIN,
                    target_pump_service,
                    target_pump_state,
                    "EMS Boiler Controller (Manual Circulation Pump)"
                )
        except Exception as ex:
            _LOGGER.error("Error applying manual heating: %s", ex)
        finally:
            self._is_applying_dp_plan = False
                
    async def _async_calculate_costs(self, _now):
        """Real-time расчёт стоимости стендбай-потерь через LUT текущего брэкета."""
        if not self.calibration_sensor:
            return

        standby = self.calibration_sensor.get_standby_losses()
        gas_lut  = standby.get("gas", {})
        elec_lut = standby.get("elec", {})

        costs = {}

        # --- Газовый бойлер ---
        t_gas = self._get_gas_temp()
        if t_gas is not None:
            rate_gas = self._get_lut_rate(gas_lut, t_gas)       # °C/h
            eff_gas  = self.calibration_sensor.get_gas_efficiency()  # °C/m³
            if rate_gas is not None and eff_gas and eff_gas > 0:
                m3_per_h = rate_gas / eff_gas
                costs["gas_standby_cost_24h"] = round(m3_per_h * 24 * self.gas_cost_m3, 4)
                costs["gas_standby_rate_c_h"]  = round(rate_gas, 4)

        # --- Электрический бойлер ---
        t_elec = self._get_elec_temp()
        if t_elec is not None:
            rate_elec = self._get_lut_rate(elec_lut, t_elec)    # °C/h
            costs["elec_standby_rate_c_h"] = round(rate_elec, 4) if rate_elec is not None else 0.0
            # Финансовая модель по электро добавляется когда появится тариф ЦЕН/кВт

        if costs:
            self.calibration_sensor.update_standby_costs(costs)

    def _get_water_flow_rate(self) -> float:
        flow_sensor = self.config.get(CONF_WATER_FLOW_SENSOR)
        if not flow_sensor:
            return 0.0
        state = self.hass.states.get(flow_sensor)
        if not state or state.state in ("unknown", "unavailable"):
            return 0.0
        if flow_sensor.startswith("binary_sensor."):
            return 5.0 if state.state == STATE_ON else 0.0
        try:
            return float(state.state)
        except (ValueError, TypeError):
            return 0.0

    def _is_water_flowing(self) -> bool:
        return self._get_water_flow_rate() > 0.5

    @staticmethod
    def _dhw_hour_sort_key(hour_key: str) -> tuple[str, int]:
        """Sort key (date_str, int_hour) for finalized DHW hour keys."""
        date_part, sep, hour_part = str(hour_key).rpartition(":")
        if not sep:
            return (str(hour_key), -1)
        try:
            return (date_part, int(hour_part))
        except ValueError:
            return (str(hour_key), -1)

    @staticmethod
    def _normalize_dhw_hour_key(hour_key: str) -> str:
        """Normalize legacy 'YYYY-MM-DD:H' keys to zero-padded 'YYYY-MM-DD:HH'."""
        date_part, sep, hour_part = str(hour_key).rpartition(":")
        if not sep:
            return str(hour_key)
        try:
            return f"{date_part}:{int(hour_part):02d}"
        except ValueError:
            return str(hour_key)

    def _finalize_dhw_hour_ema(self, target_date: datetime.date, target_hour: int) -> None:
        """Finalize completed hour DHW volume into the weekday EMA profile once."""
        if not isinstance(target_hour, int) or not (0 <= target_hour < 24):
            return

        hour_key = f"{target_date.isoformat()}:{target_hour:02d}"
        legacy_key = f"{target_date.isoformat()}:{target_hour}"
        finalized = getattr(self, "_dhw_ema_finalized_hours", None)
        if not isinstance(finalized, set):
            finalized = set()
            self._dhw_ema_finalized_hours = finalized
        if hour_key in finalized or legacy_key in finalized:
            return

        dhw_prof = getattr(self, "_dhw_hourly_profile", None)
        hourly_kwh = (
            float(dhw_prof[target_hour])
            if isinstance(dhw_prof, list) and len(dhw_prof) == 24
            else 0.0
        )
        hourly_liters = max(0.0, hourly_kwh / 0.035)

        weekday_str = str(target_date.weekday())
        profiles = getattr(self, "_dhw_daily_profiles", {})
        if not isinstance(profiles, dict):
            profiles = {}
        if (
            weekday_str not in profiles
            or not isinstance(profiles[weekday_str], list)
            or len(profiles[weekday_str]) != 24
        ):
            profiles[weekday_str] = [0.0] * 24

        day_prof = profiles[weekday_str]
        day_prof[target_hour] = round(0.85 * float(day_prof[target_hour]) + 0.15 * hourly_liters, 1)
        profiles[weekday_str] = day_prof
        self._dhw_daily_profiles = profiles

        finalized.add(hour_key)
        if len(finalized) > 48:
            self._dhw_ema_finalized_hours = set(
                sorted(finalized, key=self._dhw_hour_sort_key)[-48:]
            )

    def _update_water_flow_stats(self):
        """Track cold and hot water consumption volumes via thermal balance and total meter deltas."""
        water_flow_entity = self.config.get(CONF_TOTAL_WATER_METER_SENSOR) or self.config.get(CONF_WATER_FLOW_SENSOR)
        if not water_flow_entity:
            return

        now = dt_util.now()
        today_date = now.date()
        cur_hour = now.hour

        prev_date = getattr(self, "_water_stats_date", None)
        prev_hour = getattr(self, "_water_stats_hour", None)
        finalized_on_transition = False

        if prev_date != today_date:
            if prev_date is not None and prev_hour is not None:
                self._finalize_dhw_hour_ema(prev_date, prev_hour)
                finalized_on_transition = True
            self._water_stats_date = today_date
            self._water_stats_hour = cur_hour
            self._today_cold_water_liters = 0.0
            self._today_hot_water_liters = 0.0
            self._today_meter_start = None
            self._dhw_hourly_profile = [0.0] * 24
            self._cold_hourly_profile = [0.0] * 24
        elif prev_hour is not None and prev_hour != cur_hour:
            self._finalize_dhw_hour_ema(today_date, prev_hour)
            self._water_stats_hour = cur_hour
            finalized_on_transition = True
        elif prev_hour is None:
            self._water_stats_hour = cur_hour

        flow_state = self.hass.states.get(water_flow_entity)
        if not flow_state or flow_state.state in ("unknown", "unavailable", None):
            if finalized_on_transition:
                self._async_save_water_stats()
            return

        try:
            val = float(flow_state.state)
        except (ValueError, TypeError):
            if finalized_on_transition:
                self._async_save_water_stats()
            return

        unit = str(flow_state.attributes.get("unit_of_measurement", "")).lower()
        multiplier = 1000.0 if ("m³" in unit or "m3" in unit) else 1.0
        state_class = str(flow_state.attributes.get("state_class", "")).lower()
        is_daily_meter = ("daily" in water_flow_entity.lower() or "today" in water_flow_entity.lower()) and "total" not in water_flow_entity.lower()

        if is_daily_meter:
            total_today = max(0.0, val * multiplier)
        else:
            if getattr(self, "_today_meter_start", None) is None or float(self._today_meter_start) > val:
                self._today_meter_start = val
            total_today = max(0.0, (val - float(self._today_meter_start)) * multiplier)

        last_time = getattr(self, "_last_flow_sample_time", None)
        self._last_flow_sample_time = now

        t_elec_curr = self._get_elec_temp()
        t_gas_curr = self._get_gas_temp()
        last_t_elec = getattr(self, "_last_flow_t_elec", t_elec_curr)
        last_t_gas = getattr(self, "_last_flow_t_gas", t_gas_curr)
        
        self._last_flow_t_elec = t_elec_curr
        self._last_flow_t_gas = t_gas_curr

        # Determine active boiler contour from bypass valve state
        is_bypass_on = True
        if self.bypass_valve:
            vstate = self.hass.states.get(self.bypass_valve)
            if vstate and vstate.state == STATE_OFF:
                is_bypass_on = False

        dhw_step_liters = 0.0
        v_boiler = float(self.config.get("elec_boiler_capacity", self.config.get("boiler_capacity", 75.0))) if is_bypass_on else float(self.config.get("gas_boiler_capacity", 45.0))

        if is_bypass_on:
            if t_elec_curr is not None and last_t_elec is not None and last_t_elec > t_elec_curr:
                delta_t = last_t_elec - t_elec_curr
                t_avg = max(30.0, t_elec_curr)
                if (t_avg - 10.0) > 5.0:
                    dhw_step_liters += v_boiler * (delta_t / (t_avg - 10.0))
        else:
            if t_gas_curr is not None and last_t_gas is not None and last_t_gas > t_gas_curr:
                delta_t = last_t_gas - t_gas_curr
                t_avg = max(30.0, t_gas_curr)
                if (t_avg - 10.0) > 5.0:
                    dhw_step_liters += v_boiler * (delta_t / (t_avg - 10.0))

        # Check water meter flow delta between samples to prevent fake heat-loss draw steps
        last_total = getattr(self, "_last_total_today_water", total_today)
        self._last_total_today_water = total_today
        meter_delta_liters = max(0.0, total_today - last_total)

        actual_dhw_step = 0.0
        if dhw_step_liters > 0.0 and meter_delta_liters > 0.0:
            actual_dhw_step = min(meter_delta_liters, dhw_step_liters)
            self._today_hot_water_liters = min(total_today, getattr(self, "_today_hot_water_liters", 0.0) + actual_dhw_step)
            hour = now.hour

            # Real-time update of current hour DHW profile (in kWh)
            dhw_prof = list(getattr(self, "_dhw_hourly_profile", [0.0] * 24))
            if len(dhw_prof) == 24:
                dhw_prof[hour] = round(dhw_prof[hour] + actual_dhw_step * 0.035, 3)
                self._dhw_hourly_profile = dhw_prof

        self._today_cold_water_liters = max(0.0, total_today - getattr(self, "_today_hot_water_liters", 0.0))

        # Real-time update of current hour cold water profile (in Liters)
        cold_prof = list(getattr(self, "_cold_hourly_profile", [0.0] * 24))
        if len(cold_prof) == 24:
            if meter_delta_liters > 0.0:
                cold_step = max(0.0, meter_delta_liters - actual_dhw_step)
                cold_prof[now.hour] = round(cold_prof[now.hour] + cold_step, 1)
            
            # Reconcile any unallocated water so chart sum always matches total_today
            current_sum = sum(cold_prof) + getattr(self, "_today_hot_water_liters", 0.0)
            if total_today > current_sum + 0.5:
                unallocated = total_today - current_sum
                cold_prof[now.hour] = round(cold_prof[now.hour] + unallocated, 1)

            self._cold_hourly_profile = cold_prof

        self._async_save_water_stats()

    async def _async_load_water_stats(self):
        """Load persistent water statistics from storage."""
        try:
            data = await self._water_store.async_load()
            if data:
                now = dt_util.now()
                today_str = str(now.date())
                saved_date = data.get("date")
                self._dhw_daily_profiles = data.get("dhw_daily_profiles", {})
                raw_finalized = data.get("dhw_ema_finalized_hours", [])
                self._dhw_ema_finalized_hours = (
                    {self._normalize_dhw_hour_key(k) for k in raw_finalized}
                    if isinstance(raw_finalized, list)
                    else set()
                )
                if saved_date == today_str:
                    self._today_cold_water_liters = float(data.get("today_cold_water_liters", 0.0))
                    self._today_hot_water_liters = float(data.get("today_hot_water_liters", 0.0))
                    self._today_meter_start = data.get("today_meter_start")
                    self._water_stats_date = now.date()
                    saved_hour = data.get("water_stats_hour")
                    self._water_stats_hour = int(saved_hour) if saved_hour is not None else now.hour
                    self._dhw_hourly_profile = data.get("dhw_hourly_profile", [0.0] * 24)
                    self._cold_hourly_profile = data.get("cold_hourly_profile", [0.0] * 24)
                    if self._today_cold_water_liters > 5000.0:
                        self._today_cold_water_liters = 0.0
                    if self._today_hot_water_liters > 2000.0:
                        self._today_hot_water_liters = 0.0
                else:
                    saved_dhw_prof = data.get("dhw_hourly_profile")
                    saved_hour = data.get("water_stats_hour")
                    if (
                        isinstance(saved_date, str)
                        and isinstance(saved_dhw_prof, list)
                        and len(saved_dhw_prof) == 24
                        and saved_hour is not None
                    ):
                        try:
                            parsed_saved_date = datetime.date.fromisoformat(saved_date)
                            self._dhw_hourly_profile = saved_dhw_prof
                            self._finalize_dhw_hour_ema(parsed_saved_date, int(saved_hour))
                        except (ValueError, TypeError):
                            pass
                    self._today_cold_water_liters = 0.0
                    self._today_hot_water_liters = 0.0
                    self._today_meter_start = None
                    self._water_stats_date = now.date()
                    self._water_stats_hour = now.hour
                    self._dhw_hourly_profile = [0.0] * 24
                    self._cold_hourly_profile = [0.0] * 24
        except Exception as err:
            _LOGGER.warning("EMS Boiler Controller: Failed to load water stats: %s", err)

    def _build_water_stats_data(self) -> dict:
        """Build persistent water statistics payload."""
        now = dt_util.now()
        stats_date = getattr(self, "_water_stats_date", None) or now.date()
        stats_hour = getattr(self, "_water_stats_hour", None)
        if stats_hour is None:
            stats_hour = now.hour
        return {
            "date": str(stats_date),
            "water_stats_hour": stats_hour,
            "today_cold_water_liters": getattr(self, "_today_cold_water_liters", 0.0),
            "today_hot_water_liters": getattr(self, "_today_hot_water_liters", 0.0),
            "today_meter_start": getattr(self, "_today_meter_start", None),
            "dhw_daily_profiles": getattr(self, "_dhw_daily_profiles", {}),
            "dhw_hourly_profile": getattr(self, "_dhw_hourly_profile", [0.0] * 24),
            "cold_hourly_profile": getattr(self, "_cold_hourly_profile", [0.0] * 24),
            "dhw_ema_finalized_hours": sorted(
                getattr(self, "_dhw_ema_finalized_hours", set()),
                key=self._dhw_hour_sort_key,
            )[-48:],
        }

    def _async_save_water_stats(self):
        """Save persistent water statistics to storage."""
        self._water_save_pending = True

        def _data_cb():
            self._water_save_pending = False
            return self._build_water_stats_data()

        self._water_store.async_delay_save(_data_cb, 5)

    async def _async_restore_stats_from_history(self):
        """Restore today's water stats and calculate 7-day DHW daily profiles from HA Recorder DB statistics."""
        if "recorder" not in self.hass.config.components:
            return

        from homeassistant.components.recorder.statistics import statistics_during_period
        from datetime import timedelta

        from .const import CONF_STATISTICS_DAYS
        stat_days = int(self.config.get(CONF_STATISTICS_DAYS, 42))

        now = dt_util.now()
        start_time = (now - timedelta(days=stat_days)).replace(hour=0, minute=0, second=0, microsecond=0)
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

        water_flow_entity = self.config.get(CONF_TOTAL_WATER_METER_SENSOR) or self.config.get(CONF_WATER_FLOW_SENSOR)
        if not water_flow_entity:
            return

        try:
            stats = await self.hass.async_add_executor_job(
                statistics_during_period,
                self.hass,
                start_time,
                now,
                {water_flow_entity},
                "hour",
                None,
                {"change", "sum"},
            )
        except Exception as err:
            _LOGGER.warning("EMS Boiler Controller: Failed to query recorder statistics: %s", err)
            return

        ent_stats = stats.get(water_flow_entity, []) if stats else []
        if not ent_stats:
            return

        daily_sums = {str(d): [0.0] * 24 for d in range(7)}
        daily_counts = {str(d): [0] * 24 for d in range(7)}

        today_cold = 0.0
        today_hot = 0.0
        today_profile = [0.0] * 24
        today_cold_profile = [0.0] * 24

        meter_state = self.hass.states.get(water_flow_entity)
        meter_unit = str(meter_state.attributes.get("unit_of_measurement", "")).lower() if meter_state else ""

        for record in ent_stats:
            start_ts = record.get("start")
            if not start_ts:
                continue

            dt_rec = dt_util.as_local(dt_util.utc_from_timestamp(start_ts))
            change = record.get("change")
            if change is None:
                continue

            change_val = float(change)
            if change_val <= 0:
                continue

            unit = str(record.get("unit_of_measurement") or meter_unit).lower()
            if "m³" in unit or "m3" in unit:
                change_val *= 1000.0

            weekday_str = str(dt_rec.weekday())
            hour = dt_rec.hour

            if dt_rec >= today_start:
                hot_part = change_val * 0.35
                cold_part = change_val * 0.65
                today_hot += hot_part
                today_cold += cold_part
                today_profile[hour] = round(hot_part * 0.035, 3)
                today_cold_profile[hour] = round(cold_part, 1)
            else:
                daily_sums[weekday_str][hour] += change_val * 0.35
                daily_counts[weekday_str][hour] += 1

        dhw_profiles = {}
        for d in range(7):
            d_str = str(d)
            dhw_profiles[d_str] = [
                round(daily_sums[d_str][h] / max(1, daily_counts[d_str][h]), 1)
                for h in range(24)
            ]

        # Ensure future hours (hour > now.hour) in today_profile are strictly 0.0
        cur_hour = now.hour
        for h in range(cur_hour + 1, 24):
            today_profile[h] = 0.0
            today_cold_profile[h] = 0.0

        if today_cold > 0 or today_hot > 0:
            self._today_cold_water_liters = round(today_cold, 1)
            self._today_hot_water_liters = round(today_hot, 1)
            self._water_stats_date = now.date()

        if any(sum(dhw_profiles[d]) > 0 for d in dhw_profiles):
            self._dhw_daily_profiles = dhw_profiles

        # Query raw state changes from recorder archive for today
        try:
            from homeassistant.components.recorder import history
            today_states_dict = await self.hass.async_add_executor_job(
                history.state_changes_during_period,
                self.hass,
                today_start,
                now,
                water_flow_entity,
            )
            raw_states = today_states_dict.get(water_flow_entity, []) if today_states_dict else []
            if raw_states:
                hourly_vals = {h: [] for h in range(24)}
                for st in raw_states:
                    if not st or st.state in (None, "unknown", "unavailable"):
                        continue
                    try:
                        val_m = float(st.state)
                        st_unit = str(st.attributes.get("unit_of_measurement") or meter_unit).lower()
                        val_l = val_m * 1000.0 if ("m³" in st_unit or "m3" in st_unit) else val_m
                        dt = dt_util.as_local(st.last_updated)
                        if dt.date() == now.date():
                            hourly_vals[dt.hour].append(val_l)
                    except (ValueError, TypeError):
                        continue

                computed_today_cold = [0.0] * 24
                prev_val = None
                for h in range(now.hour + 1):
                    h_list = hourly_vals.get(h, [])
                    if h_list:
                        if prev_val is None:
                            prev_val = h_list[0]
                        h_end = h_list[-1]
                        delta = max(0.0, h_end - prev_val)
                        dhw_kwh_h = (
                            today_profile[h]
                            if today_profile[h] > 0.0
                            else (
                                self._dhw_hourly_profile[h]
                                if h < len(getattr(self, "_dhw_hourly_profile", []))
                                else 0.0
                            )
                        )
                        dhw_l_h = dhw_kwh_h / 0.035 if dhw_kwh_h > 0.0 else 0.0
                        computed_today_cold[h] = round(max(0.0, delta - dhw_l_h), 1)
                        prev_val = h_end

                if any(v > 0 for v in computed_today_cold):
                    today_cold_profile = computed_today_cold
                    today_cold = sum(today_cold_profile)
                    self._today_cold_water_liters = round(today_cold, 1)
        except Exception as err:
            _LOGGER.warning("EMS Boiler Controller: Failed to query recorder state changes: %s", err)

        # dhw_hourly_profile represents ACTUAL DHW today (0.0 for future hours)
        if any(v > 0 for v in today_profile):
            self._dhw_hourly_profile = today_profile
        if any(v > 0 for v in today_cold_profile):
            self._cold_hourly_profile = today_cold_profile

        _LOGGER.info(
            "EMS Boiler Controller: Extracted 14 days of hourly water statistics from HA DB! Today Cold=%.1fL, Hot=%.1fL, Day %s profile sum=%.1fL",
            self._today_cold_water_liters,
            self._today_hot_water_liters,
            now.weekday(),
            sum(self._dhw_hourly_profile) / 0.035 if sum(self._dhw_hourly_profile) > 0 else 0.0
        )
        self._async_save_water_stats()

    def get_today_cold_water_liters(self) -> float:
        val = getattr(self, "_today_cold_water_liters", 0.0)
        if val <= 0.0:
            prof_sum = sum(self.get_cold_hourly_profile())
            if prof_sum > 0.0:
                return round(prof_sum, 1)
        return round(val, 1)

    def get_today_hot_water_liters(self) -> float:
        val = getattr(self, "_today_hot_water_liters", 0.0)
        if val <= 0.0:
            prof_sum = sum(self.get_dhw_hourly_profile()) / 0.035
            if prof_sum > 0.0:
                return round(prof_sum, 1)
        return round(val, 1)

    def get_today_expected_hot_water_liters(self) -> float:
        now = dt_util.now()
        weekday_str = str(now.weekday())
        profiles = getattr(self, "_dhw_daily_profiles", {})
        if isinstance(profiles, dict) and weekday_str in profiles:
            return round(sum(profiles[weekday_str]), 1)
        overall = getattr(self, "_dhw_hourly_profile", [0.0] * 24)
        return round(sum(overall) / 0.035, 1)

    def get_dhw_today_forecast_profile(self) -> list:
        now = dt_util.now()
        weekday_str = str(now.weekday())
        profiles = getattr(self, "_dhw_daily_profiles", {})
        if isinstance(profiles, dict) and weekday_str in profiles:
            return profiles[weekday_str]
        overall = getattr(self, "_dhw_hourly_profile", [0.0] * 24)
        return [round(k / 0.035, 1) for k in overall]

    def get_dhw_hourly_profile(self) -> list:
        now = dt_util.now()
        prof = list(getattr(self, "_dhw_hourly_profile", [0.0] * 24))
        cur_h = now.hour
        for h in range(cur_h + 1, 24):
            if h < len(prof):
                prof[h] = 0.0
        return prof

    def get_cold_hourly_profile(self) -> list:
        now = dt_util.now()
        prof = list(getattr(self, "_cold_hourly_profile", [0.0] * 24))
        cur_h = now.hour
        for h in range(cur_h + 1, 24):
            if h < len(prof):
                prof[h] = 0.0
        return prof

    def _is_gvs_pump_active(self) -> bool:
        from .const import CONF_HW_CIRCULATION_PUMP
        pump_sensor = self.config.get(CONF_HW_CIRCULATION_PUMP)
        if not pump_sensor:
            return False
        state = self.hass.states.get(pump_sensor)
        return state is not None and state.state == STATE_ON

    def _is_any_heating_active(self) -> bool:
        if self.elec_heater:
            state = self.hass.states.get(self.elec_heater)
            if state and state.state == STATE_ON:
                return True
            # Дополнительная проверка мощности ТЭНа, если переключатель выключен, но мощность идет
            if self.elec_power:
                pow_state = self.hass.states.get(self.elec_power)
                pow_watts = self._state_power_to_watts(pow_state)
                if pow_watts is not None and pow_watts > 50.0:
                    return True
        if self.gas_climate:
            state = self.hass.states.get(self.gas_climate)
            if state:
                hvac_action = state.attributes.get("hvac_action")
                if hvac_action == "heating":
                    return True
                elif hvac_action is None and state.state in ("heat", "on"):
                    # Безопасный фолбэк при отсутствии hvac_action
                    t_curr = state.attributes.get("current_temperature")
                    t_target = state.attributes.get("temperature")
                    if t_curr is None or t_target is None:
                        return True
                    try:
                        if float(t_curr) < float(t_target):
                            return True
                    except (ValueError, TypeError):
                        return True
        if self.pump:
            state = self.hass.states.get(self.pump)
            if state and state.state == STATE_ON:
                return True
        return False


    def _is_auto_standby_enabled(self) -> bool:
        cal_type = self.config.get(CONF_CALIBRATION_TYPE, "manual")
        flow_sensor = self.config.get(CONF_WATER_FLOW_SENSOR)
        return cal_type == "auto" and flow_sensor not in (None, "", "undefined")

    def _init_auto_standby_boiler_state(self, temp: float, prev_state: dict | None = None) -> dict | None:
        if temp is None:
            return None
        import math
        bracket_top = math.ceil(temp / 5.0) * 5.0
        if temp == bracket_top:
            bracket_top += 5.0
        # Preserve bracket_entered_at and start_temp if still in the same bracket —
        # frequent interruptions must not reset the accumulation timer
        if prev_state and prev_state.get("bracket_top") == bracket_top:
            return {
                "bracket_top": bracket_top,
                "bracket_entered_at": prev_state["bracket_entered_at"],
                "start_temp": prev_state["start_temp"],
                "prev_temp": temp,
            }
        return {
            "bracket_top": bracket_top,
            "bracket_entered_at": dt_util.now().isoformat(),
            "start_temp": temp,
            "prev_temp": temp,
        }

    def _check_init_auto_standby(self):
        if not hasattr(self, "_auto_standby_state") or not self._auto_standby_state:
            self._auto_standby_state = {}
        
        gas_temp = self._get_gas_temp()
        elec_temp = self._get_elec_temp()
        
        if "gas" not in self._auto_standby_state and gas_temp is not None and gas_temp > 20.0:
            self._auto_standby_state["gas"] = self._init_auto_standby_boiler_state(gas_temp)
        if "elec" not in self._auto_standby_state and elec_temp is not None and elec_temp > 20.0:
            self._auto_standby_state["elec"] = self._init_auto_standby_boiler_state(elec_temp)

    def _handle_auto_standby_interruption(self, boiler: str, t_curr: float, reason: str):
        state = self._auto_standby_state.get(boiler)
        if state is None:
            return
            
        start_temp = state["start_temp"]
        entered_at_str = state["bracket_entered_at"]
        entered_at = dt_util.parse_datetime(entered_at_str)
        
        if entered_at:
            elapsed_h = (dt_util.now() - entered_at).total_seconds() / 3600.0
        else:
            elapsed_h = 0.0
            
        temp_drop = start_temp - t_curr
        
        # Save as partial bracket if lasted >= 20 mins and temp drop >= 0.2°C
        if elapsed_h >= (20.0 / 60.0) and temp_drop >= 0.2:
            rate = round(temp_drop / elapsed_h, 4)
            t_mid = (start_temp + t_curr) / 2.0
            
            import math
            b_top = math.ceil(t_mid / 5.0) * 5.0
            if t_mid == b_top:
                b_top += 5.0
            b_bottom = b_top - 5.0
            
            if b_bottom >= 20.0:
                key = self._get_bracket_key(b_top, b_bottom)
                standby = self.calibration_sensor.get_standby_losses()
                old_rate_raw = standby.get(boiler, {}).get(key, 0.0)
                old_rate = old_rate_raw.get("value", 0.0) if isinstance(old_rate_raw, dict) else float(old_rate_raw or 0.0)
                new_rate = self._apply_ema(old_rate, rate, alpha=0.1)
                
                self.calibration_sensor.update_calibration_coefficient(
                    "overnight_loss",
                    {
                        boiler: {key: new_rate},
                        "last_calibrated": dt_util.now().strftime("%Y-%m-%d %H:%M:%S")
                    }
                )
                _LOGGER.info(
                    "[auto/%s] Interrupted by %s. Saved partial bracket %s: %.4f °C/h (EMA alpha=0.1, drop=%.2f°C, elapsed=%.2fh)",
                    boiler, reason, key, new_rate, temp_drop, elapsed_h
                )
        else:
            _LOGGER.debug(
                "[auto/%s] Interrupted by %s. Discarded: elapsed=%.2fh, drop=%.2f°C",
                boiler, reason, elapsed_h, temp_drop
            )
            
        # Pass current state so bracket_entered_at is preserved when still in same bracket
        self._auto_standby_state[boiler] = self._init_auto_standby_boiler_state(t_curr, prev_state=state)

    async def _async_auto_standby_poll(self):
        if not self.calibration_sensor:
            return
            
        if self.calibration_sensor.native_value != "idle":
            self._auto_standby_state = {}
            return
            
        self._check_init_auto_standby()
        
        flow_rate = self._get_water_flow_rate()
        is_gvs = self._is_gvs_pump_active()
        is_heat = self._is_any_heating_active()
        
        readings = {
            "gas": self._get_gas_temp(),
            "elec": self._get_elec_temp(),
        }
        
        for boiler, t_curr in readings.items():
            state = self._auto_standby_state.get(boiler)
            if state is None or t_curr is None:
                continue
                
            t_prev = state["prev_temp"]
            
            # Initialize flow debounce count for this boiler
            if "flow_debounce" not in state:
                state["flow_debounce"] = 0
            
            interrupted = False
            reason = ""
            
            # Water flow checks with debounce
            if flow_rate >= 2.0:
                interrupted = True
                reason = f"water flow (instant, {flow_rate:.2f} L/min)"
                state["flow_debounce"] = 0
            elif flow_rate >= 0.5:
                state["flow_debounce"] += 1
                if state["flow_debounce"] >= 2:
                    interrupted = True
                    reason = f"water flow (sustained, {flow_rate:.2f} L/min)"
                    state["flow_debounce"] = 0
                else:
                    _LOGGER.info(
                        "[auto/%s] Water flow of %.2f L/min detected. Waiting for confirmation (count=%d)",
                        boiler, flow_rate, state["flow_debounce"]
                    )
            else:
                state["flow_debounce"] = 0
                
            if not interrupted:
                if is_gvs:
                    interrupted = True
                    reason = "GVS pump active"
                elif is_heat:
                    interrupted = True
                    reason = "active heating"
                elif abs(t_curr - t_prev) > 2.0:
                    interrupted = True
                    reason = f"temp jump {t_prev:.1f}->{t_curr:.1f}°C"
                
            if interrupted:
                self._handle_auto_standby_interruption(boiler, t_curr, reason)
                continue
                
            bracket_top = state["bracket_top"]
            bracket_bottom = bracket_top - 5.0
            
            if t_curr <= bracket_bottom and bracket_bottom >= 20.0:
                start_temp = state["start_temp"]
                entered_at_str = state["bracket_entered_at"]
                entered_at = dt_util.parse_datetime(entered_at_str)
                if entered_at:
                    elapsed_h = (dt_util.now() - entered_at).total_seconds() / 3600.0
                else:
                    elapsed_h = 0.0
                    
                temp_drop = start_temp - t_curr
                if elapsed_h >= 0.1 and temp_drop > 0.0:
                    rate = round(temp_drop / elapsed_h, 4)
                    key = self._get_bracket_key(bracket_top, bracket_bottom)
                    standby = self.calibration_sensor.get_standby_losses()
                    old_rate_raw = standby.get(boiler, {}).get(key, 0.0)
                    old_rate = old_rate_raw.get("value", 0.0) if isinstance(old_rate_raw, dict) else float(old_rate_raw or 0.0)
                    new_rate = self._apply_ema(old_rate, rate, alpha=0.1)
                    
                    self.calibration_sensor.update_calibration_coefficient(
                        "overnight_loss",
                        {
                            boiler: {key: new_rate},
                            "last_calibrated": dt_util.now().strftime("%Y-%m-%d %H:%M:%S")
                        }
                    )
                    _LOGGER.info(
                        "[auto/%s] Completed full bracket %s: %.4f °C/h (EMA alpha=0.1, elapsed=%.2fh)",
                        boiler, key, new_rate, elapsed_h
                    )
                
                state["bracket_top"] = bracket_bottom
                state["bracket_entered_at"] = dt_util.now().isoformat()
                state["start_temp"] = t_curr
                
            state["prev_temp"] = t_curr

    # =========================================================================
    # Passive Overnight Thermal Loss Calibration (01:00 AM - 05:00 AM)
    # Newton's Law LUT — температурно-брэкетная таблица 5°C шаг
    # =========================================================================

    async def _async_overnight_start(self, _now=None):
        """Запуск ночного мониторинга в 01:00 — инициализация state machine."""
        if self._is_auto_standby_enabled():
            return

        if not self.calibration_sensor:
            return

        if self.calibration_sensor.native_value != "idle":
            _LOGGER.warning(
                "Overnight loss calibration skipped: calibration already running (%s)",
                self.calibration_sensor.native_value,
            )
            return

        gas_temp  = self._get_gas_temp()
        elec_temp = self._get_elec_temp()

        gas_active  = gas_temp  is not None and gas_temp  > 20.0
        elec_active = elec_temp is not None and elec_temp > 20.0

        if not gas_active and not elec_active:
            _LOGGER.info(
                "Overnight loss calibration skipped: both boilers <= 20°C (Gas: %s, Elec: %s)",
                gas_temp, elec_temp,
            )
            return

        now_iso = dt_util.now().isoformat()

        def _init_boiler_state(temp):
            if temp is None:
                return None
            # Верхняя граница текущего брэкета — ближайший кратный 5 выше T
            import math
            bracket_top = math.ceil(temp / 5.0) * 5.0
            # Если temp точно на границе — брэкет начинается с неё
            if temp == bracket_top:
                bracket_top = temp
            return {
                "bracket_top":       bracket_top,
                "bracket_entered_at": now_iso,
                "prev_temp":         temp,
                "discarded":         False,  # флаг: текущий брэкет заблокирован шумом
            }

        self._overnight_state = {
            "gas":  _init_boiler_state(gas_temp)  if gas_active  else None,
            "elec": _init_boiler_state(elec_temp) if elec_active else None,
        }
        self._overnight_pending = {"gas": {}, "elec": {}}

        calibration_data = {
            "phase":       "overnight_loss",
            "gas_t_start": gas_temp  if gas_active  else None,
            "elec_t_start": elec_temp if elec_active else None,
            "started_at":  now_iso,
        }
        self.calibration_sensor.set_calibration_state("overnight_loss", calibration_data)
        _LOGGER.info(
            "Overnight Newton LUT calibration started. Gas: %s°C, Elec: %s°C",
            gas_temp, elec_temp,
        )

    async def _async_overnight_poll(self, _now=None):
        """Ежеминутный polling (01:00–05:00): обнаружение пересечений брэкетов."""
        if self._is_auto_standby_enabled():
            await self._async_auto_standby_poll()
            return

        if not self.calibration_sensor:
            return
        if self.calibration_sensor.native_value != "overnight_loss":
            return  # Быстрый выход вне ночного окна — не блокируем event loop

        now = dt_util.now()
        standby = self.calibration_sensor.get_standby_losses()

        readings = {
            "gas":  self._get_gas_temp(),
            "elec": self._get_elec_temp(),
        }

        for boiler, t_curr in readings.items():
            state = self._overnight_state.get(boiler)
            if state is None or t_curr is None:
                continue

            t_prev = state["prev_temp"]

            # --- Noise Filter: внезапный рост или падение > 2°C за 1 минуту = водозабор ---
            if abs(t_curr - t_prev) > 2.0:
                _LOGGER.warning(
                    "[overnight/%s] Water usage detected (%.1f→%.1f°C). Bracket discarded.",
                    boiler, t_prev, t_curr,
                )
                # Сбрасываем текущий брэкет и начинаем заново с текущей T
                import math
                bracket_top = math.ceil(t_curr / 5.0) * 5.0
                state["bracket_top"]        = bracket_top
                state["bracket_entered_at"] = now.isoformat()
                state["prev_temp"]          = t_curr
                state["discarded"]          = False
                continue

            bracket_top    = state["bracket_top"]
            bracket_bottom = bracket_top - 5.0

            # --- Пересечение нижней границы брэкета ---
            if t_curr <= bracket_bottom and bracket_bottom >= 20.0:
                entered_at = dt_util.parse_datetime(state["bracket_entered_at"])
                if entered_at:
                    elapsed_h = (now - entered_at).total_seconds() / 3600.0
                else:
                    elapsed_h = 0.0

                key = self._get_bracket_key(bracket_top, bracket_bottom)
                if elapsed_h >= 0.1 and not state["discarded"]:  # >= 6 минут в брэкете
                    rate = round(5.0 / elapsed_h, 4)  # °C/h
                    old_rate_raw = standby.get(boiler, {}).get(key, 0.0)
                    old_rate = old_rate_raw.get("value", 0.0) if isinstance(old_rate_raw, dict) else float(old_rate_raw or 0.0)
                    new_rate = self._apply_ema(old_rate, rate)
                    self._overnight_pending[boiler][key] = new_rate
                    _LOGGER.info(
                        "[overnight/%s] Bracket %s completed: %.4f °C/h (EMA from %.4f). elapsed=%.2fh",
                        boiler, key, new_rate, old_rate, elapsed_h,
                    )
                elif state["discarded"]:
                    _LOGGER.debug("[overnight/%s] Bracket %s skipped (discarded by noise filter).", boiler, key)
                else:
                    _LOGGER.debug("[overnight/%s] Bracket %s too short (%.1f min), skipped.", boiler, key, elapsed_h * 60)

                # Переход в следующий брэкет вниз
                state["bracket_top"]        = bracket_bottom
                state["bracket_entered_at"] = now.isoformat()
                state["discarded"]          = False

            state["prev_temp"] = t_curr

        # Публикуем промежуточное состояние в calibration_data для UI
        cal_data = self.calibration_sensor._calibration_data or {}
        cal_data["pending_brackets_gas"]  = len(self._overnight_pending.get("gas", {}))
        cal_data["pending_brackets_elec"] = len(self._overnight_pending.get("elec", {}))
        cal_data["gas_current_temp"]  = readings["gas"]
        cal_data["elec_current_temp"] = readings["elec"]
        self.calibration_sensor.set_calibration_state("overnight_loss", cal_data)

    async def _async_overnight_end(self, _now=None):
        """Завершение ночного мониторинга в 05:00 — финализация LUT."""
        if self._is_auto_standby_enabled():
            return

        if not self.calibration_sensor or self.calibration_sensor.native_value != "overnight_loss":
            return

        now     = dt_util.now()
        standby = self.calibration_sensor.get_standby_losses()

        # --- Финализировать незавершённые брэкеты (если >= 30 мин в них) ---
        for boiler, state in self._overnight_state.items():
            if state is None or state.get("discarded"):
                continue
            entered_at = dt_util.parse_datetime(state.get("bracket_entered_at", ""))
            if not entered_at:
                continue
            elapsed_h = (now - entered_at).total_seconds() / 3600.0
            if elapsed_h >= 0.5:  # >= 30 минут — достаточно для надёжного замера
                bracket_top    = state["bracket_top"]
                bracket_bottom = bracket_top - 5.0
                if bracket_bottom >= 20.0:
                    t_curr = self._get_gas_temp() if boiler == "gas" else self._get_elec_temp()
                    if t_curr is not None:
                        # Реальное падение за elapsed_h (частичный брэкет)
                        t_prev_in_bracket = bracket_top  # вошли с верхней границы
                        actual_drop = max(0.0, t_prev_in_bracket - t_curr)
                        if actual_drop > 0.2:
                            rate = round(actual_drop / elapsed_h, 4)
                            key  = self._get_bracket_key(bracket_top, bracket_bottom)
                            old_rate_raw = standby.get(boiler, {}).get(key, 0.0)
                            old_rate = old_rate_raw.get("value", 0.0) if isinstance(old_rate_raw, dict) else float(old_rate_raw or 0.0)
                            new_rate = self._apply_ema(old_rate, rate)
                            self._overnight_pending[boiler][key] = new_rate
                            _LOGGER.info(
                                "[overnight/%s] Partial bracket %s finalized: %.4f °C/h (drop=%.2f°C, elapsed=%.2fh)",
                                boiler, key, new_rate, actual_drop, elapsed_h,
                            )

        # --- Записываем все накопленные обновления LUT ---
        date_str    = now.strftime("%Y-%m-%d %H:%M:%S")
        update_data = {"last_calibrated": date_str}

        for boiler in ("gas", "elec"):
            pending = self._overnight_pending.get(boiler, {})
            if pending:
                update_data[boiler] = pending
                _LOGGER.info(
                    "[overnight/%s] Saving %d bracket(s) to LUT: %s",
                    boiler, len(pending), list(pending.keys()),
                )

        self.calibration_sensor.update_calibration_coefficient("overnight_loss", update_data)
        self.calibration_sensor.set_calibration_state("idle", {})

        # Сброс state machine
        self._overnight_state   = {}
        self._overnight_pending = {}
        _LOGGER.info("Overnight Newton LUT calibration completed and saved.")

    # =========================================================================
    # Manually Triggered Heating Calibration Phases
    # =========================================================================
    async def async_start_calibration(
        self, 
        phase: str, 
        heating_duration_minutes: int | None = None,
        target_temperature_delta: float | None = None,
        stabilization_minutes: int | None = None
    ) -> bool:
        """Запуск ручной фазы калибровки с валидацией конфигурации и выводом ошибок в UI."""
        if not self.calibration_sensor:
            raise HomeAssistantError("Cannot start calibration: calibration sensor not registered yet.")
            
        if self.calibration_sensor.native_value != "idle":
            raise HomeAssistantError(
                f"Calibration is already running! Current active phase: {self.calibration_sensor.native_value}"
            )

        # Валидация фазы
        valid_phases = ["gas_only", "gas_with_pump", "elec_only", "elec_with_pump"]
        if phase not in valid_phases:
            raise HomeAssistantError(f"Invalid calibration phase requested: {phase}")

        # Проверка физической конфигурации сущностей перед запуском (SRE-контроль)
        if "gas" in phase:
            if not self.gas_climate:
                raise HomeAssistantError(
                    "Gas boiler climate entity (gas_boiler_climate) is not configured in settings."
                )
            if not self.gas_meter:
                raise HomeAssistantError(
                    "Gas meter sensor entity (gas_boiler_meter) is not configured in settings."
                )
            if "pump" in phase and not self.elec_temp:
                raise HomeAssistantError(
                    "Electric temperature sensor entity (elec_boiler_temp) is required for gas_with_pump phase."
                )
        else:  # elec
            if not self.elec_heater:
                raise HomeAssistantError(
                    "Electric heater switch entity (elec_boiler_heater) is not configured in settings."
                )
            if not self.elec_energy:
                raise HomeAssistantError(
                    "Electric energy sensor entity (elec_boiler_energy) is not configured in settings."
                )
            if not self.elec_temp:
                raise HomeAssistantError(
                    "Electric temperature sensor entity (elec_boiler_temp) is not configured in settings."
                )
            if "pump" in phase and not self.gas_climate:
                raise HomeAssistantError(
                    "Gas boiler climate entity (gas_boiler_climate) is required for elec_with_pump phase."
                )

        # Останавливаем активный ручной нагрев перед запуском калибровки
        if self._manual_heating_active:
            _LOGGER.info("EMS Boiler Controller: Stopping active manual heating before starting calibration phase %s.", phase)
            await self.async_stop_manual_heating()

        # Проверка и сбор показаний на старте
        try:
            baseline = self._get_baseline_readings(phase)
        except ValueError as err:
            _LOGGER.error("Calibration baseline readings failed: %s", err)
            raise HomeAssistantError(f"Calibration baseline readings failed: {err}")

        # Сохраняем временное состояние для устойчивости к перезапуску
        cal_data = {
            "phase": phase,
            "t_start": baseline["t_start"],
            "v_start": baseline.get("v_start"),
            "e_start": baseline.get("e_start"),
            "heating_duration_minutes": heating_duration_minutes,
            "target_temperature_delta": target_temperature_delta,
            "stabilization_minutes": stabilization_minutes,
            "started_at": dt_util.now().isoformat()
        }
        self.calibration_sensor.set_calibration_state(phase, cal_data)

        # Запуск фонового процесса выполнения калибровки
        self._calibration_task = self._create_task(self._async_execute_heating_phase(phase, cal_data))
        return True

    def _is_temp_too_high_for_calibration(self, phase: str, target_delta: float) -> bool:
        if "gas" in phase:
            t_curr = self._get_gas_temp()
            t_max_limit = float(self.config.get("gas_boiler_max_temp", 50.0))
        else:
            t_curr = self._get_elec_temp()
            t_max_limit = float(self.config.get("elec_boiler_max_temp", 70.0))
            
        if t_curr is None:
            return False
            
        return t_curr >= (t_max_limit - target_delta - 2.0)

    async def _async_execute_heating_phase(self, phase: str, cal_data: dict):
        """Фоновый процесс циклического нагрева, стабилизации и финализации с поддержкой авторестартов."""
        attempt = 1
        max_attempts = 3 if self.config.get(CONF_CALIBRATION_TYPE, "manual") == "auto" else 1
        
        while attempt <= max_attempts:
            target_delta = cal_data.get("target_temperature_delta") or 12.0
            
            # 1. Ожидание остывания, если температура слишком высокая (только в режиме auto)
            if self.config.get(CONF_CALIBRATION_TYPE, "manual") == "auto":
                while self._is_temp_too_high_for_calibration(phase, target_delta):
                    await self._actuate_heating(phase, turn_on=False)
                    cal_data["status_desc"] = f"Ожидание остывания (Попытка {attempt}/{max_attempts})"
                    cal_data["time_left"] = None
                    self.calibration_sensor.set_calibration_state(phase, cal_data)
                    await asyncio.sleep(10)
                    if not self.calibration_sensor or self.calibration_sensor.native_value == "idle":
                        return

            # Обновляем базовые показания датчиков на старте попытки
            try:
                baseline = self._get_baseline_readings(phase)
                cal_data["t_start"] = baseline["t_start"]
                cal_data["v_start"] = baseline.get("v_start")
                cal_data["e_start"] = baseline.get("e_start")
                cal_data["started_at"] = dt_util.now().isoformat()
                if "power_readings" in cal_data:
                    cal_data["power_readings"] = []
            except ValueError as err:
                _LOGGER.error("Calibration baseline readings failed for attempt %d: %s", attempt, err)
                if attempt >= max_attempts:
                    self.calibration_sensor.set_calibration_state("idle", {})
                    return
                attempt += 1
                await asyncio.sleep(5)
                continue

            t_start = cal_data["t_start"]
            attempt_failed = False
            attempt_failed_reason = ""
            if "gas" in phase:
                t_max_boiler = min(float(self.config.get("gas_boiler_max_temp", 50.0)), 85.0)
            else:
                t_max_boiler = min(float(self.config.get("elec_boiler_max_temp", 70.0)), 85.0)

            try:
                if "pump" in phase:
                    duration_minutes = cal_data.get("heating_duration_minutes") or 5
                    duration = duration_minutes * 60
                    _LOGGER.info(
                        "Starting active calibration phase: %s (Attempt %d/%d). Baseline Temp: %s°C, Max Temp: %.1f°C, Duration: %ss",
                        phase, attempt, max_attempts, t_start, t_max_boiler, duration
                    )
                    await self._actuate_heating(phase, turn_on=True, target_temp=t_max_boiler)

                    elapsed = 0
                    none_temp_count = 0
                    cal_data["status_desc"] = f"Нагрев {duration_minutes} мин (Попытка {attempt}/{max_attempts})"
                    cal_data["time_left"] = duration
                    self.calibration_sensor.set_calibration_state(phase, cal_data)

                    while elapsed < duration:
                        await asyncio.sleep(10)
                        elapsed += 10
                        if "elec" in phase:
                            p_val = self._get_elec_power()
                            if p_val is not None:
                                if "power_readings" not in cal_data:
                                    cal_data["power_readings"] = []
                                cal_data["power_readings"].append(p_val)
                        t_curr = self._get_system_temp()
                        t_boiler = self._get_gas_temp() if "gas" in phase else self._get_elec_temp()
                        _LOGGER.info("[%s Attempt %d] Heating... Elapsed: %ss/%ss, Temp: %s°C", phase, attempt, elapsed, duration, t_curr)

                        if (t_boiler is not None and t_boiler >= t_max_boiler) or (t_curr is not None and t_curr >= t_max_boiler):
                            _LOGGER.warning(
                                "Calibration phase %s reached safety max temperature (boiler=%s°C, system=%s°C >= %.1f°C). Stopping heating immediately.",
                                phase, t_boiler, t_curr, t_max_boiler,
                            )
                            break

                        if t_curr is None or t_boiler is None:
                            none_temp_count += 1
                            if none_temp_count >= 3:
                                _LOGGER.error(
                                    "Calibration phase %s aborted: temperature sensor unavailable for %d consecutive checks.",
                                    phase, none_temp_count,
                                )
                                attempt_failed = True
                                attempt_failed_reason = "sensor_unavailable"
                                break
                        else:
                            none_temp_count = 0

                        # Проверка на прерывание водозабором или насосом ГВС
                        if self.config.get(CONF_CALIBRATION_TYPE, "manual") == "auto":
                            if self._is_water_flowing() or self._is_gvs_pump_active():
                                _LOGGER.warning("[%s Attempt %d] Water draw or GVS pump active during heating. Retrying...", phase, attempt)
                                attempt_failed = True
                                attempt_failed_reason = "water_draw_or_gvs_pump"
                                break

                        cal_data["status_desc"] = f"Нагрев {duration_minutes} мин (Попытка {attempt}/{max_attempts})"
                        cal_data["time_left"] = max(0, duration - elapsed)
                        self.calibration_sensor.set_calibration_state(phase, cal_data)
                else:
                    # Одиночные фазы без насоса
                    delta = cal_data.get("target_temperature_delta") or 12.0
                    t_target = min(t_start + delta, t_max_boiler)
                    _LOGGER.info(
                        "Starting active calibration phase: %s (Attempt %d/%d). Baseline Temp: %s°C, Target Temp: %.1f°C (Max: %.1f°C)",
                        phase, attempt, max_attempts, t_start, t_target, t_max_boiler
                    )
                    await self._actuate_heating(phase, turn_on=True, target_temp=t_target)

                    timeout = 5400  # 90 минут
                    elapsed = 0
                    none_temp_count = 0
                    cal_data["status_desc"] = f"Нагрев до {t_target:.1f}°C (Попытка {attempt}/{max_attempts})"
                    cal_data["time_left"] = None
                    self.calibration_sensor.set_calibration_state(phase, cal_data)

                    while elapsed < timeout:
                        await asyncio.sleep(10)
                        elapsed += 10
                        if "elec" in phase:
                            p_val = self._get_elec_power()
                            if p_val is not None:
                                if "power_readings" not in cal_data:
                                    cal_data["power_readings"] = []
                                cal_data["power_readings"].append(p_val)

                        if "gas" in phase:
                            t_curr = self._get_gas_temp()
                        else:
                            t_curr = self._get_elec_temp()

                        _LOGGER.info("[%s Attempt %d] Heating... Elapsed: %ss/%ss, Temp: %s°C, Target: %.1f°C", phase, attempt, elapsed, timeout, t_curr, t_target)

                        if t_curr is None:
                            none_temp_count += 1
                            if none_temp_count >= 3:
                                _LOGGER.error(
                                    "Calibration phase %s aborted: temperature sensor unavailable for %d consecutive checks.",
                                    phase, none_temp_count,
                                )
                                attempt_failed = True
                                attempt_failed_reason = "sensor_unavailable"
                                break
                        else:
                            none_temp_count = 0

                        if self.config.get(CONF_CALIBRATION_TYPE, "manual") == "auto":
                            if self._is_water_flowing() or self._is_gvs_pump_active():
                                _LOGGER.warning("[%s Attempt %d] Water draw or GVS pump active during heating. Retrying...", phase, attempt)
                                attempt_failed = True
                                attempt_failed_reason = "water_draw_or_gvs_pump"
                                break

                        cal_data["status_desc"] = f"Нагрев до {t_target:.1f}°C (Попытка {attempt}/{max_attempts})"
                        cal_data["time_left"] = None
                        self.calibration_sensor.set_calibration_state(phase, cal_data)

                        if t_curr is not None and t_curr >= t_target:
                            break
                    else:
                        if not attempt_failed:
                            _LOGGER.error("Calibration phase %s aborted: safety timeout (90 min) reached.", phase)
                            attempt_failed = True
                            attempt_failed_reason = "timeout"
            except asyncio.CancelledError:
                _LOGGER.info("Calibration heating phase %s cancelled; ensuring heaters are turned OFF.", phase)
                raise
            except Exception as ex:
                _LOGGER.error("Error during calibration heating loop: %s", ex)
                attempt_failed = True
                attempt_failed_reason = "exception"
            finally:
                # Гарантированно выключаем нагрев при любом исходе (в т.ч. CancelledError / исключение при turn_on=True)
                try:
                    await self._actuate_heating(phase, turn_on=False)
                except Exception as off_ex:
                    _LOGGER.error("Error turning off heating in calibration finally block (%s): %s", phase, off_ex)

            if attempt_failed:
                if attempt_failed_reason == "water_draw_or_gvs_pump" and attempt < max_attempts:
                    attempt += 1
                    await asyncio.sleep(5)
                    continue
                else:
                    self.calibration_sensor.set_calibration_state("idle", {})
                    return

            # 4. Стабилизация
            stab_minutes = cal_data.get("stabilization_minutes") or 10
            stab_duration = float(stab_minutes * 60)
            _LOGGER.info("Heating target reached. Starting %s-minute stabilization delay...", stab_minutes)
            cal_data["heating_ended_at"] = dt_util.now().isoformat()
            cal_data["stabilization_duration"] = stab_duration
            cal_data["status_desc"] = f"Стабилизация {stab_minutes} мин (Попытка {attempt}/{max_attempts})"
            cal_data["time_left"] = int(stab_duration)
            self.calibration_sensor.set_calibration_state(phase, cal_data)

            # Выполняем стабилизацию с отслеживанием прерываний
            stab_failed = False
            elapsed_stab = 0
            while elapsed_stab < stab_duration:
                cal_data["status_desc"] = f"Стабилизация {stab_minutes} мин (Попытка {attempt}/{max_attempts})"
                cal_data["time_left"] = int(max(0, stab_duration - elapsed_stab))
                self.calibration_sensor.set_calibration_state(phase, cal_data)
                
                step = min(10.0, stab_duration - elapsed_stab)
                await asyncio.sleep(step)
                elapsed_stab += step
                
                if self.config.get(CONF_CALIBRATION_TYPE, "manual") == "auto":
                    if self._is_water_flowing() or self._is_gvs_pump_active():
                        _LOGGER.warning("[%s Attempt %d] Water draw or GVS pump active during stabilization. Retrying...", phase, attempt)
                        stab_failed = True
                        break
            
            if stab_failed:
                if attempt < max_attempts:
                    attempt += 1
                    await asyncio.sleep(5)
                    continue
                else:
                    self.calibration_sensor.set_calibration_state("idle", {})
                    return

            # Финализация
            await self._async_stabilize_and_finalize(phase, cal_data, 0.0)
            return

    async def _async_stabilize_and_finalize(self, phase: str, cal_data: dict, wait_seconds: float):
        """Ожидание стабилизации температуры и финальный расчет коэффициентов."""
        if wait_seconds > 0:
            elapsed = 0
            total_wait = wait_seconds
            original_duration = float(cal_data.get("stabilization_duration", 600.0))
            stab_minutes = int(original_duration // 60)
            
            while elapsed < total_wait:
                cal_data["status_desc"] = f"Стабилизация {stab_minutes} мин"
                cal_data["time_left"] = int(max(0, total_wait - elapsed))
                self.calibration_sensor.set_calibration_state(phase, cal_data)
                
                step = min(10.0, total_wait - elapsed)
                await asyncio.sleep(step)
                elapsed += step
            
        _LOGGER.info("Stabilization delay completed. Performing mathematical final calculations...")

        # Получаем конечные показания датчиков
        t_start = cal_data["t_start"]
        if "pump" in phase:
            t_end = self._get_system_temp()
        elif "gas" in phase:
            t_end = self._get_gas_temp()
        else:
            t_end = self._get_elec_temp()
        
        if t_end is None:
            _LOGGER.error("Calibration final calculation failed: unable to read final stabilized temperature.")
            self.calibration_sensor.set_calibration_state("idle", {})
            return
            
        date_str = dt_util.now().strftime("%Y-%m-%d %H:%M:%S")
        update_data = {"last_calibrated": date_str}
        
        if "gas" in phase:
            v_start = cal_data["v_start"]
            v_end = self._get_gas_meter()
            if v_end is None or v_start is None:
                _LOGGER.error("Gas calibration final calculations failed: gas meter state is unavailable.")
                self.calibration_sensor.set_calibration_state("idle", {})
                return
                
            delta_v = v_end - v_start
            if delta_v <= 0.001:
                _LOGGER.error("Gas calibration failed: delta gas meter too small (%s m³). Div by zero safety override triggered.", delta_v)
                self.calibration_sensor.set_calibration_state("idle", {})
                return
                
            efficiency = round((t_end - t_start) / delta_v, 4)
            update_data["efficiency_c_per_m3"] = efficiency
            _LOGGER.info("Gas Efficiency calculated successfully: %s °C/m³", efficiency)
            
        else:  # elec
            e_start = cal_data["e_start"]
            e_end = self._get_elec_energy()
            if e_end is None or e_start is None:
                _LOGGER.error("Electric calibration final calculations failed: energy meter state is unavailable.")
                self.calibration_sensor.set_calibration_state("idle", {})
                return
                
            delta_e = e_end - e_start
            if delta_e <= 0.001:
                _LOGGER.error("Electric calibration failed: delta energy too small (%s kWh). Div by zero safety override triggered.", delta_e)
                self.calibration_sensor.set_calibration_state("idle", {})
                return
                
            efficiency = round((t_end - t_start) / delta_e, 4)
            update_data["efficiency_c_per_kwh"] = efficiency
            _LOGGER.info("Electric Efficiency calculated successfully: %s °C/kWh", efficiency)

            # Calculate and save heater_power_kw based on readings, duration, or fallback
            readings = cal_data.get("power_readings", [])
            avg_p = None
            if readings:
                avg_p = sum(readings) / len(readings)
                _LOGGER.info("Average electric power from instant sensor: %.3f kW", avg_p)
            
            if avg_p is None:
                started_at_str = cal_data.get("started_at")
                ended_at_str = cal_data.get("heating_ended_at")
                if started_at_str and ended_at_str:
                    try:
                        started_dt = dt_util.parse_datetime(started_at_str)
                        ended_dt = dt_util.parse_datetime(ended_at_str)
                        if started_dt and ended_dt:
                            duration_hours = (ended_dt - started_dt).total_seconds() / 3600.0
                            if duration_hours > 0.0:
                                avg_p = delta_e / duration_hours
                                _LOGGER.info("Calculated electric power from energy/duration: %.3f kW", avg_p)
                    except Exception as ex:
                        _LOGGER.warning("Could not calculate electric power from duration: %s", ex)
            
            if avg_p is None or avg_p <= 0.0:
                avg_p = 2.5
                _LOGGER.info("Using default electric power: %.3f kW", avg_p)
            
            update_data["heater_power_kw"] = round(avg_p, 3)

        # Сохранение результатов и сброс в IDLE
        self.calibration_sensor.update_calibration_coefficient(phase, update_data)
        self.calibration_sensor.set_calibration_state("idle", {})
        _LOGGER.info("Calibration phase %s completed successfully.", phase)

    async def async_recover_calibration(self, calibration_data: dict):
        """Восстановление прерванной калибровки после перезапуска Home Assistant."""
        phase = calibration_data.get("phase")
        if not phase:
            return
            
        _LOGGER.info("Attempting to recover active calibration phase: %s", phase)
        
        # Если HA перезагрузился на этапе ожидания стабилизации
        if "heating_ended_at" in calibration_data:
            ended_dt = dt_util.parse_datetime(calibration_data["heating_ended_at"])
            if ended_dt:
                elapsed = (dt_util.now() - ended_dt).total_seconds()
                stab_total = float(calibration_data.get("stabilization_duration", 600.0))
                remaining = stab_total - elapsed
                if remaining > 0:
                    _LOGGER.info("Resuming stabilization delay for phase %s: %s seconds remaining.", phase, round(remaining, 1))
                    self._calibration_task = self._create_task(self._async_stabilize_and_finalize(phase, calibration_data, remaining))
                    return
                else:
                    _LOGGER.info("Stabilization delay elapsed during reboot. final calculations will run immediately.")
                    self._calibration_task = self._create_task(self._async_stabilize_and_finalize(phase, calibration_data, 0.0))
                    return
                    
        # Если HA перезапустился прямо в процессе нагрева - аварийно выключаем нагреватели ради безопасности
        _LOGGER.warning("Home Assistant restarted during heating phase of %s. Emergency safety cooldown triggered.", phase)
        await self._actuate_heating(phase, turn_on=False)
        self.calibration_sensor.set_calibration_state("idle", {})

    # =========================================================================
    # Helpers: Readings and Actuation
    # =========================================================================
    def _get_elec_power(self) -> float | None:
        """Получить показания мгновенной мощности ТЭНа в кВт."""
        if not self.elec_power:
            return None
        state = self.hass.states.get(self.elec_power)
        watts = self._state_power_to_watts(state)
        if watts is None:
            return None
        return watts / 1000.0

    def _get_baseline_readings(self, phase: str) -> dict:
        """Сбор базовых параметров перед калибровкой с жесткой проверкой ошибок."""
        readings = {}
        
        # 1. Температура
        if "pump" in phase:
            t = self._get_system_temp()
            if t is None:
                raise ValueError("System temperature is unavailable (check gas and electric temperature sensors).")
            readings["t_start"] = t
        elif "gas" in phase:
            t = self._get_gas_temp()
            if t is None:
                raise ValueError("Gas climate temperature is unavailable.")
            readings["t_start"] = t
        else:
            t = self._get_elec_temp()
            if t is None:
                raise ValueError("Electric temperature sensor is unavailable.")
            readings["t_start"] = t
            
        # 2. Счетчики ресурсов
        if "gas" in phase:
            v = self._get_gas_meter()
            if v is None:
                raise ValueError("Gas meter sensor is not configured or unavailable.")
            readings["v_start"] = v
        else:
            e = self._get_elec_energy()
            if e is None:
                raise ValueError("Electric energy sensor is not configured or unavailable.")
            readings["e_start"] = e
            
        return readings

    async def _actuate_heating(self, phase: str, turn_on: bool, target_temp: float = None):
        """Включение или выключение исполнительных механизмов в зависимости от фазы (с блокировкой)."""
        async with self._actuation_lock:
            await self._actuate_heating_unlocked(phase, turn_on, target_temp=target_temp)

    async def _actuate_heating_unlocked(self, phase: str, turn_on: bool, target_temp: float = None):
        """Включение или выключение исполнительных механизмов в зависимости от фазы."""
        if "gas" in phase:
            if not self.gas_climate:
                return
                
            if turn_on and target_temp is not None:
                # 1. Включаем нагрев газового бойлера
                await self.hass.services.async_call(
                    CLIMATE_DOMAIN,
                    "set_hvac_mode",
                    {ATTR_ENTITY_ID: self.gas_climate, "hvac_mode": "heat"}
                )
                self._turned_on_by_ems[self.gas_climate] = True
                await self.hass.services.async_call(
                    CLIMATE_DOMAIN,
                    "set_temperature",
                    {ATTR_ENTITY_ID: self.gas_climate, ATTR_TEMPERATURE: target_temp}
                )
                
                # 2. Если фаза с насосом - заводим циркуляцию
                if "pump" in phase and self.pump:
                    await self.hass.services.async_call(
                        SWITCH_DOMAIN,
                        SERVICE_TURN_ON,
                        {ATTR_ENTITY_ID: self.pump}
                    )
                    self._turned_on_by_ems[self.pump] = True
            else:
                # Гасим нагрев (отдельный try/except для каждого актуатора)
                try:
                    await self.hass.services.async_call(
                        CLIMATE_DOMAIN,
                        "set_hvac_mode",
                        {ATTR_ENTITY_ID: self.gas_climate, "hvac_mode": "off"}
                    )
                except Exception as ex:
                    _LOGGER.error("Error turning off gas climate in _actuate_heating: %s", ex)
                finally:
                    self._turned_on_by_ems[self.gas_climate] = False
                if self.pump:
                    try:
                        await self.hass.services.async_call(
                            SWITCH_DOMAIN,
                            SERVICE_TURN_OFF,
                            {ATTR_ENTITY_ID: self.pump}
                        )
                    except Exception as ex:
                        _LOGGER.error("Error turning off circulation pump in _actuate_heating (gas): %s", ex)
                    finally:
                        self._turned_on_by_ems[self.pump] = False
        else:  # elec
            if not self.elec_heater:
                return
                
            if turn_on:
                # 1. Открываем байпасный клапан (В последовательный режим)
                if self.bypass_valve:
                    domain = self.bypass_valve.split(".")[0]
                    await self.hass.services.async_call(
                        domain,
                        SERVICE_TURN_ON,
                        {ATTR_ENTITY_ID: self.bypass_valve}
                    )
                    self._turned_on_by_ems[self.bypass_valve] = True
                # 2. Включаем ТЭН
                await self.hass.services.async_call(
                    SWITCH_DOMAIN,
                    SERVICE_TURN_ON,
                    {ATTR_ENTITY_ID: self.elec_heater}
                )
                self._turned_on_by_ems[self.elec_heater] = True
                # 3. Если фаза с насосом - заводим циркуляцию
                if "pump" in phase and self.pump:
                    await self.hass.services.async_call(
                        SWITCH_DOMAIN,
                        SERVICE_TURN_ON,
                        {ATTR_ENTITY_ID: self.pump}
                    )
                    self._turned_on_by_ems[self.pump] = True
            else:
                # Выключаем ТЭН и насос (отдельный try/except для каждого актуатора)
                try:
                    await self.hass.services.async_call(
                        SWITCH_DOMAIN,
                        SERVICE_TURN_OFF,
                        {ATTR_ENTITY_ID: self.elec_heater}
                    )
                except Exception as ex:
                    _LOGGER.error("Error turning off electric heater in _actuate_heating: %s", ex)
                finally:
                    self._turned_on_by_ems[self.elec_heater] = False
                if self.pump:
                    try:
                        await self.hass.services.async_call(
                            SWITCH_DOMAIN,
                            SERVICE_TURN_OFF,
                            {ATTR_ENTITY_ID: self.pump}
                        )
                    except Exception as ex:
                        _LOGGER.error("Error turning off circulation pump in _actuate_heating (elec): %s", ex)
                    finally:
                        self._turned_on_by_ems[self.pump] = False
                # Примечание: байпасный клапан оставляем в покое (не перекрываем насильно)

    # Вспомогательные геттеры физических сенсоров
    def _get_system_temp(self) -> float | None:
        """Расчет средневзвешенной температуры системы на основе емкостей нагревателей."""
        t_gas = self._get_gas_temp()
        t_elec = self._get_elec_temp()
        if t_gas is None or t_elec is None:
            return None
        
        try:
            vol_gas = float(self.gas_capacity)
            vol_elec = float(self.elec_capacity)
        except (ValueError, TypeError):
            vol_gas = 100.0
            vol_elec = 100.0
            
        total_vol = vol_gas + vol_elec
        if total_vol <= 0:
            return (t_gas + t_elec) / 2.0
            
        return round((t_gas * vol_gas + t_elec * vol_elec) / total_vol, 4)

    def _get_gas_temp(self) -> float | None:
        if not self.gas_climate:
            return None
        state = self.hass.states.get(self.gas_climate)
        if state and state.state not in (None, "unknown", "unavailable") and state.attributes.get("current_temperature") is not None:
            try:
                return float(state.attributes.get("current_temperature"))
            except (ValueError, TypeError):
                pass
        return None

    def _get_elec_temp(self) -> float | None:
        if not self.elec_temp:
            return None
        state = self.hass.states.get(self.elec_temp)
        if state and state.state not in (None, "unknown", "unavailable"):
            try:
                return float(state.state)
            except (ValueError, TypeError):
                pass
        return None

    def _get_gas_meter(self) -> float | None:
        if not self.gas_meter:
            return None
        state = self.hass.states.get(self.gas_meter)
        if state and state.state not in (None, "unknown", "unavailable"):
            try:
                return float(state.state)
            except (ValueError, TypeError):
                pass
        return None

    def _get_elec_energy(self) -> float | None:
        if not self.elec_energy:
            return None
        state = self.hass.states.get(self.elec_energy)
        if state and state.state not in (None, "unknown", "unavailable"):
            try:
                return float(state.state)
            except (ValueError, TypeError):
                pass
        return None

    # =========================================================================
    # LUT Helpers — Newton's Law of Cooling bracket utilities
    # =========================================================================

    @staticmethod
    def _get_bracket_key(bracket_top: float, bracket_bottom: float) -> str:
        """Формирует строковый ключ брэкета: '70_65' для [70°C → 65°C]."""
        return f"{int(bracket_top)}_{int(bracket_bottom)}"

    @staticmethod
    def _apply_ema(old: float, new_measurement: float, alpha: float = 0.3) -> float:
        """EMA с cold-start: если старое значение 0.0 — принимаем новое напрямую.
        
        EMA = alpha * new + (1 - alpha) * old
        Cold-start: если old == 0.0 — возвращаем new_measurement без занижения.
        """
        if old == 0.0:
            return round(new_measurement, 4)
        return round(alpha * new_measurement + (1.0 - alpha) * old, 4)

    @staticmethod
    def _get_lut_rate(lut: dict, temp: float) -> float | None:
        """Находит скорость потерь (°C/h) для текущей температуры по LUT.

        Брэкеты: 75_70, 70_65, 65_60 ... 25_20
        Для T=63°C → брэкет '65_60'.
        Для T ниже нижней границы LUT → берём ближайший нижний брэкет.
        """
        if not lut:
            return None

        # Определяем нижнюю границу брэкета для данной T
        import math
        bracket_top    = math.ceil(temp / 5.0) * 5.0
        bracket_bottom = bracket_top - 5.0

        # Если T точно на верхней границе — принадлежит брэкету выше
        if temp == bracket_top:
            bracket_top    += 5.0
            bracket_bottom  = bracket_top - 5.0

        key = f"{int(bracket_top)}_{int(bracket_bottom)}"
        raw_rate = lut.get(key)
        if raw_rate is not None:
            rate_val = raw_rate.get("value") if isinstance(raw_rate, dict) else raw_rate
            if rate_val is not None:
                try:
                    rate_float = float(rate_val)
                    if rate_float > 0:
                        return rate_float
                except (ValueError, TypeError):
                    pass

        # Fallback: ищем ближайший существующий брэкет с ненулевым значением
        # (бойлер мог быть холоднее чем диапазон LUT)
        best_key   = None
        best_delta = float("inf")
        for k, v in lut.items():
            val = v.get("value") if isinstance(v, dict) else v
            if val is None:
                continue
            try:
                val_float = float(val)
                if val_float <= 0:
                    continue
            except (ValueError, TypeError):
                continue

            try:
                parts = k.split("_")
                k_top = int(parts[0])
                k_bot = int(parts[1])
                k_mid = (k_top + k_bot) / 2.0
                delta = abs(temp - k_mid)
                if delta < best_delta:
                    best_delta = delta
                    best_key   = k
            except (ValueError, IndexError):
                continue

        if best_key:
            best_val = lut[best_key]
            rate_val = best_val.get("value") if isinstance(best_val, dict) else best_val
            if rate_val is not None:
                try:
                    return float(rate_val)
                except (ValueError, TypeError):
                    pass
        return None

    async def _async_dp_plan_changed(self, event):
        """Handle DP plan state changes."""
        await self._async_apply_current_dp_plan()

    async def _async_system_mode_changed(self, event):
        """Handle system mode selection changes (Auto/Manual)."""
        new_state = event.data.get("new_state")
        if new_state and new_state.state in ("Auto", "Manual"):
            await self.async_set_system_mode(new_state.state)

    async def async_set_system_mode(self, new_mode: str) -> None:
        """Centralized serialized handler for Auto <-> Manual system mode transitions."""
        if not new_mode or new_mode not in ("Auto", "Manual"):
            return

        should_apply_auto = False
        async with self._actuation_lock:
            old_mode = getattr(self, "current_mode", "Auto")
            was_pending = getattr(self, "_startup_mode_pending", False)
            self._startup_mode_pending = False
            if not was_pending and old_mode == new_mode:
                return
            self.current_mode = new_mode

            if new_mode.lower() == "auto":
                self._manual_heating_active = False
                self._manual_pump_dump_active = False
                self._cancel_pump_only_timer()
                should_apply_auto = True
            elif new_mode.lower() == "manual" and old_mode.lower() == "auto":
                self._elec_pump_pumping = False
                self._warm_boiler_bypass_active = False
                if not was_pending:
                    await self._async_shutdown_ems_heaters_unlocked()

        if should_apply_auto:
            await self._async_apply_current_dp_plan()

    async def _async_shutdown_ems_heaters(self):
        """Безопасное отключение нагревателей, включенных автоматикой EMS, при переходе в Manual."""
        async with self._actuation_lock:
            await self._async_shutdown_ems_heaters_unlocked()

    async def _async_shutdown_ems_heaters_unlocked(self):
        """Безопасное отключение нагревателей и насоса EMS (без захвата лока)."""
        self._elec_pump_pumping = False
        self._warm_boiler_bypass_active = False
        self._last_pump_mode = None
        if self._manual_heating_active:
            return

        _LOGGER.info("EMS Boiler Controller: Transitioned to Manual mode. Shutting down EMS-managed heaters.")
        if self.gas_climate and self._turned_on_by_ems.get(self.gas_climate):
            try:
                await self._async_control_actuator(
                    self.gas_climate,
                    CLIMATE_DOMAIN,
                    "set_hvac_mode",
                    "off",
                    "EMS Boiler Controller (Auto->Manual Gas Shutdown)",
                    service_data={ATTR_ENTITY_ID: self.gas_climate, "hvac_mode": "off"}
                )
            except Exception as ex:
                _LOGGER.warning("Error turning off gas climate on Manual switch: %s", ex)
            finally:
                self._turned_on_by_ems[self.gas_climate] = False

        if self.elec_heater and self._turned_on_by_ems.get(self.elec_heater):
            try:
                await self._async_control_actuator(
                    self.elec_heater,
                    SWITCH_DOMAIN,
                    SERVICE_TURN_OFF,
                    STATE_OFF,
                    "EMS Boiler Controller (Auto->Manual Elec Shutdown)"
                )
            except Exception as ex:
                _LOGGER.warning("Error turning off electric heater on Manual switch: %s", ex)
            finally:
                self._turned_on_by_ems[self.elec_heater] = False

        if self.pump and not getattr(self, "_cwu_active", False):
            try:
                await self._async_control_actuator(
                    self.pump,
                    SWITCH_DOMAIN,
                    SERVICE_TURN_OFF,
                    STATE_OFF,
                    "EMS Boiler Controller (Auto->Manual Pump Shutdown)"
                )
            except Exception as ex:
                _LOGGER.warning("Error turning off circulation pump on Manual switch: %s", ex)
            finally:
                self._turned_on_by_ems[self.pump] = False

    async def _async_people_home_changed(self, event) -> None:
        """Handle presence sensor state change."""
        new_state = event.data.get("new_state")
        old_state = event.data.get("old_state")
        if old_state is not None and new_state is not None and old_state.state == new_state.state:
            # Ignore attribute changes
            return
        _LOGGER.debug("Occupancy sensor changed state: %s", new_state.state if new_state else "None")
        await self._async_apply_current_dp_plan()

    def _are_people_home(self) -> bool:
        """Check if people are home based on the presence sensor."""
        if not self.people_home_sensor:
            return True
        state = self.hass.states.get(self.people_home_sensor)
        if not state or state.state in (None, "unknown", "unavailable"):
            return True
        val = state.state.lower()
        if val in ("0", "off", "not_home", "false"):
            return False
        try:
            if float(state.state) == 0:
                return False
        except ValueError:
            pass
        return True

    async def _async_control_actuator(self, entity_id: str, domain: str, service: str, target_state: str, log_prefix: str, service_data: dict = None) -> None:
        """Centralized control for actuators in Auto mode."""
        if not entity_id:
            return

        state_obj = self.hass.states.get(entity_id)
        current_state = state_obj.state if state_obj else "unknown"

        # Perform the service call if target state differs from current state
        if current_state != target_state:
            _LOGGER.info("%s: Setting %s from %s to %s", log_prefix, entity_id, current_state, target_state)
            await self.hass.services.async_call(
                domain,
                service,
                service_data or {ATTR_ENTITY_ID: entity_id}
            )

    async def _async_apply_current_dp_plan(self):
        """Apply current DP plan recommended actions to physical hardware if in Auto mode."""
        self._update_water_flow_stats()
        if not self._resolve_startup_mode_if_ready():
            return
        if self._is_active_calibration():
            return
        if getattr(self, "_first_run", True):
            self._first_run = False
            dp_state = self.hass.states.get("sensor.boiler_dp")
            if dp_state and dp_state.state not in ("unknown", "unavailable", "error"):
                mode = dp_state.state.upper()
                recommended_bypass = dp_state.attributes.get("recommended_bypass", "OFF").upper()
                
                # Restore EMS ownership flags for running states
                if self.bypass_valve:
                    valve_state = self.hass.states.get(self.bypass_valve)
                    if valve_state and valve_state.state == STATE_ON:
                        if recommended_bypass == "ON" or getattr(self, "_warm_boiler_bypass_active", False):
                            self._turned_on_by_ems[self.bypass_valve] = True
                            
                if self.elec_heater:
                    heater_state = self.hass.states.get(self.elec_heater)
                    if heater_state and heater_state.state == STATE_ON:
                        if "ELEC" in mode and not self._elec_cutoff_active:
                            self._turned_on_by_ems[self.elec_heater] = True
                            
                if self.pump:
                    pump_state = self.hass.states.get(self.pump)
                    if pump_state and pump_state.state == STATE_ON:
                        if "PUMP" in mode:
                            self._turned_on_by_ems[self.pump] = True
                            
                if self.gas_climate:
                    gas_state = self.hass.states.get(self.gas_climate)
                    if gas_state and gas_state.state == "heat":
                        if "GAS" in mode and not self._gas_cutoff_active:
                            self._turned_on_by_ems[self.gas_climate] = True

        if self.current_mode.lower() != "auto":
            return

        dp_state = self.hass.states.get("sensor.boiler_dp")
        if not dp_state or dp_state.state in ("unknown", "unavailable", "error", "idle_bypass", "NO PATH", "NO CALIB DATA"):
            self._gas_heating_delayed = False
            # Safe default to IDLE mode, closed bypass (OFF)
            await self._async_set_boiler_mode("IDLE", "OFF")
            return

        mode = dp_state.state.upper()
        recommended_bypass = dp_state.attributes.get("recommended_bypass", "OFF").upper()

        # 1. Update self._warm_boiler_bypass_active status with hysteresis using configured difference
        t_min = float(self.config.get("thermostat_set_temp", 45.0))
        t_elec = self._get_elec_temp()
        warm_diff = float(self.config.get(CONF_BOILER_WARM_DIFF, DEFAULT_BOILER_WARM_DIFF))

        # Инициализация флага при первом запуске: если оверрайд еще не был взведен,
        # но клапан байпаса в HA уже открыт, считаем его активным
        if not hasattr(self, "_warm_boiler_bypass_initialized"):
            self._warm_boiler_bypass_initialized = True
            current_valve = self.hass.states.get(self.bypass_valve) if self.bypass_valve else None
            if current_valve and current_valve.state == STATE_ON:
                self._warm_boiler_bypass_active = True

        if t_elec is not None:
            try:
                t_elec_val = float(t_elec)
                threshold_on = 37.0
                threshold_off = 35.0
                
                if getattr(self, "_warm_boiler_bypass_active", False):
                    if t_elec_val < threshold_off:
                        self._warm_boiler_bypass_active = False
                        _LOGGER.info(
                            "EMS Boiler Controller: Electric boiler temperature (%.1f°C) dropped below override threshold (%.1f°C). "
                            "Disabling warm boiler bypass override.",
                            t_elec_val, threshold_off
                        )
                else:
                    if t_elec_val >= threshold_on:
                        self._warm_boiler_bypass_active = True
                        _LOGGER.info(
                            "EMS Boiler Controller: Electric boiler temperature (%.1f°C) reached warm override threshold (%.1f°C). "
                            "Enabling warm boiler bypass override.",
                            t_elec_val, threshold_on
                        )
            except (ValueError, TypeError):
                self._warm_boiler_bypass_active = False
        else:
            self._warm_boiler_bypass_active = False

        # Gas heating delay: as long as electric boiler is warm (t_elec >= t_min - 5.0°C),
        # gas heating MUST BE BLOCKED until the stored electric heat is consumed!
        if "GAS" in mode and getattr(self, "_warm_boiler_bypass_active", False):
            _LOGGER.info(
                "EMS Boiler Controller: DP recommends %s, but electric boiler is warm (%.1f°C >= threshold). "
                "Delaying gas heating and keeping bypass ON until stored electric heat is consumed.",
                mode, float(t_elec_val) if t_elec_val is not None else 0.0
            )
            self._gas_heating_delayed = True
            await self._async_set_boiler_mode("IDLE", "ON")
            return
        else:
            self._gas_heating_delayed = False

        # 2. If gas heating is NOT delayed, apply occupancy override:
        # If the mode is GAS (or GAS_PUMP) and no one is home, override mode to IDLE to save energy.
        if "GAS" in mode and not self._are_people_home():
            _LOGGER.info(
                "EMS Boiler Controller: DP recommends %s, but no one is home. Overriding mode to IDLE",
                mode
            )
            mode = "IDLE"

        await self._async_set_boiler_mode(mode, recommended_bypass)
        await self._async_check_cwu_request()

    async def _async_cwu_state_changed(self, event):
        """Callback when CWU request entity, setpoint, or return temp sensor changes state."""
        await self._async_check_cwu_request()

    async def _async_deactivate_cwu_unlocked(self, turn_off_request: bool = True) -> None:
        """Turn off CWU pumps (and writable request entity if enabled) while holding _actuation_lock."""
        self._cancel_cwu_timeout()
        self._cwu_active = False
        self._cwu_start_time = None
        if self.hw_circulation_pump:
            await self._async_control_actuator(
                self.hw_circulation_pump,
                SWITCH_DOMAIN,
                SERVICE_TURN_OFF,
                STATE_OFF,
                "EMS Boiler Controller (CWU Circulation Pump)"
            )
        if turn_off_request and self.cwu_request_entity:
            req_domain = self.cwu_request_entity.split(".")[0]
            if req_domain in ("input_boolean", "switch"):
                await self._async_control_actuator(
                    self.cwu_request_entity,
                    req_domain,
                    SERVICE_TURN_OFF,
                    STATE_OFF,
                    "EMS Boiler Controller (CWU Request Entity)"
                )
        if self.pump and not self._is_active_calibration() and not self._should_keep_pump_active_outside_cwu():
            await self._async_control_actuator(
                self.pump,
                SWITCH_DOMAIN,
                SERVICE_TURN_OFF,
                STATE_OFF,
                "EMS Boiler Controller (Boiler Loading Pump)"
            )

    async def _async_force_stop_cwu_timeout(self) -> None:
        """Watchdog handler ensuring CWU pumps stop at 600s even if return temp sensor freezes."""
        async with self._actuation_lock:
            self._cwu_timeout_unsub = None
            if not getattr(self, "_cwu_active", False):
                return
            self._cwu_completed_for_request = True
            _LOGGER.info(
                "EMS Boiler Controller: 600s CWU pulse watchdog expired — deactivating CWU recirculation pump and boiler loading pump."
            )
            await self._async_deactivate_cwu_unlocked(turn_off_request=True)

    async def _async_check_cwu_request(self):
        """Check CWU request entity and return temperature setpoint to control CWU recirculation pump as a single 10-minute pulse."""
        if not self.cwu_request_entity:
            return

        async with self._actuation_lock:
            req_state = self.hass.states.get(self.cwu_request_entity)
            if not req_state:
                return

            is_cwu_requested = req_state.state in (STATE_ON, "true", "home", "on")

            if is_cwu_requested:
                # If this pulse request was already completed, do NOT run again until entity turns OFF first
                if getattr(self, "_cwu_completed_for_request", False):
                    return

                return_temp = None
                if self.hw_circulation_return_temp:
                    ret_state = self.hass.states.get(self.hw_circulation_return_temp)
                    if ret_state and ret_state.state not in ("unknown", "unavailable", None):
                        try:
                            return_temp = float(ret_state.state)
                        except (ValueError, TypeError):
                            pass

                setpoint_temp = None
                if self.cwu_setpoint_entity:
                    sp_state = self.hass.states.get(self.cwu_setpoint_entity)
                    if sp_state and sp_state.state not in ("unknown", "unavailable", None):
                        try:
                            setpoint_temp = float(sp_state.state)
                        except (ValueError, TypeError):
                            pass

                if return_temp is not None and setpoint_temp is not None:
                    threshold_on = setpoint_temp - 2.0
                    threshold_off = setpoint_temp - 0.5
                    now = dt_util.now()

                    # Single-pulse maximum run time: 10 minutes (600 seconds)
                    cwu_start = getattr(self, "_cwu_start_time", None)
                    is_timeout = False
                    if cwu_start and (now - cwu_start).total_seconds() >= 600:
                        is_timeout = True

                    # Check minimum boiler water temperature (do not run CWU if boilers are cold)
                    t_elec_val = float(self._get_elec_temp()) if self._get_elec_temp() is not None else 0.0
                    t_gas_val = float(self._get_gas_temp()) if self._get_gas_temp() is not None else 0.0
                    max_boiler_temp = max(t_elec_val, t_gas_val)

                    if getattr(self, "_cwu_active", False):
                        # Currently ACTIVE -> check if we should deactivate
                        if return_temp >= threshold_off or is_timeout:
                            self._cwu_completed_for_request = True
                            reason = "10-minute pulse timeout reached" if is_timeout else f"return temp ({return_temp:.1f}°C) >= target ({threshold_off:.1f}°C)"
                            _LOGGER.info(
                                "EMS Boiler Controller: Deactivating CWU recirculation pump and boiler loading pump (%s). Turning off CWU request entity.",
                                reason
                            )
                            await self._async_deactivate_cwu_unlocked(turn_off_request=True)
                        else:
                            # Keep running CWU recirculation pump and boiler loading pump (only if bypass is open and calibration is inactive)
                            if self.hw_circulation_pump:
                                await self._async_control_actuator(
                                    self.hw_circulation_pump,
                                    SWITCH_DOMAIN,
                                    SERVICE_TURN_ON,
                                    STATE_ON,
                                    "EMS Boiler Controller (CWU Circulation Pump)"
                                )
                            if self.pump and not self._is_active_calibration() and self._is_bypass_open():
                                await self._async_control_actuator(
                                    self.pump,
                                    SWITCH_DOMAIN,
                                    SERVICE_TURN_ON,
                                    STATE_ON,
                                    "EMS Boiler Controller (Boiler Loading Pump)"
                                )
                    else:
                        # Currently INACTIVE -> check if we should activate new pulse
                        if return_temp < threshold_on and max_boiler_temp >= threshold_on:
                            self._cwu_active = True
                            self._cwu_start_time = now
                            self._cancel_cwu_timeout()

                            async def _cwu_timeout_cb(_now) -> None:
                                await self._async_force_stop_cwu_timeout()

                            self._cwu_timeout_unsub = async_call_later(self.hass, 600, _cwu_timeout_cb)
                            _LOGGER.info(
                                "EMS Boiler Controller: CWU request pulse started. Return temp (%.1f°C) < threshold (%.1f°C). "
                                "Activating CWU recirculation pump and boiler loading pump for max 10 minutes.",
                                return_temp, threshold_on
                            )
                            if self.hw_circulation_pump:
                                await self._async_control_actuator(
                                    self.hw_circulation_pump,
                                    SWITCH_DOMAIN,
                                    SERVICE_TURN_ON,
                                    STATE_ON,
                                    "EMS Boiler Controller (CWU Circulation Pump)"
                                )
                            if self.pump and not self._is_active_calibration() and self._is_bypass_open():
                                await self._async_control_actuator(
                                    self.pump,
                                    SWITCH_DOMAIN,
                                    SERVICE_TURN_ON,
                                    STATE_ON,
                                    "EMS Boiler Controller (Boiler Loading Pump)"
                                )
            else:
                # Request entity turned OFF -> reset pulse completed flag
                self._cwu_completed_for_request = False
                if getattr(self, "_cwu_active", False):
                    _LOGGER.info(
                        "EMS Boiler Controller: CWU request turned OFF. Deactivating CWU recirculation pump and boiler loading pump."
                    )
                    await self._async_deactivate_cwu_unlocked(turn_off_request=False)

    async def _async_set_boiler_mode(self, mode: str, recommended_bypass: str, *, expected_mode: str = "auto"):
        """Turn on/off actuators based on mode and recommended bypass."""
        async with self._actuation_lock:
            if self._is_active_calibration():
                return
            if expected_mode == "auto" and self.current_mode.lower() != "auto":
                return
            if expected_mode == "manual_idle":
                if self.current_mode.lower() != "manual" or self._manual_heating_active:
                    return
                if self.bypass_valve and recommended_bypass and recommended_bypass.upper() in ("ON", "OFF"):
                    self._is_applying_dp_plan = True
                    try:
                        target_bypass = recommended_bypass.upper()
                        valve_domain = self.bypass_valve.split(".")[0]
                        target_service = SERVICE_TURN_ON if target_bypass == "ON" else SERVICE_TURN_OFF
                        target_state = STATE_ON if target_bypass == "ON" else STATE_OFF
                        await self._async_control_actuator(
                            self.bypass_valve,
                            valve_domain,
                            target_service,
                            target_state,
                            f"EMS Boiler Controller (Manual Idle Bypass, target: {target_bypass})"
                        )
                    except Exception as ex:
                        _LOGGER.error("Error controlling bypass valve in manual_idle: %s", ex)
                    finally:
                        self._is_applying_dp_plan = False
                return

            self._is_applying_dp_plan = True
            try:
                # Обновляем флаги программной отсечки по температуре
                self._update_cutoff_states()
                self._last_pump_mode = mode

                # 1. Control Bypass Valve
                target_bypass = None
                if self.bypass_valve:
                    try:
                        valve_domain = self.bypass_valve.split(".")[0]

                        # Determine target bypass:
                        # 1. Mode GAS or GAS_PUMP (active gas heating): ALWAYS close bypass (OFF) to prevent gas heat from bleeding into electric boiler!
                        if "GAS" in mode:
                            target_bypass = "OFF"
                            bypass_source = "Gas Heating Mode (Isolate Electric Boiler from Gas Heat)"
                        # 2. Mode ELEC or ELEC_PUMP always opens bypass (ON)
                        elif "ELEC" in mode:
                            target_bypass = "ON"
                            bypass_source = "Electric Heating Mode"
                        # 3. Override: if electric boiler is warm, keep bypass ON (connected)
                        elif getattr(self, "_warm_boiler_bypass_active", False):
                            target_bypass = "ON"
                            bypass_source = "Warm Electric Boiler Override"
                        # 4. If recommended_bypass is provided by DP sensor and is valid, use it directly
                        elif recommended_bypass and recommended_bypass.upper() in ("ON", "OFF"):
                            target_bypass = recommended_bypass.upper()
                            bypass_source = "DP solver recommendation"
                        # 5. Fallback logic based on electric boiler temperature for IDLE
                        else:
                            t_elec_curr = self._get_elec_temp()
                            t_min_cfg = float(self.config.get(CONF_THERMOSTAT_SET_TEMP, DEFAULT_THERMOSTAT_SET_TEMP))
                            target_bypass = "ON" if (t_elec_curr is not None and t_elec_curr >= (t_min_cfg - 5.0)) else "OFF"
                            bypass_source = "Local Fallback Logic"

                        if target_bypass in ("ON", "OFF"):
                            target_service = SERVICE_TURN_ON if target_bypass == "ON" else SERVICE_TURN_OFF
                            target_state = STATE_ON if target_bypass == "ON" else STATE_OFF
                            await self._async_control_actuator(
                                self.bypass_valve,
                                valve_domain,
                                target_service,
                                target_state,
                                f"EMS Boiler Controller (Bypass, source: {bypass_source}, mode: {mode})"
                            )
                    except Exception as ex:
                        _LOGGER.error("Error controlling bypass valve in mode %s: %s", mode, ex)

                # 2. Control Electric Heater
                target_heater_state = STATE_OFF
                if self.elec_heater:
                    try:
                        target_heater_service = SERVICE_TURN_ON if ("ELEC" in mode and not self._elec_cutoff_active) else SERVICE_TURN_OFF
                        target_heater_state = STATE_ON if ("ELEC" in mode and not self._elec_cutoff_active) else STATE_OFF
                        await self._async_control_actuator(
                            self.elec_heater,
                            SWITCH_DOMAIN,
                            target_heater_service,
                            target_heater_state,
                            "EMS Boiler Controller (Electric Heater)"
                        )
                        self._turned_on_by_ems[self.elec_heater] = (target_heater_state == STATE_ON)
                    except Exception as ex:
                        _LOGGER.error("Error controlling electric heater in mode %s: %s", mode, ex)
                        if target_heater_state == STATE_OFF:
                            self._turned_on_by_ems[self.elec_heater] = False

                # 3. Control Circulation Pump (Strict enforcement)
                if self.pump:
                    should_run_pump = False
                    cwu_pump_allowed = False
                    try:
                        is_cwu_active = getattr(self, "_cwu_active", False)
                        cwu_pump_allowed = is_cwu_active and (
                            True if not self.bypass_valve else (target_bypass == "ON" or (target_bypass is None and self._is_bypass_open()))
                        )

                        if mode == "ELEC_PUMP":
                            t_elec = self._get_elec_temp()
                            setpoint = float(self._t_max_elec) if self._t_max_elec is not None else 70.0

                            if t_elec is None:
                                _LOGGER.warning("EMS Boiler Controller: t_elec sensor unavailable during ELEC_PUMP. Pump kept OFF for safety.")
                                self._elec_pump_pumping = False
                            else:
                                if not self._elec_pump_pumping:
                                    # 1. Электро бойлер греется до сетпоинт - 2.0, в это время насос выключен
                                    if t_elec >= (setpoint - 2.0):
                                        self._elec_pump_pumping = True
                                        _LOGGER.info(
                                            "EMS Boiler Controller: ELEC_PUMP started pumping (t_elec=%.1f >= setpoint-2=%.1f)",
                                            t_elec, setpoint - 2.0
                                        )
                                else:
                                    # 2. Насос работает до снижения температуры ниже setpoint - 10.0
                                    if t_elec <= (setpoint - 10.0):
                                        self._elec_pump_pumping = False
                                        _LOGGER.info(
                                            "EMS Boiler Controller: ELEC_PUMP stopped pumping (cooled down: t_elec=%.1f <= setpoint-10=%.1f)",
                                            t_elec, setpoint - 10.0
                                        )
                            should_run_pump = self._elec_pump_pumping
                        elif "PUMP" in mode:
                            self._elec_pump_pumping = False
                            should_run_pump = True
                        else:
                            self._elec_pump_pumping = False
                            should_run_pump = False

                        if should_run_pump or cwu_pump_allowed:
                            # EMS requires pump -> turn ON
                            await self._async_control_actuator(
                                self.pump,
                                SWITCH_DOMAIN,
                                SERVICE_TURN_ON,
                                STATE_ON,
                                "EMS Boiler Controller (Circulation Pump)"
                            )
                            self._turned_on_by_ems[self.pump] = True
                        else:
                            # Not in pump mode AND CWU is not active -> enforce OFF!
                            await self._async_control_actuator(
                                self.pump,
                                SWITCH_DOMAIN,
                                SERVICE_TURN_OFF,
                                STATE_OFF,
                                "EMS Boiler Controller (Circulation Pump)"
                            )
                            self._turned_on_by_ems[self.pump] = False
                    except Exception as ex:
                        _LOGGER.error("Error controlling circulation pump in mode %s: %s", mode, ex)
                        if not (should_run_pump or cwu_pump_allowed):
                            self._turned_on_by_ems[self.pump] = False

                # 4. Control Gas Climate
                if self.gas_climate:
                    target_hvac = "heat" if ("GAS" in mode and not self._gas_cutoff_active) else "off"
                    try:
                        await self._async_control_actuator(
                            self.gas_climate,
                            CLIMATE_DOMAIN,
                            "set_hvac_mode",
                            target_hvac,
                            "EMS Boiler Controller (Gas Climate)",
                            service_data={ATTR_ENTITY_ID: self.gas_climate, "hvac_mode": target_hvac}
                        )
                        self._turned_on_by_ems[self.gas_climate] = (target_hvac == "heat")

                        if target_hvac == "heat":
                            current_gas = self.hass.states.get(self.gas_climate)
                            target_temp = None
                            dp_state = self.hass.states.get("sensor.boiler_dp")
                            if dp_state and self.current_mode.lower() == "auto":
                                schedule = dp_state.attributes.get("schedule", [])
                                if schedule:
                                    target_temp = schedule[0].get("temp_gas_end")

                            if target_temp is None:
                                target_temp = float(self.config.get("gas_boiler_max_temp", 50.0))
                                storage = self.storage
                                if storage and self.current_mode.lower() == "auto":
                                    target_temp = min(target_temp, float(getattr(storage, "boiler_auto_temp_limit", 60.0)))
                            current_target_temp = current_gas.attributes.get("temperature") if current_gas else None
                            if current_target_temp != target_temp:
                                await self.hass.services.async_call(
                                    CLIMATE_DOMAIN,
                                    "set_temperature",
                                    {ATTR_ENTITY_ID: self.gas_climate, ATTR_TEMPERATURE: target_temp}
                                )
                    except Exception as ex:
                        _LOGGER.error("Error controlling gas climate in mode %s: %s", mode, ex)
                        if target_hvac == "off":
                            self._turned_on_by_ems[self.gas_climate] = False
            finally:
                self._is_applying_dp_plan = False

    async def _async_solar_deficit_monitor(self, _now=None):
        """Мониторинг 5-минутного скользящего дефицита солнечной генерации."""
        if not self._resolve_startup_mode_if_ready():
            return
        if self._is_active_calibration():
            return
        if self.current_mode.lower() != "auto":
            return

        pv_sensor = self.config.get("current_pv_generation")
        load_sensor = self.config.get("current_house_consumption")

        # Если один из датчиков не настроен — пропускаем проверку
        if not pv_sensor or not load_sensor:
            return

        pv_state = self.hass.states.get(pv_sensor)
        load_state = self.hass.states.get(load_sensor)

        if not pv_state or pv_state.state in (None, "unknown", "unavailable"):
            return
        if not load_state or load_state.state in (None, "unknown", "unavailable"):
            return

        # Проверяем режим инвертора: если grid_bypass=True (например buy) —
        # покупка из сети является намеренным действием DP, отсечка неприменима
        try:
            from .const import INVERTER_MODES
            current_physical_mode = None
            
            # Сначала пытаемся получить физический режим из активного селектора инвертора (после маппинга)
            inverter_modes_list = self.config.get("inverter_modes_list")
            if inverter_modes_list:
                mode_state = self.hass.states.get(inverter_modes_list)
                if mode_state and mode_state.state not in (None, "unknown", "unavailable"):
                    current_physical_mode = mode_state.state.lower()

            # Фолбэк: если селектор не настроен или недоступен — берем из первого слота расписания DP
            if not current_physical_mode:
                dp_state = self.hass.states.get("sensor.dp")
                if dp_state:
                    schedule = dp_state.attributes.get("schedule", [])
                    if schedule and isinstance(schedule, list) and len(schedule) > 0:
                        current_physical_mode = schedule[0].get("physical_mode")
                        if current_physical_mode:
                            current_physical_mode = current_physical_mode.lower()

            mode_cfg = INVERTER_MODES.get(current_physical_mode) if current_physical_mode else None
            grid_is_intentional = getattr(mode_cfg, "is_grid_bypass", False) if mode_cfg else False
        except Exception:
            grid_is_intentional = False

        if grid_is_intentional:
            # В режиме с доступом к сети (buy и т.п.) — сбрасываем отсечку если была активна
            if self._solar_deficit_cutoff:
                _LOGGER.info(
                    "EMS Boiler Controller: Grid import is intentional in mode '%s' (is_grid_bypass=True). "
                    "Deactivating solar deficit cutoff.",
                    current_physical_mode
                )
                self._solar_deficit_cutoff = False
                await self._async_apply_current_dp_plan()
            return

        # Определяем пороговый SOC для отмены отсечки
        # (в режиме curtail_pv используем лимит режима, иначе 95.0% для любого режима)
        active_limit = 95.0
        if mode_cfg and getattr(mode_cfg, "curtail_pv", False):
            active_limit = getattr(mode_cfg, "calibration_limit_soc", 90.0) or 90.0

        bat_soc_sensor = self.config.get(CONF_BAT_SOC_ENTITY)
        bat_soc = None
        if bat_soc_sensor:
            soc_state = self.hass.states.get(bat_soc_sensor)
            if soc_state and soc_state.state not in (None, "unknown", "unavailable"):
                try:
                    bat_soc = float(soc_state.state)
                except (ValueError, TypeError):
                    pass

        if bat_soc is not None:
            # Вводим гистерезис 1.0% по уровню SOC для предотвращения дребезга
            if self._solar_deficit_cutoff:
                should_bypass = bat_soc >= active_limit
            else:
                should_bypass = bat_soc >= (active_limit - 1.0)

            if should_bypass:
                if self._solar_deficit_cutoff:
                    _LOGGER.info(
                        "EMS Boiler Controller: Battery SOC %.1f%% >= limit %.1f%%. "
                        "Deactivating solar deficit cutoff to allow heating.",
                        bat_soc,
                        active_limit
                    )
                    self._solar_deficit_cutoff = False
                    await self._async_apply_current_dp_plan()
                return

        curr_pv = self._state_power_to_watts(pv_state)
        curr_load = self._state_power_to_watts(load_state)
        if curr_pv is None or curr_load is None:
            return

        # Инициализация EMA при первом запуске (Cold Start)
        alpha = 0.0645  # 5 минут при 10-секундных интервалах (N = 30)
        if self._avg_pv is None:
            self._avg_pv = curr_pv
        else:
            self._avg_pv = alpha * curr_pv + (1.0 - alpha) * self._avg_pv

        if self._avg_load is None:
            self._avg_load = curr_load
        else:
            self._avg_load = alpha * curr_load + (1.0 - alpha) * self._avg_load

        # Проверяем состояние ТЭНа
        is_heater_on = False
        if self.elec_heater:
            heater_state = self.hass.states.get(self.elec_heater)
            is_heater_on = heater_state and heater_state.state == STATE_ON

        # Логика отсечки с гистерезисом включения/выключения
        if is_heater_on:
            # Если ТЭН включен и средний дефицит (потребление - генерация) >= 500 Вт
            if self._avg_load - self._avg_pv >= 500.0:
                if not self._solar_deficit_cutoff:
                    _LOGGER.info(
                        "EMS Boiler Controller: 5-minute solar deficit detected (Avg Load: %.0f W, Avg PV: %.0f W). Activating solar deficit cutoff.",
                        self._avg_load,
                        self._avg_pv
                    )
                    self._solar_deficit_cutoff = True
                    # Принудительно обновляем физическое состояние
                    await self._async_apply_current_dp_plan()
        else:
            # Если ТЭН выключен, сбрасываем отсечку только когда избыток солнца превышает 2500 Вт
            # (это гарантирует, что ТЭН мощностью 2.5 кВт будет полностью питаться от солнца без АКБ)
            if self._avg_pv - self._avg_load >= 2500.0:
                if self._solar_deficit_cutoff:
                    _LOGGER.info(
                        "EMS Boiler Controller: Solar excess recovered (Avg PV: %.0f W, Avg Load: %.0f W). Deactivating solar deficit cutoff.",
                        self._avg_pv,
                        self._avg_load
                    )
                    self._solar_deficit_cutoff = False
                    # Принудительно возобновляем план
                    await self._async_apply_current_dp_plan()

    async def async_reset_calibration(self, reset_type: str = "all") -> None:
        """Abort any active calibration task, turn off all equipment unconditionally, and reset coefficients."""
        old_task = self._calibration_task
        self._calibration_task = None
        if old_task and not old_task.done():
            _LOGGER.info("EMS Reset Calibration: canceling active calibration background task.")
            old_task.cancel()
            try:
                await asyncio.wait_for(asyncio.gather(old_task, return_exceptions=True), timeout=3.0)
            except asyncio.TimeoutError:
                _LOGGER.warning("EMS Reset Calibration: timeout waiting for calibration task cancellation")
            except Exception as err:
                _LOGGER.warning("EMS Reset Calibration: error waiting for calibration task cancellation: %s", err)

        if self.calibration_sensor:
            async with self._actuation_lock:
                phase = self.calibration_sensor.native_value
                if phase and phase != "idle":
                    _LOGGER.info("EMS Reset Calibration: aborting active phase '%s'.", phase)
                    try:
                        await self._actuate_heating_unlocked(phase, turn_on=False)
                    except Exception as ex:
                        _LOGGER.error("EMS Reset Calibration: failed to turn off heating: %s", ex)

                # Unconditional safety shutdowns for ТЭН, pump and gas boiler climate (isolated per actuator)
                _LOGGER.info("EMS Reset Calibration: executing safety shutdowns of heaters and pump.")
                if self.elec_heater:
                    try:
                        await self.hass.services.async_call(
                            SWITCH_DOMAIN,
                            SERVICE_TURN_OFF,
                            {ATTR_ENTITY_ID: self.elec_heater}
                        )
                    except Exception as ex:
                        _LOGGER.error("EMS Reset Calibration: failed to turn off electric heater: %s", ex)
                    finally:
                        self._turned_on_by_ems[self.elec_heater] = False
                if self.pump:
                    try:
                        await self.hass.services.async_call(
                            SWITCH_DOMAIN,
                            SERVICE_TURN_OFF,
                            {ATTR_ENTITY_ID: self.pump}
                        )
                    except Exception as ex:
                        _LOGGER.error("EMS Reset Calibration: failed to turn off pump: %s", ex)
                    finally:
                        self._turned_on_by_ems[self.pump] = False
                if self.gas_climate:
                    try:
                        await self.hass.services.async_call(
                            CLIMATE_DOMAIN,
                            "set_hvac_mode",
                            {ATTR_ENTITY_ID: self.gas_climate, "hvac_mode": "off"}
                        )
                    except Exception as ex:
                        _LOGGER.error("EMS Reset Calibration: failed to turn off gas climate: %s", ex)
                    finally:
                        self._turned_on_by_ems[self.gas_climate] = False

            await self.calibration_sensor.async_reset_calibration(reset_type)

