# Technical Specification (ТЗ): Energy Management System (EMS) Integration for Home Assistant

This specification describes the first stage of creating a new Energy Management System (EMS) integration for Home Assistant.

## 1. Domain and Identification
- **Domain Name**: `ems`
- **Integration Name**: `Energy Management System (EMS)`

## 2. Configuration Flow and Options Flow Requirements
To ensure flexibility and modular configuration, the integration must implement:
1. **Config Flow**:
   - Initial entry setup where the user defines the name of the integration instance (default: "Energy Management System").
   - Triggers the creation of the integration entry.
2. **Options Flow**:
   - Offers a settings menu to easily navigate between different configuration categories.
   - The categories are:
     1. **Basic settings** (Основные настройки):
        - **Total load consumption** (Общее потребление нагрузки): cumulative energy sensor (domain: sensor) [Required]
        - **Current house consumption** (Текущее потребление дома): power sensor (domain: sensor) [Optional]
        - **Inverter Modes List** (Список режимов инвертора): dropdown select helper (domain: select, input_select) [Optional]
        - **Number of history days for averaging** (Количество дней истории для усреднения): positive integer (range: 1 - 365, default: 14) [Required]
        - **Fallback consumption per hour** (Фолбэк потребления в час): decimal value in kWh (range: 0.0 - 100.0, default: 0.5) [Required]
        - **Enable debug logging** (Включить отладочное логирование): boolean flag (default: False) [Required]
     2. **PV Forecast** (Прогноз СЭС / Настройки генерации и прогнозов СЭС):
        - **Current PV generation** (Текущая генерация СЭС): power sensor (domain: sensor) [Optional]
        - **PV generation today** (Генерация СЭС за сегодня): energy sensor (domain: sensor) [Optional]
        - **PV Forecast today** (Прогноз СЭС на сегодня): solar forecast sensor (domain: sensor) [Required]
        - **PV Forecast tomorrow** (Прогноз СЭС на завтра): solar forecast sensor (domain: sensor) [Required]
     3. **Financial** (Финансы):
        - **Price Buy sensor** (Сенсор цены покупки электричества): price sensor (domain: sensor) [Required]
        - **Price Sell Sensor** (Сенсор цены продажи электричества): price sensor (domain: sensor) [Required]
        - **System cost** (Стоимость системы): decimal numeric value (default: 0.0) [Required]
     4. **Battery optimization** (Оптимизация АКБ):
        - **Bat price** (Стоимость АКБ): decimal numeric value (default: 0.0) [Required]
        - **Bat cycles** (Количество циклов АКБ): integer numeric value (default: 6000) [Required]
        - **Bat capacity (entity)** (Сенсор емкости АКБ): energy capacity sensor (domain: sensor) [Required]
        - **Bat max charge power** (Максимальная мощность заряда АКБ): decimal numeric value (default: 3000.0) [Required]
        - **Bat max discharge power** (Максимальная мощность разряда АКБ): decimal numeric value (default: 3000.0) [Required]
        - **Max daily battery discharge** (Лимит суточной продажи из АКБ в сеть): decimal numeric value (default: 0.0, 0 = no sale) [Required]
        - **Bat SOC (entity)** (Сенсор уровня заряда АКБ / SOC): state of charge percentage sensor (domain: sensor) [Required]
        - **Bat cur power (entity)** (Сенсор текущей мощности АКБ): power sensor (domain: sensor) [Optional]
        - **Bat voltage (entity)** (Сенсор напряжения АКБ): voltage sensor (domain: sensor) [Required]

Based on `bat_price`, `bat_cycles`, and `bat_capacity_entity`, the integration dynamically calculates battery degradation cost per kWh of energy throughput using the formula:
`degradation_cost = bat_price / (bat_cycles * bat_capacity)`. If capacity is reported in Wh, it is automatically converted to kWh. This calculated value is logged to `ems.log` and stored in `hass.data[DOMAIN]["bat_degradation_per_kwh"]`.

## 3. Localization
The system must support localization in English and Russian, defined in `strings.json` and translated under `translations/ru.json` and `translations/en.json`.

