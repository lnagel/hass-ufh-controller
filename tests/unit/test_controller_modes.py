"""Test heating controller mode evaluation and configuration."""

from datetime import UTC, datetime

import pytest

from custom_components.ufh_controller.const import (
    DEFAULT_PID,
    DEFAULT_SETPOINT,
    ControllerStatus,
    OperationMode,
    ValveState,
    ZoneStatus,
)
from custom_components.ufh_controller.core.controller import (
    ControllerActions,
    ControllerConfig,
    HeatingController,
    ZoneConfig,
)
from custom_components.ufh_controller.core.zone import (
    CircuitType,
    ZoneAction,
)
from tests.conftest import setup_zone_historical, setup_zone_pid

NOW = datetime(2026, 2, 1, 12, 0, 0, tzinfo=UTC)


@pytest.fixture
def basic_config() -> ControllerConfig:
    """Create a basic controller configuration with two zones."""
    return ControllerConfig(
        controller_id="heating",
        name="Heating Controller",
        zones=[
            ZoneConfig(
                zone_id="living_room",
                name="Living Room",
                temp_sensor="sensor.living_room_temp",
                valve_switch="switch.living_room_valve",
            ),
            ZoneConfig(
                zone_id="bedroom",
                name="Bedroom",
                temp_sensor="sensor.bedroom_temp",
                valve_switch="switch.bedroom_valve",
            ),
        ],
    )


class TestEvaluateZonesHeatMode:
    """Test evaluate_zones in heat mode."""

    def test_zone_with_quota_turns_on(self, basic_config: ControllerConfig) -> None:
        """Test zone with remaining quota turns on."""
        controller = HeatingController(
            basic_config, started_at=NOW, status=ControllerStatus.NORMAL
        )

        # Set up zone with duty cycle and unused quota
        setup_zone_pid(controller, "living_room", 20.0, 60.0)
        setup_zone_historical(
            controller,
            "living_room",
            valve_position=0.0,
            window=False,
        )

        # Update requested_duration from duty cycle
        runtime = controller.get_zone_runtime("living_room")
        assert runtime is not None
        runtime.update_requested_duration(7200)

        actions = controller.evaluate(now=datetime.now(UTC)).valve_actions

        assert actions["living_room"] == ZoneAction.TURN_ON

    def test_disabled_zone_turns_off(self, basic_config: ControllerConfig) -> None:
        """Test disabled zone with unknown valve state emits TURN_OFF."""
        controller = HeatingController(
            basic_config, started_at=NOW, status=ControllerStatus.NORMAL
        )
        controller.set_zone_enabled("living_room", enabled=False)

        actions = controller.evaluate(now=datetime.now(UTC)).valve_actions

        # Valve state is UNKNOWN by default, so actively turn off
        assert actions["living_room"] == ZoneAction.TURN_OFF

    def test_disabled_zone_confirmed_off_stays_off(
        self, basic_config: ControllerConfig
    ) -> None:
        """Test disabled zone with confirmed OFF valve stays off."""
        controller = HeatingController(
            basic_config, started_at=NOW, status=ControllerStatus.NORMAL
        )
        controller.set_zone_enabled("living_room", enabled=False)
        zone_state = controller.get_zone_state("living_room")
        assert zone_state is not None
        zone_state.valve_state = ValveState.OFF

        actions = controller.evaluate(now=datetime.now(UTC)).valve_actions

        assert actions["living_room"] == ZoneAction.STAY_OFF


class TestEvaluateZonesAllOnMode:
    """Test evaluate_zones in all_on mode."""

    def test_all_valves_turn_on(self, basic_config: ControllerConfig) -> None:
        """Test all valves turn on in all_on mode."""
        controller = HeatingController(
            basic_config, started_at=NOW, status=ControllerStatus.NORMAL
        )
        controller.mode = OperationMode.ALL_ON

        actions = controller.evaluate(now=datetime.now(UTC)).valve_actions

        assert actions["living_room"] == ZoneAction.TURN_ON
        assert actions["bedroom"] == ZoneAction.TURN_ON

    def test_valve_stays_on(self, basic_config: ControllerConfig) -> None:
        """Test valve that's already on stays on."""
        controller = HeatingController(
            basic_config, started_at=NOW, status=ControllerStatus.NORMAL
        )
        controller.mode = OperationMode.ALL_ON

        # Simulate valve already being on (as if previously executed)
        zone_state = controller.get_zone_state("living_room")
        assert zone_state is not None
        zone_state.valve_state = ValveState.ON

        # Evaluation with valve already on should stay on
        actions = controller.evaluate(now=datetime.now(UTC)).valve_actions

        assert actions["living_room"] == ZoneAction.STAY_ON


class TestEvaluateZonesAllOffMode:
    """Test evaluate_zones in all_off mode."""

    def test_all_valves_stay_off(self, basic_config: ControllerConfig) -> None:
        """Test all valves stay off in all_off mode."""
        controller = HeatingController(
            basic_config, started_at=NOW, status=ControllerStatus.NORMAL
        )
        controller.mode = OperationMode.ALL_OFF

        actions = controller.evaluate(now=datetime.now(UTC)).valve_actions

        assert actions["living_room"] == ZoneAction.STAY_OFF
        assert actions["bedroom"] == ZoneAction.STAY_OFF


