# Configuration Reference


This section provides detailed documentation for all configuration parameters in the Underfloor Heating Controller. Each parameter directly affects how the heating system operates.

### Timing Parameters

Timing parameters control the scheduling, valve operation, and observation windows used by the controller. All values are in seconds unless otherwise noted.

#### observation_period

**Default:** 7200 seconds (2 hours)
**Range:** 1800-14400 seconds (30 minutes to 4 hours)
**Config location:** Controller subentry → `data.timing.observation_period`

The observation period defines the time window used for quota-based valve scheduling. Each zone is allocated a "quota" of valve-on time based on its PID-calculated duty cycle, and this quota is distributed across the observation period.

Commands are re-sent at least once per period for external dead-man-switch compatibility.

**How it works:** Observation periods are aligned to midnight and use the exact configured duration. When an observation period ends, a new one begins and all zone quotas reset. The controller calculates how much time each zone's valve has been open during the current period (`used_duration`) and compares it to how much time it should be open (`requested_duration = duty_cycle% × observation_period`).

**Note:** When a period doesn't divide evenly into 24 hours, the last period of the day will be shorter (truncated at midnight). The next day starts fresh from midnight.

**Examples:**
- With a 2-hour (7200s) observation period and a zone duty cycle of 50%, the zone's valve should be open for 3600 seconds (1 hour) during that period.
- If a zone has been on for 2000 seconds already and needs 3600 total, it still has 1600 seconds of quota remaining and will be allowed to turn on again.

**Why it matters:** Shorter periods allow more responsive heating but may cause more valve cycling. Longer periods reduce valve wear but make the system less responsive to temperature changes.

#### min_run_time

**Default:** 540 seconds (9 minutes)
**Range:** 60-1800 seconds (1 to 30 minutes)
**Config location:** Controller subentry → `data.timing.min_run_time`

The minimum meaningful duration for a valve state change. This parameter serves two purposes:

1. **Prevents short valve runs:** Before turning ON a valve, the controller checks if the zone's remaining quota is at least `min_run_time`. If not, the valve stays off rather than doing a brief run.

2. **Prevents end-of-period cycling:** When the time remaining in the observation period is less than `min_run_time`, valve positions are frozen. This prevents unnecessary cycling at period boundaries (e.g., turning off a valve only to turn it back on when the new period starts moments later).

**How it works:** The controller applies two checks using this parameter:
- Before turning ON: `remaining_quota >= min_run_time`
- Before any change: `time_remaining_in_period >= min_run_time`

If either check fails, the valve maintains its current state.

**Examples:**
- Zone has used 6700s of a 7200s quota (500s remaining). With `min_run_time=540s`, the valve won't turn on because 500 < 540.
- Zone has used 0s of a 3600s quota (3600s remaining). With `min_run_time=540s`, the valve can turn on because 3600 > 540.
- 5 minutes remain in the observation period and a zone's quota is met. With `min_run_time=540s` (9 min), the valve stays in its current state rather than turning off, since the new period would likely turn it back on anyway.

**Why it matters:** Too low causes valve wear from frequent switching. Too high prevents zones from using their full quota in small increments and extends the freeze period at observation boundaries.

#### valve_open_time

**Default:** 210 seconds (3.5 minutes)
**Range:** 60-600 seconds (1 to 10 minutes)
**Config location:** Controller subentry → `data.timing.valve_open_time`

The time for a thermal wax actuator to fully open when powered. The 3.5-minute default matches typical actuator travel times (e.g. Danfoss TWA specifies ~3 min spindle travel).

**How it works:** The controller estimates the physical valve position by walking through historical state changes over a window of `valve_open_time + valve_close_time` seconds. During ON segments, the estimated position ramps up at a rate of `duration / valve_open_time`. When the estimated position reaches ≥ 0.85, the valve is considered fully open and can contribute to the heat request. This prevents firing the boiler before water can flow through the zone.

**Examples:**
- Valve turned on 4 minutes ago. With `valve_open_time=210s`, the estimated position is `min(1.0, 240/210) = 1.0` (fully open). The zone requests heat.
- Valve just turned on 30 seconds ago. With `valve_open_time=210s`, the estimated position is `30/210 ≈ 0.14`, which is < 0.85. The zone doesn't request heat yet.

**Why it matters:** Too short risks firing the boiler before valves are open, wasting energy. Too long delays heat delivery and reduces comfort.

#### valve_close_time

**Default:** 210 seconds (3.5 minutes)
**Range:** 60-600 seconds (1 to 10 minutes)
**Config location:** Controller subentry → `data.timing.valve_close_time`

The time for a thermal wax actuator to fully close when unpowered. Closing is passive (wax cooling + spring return), so it may differ from the opening time.

