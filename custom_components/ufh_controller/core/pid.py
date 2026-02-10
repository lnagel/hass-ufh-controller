"""
PID controller implementation for Underfloor Heating Controller.

This module provides a pure Python PID controller with anti-windup
for temperature regulation in heating zones.
"""

from dataclasses import dataclass, field, replace

MIN_DUTY = 0.0
MAX_DUTY = 100.0


@dataclass(frozen=True)
class PIDState:
    """
    Complete state of the PID controller.

    This frozen dataclass contains both the output values from the last
    update and the internal accumulator state (integral serves as the
    integral accumulator, current serves as last_current for derivative).
    """

    current: float
    error: float
    proportional: float
    integral: float
    derivative: float
    duty_cycle: float


@dataclass
class PIDController:
    """
    PID controller with anti-windup for temperature control.

    The controller calculates a duty cycle (0-100%) based on the
    temperature error (setpoint - current temperature).

    Attributes:
        kp: Proportional gain.
        ki: Integral gain.
        kd: Derivative gain.
        integral_min: Minimum integral term contribution in % (anti-windup).
        integral_max: Maximum integral term contribution in % (anti-windup).

    """

    kp: float = 50.0
    ki: float = 0.001
    kd: float = 0.0
    integral_min: float = 0.0
    integral_max: float = 100.0

    _state: PIDState | None = field(default=None, init=False, repr=False)

    @property
    def state(self) -> PIDState | None:
        """Return the current PID state."""
        return self._state

    def update(
        self, setpoint: float, current: float, dt: float, *, integrate: bool = True
    ) -> PIDState | None:
        """
        Calculate duty cycle from temperature error.

        Args:
            setpoint: Target temperature.
            current: Current temperature.
            dt: Time delta in seconds since last update.
            integrate: Whether the integral term may accumulate.

        Returns:
            PIDState with all terms and clamped output (0.0 to 100.0),
            or None if dt <= 0 and no prior state exists.

        """
        if dt <= 0:
            return self._state

        error = setpoint - current

        # Proportional term
        proportional = self.kp * error

        # Derivative term - use previous temperature from state
        last_current = self._state.current if self._state else current
        derivative = -self.kd * (current - last_current) / dt

        # Integral term, not accumulated while it would push further into saturation
        integral = self._state.integral if self._state else 0.0
        output = proportional + integral + derivative
        saturated = (output > MAX_DUTY and error > 0) or (
            output < MIN_DUTY and error < 0
        )
        if integrate and not saturated:
            integral += self.ki * error * dt
        integral = max(self.integral_min, min(self.integral_max, integral))

        # Output clamped to 0-100%
        duty_cycle = max(MIN_DUTY, min(MAX_DUTY, proportional + integral + derivative))

        self._state = PIDState(
            current=current,
            error=error,
            proportional=proportional,
            integral=integral,
            derivative=derivative,
            duty_cycle=duty_cycle,
        )
        return self._state

    def set_state(self, state: PIDState) -> None:
        """
        Set the PID state directly (for state restoration).

        Args:
            state: The PIDState to restore.

        """
        self._state = state

    def apply_saturation_correction(
        self, u_actual: float, u_commanded: float, dt: float
    ) -> None:
        """
        Apply back-calculation anti-windup correction to the integral term.

        When the actual output delivered differs from the commanded output,
        this corrects the integral to prevent windup. Uses tracking gain
        Kt = ki/kp (Åström & Hägglund: Kt = 1/Ti where Ti = kp/ki).

        Args:
            u_actual: The actual output delivered (0-100%).
            u_commanded: The commanded output at period end (0-100%).
            dt: Duration over which the discrepancy occurred (seconds).

        """
        if self._state is None or dt <= 0 or self.kp == 0:
            return

        kt = self.ki / self.kp
        new_integral = self._state.integral + kt * (u_actual - u_commanded) * dt
        new_integral = max(self.integral_min, min(self.integral_max, new_integral))

        if new_integral == self._state.integral:
            return

        self._state = replace(self._state, integral=new_integral)