class TestEvaluateZonesFlushMode:
    """Test evaluate_zones in flush mode."""

    def test_all_valves_turn_on(self, basic_config: ControllerConfig) -> None:
        """Test all valves turn on in flush mode."""
        controller = HeatingController(
            basic_config, started_at=NOW, status=ControllerStatus.NORMAL
        )
        controller.mode = OperationMode.FLUSH

        actions = controller.evaluate(now=datetime.now(UTC)).valve_actions

        assert actions["living_room"] == ZoneAction.TURN_ON
        assert actions["bedroom"] == ZoneAction.TURN_ON


class TestEvaluateZonesOffMode:
    """Test evaluate_zones in off mode."""

    def test_no_actions_returned(self, basic_config: ControllerConfig) -> None:
        """Test off mode returns no actions - no state detection, no changes."""
        controller = HeatingController(
            basic_config, started_at=NOW, status=ControllerStatus.NORMAL
        )

        # Simulate valve already being on (as if previously executed in all_on mode)
        zone_state = controller.get_zone_state("living_room")
        assert zone_state is not None
        zone_state.valve_state = ValveState.ON

        # Switch to off
        controller.mode = OperationMode.OFF
        actions = controller.evaluate(now=datetime.now(UTC)).valve_actions

        # Off mode returns empty actions
        assert actions == {}


class TestEvaluateInitializing:
    """Test evaluate while the controller is initializing."""

    def test_no_actions_returned(self, basic_config: ControllerConfig) -> None:
        """Test initializing returns no actions, even with a zone demanding heat."""
        controller = HeatingController(basic_config, started_at=NOW)
        setup_zone_pid(controller, "living_room", 20.0, 60.0)
        setup_zone_historical(
            controller,
            "living_room",
            valve_position=1.0,
            window=False,
        )
        controller.get_zone_runtime("living_room").update_requested_duration(7200)

        actions = controller.evaluate(now=datetime.now(UTC))

        assert actions == ControllerActions()


class TestEvaluateFailSafe:
    """Test evaluate while the controller is in fail-safe."""

    @pytest.mark.parametrize(
        "mode",
        [
            OperationMode.HEAT,
            OperationMode.FLUSH,
            OperationMode.CYCLE,
            OperationMode.ALL_ON,
            OperationMode.ALL_OFF,
        ],
    )
    def test_closes_valves_and_clears_requests(
        self, basic_config: ControllerConfig, mode: OperationMode
    ) -> None:
        """Test fail-safe closes open valves and turns off every request."""
        controller = HeatingController(
            basic_config, started_at=NOW, status=ControllerStatus.NORMAL
        )

        # Set up a zone that is open, flowing and heating
        setup_zone_pid(controller, "living_room", 20.0, 60.0)
        setup_zone_historical(
            controller,
            "living_room",
            valve_position=1.0,
            window=False,
        )
        runtime = controller.get_zone_runtime("living_room")
        runtime.update_requested_duration(7200)
        runtime.state.valve_state = ValveState.ON
        controller.get_zone_state("bedroom").valve_state = ValveState.OFF
        assert controller.evaluate(now=datetime.now(UTC)).heat_request is True

        controller.mode = mode
        controller.state.status = ControllerStatus.FAIL_SAFE

        actions = controller.evaluate(now=datetime.now(UTC))

        assert actions.valve_actions == {
            "living_room": ZoneAction.TURN_OFF,
            "bedroom": ZoneAction.STAY_OFF,
        }
        assert actions.pump_request is False
        assert actions.heat_request is False
        assert actions.flush_request is False

    def test_off_mode_returns_no_actions(self, basic_config: ControllerConfig) -> None:
        """Test off mode takes no actions even in fail-safe."""
        controller = HeatingController(
            basic_config, started_at=NOW, status=ControllerStatus.FAIL_SAFE
        )
        controller.mode = OperationMode.OFF

        actions = controller.evaluate(now=datetime.now(UTC))

        assert actions.valve_actions == {}
        assert actions.pump_request is None
        assert actions.heat_request is None