**How it works:** During OFF segments, the estimated position ramps down at a rate of `duration / valve_close_time`. This models the physical reality that a valve doesn't close instantly when power is removed.

**Examples:**
- Valve was fully open and turned off 105 seconds ago. With `valve_close_time=210s`, the estimated position is `1.0 - 105/210 = 0.5` (half closed).
- With asymmetric times (`valve_open_time=210s`, `valve_close_time=420s`), the valve opens in 3.5 minutes but takes 7 minutes to fully close.

**Why it matters:** Actuators often have asymmetric open/close times. Modelling the close time separately provides a more accurate representation of the actual valve position, improving flow detection accuracy.

#### closing_warning_duration

**Default:** 240 seconds (4 minutes)
**Range:** 60-600 seconds (1 to 10 minutes)
**Config location:** Controller subentry → `data.timing.closing_warning_duration`

The minimum quota remaining before a zone stops requesting heat from the boiler, even if the valve is still open.

**How it works:** When a zone has less than `closing_warning_duration` seconds of quota remaining, it stops contributing to the heat request signal. This gives the boiler advance notice that the zone is about to close, preventing short heating cycles.

**Examples:**
- Zone has 1000s quota, used 800s, leaving 200s remaining. With `closing_warning_duration=240s`, the zone stops requesting heat because 200 < 240, even though the valve stays open.
- Zone has 3600s quota, used 3000s, leaving 600s remaining. With `closing_warning_duration=240s`, the zone continues requesting heat because 600 > 240.

**Why it matters:** Prevents the boiler from firing up shortly before a valve closes, which wastes energy and causes inefficient cycling.

#### window_block_time

**Default:** 600 seconds (10 minutes)
**Range:** 0-3600 seconds (0 to 60 minutes)
**Config location:** Controller subentry → `data.timing.window_block_time`

The time period after a window closes during which PID control remains paused to allow room temperature to stabilize.

**How it works:** The controller checks if any window sensor was open within the last `window_block_time` seconds. If so, PID controller updates are paused but the valve maintains its last calculated duty cycle. This allows the room temperature to stabilize naturally after a window opening without the PID controller reacting to temporary temperature fluctuations. Once `window_block_time` seconds have passed since all windows were last open, PID control resumes.

**Examples:**
- Window opens at 14:00 and closes at 14:05 (5 minutes open). With `window_block_time=600s`, PID is paused from 14:00 until 14:15 (10 minutes after the window closed). At 14:15, PID control resumes.
- Window is currently open → PID remains paused, valve maintains last duty cycle.
- Window closed 15 minutes ago → PID control is active, valve follows quota-based scheduling.

**Why it matters:** For underfloor heating systems, pausing PID control rather than closing valves is more effective. The high thermal mass means temperature changes slowly, so letting the system stabilize naturally produces better control than immediate reactions. Setting to 0 disables window blocking entirely.

#### controller_loop_interval

**Default:** 60 seconds
**Range:** 10-300 seconds
**Config location:** Controller subentry → `data.timing.controller_loop_interval`

The interval at which the coordinator runs the control loop, updating PID controllers and making valve decisions.

**How it works:** Every `controller_loop_interval` seconds, the coordinator:
1. Updates each zone's PID controller with the latest temperature
2. Queries historical state from the recorder
3. Evaluates zone decisions
4. Aggregates heat request
5. Updates all entities

**Examples:**
- With `controller_loop_interval=60s`, the PID controller receives updates every minute, and `dt=60` in the PID calculations.
- With `controller_loop_interval=30s`, updates happen twice as often with `dt=30`.

**Why it matters:** Shorter intervals provide more responsive control but increase database load from recorder queries. Longer intervals reduce load but make the system less responsive. 60 seconds is a good balance for residential heating.

#### flush_duration

**Default:** 480 seconds (8 minutes)
**Range:** 0-1800 seconds (0 to 30 minutes)
**Config location:** Controller subentry → `data.timing.flush_duration`

The duration to continue flush circuit operation after DHW heating ends.

**How it works:** When DHW heating completes (DHW sensor transitions from ON to OFF) and `flush_enabled` is on, flush circuits continue operating for `flush_duration` seconds to capture residual heat from the DHW tank and pipes. Set to 0 to disable post-DHW flushing (flush circuits will only operate while DHW is actively heating).

**Examples:**
- With `flush_duration=480s` (8 minutes): After DHW heating stops, flush circuits remain active for 8 more minutes to capture residual heat.
- With `flush_duration=0s`: Flush circuits only operate while DHW is actively heating, stopping immediately when DHW completes.

**Why it matters:** DHW tanks and pipes retain heat after the heating cycle completes. This residual heat would otherwise be wasted. By continuing flush circuit operation for a period after DHW ends, you can capture this latent heat and distribute it to flush-type zones (typically bathrooms), improving energy efficiency.