## 4. Basic Files Structure
- `custom_components/ems/manifest.json`: Integration metadata.
- `custom_components/ems/const.py`: Shared constants.
- `custom_components/ems/__init__.py`: Entry setup and unload logic.
- `custom_components/ems/config_flow.py`: Setup and Options flows with menu.
- `custom_components/ems/strings.json`: Translation strings for config/options flow.
- `custom_components/ems/utils.py`: Logging and other utility functions.
- `custom_components/ems/statistics.py`: DB statistics querying and calculations.
- `custom_components/ems/sensor.py`: Home Assistant sensor entities.

## 5. Deployment and Synchronization (Развертывание и Синхронизация)
To deploy the integration files to the Home Assistant server, the following rules must be followed:
1. **Target Path**: All files under `custom_components/ems/` must be synchronized to:
   `\\192.168.100.5\config\custom_components\ems`
2. **Bytecode Cache Reset**: After the files are successfully copied, the compiled bytecode directory `__pycache__` on the server must be deleted:
   `\\192.168.100.5\config\custom_components\ems\__pycache__`
   This is critical to prevent Home Assistant from executing outdated cached Python files.

## 6. Statistics Management (Работа со статистикой)
To analyze historical energy usage and compute average consumption profiles, the module `custom_components/ems/statistics.py` implements the following procedure:

### `async_get_average_hourly_consumption`
- **Purpose**: Computes average energy consumption in kWh grouped by weekday (0-6) and hour of the day (0-23) based on historical recorder data.
- **Parameters**:
  - `hass`: Home Assistant core instance.
  - `sensor_id` (str): Entity ID of the cumulative energy sensor (must support `sum` statistic).
  - `days` (int): Number of days back to retrieve statistics.
- **Implementation details**:
  - Validates that the `recorder` component is loaded.
  - Fetches hourly cumulative statistics using `statistics_during_period` with statistics type `{"sum"}`.
  - Runs database fetching and mathematical calculations (`_calculate_hourly_averages`) inside the executor thread pool (`hass.async_add_executor_job`) to prevent blocking the Event Loop.
  - Ignores negative consumption deltas (resets/rollbacks) to ensure profile integrity.
  - Returns a dictionary format: `{ weekday (0-6): { hour (0-23): average_kwh } }` or `None` if data is unavailable.

## 7. Sensor Management (Управление сенсорами)
To track and report load energy consumption dynamically, the integration provides the `load_consumption` sensor platform (`custom_components/ems/sensor.py`).

### `EmsLoadConsumptionSensor`
- **Entity ID**: `sensor.load_consumption`
- **State**: Total energy consumption tracked for the current calendar day (sum of hourly consumption).
- **Unit of Measurement**: `kWh`
- **Device Class**: `energy`
- **State Class**: `total_increasing`
- **Attributes**:
  - `today`: An array of 24 decimal values representing actual hourly consumption for the current day.
  - `average_today`: An array of 24 decimal values representing average hourly consumption for the current day of the week, calculated from historical statistics.
  - `average_monday` to `average_sunday`: Arrays of 24 decimal values representing average hourly consumption for each day of the week, calculated from historical statistics.
  - `last_total_value`: The last recorded raw cumulative value of the target sensor.
  - `last_hour`: The last hour slot updated.
  - `last_day`: The last calendar day processed (for midnight transitions).
- **Device Registry Integration**:
  - Registers a Device in Home Assistant Device Registry using `DeviceInfo`.
  - **Identifiers**: `{(DOMAIN, entry_id)}`
  - **Name**: Dynamically set to the title of the config entry (default: `"Energy Management"`).
  - **Manufacturer**: `"Energy Trader System"`
  - **Model**: `"EMS Controller"`
  - **Software Version**: `VERSION` (`0.1.0`)
  - By registering a device, the Home Assistant UI groups all integration entities under a single device card in the "Devices" (Устройства) tab, and changes the setup button label from "Add Hub" (Добавить хаб) to "Add Device" (Добавить устройство).