class TestEvaluateZoneFailSafe:
    """Test evaluate with a single zone in fail-safe."""

    @pytest.mark.parametrize(
        ("valve_state", "expected"),
        [
            (ValveState.ON, ZoneAction.TURN_OFF),
            (ValveState.UNKNOWN, ZoneAction.TURN_OFF),
            (ValveState.UNAVAILABLE, ZoneAction.TURN_OFF),
            (ValveState.OFF, ZoneAction.STAY_OFF),
        ],
    )
    @pytest.mark.parametrize(
        "mode",
        [
            OperationMode.HEAT,
            OperationMode.FLUSH,
            OperationMode.CYCLE,
            OperationMode.ALL_ON,
            OperationMode.ALL_OFF,
        ],
    )
    def test_failed_zone_valve_forced_closed(
        self,
        basic_config: ControllerConfig,
        mode: OperationMode,
        valve_state: ValveState,
        expected: ZoneAction,
    ) -> None:
        """Test a failed zone's valve is closed whatever the mode decides."""
        controller = HeatingController(
            basic_config, started_at=NOW, status=ControllerStatus.DEGRADED
        )
        controller.mode = mode
        zone_state = controller.get_zone_state("living_room")
        zone_state.zone_status = ZoneStatus.FAIL_SAFE
        zone_state.valve_state = valve_state

        actions = controller.evaluate(now=NOW).valve_actions

        assert actions["living_room"] == expected

    def test_off_mode_leaves_failed_zone_alone(
        self, basic_config: ControllerConfig
    ) -> None:
        """Test off mode takes no action for a failed zone."""
        controller = HeatingController(
            basic_config, started_at=NOW, status=ControllerStatus.DEGRADED
        )
        controller.mode = OperationMode.OFF
        zone_state = controller.get_zone_state("living_room")
        zone_state.zone_status = ZoneStatus.FAIL_SAFE
        zone_state.valve_state = ValveState.ON

        assert controller.evaluate(now=NOW).valve_actions == {}


class TestEvaluateZonesCycleMode:
    """Test evaluate_zones in cycle mode."""

    def test_cycle_mode_hour_0_all_off(self, basic_config: ControllerConfig) -> None:
        """Test all zones off during rest hour (hour 0)."""
        controller = HeatingController(
            basic_config, started_at=NOW, status=ControllerStatus.NORMAL
        )
        controller.mode = OperationMode.CYCLE

        # Pass time directly - no mocking needed with new architecture
        now = datetime(2024, 1, 15, 0, 30, 0, tzinfo=UTC)
        actions = controller.evaluate(now=now).valve_actions

        assert actions["living_room"] == ZoneAction.STAY_OFF
        assert actions["bedroom"] == ZoneAction.STAY_OFF

    def test_cycle_mode_first_zone_active(self, basic_config: ControllerConfig) -> None:
        """Test first zone active during hour 1."""
        controller = HeatingController(
            basic_config, started_at=NOW, status=ControllerStatus.NORMAL
        )
        controller.mode = OperationMode.CYCLE

        # Pass time directly - no mocking needed with new architecture
        now = datetime(2024, 1, 15, 1, 30, 0, tzinfo=UTC)
        actions = controller.evaluate(now=now).valve_actions

        # First zone should be on, second should be off
        assert actions["living_room"] == ZoneAction.TURN_ON
        assert actions["bedroom"] == ZoneAction.STAY_OFF

    def test_cycle_mode_second_zone_active(
        self, basic_config: ControllerConfig
    ) -> None:
        """Test second zone active during hour 2."""
        controller = HeatingController(
            basic_config, started_at=NOW, status=ControllerStatus.NORMAL
        )
        controller.mode = OperationMode.CYCLE

        # Pass time directly - no mocking needed with new architecture
        now = datetime(2024, 1, 15, 2, 30, 0, tzinfo=UTC)
        actions = controller.evaluate(now=now).valve_actions

        # Second zone should be on
        assert actions["living_room"] == ZoneAction.STAY_OFF
        assert actions["bedroom"] == ZoneAction.TURN_ON


class TestZoneConfig:
    """Test ZoneConfig dataclass."""

    def test_default_values(self) -> None:
        """Test default values are set correctly."""
        config = ZoneConfig(
            zone_id="test",
            name="Test Zone",
            temp_sensor="sensor.test_temp",
            valve_switch="switch.test_valve",
        )
        assert config.circuit_type == CircuitType.REGULAR
        assert config.setpoint_min == DEFAULT_SETPOINT["min"]
        assert config.setpoint_max == DEFAULT_SETPOINT["max"]
        assert config.setpoint_default == DEFAULT_SETPOINT["default"]
        assert config.kp == DEFAULT_PID["kp"]
        assert config.ki == DEFAULT_PID["ki"]

    def test_flush_circuit(self) -> None:
        """Test flush circuit configuration."""
        config = ZoneConfig(
            zone_id="bathroom",
            name="Bathroom",
            temp_sensor="sensor.bathroom_temp",
            valve_switch="switch.bathroom_valve",
            circuit_type=CircuitType.FLUSH,
        )
        assert config.circuit_type == CircuitType.FLUSH


class TestControllerConfig:
    """Test ControllerConfig dataclass."""

    def test_minimal_config(self) -> None:
        """Test minimal configuration."""
        config = ControllerConfig(
            controller_id="heating",
            name="Heating",
        )
        assert config.dhw_active_entity is None
        assert config.summer_mode_entity is None
        assert len(config.zones) == 0

    def test_with_optional_entities(self) -> None:
        """Test configuration with optional entities."""
        config = ControllerConfig(
            controller_id="heating",
            name="Heating",
            dhw_active_entity="binary_sensor.dhw",
            summer_mode_entity="select.summer",
        )
        assert config.dhw_active_entity == "binary_sensor.dhw"
        assert config.summer_mode_entity == "select.summer"
