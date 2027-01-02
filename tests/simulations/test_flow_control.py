"""
Tests for flow control + back-calculation anti-windup interaction.

Scenario: 5 zones x 2 L/min each, boiler requires min 2 max 3 zones open.
Flow constraints create contention — zones compete for 3 simultaneous slots.
Deferred zones accumulate PID integral without receiving heat.
Back-calculation should correct their integrals at period boundaries.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .conftest import (
    ROOM_ARCHETYPES,
    ZoneSpec,
    assert_integral_bounded,
    assert_integral_converged,
    assert_integral_stable,
    assert_stable_temperature,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from .conftest import SimulationHarness
    from .harness import HeatingController

WELL_INSULATED = ROOM_ARCHETYPES["well_insulated"]


def _make_flow_specs(
    outdoor_temps: list[float],
    *,
    kp: float = 30.0,
    setpoint: float = 21.0,
    flow_rate: float = 2.0,
) -> list[ZoneSpec]:
    """Build 5-zone specs with equal flow rates and varying outdoor temps."""
    return [
        ZoneSpec(
            zone_id=f"z{i}",
            room=WELL_INSULATED,
            outdoor_temp=t_out,
            initial_temp=t_out + 2.0,
            setpoint=setpoint,
            kp=kp,
            ki=0.001,
            nominal_flow_rate=flow_rate,
        )
        for i, t_out in enumerate(outdoor_temps)
    ]


class TestFlowControl:
    """Verify flow-constrained scheduling with back-calculation anti-windup."""

    def test_flow_limited_zones_reach_setpoint(
        self,
        make_multi_zone_system: Callable[
            ..., tuple[SimulationHarness, HeatingController, list[str]]
        ],
    ) -> None:
        """All 5 zones reach setpoint despite only 3 firing at a time."""
        specs = _make_flow_specs([5.0, 10.0, 12.0, 15.0, 18.0])
        harness, _controller, zone_ids = make_multi_zone_system(
            specs,
            optimal_flow_rate_min=4.0,
            optimal_flow_rate_max=6.0,
        )

        log = harness.run(72 * 3600)

        for zid in zone_ids:
            assert_stable_temperature(log, zid, 21.0, tolerance=1.0, after_hours=48)
            assert_integral_bounded(log, zid, lo=0.0, hi=100.0)

    def test_flow_limited_integral_stays_reasonable(
        self,
        make_multi_zone_system: Callable[
            ..., tuple[SimulationHarness, HeatingController, list[str]]
        ],
    ) -> None:
        """Integral doesn't ratchet to clamp for deferred zones (uniform demand)."""
        # All zones identical outdoor temp → equal theoretical duty ~11.2%
        specs = _make_flow_specs([15.0, 15.0, 15.0, 15.0, 15.0])
        harness, _controller, zone_ids = make_multi_zone_system(
            specs,
            optimal_flow_rate_min=4.0,
            optimal_flow_rate_max=6.0,
        )

        log = harness.run(72 * 3600)

        for zid in zone_ids:
            assert_integral_converged(log, zid, max_value=30.0, after_hours=36)
            assert_integral_stable(log, zid, after_hours=36, max_drift=10.0)

    def test_flow_limited_fair_allocation(
        self,
        make_multi_zone_system: Callable[
            ..., tuple[SimulationHarness, HeatingController, list[str]]
        ],
    ) -> None:
        """Zones with higher demand get proportionally more runtime."""
        outdoor_temps = [0.0, 5.0, 10.0, 15.0, 18.0]
        specs = _make_flow_specs(outdoor_temps)
        harness, _controller, zone_ids = make_multi_zone_system(
            specs,
            optimal_flow_rate_min=4.0,
            optimal_flow_rate_max=6.0,
        )

        log = harness.run(72 * 3600)

        # Sum the logged used_duration per zone after the first day
        used_durations: dict[str, float] = {}
        for zid in zone_ids:
            entries = log.zone_entries_after(zid, 24 * 3600)
            used_durations[zid] = sum(e.used_duration for e in entries)

        # Highest demand zone (outdoor=0) should have most used_duration
        assert used_durations["z0"] > used_durations["z4"], (
            f"Highest demand zone z0 ({used_durations['z0']:.0f}s) should "
            f"exceed lowest demand z4 ({used_durations['z4']:.0f}s)"
        )

        # Temperature ordering: colder outdoor → lower room temp (harder to heat)
        avg_temps: dict[str, float] = {}
        for zid in zone_ids:
            entries = log.zone_entries_after(zid, 48 * 3600)
            avg_temps[zid] = sum(e.room_temp for e in entries) / len(entries)

        # All zones should be within reasonable range of setpoint
        for zid in zone_ids:
            assert abs(avg_temps[zid] - 21.0) <= 1.5, (
                f"{zid}: avg temp {avg_temps[zid]:.2f}°C too far from 21°C"
            )

    def test_heat_request_requires_min_flow(
        self,
        make_multi_zone_system: Callable[
            ..., tuple[SimulationHarness, HeatingController, list[str]]
        ],
    ) -> None:
        """
        Single high-demand zone flows below the minimum; heat never fires.

        The valve opens and flow is established, but 2 L/min is below the
        4 L/min minimum, so heat_request stays False.
        """
        # One high-demand zone, four low-demand zones (outdoor >= setpoint)
        specs = _make_flow_specs([0.0, 22.0, 22.0, 22.0, 22.0])
        harness, _controller, _zone_ids = make_multi_zone_system(
            specs,
            optimal_flow_rate_min=4.0,
            optimal_flow_rate_max=6.0,
        )

        log = harness.run(24 * 3600)

        # z0 should flow on latent heat
        z0_entries = log.zone_entries_after("z0", 1 * 3600)
        assert any(e.flow for e in z0_entries), "z0 should open below the minimum"

        # heat_request should never be True (flow below the minimum)
        heat_by_time: dict[float, bool | None] = {}
        for e in log.entries:
            heat_by_time[e.time] = e.heat_request
        heat_true_count = sum(1 for hr in heat_by_time.values() if hr is True)
        assert heat_true_count == 0, (
            f"heat_request was True {heat_true_count} times — "
            "should never fire below the minimum flow"
        )