---

### PID Parameters

PID parameters control the temperature regulation algorithm for each zone. These are configured per-zone and affect how aggressively the system responds to temperature errors.

#### kp (Proportional Gain)

**Default:** 50.0
**Range:** Any positive float (typically 1.0-200.0)
**Config location:** Zone subentry → `data.pid.kp`

The proportional gain determines the immediate response to temperature error. Higher values create stronger responses to temperature deviations.

**How it works:** The proportional term is calculated as `proportional = kp × error`, where `error = setpoint - current_temperature`. If the room is 2°C below setpoint and `kp=50`, then `proportional = 50 × 2 = 100%` duty cycle (clamped to 100%).

**Examples:**
- Room at 20°C, setpoint 21°C, `kp=50`: `proportional = 50 × 1 = 50%` duty cycle.
- Room at 19°C, setpoint 21°C, `kp=50`: `proportional = 50 × 2 = 100%` duty cycle.
- Room at 20.5°C, setpoint 21°C, `kp=50`: `proportional = 50 × 0.5 = 25%` duty cycle.
- Same conditions with `kp=100`: `proportional = 100 × 0.5 = 50%` duty cycle (more aggressive).

**Why it matters:** Too low results in slow temperature recovery. Too high causes oscillation around the setpoint. For hydronic heating with slow thermal response, 50.0 is a good starting point.

#### ki (Integral Gain)

**Default:** 0.001
**Range:** Any positive float (typically 0.0001-0.01)
**Config location:** Zone subentry → `data.pid.ki`

The integral gain determines how past temperature errors accumulate to eliminate steady-state error. The integral term grows over time when temperature remains below setpoint.

**How it works:** The integral accumulates as `integral += ki × error × dt` (in % units). With `ki=0.001`, `error=1°C`, and `dt=60s`, the integral increases by `0.001 × 1 × 60 = 0.06%` per control cycle. Over time, this adds up to eliminate persistent errors.

**Examples:**
- Room stuck at 20.5°C, setpoint 21°C (error = 0.5°C), `ki=0.001`, `dt=60s`:
  - After 1 minute: `integral += 0.001 × 0.5 × 60 = 0.03%`
  - After 10 minutes: `integral ≈ 0.3%` (accumulated)
  - After 1 hour: `integral ≈ 1.8%` (accumulated)
- With higher `ki=0.01`, the same scenario accumulates 10× faster, reaching 18% after 1 hour.

**Why it matters:** The integral term ensures the room eventually reaches the exact setpoint even if the proportional term alone isn't enough. Too low and the room never quite reaches setpoint. Too high causes overshoot and oscillation. The default `0.001` provides gentle long-term correction.

**Special note:** The integral is stored in percentage units (not raw error-seconds), so changing `ki` doesn't immediately affect the accumulated contribution—only future accumulation rates change.

---

### Temperature Smoothing

#### temp_ema_time_constant (EMA Filter Time Constant)

**Default:** 600 seconds (10 minutes)
**Range:** 0-1800 seconds (0 to 30 minutes)
**Config location:** Zone subentry → `data.temp_ema_time_constant`

The time constant for the Exponential Moving Average (EMA) filter applied to temperature sensor readings. This low-pass filter smooths out sensor noise and rapid fluctuations before the temperature is used in PID calculations and displayed in the climate entity.

**How it works:** The EMA filter applies the formula: `filtered = α × raw + (1 - α) × previous_filtered`, where the smoothing factor `α = dt / (τ + dt)`. Here, `τ` is the time constant and `dt` is the time since the last reading (typically 60 seconds). Higher time constants result in more smoothing (slower response to changes), while lower values allow faster response but less noise filtering.

**Examples:**
- With `temp_ema_time_constant=600s` (10 minutes) and `dt=60s`:
  - `α = 60 / (600 + 60) = 0.091`
  - Each new reading contributes about 9% to the filtered value
  - A sudden 1°C sensor spike would only raise the filtered temperature by ~0.09°C
- With `temp_ema_time_constant=0s`: No filtering applied, raw sensor values are used directly
- With `temp_ema_time_constant=300s` (5 minutes):
  - `α = 60 / (300 + 60) = 0.167`
  - Faster response, less smoothing than the default

**Restart behavior:** The filtered temperature value is persisted across Home Assistant restarts. On startup, the EMA continues from its previous value, ensuring smooth operation without step changes or re-initialization artifacts.

**Why it matters:** Temperature sensors (especially wireless ones like Zigbee) can produce noisy readings due to irregular reporting intervals, quantization steps, and occasional erroneous readings. Without filtering, this noise propagates to the PID controller, causing unnecessary valve cycling and wear. A 600s time constant introduces lag equal to just 0.5–1.7% of the UFH process time constant (10–30 hours), well within the recommended <10% guideline — negligible control impact with meaningful noise reduction.

