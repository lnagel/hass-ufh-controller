"""Unit tests for flow-rate-aware zone scheduling."""

from __future__ import annotations

import pytest

from custom_components.ufh_controller.const import ValveState
from custom_components.ufh_controller.core.pid import PIDController
from custom_components.ufh_controller.core.scheduler import (
    aggregate_flow,
    apply_flow_constraint,
)
from custom_components.ufh_controller.core.zone import (
    ZoneAction,
    ZoneConfig,
    ZoneRuntime,
    ZoneState,
)


def _make_runtime(
    zone_id: str,
    *,
    nominal_flow_rate: float | None = 2.0,
    requested_duration: float = 3600.0,
    used_duration: float = 0.0,
    valve_state: ValveState = ValveState.OFF,
) -> ZoneRuntime:
    """Create a minimal ZoneRuntime for scheduler tests."""
    config = ZoneConfig(
        zone_id=zone_id,
        name=f"Zone {zone_id}",
        temp_sensor=f"sensor.{zone_id}_temp",
        valve_switch=f"switch.{zone_id}_valve",
        nominal_flow_rate=nominal_flow_rate,
    )
    pid = PIDController(kp=config.kp, ki=config.ki, kd=config.kd)
    state = ZoneState(zone_id=zone_id, valve_state=valve_state)
    state.requested_duration = requested_duration
    state.used_duration = used_duration
    return ZoneRuntime(config=config, pid=pid, state=state)


class TestMaxFlowEnforcement:
    """Tests for max-flow constraint in apply_flow_constraint."""

    def test_turn_on_without_flow_rate_passes_unconstrained(self) -> None:
        """Zones with no nominal_flow_rate are not constrained by max flow."""
        zones = {
            "z0": _make_runtime("z0", nominal_flow_rate=None),
            "z1": _make_runtime("z1", nominal_flow_rate=2.0),
        }
        actions = {"z0": ZoneAction.TURN_ON, "z1": ZoneAction.TURN_ON}

        result = apply_flow_constraint(actions, zones, optimal_flow_rate_max=2.0)

        # z0 passes through (no flow rate), z1 fits within budget
        assert result["z0"] == ZoneAction.TURN_ON
        assert result["z1"] == ZoneAction.TURN_ON

    def test_single_zone_exceeding_max_never_starved(self) -> None:
        """A single zone that exceeds max still turns on (never starve)."""
        zones = {"z0": _make_runtime("z0", nominal_flow_rate=5.0)}
        actions = {"z0": ZoneAction.TURN_ON}

        result = apply_flow_constraint(actions, zones, optimal_flow_rate_max=3.0)

        assert result["z0"] == ZoneAction.TURN_ON

    def test_second_zone_demoted_when_exceeding_max(self) -> None:
        """Second TURN_ON zone demoted when it would exceed max."""
        zones = {
            "z0": _make_runtime("z0", nominal_flow_rate=2.0, requested_duration=3600),
            "z1": _make_runtime("z1", nominal_flow_rate=2.0, requested_duration=1800),
        }
        actions = {"z0": ZoneAction.TURN_ON, "z1": ZoneAction.TURN_ON}

        result = apply_flow_constraint(actions, zones, optimal_flow_rate_max=3.0)

        # z0 has higher remaining quota, gets priority; z1 demoted
        assert result["z0"] == ZoneAction.TURN_ON
        assert result["z1"] == ZoneAction.STAY_OFF

    @pytest.mark.parametrize(
        "valve_state", [ValveState.UNKNOWN, ValveState.UNAVAILABLE]
    )
    @pytest.mark.parametrize(
        ("max_flow", "expected"),
        [(2.0, ZoneAction.STAY_OFF), (4.0, ZoneAction.TURN_ON)],
    )
    def test_uncertain_valve_attempted_last(
        self, valve_state: ValveState, max_flow: float, expected: ZoneAction
    ) -> None:
        """An uncertain valve only gets the flow that closed valves leave."""
        zones = {
            "z0": _make_runtime("z0", requested_duration=5000, valve_state=valve_state),
            "z1": _make_runtime("z1", requested_duration=1800),
        }
        actions = dict.fromkeys(zones, ZoneAction.TURN_ON)

        result = apply_flow_constraint(actions, zones, optimal_flow_rate_max=max_flow)

        assert result["z0"] == expected
        assert result["z1"] == ZoneAction.TURN_ON

    def test_flows_adding_up_to_max_all_admitted(self) -> None:
        """Float error must not push an exact fit over the maximum."""
        zones = {f"z{i}": _make_runtime(f"z{i}", nominal_flow_rate=2.1) for i in "012"}
        actions = dict.fromkeys(zones, ZoneAction.TURN_ON)

        result = apply_flow_constraint(actions, zones, optimal_flow_rate_max=6.3)

        assert result == actions

    def test_unrated_running_zone_prevents_never_starve(self) -> None:
        """A running zone without flow rate still counts as running."""
        zones = {
            "z0": _make_runtime(
                "z0",
                nominal_flow_rate=None,
                requested_duration=1800,
                valve_state=ValveState.ON,
            ),
            "z1": _make_runtime("z1", nominal_flow_rate=8.0),
        }
        actions = {"z0": ZoneAction.STAY_ON, "z1": ZoneAction.TURN_ON}

        result = apply_flow_constraint(actions, zones, optimal_flow_rate_max=5.0)

        assert result["z0"] == ZoneAction.STAY_ON
        assert result["z1"] == ZoneAction.STAY_OFF


def test_aggregate_flow_ignores_float_error() -> None:
    """Flows adding up exactly to a minimum must not total just below it."""
    zones = {
        "z0": _make_runtime("z0", nominal_flow_rate=0.7),
        "z1": _make_runtime("z1", nominal_flow_rate=0.1),
    }

    assert aggregate_flow(zones, zones) == 0.8
