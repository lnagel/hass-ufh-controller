"""Test PID controller."""

import pytest

from custom_components.ufh_controller.core.pid import (
    PIDController,
    PIDState,
)


class TestPIDController:
    """Test cases for PIDController."""

    def test_proportional_large_error_clamped(self) -> None:
        """Positive error (setpoint > current) gives positive output, clamped to 100."""
        pid = PIDController(kp=50.0, ki=0.0, kd=0.0)
        result = pid.update(setpoint=22.0, current=20.0, dt=60.0)
        assert result is not None
        assert result.duty_cycle == 100.0  # 50 * 2 = 100, clamped
        assert result.proportional == 100.0

    def test_proportional_small_error(self) -> None:
        """Smaller error gives proportional output without clamping."""
        pid = PIDController(kp=50.0, ki=0.0, kd=0.0)
        result = pid.update(setpoint=21.0, current=20.0, dt=60.0)
        assert result is not None
        assert result.duty_cycle == 50.0  # 50 * 1 = 50
        assert result.proportional == 50.0

    def test_proportional_negative_error_clamped(self) -> None:
        """Negative error (setpoint < current) gives 0 (clamped)."""
        pid = PIDController(kp=50.0, ki=0.0, kd=0.0)
        result = pid.update(setpoint=20.0, current=22.0, dt=60.0)
        assert result is not None
        assert result.duty_cycle == 0.0  # 50 * -2 = -100, clamped to 0
        assert result.proportional == -100.0

    def test_integral_accumulation(self) -> None:
        """Test that integral term accumulates with dt multiplier."""
        pid = PIDController(kp=0.0, ki=1.0, kd=0.0, integral_max=10000.0)

        # First update: integral = ki * error * dt = 1.0 * 1 * 60 = 60%
        result1 = pid.update(setpoint=21.0, current=20.0, dt=60.0)
        assert pid.state is not None
        assert result1 is not None
        assert pid.state.integral == 60.0
        assert result1.duty_cycle == pytest.approx(60.0)
        assert result1.integral == pytest.approx(60.0)

        # Second update: integral = 60 + 60 = 120%
        result2 = pid.update(setpoint=21.0, current=20.0, dt=60.0)
        assert result2 is not None
        assert pid.state.integral == 120.0
        assert result2.duty_cycle == pytest.approx(100.0)  # Clamped to 100%

    def test_integral_anti_windup(self) -> None:
        """Test that integral is clamped to prevent windup."""
        pid = PIDController(kp=0.0, ki=0.1, kd=0.0, integral_min=0.0, integral_max=50.0)

        # Large error should clamp integral at max: 0.1 * 10 * 60 = 60, clamped to 50
        result = pid.update(setpoint=30.0, current=20.0, dt=60.0)
        assert pid.state is not None
        assert result is not None
        assert pid.state.integral == 50.0  # Clamped at max
        assert result.duty_cycle == pytest.approx(50.0)

        # Further updates should not increase integral beyond max
        pid.update(setpoint=30.0, current=20.0, dt=60.0)
        assert pid.state.integral == 50.0

    def test_integral_anti_windup_negative(self) -> None:
        """Test that integral is clamped at minimum too."""
        pid = PIDController(
            kp=0.0, ki=1.0, kd=0.0, integral_min=-50.0, integral_max=100.0
        )

        # Negative error should drive integral down: 1.0 * -2 * 30 = -60, clamped to -50
        pid.update(setpoint=18.0, current=20.0, dt=30.0)
        assert pid.state is not None
        assert pid.state.integral == -50.0

    @pytest.mark.parametrize(
        ("integral", "current", "expected"),
        [
            (30.0, 19.0, 30.0),  # Above 100%, error pushes up: held
            (30.0, 22.0, 30.0),  # Below 0%, error pushes down: held
            (170.0, 22.0, 169.94),  # Above 100%, error pushes down: unwinds
        ],
    )
    def test_integral_held_when_saturated(
        self, integral: float, current: float, expected: float
    ) -> None:
        """Test that the integral never pushes the output further into saturation."""
        pid = PIDController(kp=50.0, ki=0.001, kd=0.0, integral_max=200.0)
        pid.set_state(PIDState(current, 0.0, 0.0, integral, 0.0, 0.0))

        result = pid.update(setpoint=21.0, current=current, dt=60.0)

        assert result is not None
        assert result.integral == pytest.approx(expected)

    def test_output_clamped_at_zero(self) -> None:
        """Test that output is clamped at 0%."""
        pid = PIDController(kp=50.0, ki=0.0, kd=0.0)

        result = pid.update(setpoint=15.0, current=25.0, dt=60.0)
        assert result is not None
        assert result.duty_cycle == 0.0

    def test_output_clamped_at_hundred(self) -> None:
        """Test that output is clamped at 100%."""
        pid = PIDController(kp=100.0, ki=0.0, kd=0.0)

        result = pid.update(setpoint=30.0, current=20.0, dt=60.0)
        assert result is not None
        assert result.duty_cycle == 100.0

    def test_derivative_term(self) -> None:
        """Test that derivative term responds to rate of change."""
        pid = PIDController(kp=0.0, ki=0.0, kd=10.0)

        # First update sets last_current (via state.current)
        result1 = pid.update(setpoint=21.0, current=20.0, dt=60.0)
        assert pid.state is not None
        assert result1 is not None
        assert pid.state.current == 20.0
        assert result1.derivative == pytest.approx(0.0)

        # Second update with only a setpoint change - derivative should be 0
        result2 = pid.update(setpoint=22.0, current=20.0, dt=60.0)
        assert result2 is not None
        assert result2.derivative == pytest.approx(0.0)
        assert result2.duty_cycle == pytest.approx(0.0)

        # Third update with falling temperature
        result3 = pid.update(setpoint=22.0, current=19.0, dt=60.0)
        assert result3 is not None
        # derivative = -10 * (19 - 20) / 60 = 0.167
        assert result3.derivative == pytest.approx(10.0 / 60.0, rel=0.01)
        assert result3.duty_cycle == pytest.approx(10.0 / 60.0, rel=0.01)

    def test_set_state(self) -> None:
        """Test that set_state sets the full PID state."""
        pid = PIDController(kp=50.0, ki=0.1, kd=0.0, integral_max=100.0)

        # Set full state directly
        state = PIDState(
            current=20.0,
            error=2.0,
            proportional=100.0,
            integral=50.0,
            derivative=0.0,
            duty_cycle=50.0,
        )
        pid.set_state(state)
        assert pid.state is not None
        assert pid.state.integral == 50.0
        assert pid.state.error == 2.0
        assert pid.state.duty_cycle == 50.0

    def test_zero_dt_no_prior_state_returns_none(self) -> None:
        """Test that zero dt with no prior state returns None."""
        pid = PIDController(kp=50.0, ki=0.1, kd=1.0)

        result = pid.update(setpoint=22.0, current=20.0, dt=0.0)
        assert result is None
        assert pid.state is None

    def test_zero_dt_preserves_existing_state(self) -> None:
        """Test that zero dt preserves accumulated state (no-op)."""
        pid = PIDController(kp=0.0, ki=1.0, kd=0.0, integral_max=1000.0)

        # Accumulate some integral
        pid.update(setpoint=21.0, current=20.0, dt=60.0)
        assert pid.state is not None
        assert pid.state.integral == 60.0

        # Zero dt should NOT reset the accumulated integral
        state_before = pid.state
        result = pid.update(setpoint=21.0, current=20.0, dt=0.0)
        assert result == state_before
        assert pid.state.integral == 60.0  # Integral preserved

    def test_negative_dt_no_prior_state_returns_none(self) -> None:
        """Test that negative dt with no prior state returns None."""
        pid = PIDController(kp=50.0, ki=0.1, kd=1.0)

        result = pid.update(setpoint=22.0, current=20.0, dt=-60.0)
        assert result is None
        assert pid.state is None

    def test_negative_dt_preserves_existing_state(self) -> None:
        """Test that negative dt preserves accumulated state (no-op)."""
        pid = PIDController(kp=0.0, ki=1.0, kd=0.0, integral_max=1000.0)

        # Accumulate some integral
        pid.update(setpoint=21.0, current=20.0, dt=60.0)
        assert pid.state is not None
        state_before = pid.state

        # Negative dt should NOT reset the accumulated integral
        result = pid.update(setpoint=21.0, current=20.0, dt=-60.0)
        assert result == state_before
        assert pid.state.integral == 60.0  # Integral preserved

    def test_default_values(self) -> None:
        """Test default PID parameters match spec."""
        pid = PIDController()

        assert pid.kp == 50.0
        assert pid.ki == 0.001
        assert pid.kd == 0.0
        assert pid.integral_min == 0.0
        assert pid.integral_max == 100.0

    def test_state_property_none_initially(self) -> None:
        """Test that state property is None initially."""
        pid = PIDController()
        assert pid.state is None

    def test_state_property_after_update(self) -> None:
        """Test that state property returns correct state after update."""
        pid = PIDController()
        pid.update(setpoint=22.0, current=20.0, dt=60.0)
        assert pid.state is not None
        assert isinstance(pid.state, PIDState)

    def test_combined_pid(self) -> None:
        """Test combined P, I, and D terms."""
        pid = PIDController(
            kp=10.0, ki=0.1, kd=1.0, integral_min=0.0, integral_max=1000.0
        )

        pid.update(setpoint=21.0, current=21.0, dt=60.0)
        result = pid.update(setpoint=22.0, current=20.0, dt=60.0)
        assert result is not None
        # P = 10 * 2 = 20
        # I = ki * error * dt = 0.1 * 2 * 60 = 12% (stored in % units)
        # D = -1 * (20 - 21) / 60 = 0.017
        assert result.error == 2.0
        assert result.proportional == 20.0
        assert result.integral == pytest.approx(12.0)
        assert result.derivative == pytest.approx(1.0 / 60.0)
        expected = 20.0 + 12.0 + (1.0 / 60.0)
        assert result.duty_cycle == pytest.approx(expected, rel=0.01)

    def test_ki_change_does_not_affect_accumulated_integral(self) -> None:
        """
        Test that changing ki doesn't alter accumulated integral contribution.

        Since integral is stored in % units (post-ki multiplication),
        modifying ki should not change the stored integral value.
        """
        pid = PIDController(kp=0.0, ki=0.01, kd=0.0, integral_max=1000.0)

        # Accumulate some integral: ki * error * dt = 0.01 * 2 * 60 = 1.2% per update
        pid.update(setpoint=22.0, current=20.0, dt=60.0)
        pid.update(setpoint=22.0, current=20.0, dt=60.0)
        assert pid.state is not None
        assert pid.state.integral == pytest.approx(2.4)  # 1.2% + 1.2% = 2.4%

        # Store the integral before ki change
        integral_before = pid.state.integral

        # Now change ki - this should NOT affect the stored integral
        pid.ki = 0.02

        # Integral should remain unchanged
        assert pid.state.integral == integral_before

        # Next update uses new ki: adds ki * error * dt = 0.02 * 2 * 60 = 2.4%
        result = pid.update(setpoint=22.0, current=20.0, dt=60.0)
        assert result is not None
        assert pid.state.integral == pytest.approx(4.8)  # 2.4% + 2.4% = 4.8%
        assert result.duty_cycle == pytest.approx(4.8)  # integral = 4.8%