**Tip:** Start with the default 600s (10 minutes). If the system feels sluggish, reduce to 300s. If you see excessive valve cycling, increase to 900s or higher.

---

### PID Parameters (continued)

#### kd (Derivative Gain)

**Default:** 0.0
**Range:** Any positive float (typically 0.0-10.0)
**Config location:** Zone subentry → `data.pid.kd`

The derivative gain responds to the rate of change of the measured temperature, providing damping against oscillations.

**How it works:** The derivative term is calculated as `derivative = -kd × (current - last_current) / dt`. If temperature is changing rapidly, the derivative term adjusts the output to slow the approach to setpoint.

**Examples:**
- Temperature rose from 20.0°C to 20.5°C in 60 seconds, `kd=10`:
  - `derivative = -10 × (20.5 - 20.0) / 60 = -0.083%` (negative because temperature is rising)
- Temperature fell from 20.5°C to 19.0°C in 60 seconds, `kd=10`:
  - `derivative = -10 × (19.0 - 20.5) / 60 = 0.25%` (positive because temperature is falling)

**Why it matters:** Derivative control can reduce overshoot and oscillation in fast-responding systems. However, for slow hydronic systems with time constants of 10–30 hours, derivative action amplifies sensor noise without meaningful predictive benefit. Kd=0 is standard practice for HVAC systems.

#### integral_min

**Default:** 0.0
**Range:** Any float (typically -100.0 to 0.0)
**Config location:** Zone subentry → `data.pid.integral_min`

The minimum allowed value for the integral term in percentage units. This prevents integral windup in the negative direction.

**How it works:** After each PID update, the integral is clamped: `integral = max(integral_min, min(integral_max, integral))`. Since heating systems can only add heat (not cool), negative integral values are typically not useful.

**Examples:**
- Room at 22°C, setpoint 21°C (error = -1°C). With `integral_min=0.0`, the integral cannot go below 0%, preventing negative accumulation.
- With `integral_min=-50.0`, the integral could accumulate to -50% before clamping, allowing future overcooling to be "remembered."

**Why it matters:** For heating-only systems, `integral_min=0.0` is correct since we can't cool the room. For systems with both heating and cooling, you might use negative values.

#### integral_max

**Default:** 100.0
**Range:** Any positive float (typically 50.0-200.0)
**Config location:** Zone subentry → `data.pid.integral_max`

The maximum allowed value for the integral term in percentage units. This prevents integral windup when heating is blocked or ineffective.

**How it works:** The integral is clamped to this maximum, preventing unbounded accumulation when the room can't reach setpoint (e.g., when it's very cold outside or heating capacity is insufficient).

**Examples:**
- Room stuck at 20.9°C, setpoint 21°C. Integral keeps accumulating but never exceeds `integral_max=100%`.
- When the room finally warms up, the integral doesn't cause massive overshoot because it was limited to 100%.

**Why it matters:** Prevents "integral windup" where prolonged errors cause the integral term to grow excessively, leading to overshoot when conditions change. 100% is a safe limit for most systems.

---

### Setpoint Parameters

Setpoint parameters define the allowed temperature range and precision for each zone's target temperature.

#### setpoint_min

**Default:** 16.0°C
**Range:** 5.0-30.0°C
**Config location:** Zone subentry → `data.setpoint.min`

The minimum allowed setpoint temperature for the zone climate entity.

**How it works:** Users cannot set the target temperature below this value in the Home Assistant UI. The controller also clamps any setpoint changes to this minimum.

**Examples:**
- With `setpoint_min=16.0`, the climate entity's temperature slider starts at 16°C.
- User tries to set 14°C via an automation → controller clamps to 16°C.

**Why it matters:** Prevents accidentally setting temperatures too low, which could risk pipe freezing or excessive energy waste when recovering.

#### setpoint_max

**Default:** 28.0°C
**Range:** 5.0-35.0°C
**Config location:** Zone subentry → `data.setpoint.max`

The maximum allowed setpoint temperature for the zone climate entity.

**How it works:** Users cannot set the target temperature above this value. The controller clamps any setpoint changes to this maximum.

**Examples:**
- With `setpoint_max=28.0`, the climate entity's temperature slider ends at 28°C.
- User tries to set 30°C via an automation → controller clamps to 28°C.

**Why it matters:** Prevents overheating rooms and excessive energy use. Also protects against misconfiguration or automation errors.

#### setpoint_step

**Default:** 0.5°C
**Range:** 0.1-1.0°C (from UI constraints)
**Config location:** Zone subentry → `data.setpoint.step`

