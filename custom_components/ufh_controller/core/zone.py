"""
Zone state and decision logic for Underfloor Heating Controller.

This module contains the zone state dataclasses and decision functions
for determining valve actions based on quota-based scheduling.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, NamedTuple

from custom_components.ufh_controller.const import (
    DEFAULT_HEAT_SUPPLY_COEFFICIENT_THRESHOLD,
    DEFAULT_PID,
    DEFAULT_SETPOINT,
    DEFAULT_SUPPLY_COEFFICIENT_CAP,
    DEFAULT_TEMP_EMA_TIME_CONSTANT,
    DEFAULT_VALVE_OPEN_THRESHOLD,
    FAIL_SAFE_TIMEOUT,
    INITIALIZING_TIMEOUT,
    DHWPriority,
    OperationMode,
    TimingConfig,
    ValveState,
    ZoneStatus,
)

from .ema import apply_ema
from .hysteresis import round_with_hysteresis

if TYPE_CHECKING:
    from datetime import datetime

    from .controller import ControllerState
    from .pid import PIDController


class CircuitType(StrEnum):
    """Type of heating circuit."""

    REGULAR = "regular"
    FLUSH = "flush"


class ZoneAction(StrEnum):
    """Actions that can be taken on a zone valve."""

    TURN_ON = "turn_on"
    TURN_OFF = "turn_off"
    STAY_ON = "stay_on"
    STAY_OFF = "stay_off"


class ZoneStatusTransition(StrEnum):
    """
    Status transitions that may occur during failure state update.

    These values indicate what happened so the caller can log appropriately.
    Pure core logic should not perform I/O (logging); instead it returns
    these transitions for the integration layer to handle.
    """

    NONE = "none"  # No status change
    ENTERED_DEGRADED = "entered_degraded"  # Zone entered degraded mode
    ENTERED_FAIL_SAFE = "entered_fail_safe"  # Zone entered fail-safe mode
    RECOVERED = "recovered"  # Zone recovered from degraded/fail-safe


class FailureStateResult(NamedTuple):
    """Result of update_failure_state including the timeout that was applied."""

    transition: ZoneStatusTransition
    timeout_used: int


@dataclass
class ZoneState:
    """
    Runtime state for a single zone.

    Contains valve state, historical averages, and derived scheduling values.
    PID state is stored separately in PIDController.state.
    """

    zone_id: str
    circuit_type: CircuitType = CircuitType.REGULAR

    # Temperature state
    current: float | None = None  # EMA-smoothed temperature (full precision)
    display_temp: float | None = None  # Quantized temperature with hysteresis
    setpoint: float = DEFAULT_SETPOINT["default"]
    temp_unavailable: bool = False

    # Valve state
    valve_state: ValveState = ValveState.UNKNOWN

    # Historical averages from Recorder queries
    valve_position: float = 0.0
    flow: bool = False
    heat: bool = False
    window: bool = False

    # Derived scheduling values
    supply_coefficient: float | None = None
    used_duration: float = 0.0
    requested_duration: float = 0.0
    last_requested_duration: float = 0.0
    period_fully_integrated: bool = False

    # Zone enabled state
    enabled: bool = True

    # Preset mode (home, away, eco, comfort, boost, or None for manual)
    preset_mode: str | None = None

    # Zone fault isolation state
    zone_status: ZoneStatus = ZoneStatus.INITIALIZING
    last_successful_update: datetime | None = None
    consecutive_failures: int = 0

    @property
    def remaining_duration(self) -> float:
        """Remaining quota duration in seconds, zero if disabled."""
        if self.enabled:
            return max(0.0, self.requested_duration - self.used_duration)
        return 0.0


@dataclass
class ZoneConfig:
    """Configuration for a single zone."""

    zone_id: str
    name: str
    temp_sensor: str
    valve_switch: str
    circuit_type: CircuitType = CircuitType.REGULAR
    window_sensors: list[str] = field(default_factory=list)
    setpoint_min: float = DEFAULT_SETPOINT["min"]
    setpoint_max: float = DEFAULT_SETPOINT["max"]
    setpoint_default: float = DEFAULT_SETPOINT["default"]
    kp: float = DEFAULT_PID["kp"]
    ki: float = DEFAULT_PID["ki"]
    kd: float = DEFAULT_PID["kd"]
    integral_min: float = DEFAULT_PID["integral_min"]
    integral_max: float = DEFAULT_PID["integral_max"]
    temp_ema_time_constant: int = DEFAULT_TEMP_EMA_TIME_CONSTANT


class ZoneRuntime:
    """
    Runtime data for a zone including PID controller and state.

    This class owns the zone's configuration, PID controller, and mutable state.
    It provides methods for updating temperature, PID, and historical data.
    """

    def __init__(
        self,
        config: ZoneConfig,
        pid: PIDController,
        state: ZoneState,
        last_update: datetime | None = None,
    ) -> None:
        """
        Initialize zone runtime.

        Args:
            config: Zone configuration (immutable).
            pid: PID controller instance.
            state: Zone state (mutable).
            last_update: Timestamp of last update.

        """
        self.config = config
        self.pid = pid
        self.state = state
        self.last_update = last_update

    def update_temperature(self, raw_temp: float, dt: float) -> None:
        """
        Update zone temperature with EMA smoothing and display hysteresis.

        Args:
            raw_temp: Raw temperature reading from sensor.
            dt: Time delta since last update in seconds.

        """
        self.state.current = apply_ema(
            current=raw_temp,
            previous=self.state.current,
            tau=self.config.temp_ema_time_constant,
            dt=dt,
        )
        # Apply hysteresis to prevent display flicker at quantization boundaries
        self.state.display_temp = round_with_hysteresis(
            self.state.current,
            self.state.display_temp,
        )

    def update_pid(self, dt: float, controller_mode: OperationMode) -> None:
        """
        Update the PID controller for this zone.

        PID integration is paused (no update called) when:
        - Temperature reading is unavailable
        - Controller mode is not 'heat' (PID only meaningful in heat mode)
        - Zone is disabled
        - Window was open recently (within blocking period)

        Args:
            dt: Time delta since last update in seconds.
            controller_mode: Current controller operation mode.

        """
        if self.state.current is None or self._should_pause_pid(controller_mode):
            # Maintain last duty cycle; the period no longer qualifies for
            # back-calculation
            self.state.period_fully_integrated = False
            return

        integrate = self.state.zone_status not in (
            ZoneStatus.DEGRADED,
            ZoneStatus.FAIL_SAFE,
        )
        if not integrate:
            self.state.period_fully_integrated = False

        self.pid.update(
            setpoint=self.state.setpoint,
            current=self.state.current,
            dt=dt,
            integrate=integrate,
        )

    def _should_pause_pid(self, controller_mode: OperationMode) -> bool:
        """
        Check if PID integration should be paused.

        Args:
            controller_mode: Current controller operation mode.

        Returns:
            True if PID should be paused.

        """
        if self.state.temp_unavailable:
            return True

        # Only heat mode uses PID-based control
        if controller_mode != OperationMode.HEAT:
            return True

        # Disabled zones shouldn't accumulate integral
        if not self.state.enabled:
            return True

        # Window was open recently - pause PID to let temperature stabilize
        return self.state.window

    def update_requested_duration(self, observation_period: int) -> None:
        """
        Update requested_duration based on current duty cycle.

        Args:
            observation_period: Full observation period in seconds.

        """
        duty_cycle = self.pid.state.duty_cycle if self.pid.state else 0.0
        self.state.requested_duration = calculate_requested_duration(
            duty_cycle,
            observation_period,
        )

    def update_historical(
        self,
        *,
        valve_position: float,
        window: bool,
    ) -> None:
        """
        Update zone historical averages from Recorder queries.

        Args:
            valve_position: Estimated physical valve position (0.0-1.0).
            window: Whether a window was open within the blocking period.

        """
        self.state.valve_position = valve_position
        self.state.flow = valve_position >= DEFAULT_VALVE_OPEN_THRESHOLD
        self.state.window = window

    def update_supply_coefficient(
        self, *, supply_temp: float | None, supply_target_temp: float
    ) -> None:
        """
        Update supply_coefficient based on supply vs target temperatures.

        Formula: (supply_temp - room_temp) / (supply_target_temp - setpoint) * 100
        Result is % of expected heat delivery (100% = at target, >100% = above).

        Args:
            supply_temp: Current supply temperature, or None if unavailable.
            supply_target_temp: Expected target supply temperature.

        """
        room_temp = self.state.current

        # Can't calculate without both temps
        if supply_temp is None or room_temp is None:
            self.state.supply_coefficient = None
            return

        denominator = supply_target_temp - self.state.setpoint
        if denominator <= 0:
            # Invalid config: setpoint >= supply target temp
            self.state.supply_coefficient = None
            return

        numerator = supply_temp - room_temp
        if numerator <= 0:
            # Supply at/below room - 0% performance
            self.state.supply_coefficient = 0.0
            return

        # Calculate as percentage, cap at configured maximum
        self.state.supply_coefficient = min(
            numerator / denominator * 100, DEFAULT_SUPPLY_COEFFICIENT_CAP
        )

    def update_heat_state(self) -> None:
        """
        Derive heat state from flow and supply coefficient.

        Heat requires flow to be established AND supply coefficient above
        the minimum threshold. When no supply temperature sensor is
        configured (supply_coefficient is None), heat equals flow.
        """
        sc = self.state.supply_coefficient
        self.state.heat = self.state.flow and (
            sc is None or sc > DEFAULT_HEAT_SUPPLY_COEFFICIENT_THRESHOLD
        )

    def update_used_duration(self, dt: float) -> None:
        """
        Update used_duration based on flow state and supply coefficient.

        Only accumulates time when flow=True (valve open long enough).
        When supply_coefficient is available, accumulation is weighted by it.

        Args:
            dt: Time delta since last update in seconds.

        """
        if not self.state.flow:
            return

        if self.state.supply_coefficient is not None:
            # Weight by supply coefficient (converted from % to ratio)
            self.state.used_duration += dt * (self.state.supply_coefficient / 100.0)
        else:
            # Fallback: simple accumulation
            self.state.used_duration += dt

    def apply_period_end_back_calculation(self, observation_period: int) -> None:
        """
        Apply back-calculation anti-windup at observation period boundary.

        Compares actual delivery (used_duration) against the duty cycle
        derived from the last convergence point (last_requested_duration)
        and corrects the integral term to prevent windup when the valve
        couldn't deliver the commanded output. Skipped unless the PID
        integrated throughout the period: a paused integral does not wind
        up, and a period observed only in part has no comparable delivery.

        Args:
            observation_period: Full observation period in seconds.

        """
        if self.pid.state is None or not self.state.period_fully_integrated:
            return
        u_actual = (self.state.used_duration / observation_period) * 100
        u_commanded = (self.state.last_requested_duration / observation_period) * 100
        self.pid.apply_saturation_correction(
            u_actual=u_actual,
            u_commanded=u_commanded,
            dt=float(observation_period),
        )

    def mark_convergence_point(self) -> None:
        """Record a PWM convergence point for back-calculation anti-windup."""
        self.state.last_requested_duration = self.state.requested_duration

    def start_period(self, *, from_start: bool) -> None:
        """
        Start a new observation period.

        Resets used_duration and marks a convergence point. The period
        qualifies for back-calculation only if it is observed from its start.

        Args:
            from_start: True if the period is entered at its boundary, False
                after a startup or an outage in the middle of the period.

        """
        self.state.used_duration = 0.0
        self.mark_convergence_point()
        self.state.period_fully_integrated = from_start

    def set_setpoint(self, setpoint: float) -> None:
        """
        Set the target temperature, clamped to configured limits.

        Args:
            setpoint: Target temperature in degrees.

        """
        clamped = max(
            self.config.setpoint_min,
            min(self.config.setpoint_max, setpoint),
        )
        self.state.setpoint = clamped

    def set_enabled(self, *, enabled: bool) -> None:
        """
        Enable or disable this zone.

        Args:
            enabled: Whether the zone should be enabled.

        """
        self.state.enabled = enabled

    def update_failure_state(
        self,
        now: datetime,
        *,
        temp_unavailable: bool,
        valve_unavailable: bool,
    ) -> FailureStateResult:
        """
        Update zone failure tracking state.

        Tracks consecutive failures and transitions zone status between
        INITIALIZING, NORMAL, DEGRADED, and FAIL_SAFE states.

        Args:
            now: Current timestamp.
            temp_unavailable: Whether temperature reading is unavailable.
            valve_unavailable: Whether valve entity is unavailable or unknown.

        Returns:
            FailureStateResult with the transition and the timeout applied.

        """
        # Select timeout once — used for both the fail-safe check and
        # returned to the caller so it can log the correct value.
        timeout = (
            INITIALIZING_TIMEOUT
            if self.state.zone_status == ZoneStatus.INITIALIZING
            else FAIL_SAFE_TIMEOUT
        )

        if temp_unavailable or valve_unavailable:
            # Zone has a failure - increment counter and check for fail-safe
            self.state.consecutive_failures += 1

            # Check for zone-level fail-safe
            if self._should_fail_safe(now, timeout):
                if self.state.zone_status != ZoneStatus.FAIL_SAFE:
                    self.state.zone_status = ZoneStatus.FAIL_SAFE
                    return FailureStateResult(
                        ZoneStatusTransition.ENTERED_FAIL_SAFE, timeout
                    )
            elif self.state.zone_status == ZoneStatus.NORMAL:
                # Only transition to DEGRADED if we were previously NORMAL
                self.state.zone_status = ZoneStatus.DEGRADED
                return FailureStateResult(
                    ZoneStatusTransition.ENTERED_DEGRADED, timeout
                )
            # If zone is still INITIALIZING, keep it that way - don't report
            # problems before we've had a successful update
            return FailureStateResult(ZoneStatusTransition.NONE, timeout)

        # Zone succeeded - reset failure tracking
        previous_status = self.state.zone_status
        self.state.zone_status = ZoneStatus.NORMAL
        self.state.last_successful_update = now
        self.state.consecutive_failures = 0

        if previous_status not in (ZoneStatus.NORMAL, ZoneStatus.INITIALIZING):
            return FailureStateResult(ZoneStatusTransition.RECOVERED, timeout)
        return FailureStateResult(ZoneStatusTransition.NONE, timeout)

    def _should_fail_safe(self, now: datetime, fail_safe_timeout: int) -> bool:
        """
        Check if zone should enter fail-safe mode.

        Args:
            now: Current timestamp.
            fail_safe_timeout: Seconds before entering fail-safe mode.

        Returns:
            True if zone should enter fail-safe.

        """
        if self.state.last_successful_update is None:
            # First failure - start tracking
            self.state.last_successful_update = now
            return False

        elapsed = (now - self.state.last_successful_update).total_seconds()
        return elapsed > fail_safe_timeout


def calculate_requested_duration(
    duty_cycle: float | None,
    observation_period: int,
) -> float:
    """
    Calculate how many seconds a valve should run based on duty cycle.

    Args:
        duty_cycle: PID output as percentage (0-100), or None if not yet calculated.
        observation_period: Total observation period in seconds.

    Returns:
        Number of seconds the valve should run in this period.
        Returns 0.0 if duty_cycle is None (not yet calculated).

    """
    if duty_cycle is None:
        return 0.0
    return (duty_cycle / 100.0) * observation_period


def evaluate_zone(  # noqa: PLR0911
    zone: ZoneState,
    controller: ControllerState,
    timing: TimingConfig,
    *,
    flush_request: bool = False,
) -> ZoneAction:
    """
    Evaluate zone state and determine valve action.

    Implements quota-based scheduling and flush circuit priority.
    Note: Window blocking is handled via PID pause, not valve control.
    Absolute DHW priority (controller.dhw_block) does close valves, because
    the hazard it guards against is hydraulic rather than thermal.

    Args:
        zone: Current zone state.
        controller: Current controller state.
        timing: Timing parameters.
        flush_request: Whether flush circuits should activate.

    Returns:
        The action to take on the zone valve.

    """
    valve_on = zone.valve_state == ValveState.ON
    valve_off = zone.valve_state == ValveState.OFF

    # Zone disabled or in fail-safe - always off
    if not zone.enabled or zone.zone_status == ZoneStatus.FAIL_SAFE:
        return ZoneAction.STAY_OFF if valve_off else ZoneAction.TURN_OFF

    # Absolute DHW priority - all circuit types closed, overrides every other path
    if controller.dhw_block:
        return ZoneAction.STAY_OFF if valve_off else ZoneAction.TURN_OFF

    # Flush circuit activation
    if (
        zone.circuit_type == CircuitType.FLUSH
        and controller.flush_enabled
        and flush_request
    ):
        return ZoneAction.TURN_ON if not valve_on else ZoneAction.STAY_ON

    # Near end of observation period - freeze valve positions to avoid cycling
    # If time remaining is less than min_run_time, a state change would be too brief
    time_remaining = timing.observation_period - controller.period_elapsed
    if time_remaining < timing.min_run_time:
        if valve_on:
            return ZoneAction.STAY_ON
        return ZoneAction.STAY_OFF if valve_off else ZoneAction.TURN_OFF

    # Quota-based scheduling
    if zone.used_duration < zone.requested_duration:
        # Zone still needs heating this period

        if valve_on:
            # Already on - stay on
            return ZoneAction.STAY_ON

        remaining_quota = zone.requested_duration - zone.used_duration

        # Convert remaining quota to estimated wall clock time via supply coefficient
        if zone.supply_coefficient is not None and zone.supply_coefficient > 0:
            estimated_runtime = max(
                remaining_quota,
                remaining_quota / (zone.supply_coefficient / 100.0),
            )
        else:
            estimated_runtime = remaining_quota

        if estimated_runtime < timing.min_run_time:
            return ZoneAction.STAY_OFF if valve_off else ZoneAction.TURN_OFF

        if (
            controller.dhw_active
            and controller.dhw_priority == DHWPriority.PARTIAL
            and zone.circuit_type == CircuitType.REGULAR
        ):
            # Wait for DHW heating to finish
            return ZoneAction.STAY_OFF if valve_off else ZoneAction.TURN_OFF

        # Turn on
        return ZoneAction.TURN_ON

    # Zone has met its quota
    return ZoneAction.STAY_OFF if valve_off else ZoneAction.TURN_OFF