class TestPIDState:
    """Test cases for PIDState dataclass."""

    def test_state_is_frozen(self) -> None:
        """Test that PIDState is immutable (frozen)."""
        state = PIDState(
            current=20.0,
            error=1.0,
            proportional=50.0,
            integral=10.0,
            derivative=0.0,
            duty_cycle=60.0,
        )

        with pytest.raises(AttributeError):
            state.error = 2.0  # ty: ignore[invalid-assignment]

    def test_state_fields(self) -> None:
        """Test PIDState with all fields."""
        state = PIDState(
            current=20.0,
            error=2.0,
            proportional=100.0,
            integral=30.0,
            derivative=0.5,
            duty_cycle=75.0,
        )
        assert state.current == 20.0
        assert state.error == 2.0
        assert state.proportional == 100.0
        assert state.integral == 30.0
        assert state.derivative == 0.5
        assert state.duty_cycle == 75.0

    def test_state_equality(self) -> None:
        """Test PIDState equality comparison."""
        state1 = PIDState(
            current=20.0,
            error=1.0,
            proportional=50.0,
            integral=10.0,
            derivative=0.0,
            duty_cycle=60.0,
        )
        state2 = PIDState(
            current=20.0,
            error=1.0,
            proportional=50.0,
            integral=10.0,
            derivative=0.0,
            duty_cycle=60.0,
        )
        assert state1 == state2