The increment size for setpoint adjustments in the Home Assistant UI.

**How it works:** Defines the granularity of the temperature slider and up/down buttons in the climate entity UI.

**Examples:**
- With `step=0.5`, the slider allows 16.0°C, 16.5°C, 17.0°C, etc.
- With `step=0.1`, the slider allows finer control: 16.0°C, 16.1°C, 16.2°C, etc.

**Why it matters:** Finer steps (0.1°C) allow more precise control but may be unnecessarily granular for slow-responding hydronic systems. 0.5°C is a practical compromise.

#### setpoint_default

**Default:** 21.0°C
**Range:** 5.0-35.0°C
**Config location:** Zone subentry → `data.setpoint.default`

The initial target temperature when the zone is first created or reset.

**How it works:** This is the setpoint value used when the climate entity is first set up. It should fall between `setpoint_min` and `setpoint_max`.

**Examples:**
- New zone created with `setpoint_default=21.0` → climate entity starts at 21°C.
- Zone typically uses preset modes → `setpoint_default` is only used until first preset is selected.

**Why it matters:** Sets a sensible starting point for new zones. Usually matches the "home" or "comfort" preset temperature.

---

### Preset Temperatures

Preset temperatures provide quick access to common temperature settings. Users can switch between presets in the climate entity UI instead of manually adjusting the setpoint.

#### home

**Default:** 21.0°C
**Config location:** Zone subentry → `data.presets.home`

Standard comfort temperature when occupants are home and active.

**Example:** User arrives home, switches climate entity to "Home" preset → setpoint changes to 21°C.

#### away

**Default:** 16.0°C
**Config location:** Zone subentry → `data.presets.away`

Energy-saving temperature when the home is unoccupied for extended periods (vacation, work trips).

**Example:** User leaves for a week, switches to "Away" preset → setpoint drops to 16°C, saving energy while preventing pipe freezing.

#### eco

**Default:** 19.0°C
**Config location:** Zone subentry → `data.presets.eco`

Moderate energy-saving temperature for daily use when comfort can be slightly reduced.

**Example:** Overnight or during the workday, switch to "Eco" preset → setpoint at 19°C reduces energy use while maintaining basic comfort.

#### comfort

**Default:** 22.0°C
**Config location:** Zone subentry → `data.presets.comfort`

Higher comfort temperature for maximum coziness.

**Example:** Cold winter evening, switch to "Comfort" preset → setpoint increases to 22°C for extra warmth.

#### boost

**Default:** 25.0°C
**Config location:** Zone subentry → `data.presets.boost`

Maximum temperature for rapid heating or special situations.

**Example:** Bathroom zone needs extra warmth, switch to "Boost" preset → setpoint jumps to 25°C for quick warmth, then returns to normal.

**Note:** All presets are optional. If not configured during zone setup, preset support is disabled and users control temperature via the setpoint slider only.

---

### Controller-Level Configuration

These parameters are configured once for the entire controller during initial setup.

#### pump_request_entity

**Type:** Switch entity
**Required:** No
**Config location:** ConfigEntry → `data.pump_request_entity`

A switch entity that controls an independent circulation pump. When any zone has confirmed water flow, this switch is turned on. When no zones are flowing, it's turned off.

**How it works:** The controller sets this switch based on zone flow state (`valve_position ≥ 0.85`). On combi boilers the pump is integral to the boiler and stops when the heat request drops — residual heat sits in pipes/screed without being distributed. An independent pump relay keeps water circulating through open valves even when the boiler isn't firing, distributing residual heat through the floor.

**Safety lockout:** Heat request requires pump request. The boiler cannot fire (`heat_request=True`) unless the pump is running (`pump_request=True`). The reverse is normal — `pump_request=True` with `heat_request=False` distributes residual heat.

**Example:** `switch.ufh_circulation_pump` → When any zone valve is fully open, this switch turns on the circulation pump. The pump continues running after the boiler stops firing, distributing residual heat through the screed.

**Why it matters:** Enables residual heat distribution on systems where the boiler pump stops with the heat request. If not configured, the controller manages valves and heat request only.

#### heat_request_entity

**Type:** Switch entity
**Required:** No
**Config location:** ConfigEntry → `data.heat_request_entity`

A switch entity that signals the boiler to provide heat. When zones request heat, this switch is turned on. When no zones need heat, it's turned off.

**How it works:** The controller aggregates heat requests from all zones and sets this switch accordingly. Typically connected to a relay or smart switch controlling the boiler's heat request input.

**Example:** `switch.boiler_heat_request` → When any zone valve is fully open and requesting heat, this switch turns on, telling the boiler to fire.

**Why it matters:** Allows the controller to manage boiler firing. If not configured, the boiler must remain in a mode where it's always ready to provide heat.