- **Persistence & Restoration**:
  - Implements `RestoreSensor` to reload its state and attributes upon Home Assistant restarts.
  - On restart, the sensor uses `async_get_last_state()` to restore the hourly values of `today`, `last_total_value`, `last_hour`, and `last_day`.
  - Jumps in consumption are prevented by ensuring that the initial sensor reading after startup sets the baseline tracker without recording delta spikes.
- **Hourly and Midnight Routines**:
  - Checks if the day of the month has changed relative to `last_day` to reset `today` to 24 zeros.
  - Periodically queries the database averages once a day at midnight.

### `EmsPvToBatteryTodaySensor` & `EmsBatteryToGridTodaySensor`
- **Entity IDs**:
  - `sensor.ems_pv_to_battery_today` (Заряд АКБ от солнечных панелей за день)
  - `sensor.ems_battery_to_grid_today` (Продажа из АКБ в сеть за день)
- **Unit of Measurement**: `kWh`
- **Device Class**: `energy`
- **State Class**: `total_increasing`
- **Purpose**: Real-time integration and physical tracking of specific energy flows between solar DC bus, battery, house load, and grid export.
- **Attributes**:
  - `history_7_days`: Array of completed daily totals for the last 7 calendar days: `[{"date": "YYYY-MM-DD", "kwh": float}, ...]`.
  - `total_7_days_kwh`: Cumulative energy over the last 7 days.
  - `average_daily_kwh`: Rolling 7-day daily average in kWh.
  - `current_power_w`: Current instantaneous power flow in Watts.
- **Persistence & Midnight Routine**:
  - Implements `RestoreSensor` to preserve accumulated day energy and 7-day history across Home Assistant restarts.
  - Automatically archives completed daily total to `history_7_days` and resets today's accumulator at 00:00:00 midnight.

### EmsConversionLossesTodaySensor (`sensor.ems_conversion_losses_today`)

- Conversion base is now `cycle_base_kwh = max(0.5, charge_today, discharge_today)` instead of `throughput * 0.5`; this removes the previous 2× skew observed during morning/charge and discharge hours.
- `partial_cycle` flag is set when `charge_today < 1.0 or discharge_today < 1.0`. In an incomplete cycle `round_trip_efficiency_pct` falls back to the weekly value.
- Attributes: `partial_cycle`, `daily_loss_estimate_pct`, `raw_battery_losses_today_kwh`, `stored_delta_valid`, `awaiting_counter_reset`.
- Per-sensor baselines are kept independently to protect against stale inverter daily counters in the `00:00..00:15` window; a baseline resets when `val <= 0.5` or `val < baseline * 0.5`.
- Any valid `midnight_soc` within `[0, 100]` for the current date is restored (the former `< 90.0` threshold has been removed).
- `_get_float` rejects `NaN`/`Inf`; when capacity or SoC is invalid no fictitious `raw_bat_loss` is computed.

### EmsRoundTripEfficiencySensor (`sensor.ems_battery_round_trip_efficiency`)

- New attributes: `source` (`weekly_fallback` / `daily_cycle`), `measurement_boundary` (`ac_to_ac_modeled`), `partial_cycle`, `daily_loss_estimate_pct`, `battery_losses_pct`, `inverter_ac_losses_pct`, `charge_today_kwh`, `discharge_today_kwh`, `awaiting_counter_reset`.

### EmsWeeklyLossRateSensor (`sensor.ems_battery_weekly_loss_rate`)

- Storage upgraded to `schema_version: 2` with `measurement_boundary: ac_to_ac_modeled`; stores `charge_kwh`, `discharge_kwh`, signed `raw_battery_losses_kwh` and `inverter_losses_kwh` (v1 remains readable).
- Signed 7-day aggregation: the floor `max(v2_throughput * 0.025, v2_raw_bat)` is applied once to the aggregated sum, eliminating Jensen's bias.
- Outlier days are excluded entirely from both numerator and denominator when `abs(raw_bat) > max(3.0, 0.25 * day_base)` or `eff_day_loss_pct > 25.0` (for v1 entries: `loss_pct` and `losses/inp`); a warning is logged once per date.
- `record_day()` is idempotent per date; `async_added_to_hass` is wrapped in `try/except`, deduplicates by date, sorts entries and keeps only `[-7:]`.
- `_safe_weekly_rte()` protects DP/Scheduler consumers from `bool`, `NaN`/`Inf` and non-numeric values and clamps RTE to `[0.50, 0.99]`.