class TestApplySaturationCorrection:
    """Test cases for PIDController.apply_saturation_correction."""

    def test_reduces_integral(self) -> None:
        """Verify exact correction math with known Kt."""
        pid = PIDController(kp=50.0, ki=0.001, kd=0.0)
        # Kt = ki/kp = 0.001/50 = 0.00002
        pid.set_state(
            PIDState(
                current=20.0,
                error=1.0,
                proportional=50.0,
                integral=30.0,
                derivative=0.0,
                duty_cycle=50.0,
            )
        )
        # u_actual=5%, u_commanded=50%, dt=7200
        # correction = 0.00002 * (5 - 50) * 7200 = 0.00002 * -45 * 7200 = -6.48
        pid.apply_saturation_correction(u_actual=5.0, u_commanded=50.0, dt=7200.0)
        assert pid.state is not None
        assert pid.state.integral == pytest.approx(23.52)

    def test_no_state_noop(self) -> None:
        """No crash when state is None."""
        pid = PIDController(kp=50.0, ki=0.001, kd=0.0)
        assert pid.state is None
        pid.apply_saturation_correction(u_actual=5.0, u_commanded=50.0, dt=7200.0)
        assert pid.state is None

    def test_zero_dt_noop(self) -> None:
        """No change for zero dt."""
        pid = PIDController(kp=50.0, ki=0.001, kd=0.0)
        pid.set_state(
            PIDState(
                current=20.0,
                error=1.0,
                proportional=50.0,
                integral=30.0,
                derivative=0.0,
                duty_cycle=50.0,
            )
        )
        pid.apply_saturation_correction(u_actual=5.0, u_commanded=50.0, dt=0.0)
        assert pid.state is not None
        assert pid.state.integral == 30.0

    def test_negative_dt_noop(self) -> None:
        """No change for negative dt."""
        pid = PIDController(kp=50.0, ki=0.001, kd=0.0)
        pid.set_state(
            PIDState(
                current=20.0,
                error=1.0,
                proportional=50.0,
                integral=30.0,
                derivative=0.0,
                duty_cycle=50.0,
            )
        )
        pid.apply_saturation_correction(u_actual=5.0, u_commanded=50.0, dt=-100.0)
        assert pid.state is not None
        assert pid.state.integral == 30.0

    def test_clamps_integral_at_minimum(self) -> None:
        """Integral respects bounds after correction."""
        pid = PIDController(kp=50.0, ki=0.001, kd=0.0, integral_min=0.0)
        pid.set_state(
            PIDState(
                current=20.0,
                error=1.0,
                proportional=50.0,
                integral=2.0,
                derivative=0.0,
                duty_cycle=50.0,
            )
        )
        # Large negative correction should clamp at integral_min=0
        pid.apply_saturation_correction(u_actual=0.0, u_commanded=100.0, dt=7200.0)
        assert pid.state is not None
        assert pid.state.integral == 0.0

    def test_clamps_integral_at_maximum(self) -> None:
        """Integral respects upper bound after correction."""
        pid = PIDController(kp=50.0, ki=0.001, kd=0.0, integral_max=50.0)
        pid.set_state(
            PIDState(
                current=20.0,
                error=1.0,
                proportional=50.0,
                integral=48.0,
                derivative=0.0,
                duty_cycle=50.0,
            )
        )
        # Large positive correction should clamp at integral_max=50
        pid.apply_saturation_correction(u_actual=100.0, u_commanded=0.0, dt=7200.0)
        assert pid.state is not None
        assert pid.state.integral == 50.0

    def test_zero_kp_noop(self) -> None:
        """No correction when kp=0."""
        pid = PIDController(kp=0.0, ki=0.001, kd=0.0)
        pid.set_state(
            PIDState(
                current=20.0,
                error=1.0,
                proportional=0.0,
                integral=30.0,
                derivative=0.0,
                duty_cycle=30.0,
            )
        )
        pid.apply_saturation_correction(u_actual=5.0, u_commanded=30.0, dt=7200.0)
        assert pid.state is not None
        assert pid.state.integral == 30.0

    def test_preserves_other_state_fields(self) -> None:
        """Error, proportional, derivative, duty_cycle unchanged."""
        pid = PIDController(kp=50.0, ki=0.001, kd=0.0)
        pid.set_state(
            PIDState(
                current=20.0,
                error=1.5,
                proportional=75.0,
                integral=30.0,
                derivative=0.5,
                duty_cycle=80.0,
            )
        )
        pid.apply_saturation_correction(u_actual=5.0, u_commanded=80.0, dt=7200.0)
        assert pid.state is not None
        assert pid.state.error == 1.5
        assert pid.state.proportional == 75.0
        assert pid.state.derivative == 0.5
        assert pid.state.duty_cycle == 80.0

    def test_no_correction_when_actual_equals_commanded(self) -> None:
        """No saturation = no change."""
        pid = PIDController(kp=50.0, ki=0.001, kd=0.0)
        original_state = PIDState(
            current=20.0,
            error=1.0,
            proportional=50.0,
            integral=30.0,
            derivative=0.0,
            duty_cycle=50.0,
        )
        pid.set_state(original_state)
        pid.apply_saturation_correction(u_actual=50.0, u_commanded=50.0, dt=7200.0)
        # State object should be the same (no new PIDState created)
        assert pid.state is original_state

    def test_positive_correction_when_over_delivered(self) -> None:
        """Integral increases when u_actual > u_commanded."""
        pid = PIDController(kp=50.0, ki=0.001, kd=0.0, integral_max=100.0)
        pid.set_state(
            PIDState(
                current=20.0,
                error=1.0,
                proportional=50.0,
                integral=30.0,
                derivative=0.0,
                duty_cycle=20.0,
            )
        )
        # u_actual=60% > u_commanded=20%, positive correction
        # correction = 0.00002 * (60 - 20) * 7200 = 0.00002 * 40 * 7200 = 5.76
        pid.apply_saturation_correction(u_actual=60.0, u_commanded=20.0, dt=7200.0)
        assert pid.state is not None
        assert pid.state.integral == pytest.approx(35.76)