#### dhw_active_entity

**Type:** Binary sensor entity
**Required:** No
**Config location:** ConfigEntry → `data.dhw_active_entity`

A binary sensor indicating when the boiler is heating domestic hot water (DHW).

**How it works:** When this sensor is "on", DHW priority is activated. What that means depends on [dhw_priority](#dhw_priority); the default (`partial`) behaves as follows:

- **Regular circuits already ON**: Continue running (STAY_ON). This allows existing heating to continue circulating water through the floor, maintaining heat distribution even though no new heat is being added.
- **Regular circuits currently OFF**: Cannot turn ON (STAY_OFF). New heating cycles are blocked until DHW completes.
- **Flush circuits**: Can capture latent heat if flush mode is enabled and no regular circuits are currently running (valve ON).

**Example:** `binary_sensor.boiler_tapwater_active` → When DHW heating starts, this turns on. Regular zones that were already heating continue to circulate water, but zones that were off wait until DHW finishes.

**Why it matters:** Prevents new heating demands from competing with DHW heating, which typically has priority. Allowing existing valves to stay open enables continued water circulation through the thermal mass of the floor, providing some heat distribution even during DHW priority. Also enables flush circuits to capture waste heat.

#### dhw_priority

**Type:** Select (`parallel` / `partial` / `absolute`)
**Required:** No
**Default:** `partial`
**Config location:** ConfigEntry → `data.dhw_priority`

How the heating circuits behave while the heat source is charging domestic hot water. The naming follows established boiler control terminology (*Vorrangschaltung*), where the same three positions appear on Viessmann, Vaillant, Buderus and Weishaupt controls.

| Value | Behaviour while DHW is active |
|-------|-------------------------------|
| `parallel` | No restriction. Zone scheduling ignores DHW entirely. |
| `partial` | Circuits already open stay open; closed circuits cannot start. This is the historical behaviour and the default. |
| `absolute` | **All circuits are actively closed** for the duration of DHW plus [dhw_recovery_time](#dhw_recovery_time). |

**How it works:** `parallel` and `partial` never close a running circuit. `absolute` does: it overrides the already-on path, the end-of-period valve freeze, and applies to flush circuits as well as regular ones. It also suppresses both the boiler heat request and the pump request while in force, so an independent circulation pump stops immediately rather than pushing cylinder-temperature water through circuits that are still closing. It applies in `heat`, `flush` and `cycle` modes; the manual overrides `all_on`, `all_off` and `off` state explicit user intent and are left alone.

**Which one do I need?** Look at what your heat source does to the flow temperature when it charges the cylinder:

- If a **3-way diverter valve** hydraulically isolates the heating circuit during DHW, or a **mixing valve** on the manifold limits flow temperature independently, DHW water never reaches your floor. Use `parallel` or `partial`.
- If the boiler simply raises its flow setpoint for DHW — for example ~45 °C for heating and ~70 °C for the cylinder — and nothing isolates or mixes the manifold, then **any open zone valve puts cylinder-temperature water into your screed**. Use `absolute`.

**Example:** A boiler running 45 °C for underfloor heating and 70 °C for cylinder charging, with the underfloor manifold fed directly from the boiler flow. With `partial`, a zone that happens to be open when DHW starts keeps circulating 70 °C water through the floor. With `absolute`, that zone is commanded closed the moment DHW asserts.

**Why it matters:** Sustained over-temperature flow damages screed and floor coverings — wood and vinyl generally want a surface temperature at or below 27 °C — and thermal shock stresses the pipework. `absolute` is a safety setting, not a comfort preference.

**Requires a DHW sensor.** `absolute` cannot function without [dhw_active_entity](#dhw_active_entity) — the controller would never learn that a charge had started. The config flow rejects the combination rather than accepting a setting that silently does nothing.

**Behaviour when the DHW sensor drops out:** under `absolute`, a sensor that is missing, `unavailable` or `unknown` is treated as a **fault**, not as a state to be guessed. Absolute priority exists because you must be certain DHW is not charging before opening a circuit, and neither "assume off" nor "assume the last known value" provides that certainty.

The fault escalates in two stages, matching how zone failures already escalate:

| Stage | When | Effect |
|-------|------|--------|
| Block | First control cycle that cannot read the sensor | Circuits closed in `heat`, `flush` and `cycle`, both deadlines held, controller status `degraded` |
| Escalation | Fault sustained for 1 hour | Controller status `fail_safe`; valves closed in every mode except `off`, and in `heat` mode boiler summer mode set to `auto` |

The deadlines are held rather than advanced, because an unreadable sensor gives nothing to detect a DHW end from. When the sensor returns and DHW was last seen charging, the recovery hold-off is timed from the moment visibility was regained; if it was last seen off, no new hold-off starts.

**Detection is on the control cycle, not instantaneous.** A sensor going unavailable does not trigger an immediate re-evaluation, so the block engages on the next cycle — within `controller_loop_interval` (default 60 s). This is deliberate: it debounces brief dropouts, which would otherwise close and reopen every valve for a momentary reconnect.

**Nothing is commanded during startup.** While the controller is `initializing` — up to two minutes, until every configured entity has reported — no valve command is issued at all, including this block. The controller does not act on state it cannot yet track. A valve left open across a restart therefore stays as it is until initialization completes.

The `dhw_block` sensor's `dhw_sensor_available` attribute and the `status` sensor's `fail_safe_reason` attribute both show when this is happening.

**Residual risk:** while the sensor is unreadable, you have **no heating at all**. This is deliberate — the DHW hazard is chosen over the freeze hazard — but be aware that the `auto` summer mode at escalation does *not* soften it: the controller keeps every valve shut, so the boiler's own thermostats cannot deliver floor heat either. Watch `binary_sensor.{controller_id}_status`, which reports a problem from the first blocked cycle.

**A note on flapping sensors:** because the block latches immediately, a brief dropout (an MQTT reconnect, a gateway reboot) closes every valve and reopens them, bypassing `min_run_time`. This is partly self-limiting, since actuators need around `valve_close_time` to travel, so a short flap may not move the valve far.

`parallel` and `partial` keep the historical behaviour of treating an unreadable reading as off, where the cost is comfort rather than damage, and never raise this fault.

**Limitation to be aware of:** Thermal actuators typically need around 3.5 minutes to close (see [valve_close_time](#valve_close_time)). The controller commands closure the instant DHW asserts, but it cannot make the valve close faster than the hardware allows, so a brief exposure window is unavoidable. Where the boiler offers its own diverter valve or a mixing valve can be fitted, that hardware solution remains preferable to a software one.

#### dhw_recovery_time

**Type:** Integer (seconds)
**Default:** 300 (5 minutes)
**Config location:** Controller subentry → `data.timing.dhw_recovery_time`

How long circuits stay closed after DHW charging ends, under `absolute` priority only.

**How it works:** When the DHW sensor transitions from ON to OFF, the block is held for a further `dhw_recovery_time` seconds. The primary circuit still holds cylinder-temperature water at that moment, so reopening immediately would be nearly as damaging as opening during the charge itself. Set to 0 to release circuits as soon as DHW ends.

**Interaction with the flush feature:** The post-DHW [flush window](#flush_duration) is deferred rather than cancelled. With `dhw_recovery_time=300` and `flush_duration=480`, flush circuits are eligible from 5 minutes after DHW ends until 13 minutes after.

The window closes at a fixed time, so anything that delays its start eats into it rather than shifting it. If the DHW sensor drops out during the hold-off, the block persists until the sensor returns and only the remainder of the window is used — a 90-second dropout leaves 390 seconds of a configured 480. That is the safe direction, since the delay implies the primary was hotter for longer than expected.

**A caution on latent heat capture under `absolute`:** the recovery hold-off makes deferred harvesting *safer*, not provably *safe*. On a system with no mixing valve there is no guarantee the primary has actually cooled by the time the window opens — the timer is an estimate, not a measurement. Unless you have a supply temperature sensor confirming the primary has come down, consider leaving `flush_enabled` off on these systems. It defaults to off.

**Why it matters:** Without a hold-off, the controller would reopen circuits into a primary that is still at cylinder temperature, defeating the point of `absolute` priority.

#### summer_mode_entity

**Type:** Select entity
**Required:** No
**Config location:** ConfigEntry → `data.summer_mode_entity`

A select entity on the boiler to toggle between "summer" (heating circuit disabled, DHW only) and "winter" (heating circuit enabled) modes.

**How it works:** The controller automatically sets this to "winter" when heat is needed and "summer" when no heat is needed, saving energy by disabling the heating circuit when not in use.

**Example:** `select.boiler_summer_mode` → Set to "winter" when zones request heat, "summer" when idle.

**Why it matters:** Reduces standby energy consumption by disabling the heating circuit when not needed. Alternative to using `heat_request_entity`.

---

### Heat Accounting

Supply temperature monitoring enables normalized quota tracking, where zones consume their time budget based on actual supply conditions rather than just elapsed time.

#### supply_temp_entity

**Type:** Sensor entity
**Required:** No
**Config location:** ConfigEntry → `data.supply_temp_entity`

A temperature sensor measuring the supply water temperature at the heating manifold.

**How it works:** The controller uses this sensor to calculate a supply coefficient for each zone, which scales quota consumption. When supply temperature is below target, zones consume quota slower, allowing them to stay open longer to compensate for the reduced heating effectiveness.

**Example:** `sensor.manifold_supply_temperature`

#### supply_target_temp

**Type:** Number
**Default:** 40.0°C
**Range:** 20.0-60.0°C
**Config location:** ConfigEntry → `data.supply_target_temp`

The fallback supply target temperature, used when outdoor temperature sensor is unavailable or heating curve is invalid.

**How it works:** See [Heat Accounting](heat_accounting.md) for detailed documentation.

#### outdoor_temp_entity

**Type:** Sensor entity
**Required:** No
**Config location:** ConfigEntry → `data.outdoor_temp_entity`

An outdoor temperature sensor for heating curve calculation. When configured, enables dynamic supply target adjustment based on weather conditions.

**How it works:** The controller reads this sensor and uses the heating curve to calculate a dynamic supply target. When the sensor is unavailable, the system falls back to `supply_target_temp`.

**Example:** `sensor.outdoor_temperature`

#### outdoor_temp_warm

**Type:** Number
**Default:** 15.0°C
**Range:** -30.0 to 30.0°C
**Config location:** ConfigEntry → `data.outdoor_temp_warm`

The outdoor temperature at the "warm" design point. At or above this temperature, the supply target equals `supply_temp_warm`.

**Example:** With `outdoor_temp_warm=15.0`, when outdoor temperature is 15°C or warmer, the supply target is at its minimum (warmest outdoor = lowest supply needed).

#### outdoor_temp_cold

**Type:** Number
**Default:** -10.0°C
**Range:** -30.0 to 30.0°C
**Config location:** ConfigEntry → `data.outdoor_temp_cold`

The outdoor temperature at the "cold" design point. At or below this temperature, the supply target equals `supply_temp_cold`. Must be less than `outdoor_temp_warm`.

**Example:** With `outdoor_temp_cold=-10.0`, when outdoor temperature is -10°C or colder, the supply target is at its maximum (coldest outdoor = highest supply needed).

#### supply_temp_warm

**Type:** Number
**Default:** 25.0°C
**Range:** 20.0-60.0°C
**Config location:** ConfigEntry → `data.supply_temp_warm`

The target supply temperature at the warm design point. This is the minimum supply target when outdoor conditions are mild.

**Example:** With `supply_temp_warm=25.0`, when outdoor temp is at or above `outdoor_temp_warm`, the system expects 25°C supply water.

#### supply_temp_cold

**Type:** Number
**Default:** 45.0°C
**Range:** 20.0-60.0°C
**Config location:** ConfigEntry → `data.supply_temp_cold`

The target supply temperature at the cold design point. This is the maximum supply target when outdoor conditions are extreme.

**Example:** With `supply_temp_cold=45.0`, when outdoor temp is at or below `outdoor_temp_cold`, the system expects 45°C supply water.

### Flow Scheduling

Optional bounds on the aggregate flow through the open regular circuits, applied in `heat` mode. Flush circuits are not constrained. With both bounds unset, or no zone flow rates configured, valves are scheduled as without them. See [Flow Constraint](control_algorithm.md#flow-constraint).

#### nominal_flow_rate

**Type:** Number (L/min)
**Required:** No
**Range:** 0.1-20.0 L/min
**Config location:** Zone subentry → `data.nominal_flow_rate`

The water flow through this zone's circuit while its valve is open, as read from the manifold flow meter. Zones without a flow rate are never held back by the flow bounds and do not count toward the maximum. While one would be open, the aggregate flow is unknown and the minimum does not apply.

#### optimal_flow_rate_min

**Type:** Number (L/min)
**Required:** No
**Range:** 0.1-100.0 L/min
**Config location:** Controller subentry → `data.flow_scheduling.optimal_flow_rate_min`

The lowest aggregate flow worth heating for, typically the flow the heat source needs at minimum modulation.

**How it works:** When the valves that would be open add up to less than this, closed valves stay closed until more zones need heat. Circuits already open are not closed. While the flowing zones add up to less than this, the heat request is suppressed and the pump moves the remaining heat into the floor.

#### optimal_flow_rate_max

**Type:** Number (L/min)
**Required:** No
**Range:** 0.1-100.0 L/min
**Config location:** Controller subentry → `data.flow_scheduling.optimal_flow_rate_max`

The highest aggregate flow to allow, for example to stay within the heat source's modulation range or the pump's capacity. Must not be below `optimal_flow_rate_min`.

**How it works:** Valves that want to open are admitted by remaining quota, largest first, while the total stays within this limit. The others stay closed and are retried on the next cycle. Circuits already open are never closed to make room, and a single zone may always open when nothing else is running, even if its flow alone exceeds the limit.

**Example:** To allow at most 3 circuits at a time, set every zone's `nominal_flow_rate` to 1 and this to 3.

---