## 8. Logging Utility (Утилита логирования)
To provide user-controlled debugging info, the integration implements a conditional logger in `custom_components/ems/utils.py`.

### `ems_log`
- **Purpose**: Wraps the standard Python logger to filter out `DEBUG` messages unless the `debug` flag is enabled in the integration settings.
- **Parameters**:
  - `hass`: Home Assistant core instance (used to check the cached debug flag).
  - `logger`: The target module's `logging.Logger` instance.
  - `level`: Log level (e.g., `logging.DEBUG`, `logging.INFO`, `logging.WARNING`, `logging.ERROR`).
  - `message`: Log message string.
  - `*args`, `**kwargs`: Forwarded directly to the underlying logging methods (supporting `exc_info=True`, etc.).
- **Log File Location**:
  - Redirects logs to a separate file named `ems.log` located at the root of the Home Assistant config directory:
    `\\192.168.100.5\config\ems.log`
  - All logs from `custom_components.ems` are isolated and do not populate the root `home-assistant.log`.
  - Implements a 5 MB rollover file size with up to 5 history backup files (`ems.log.1` to `ems.log.5`).
- **Caching optimization**:
  - The debug setting is retrieved and cached in `hass.data[DOMAIN]["debug"]` during the integration startup (`async_setup_entry`).
  - Checking the flag is an $O(1)$ memory operation, avoiding DB/ConfigEntry scans.

## 9. PV Forecast Management (Управление прогнозами СЭС)
To estimate future solar energy generation, the integration defines two prediction entities in `custom_components/ems/sensor.py`:
- `sensor.pv_forecast_today`: Corrected PV generation forecast for today.
- `sensor.pv_forecast_tomorrow`: Baseline PV generation forecast for tomorrow.

Both sensors associate with the same `"Energy Management"` device and retrieve their forecasts from configured Solcast sensor inputs using a **two-layer model**.

### Layer 1: Probabilistic Baseline
For each period in the Solcast forecast (typically 30-minute intervals in `detailedForecast` attribute):
```text
baseline_kwh = (pv_estimate10 + confidence * (pv_estimate - pv_estimate10)) * duration_hours
```
- `pv_estimate` (P50 estimate in kW)
- `pv_estimate10` (P10 worst-case estimate in kW)
- `confidence` (per-period confidence score between 0.0 and 1.0 from `analysis.intervals[]`)
- `duration_hours` (calculated interval duration, e.g. 0.5 for half-hour periods)

The periods are grouped by local hour (using local time conversion) to create a 24-element array of hourly baseline energy values (in kWh).

### Layer 2: Intraday Reactive Correction
For today's sensor (`sensor.pv_forecast_today`), a dynamic corrective factor is calculated on each update and hour transition:
```text
factor_today = clamp(actual_today / baseline_for_elapsed_pv_on_hours, 0.3, 1.5)
```
- `actual_today` is the actual cumulative generation from the beginning of the day (read from `pv_generation_today` configuration input).
- `baseline_for_elapsed_pv_on_hours` is the sum of baseline forecasts for elapsed hours (hour `0` up to `current_hour - 1`). If this denominator is 0.0, the factor defaults to `1.0`.
- The factor is clamped between `0.3` and `1.5`.

The factor is applied to correct the forecast for the **remaining hours of the day** (`hour >= current_hour`):
```text
corrected_forecast[hour] = baseline[hour] * factor_today
```
Elapsed hours retain their uncorrected baseline values. Tomorrow's forecast sensor does not apply the Layer 2 factor.

### Attributes
- `hourly_forecast`: List of 24 corrected values (in kWh) for the day.
- `baseline`: List of 24 baseline values (before Layer 2 correction) for the day.
- `factor_today` (only today's sensor): Current corrective factor value.
