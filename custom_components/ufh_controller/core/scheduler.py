"""
Flow-rate-aware zone scheduling for Underfloor Heating Controller.

This module provides post-processing of zone actions to constrain aggregate
flow rate to the configured maximum. It is called in heat mode on the actions
of all circuits, whatever their reason to open.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from custom_components.ufh_controller.const import ValveState

from .zone import ZoneAction, ZoneRuntime

if TYPE_CHECKING:
    from collections.abc import Iterable


def aggregate_flow(
    zone_ids: Iterable[str], zones: dict[str, ZoneRuntime]
) -> float | None:
    """Sum the zones' nominal flow rates, or None if any zone has none."""
    total = 0.0
    for zone_id in zone_ids:
        flow_rate = zones[zone_id].config.nominal_flow_rate
        if flow_rate is None:
            return None
        total += flow_rate
    return round(total, 3)


def apply_flow_constraint(
    desired_actions: dict[str, ZoneAction],
    zones: dict[str, ZoneRuntime],
    optimal_flow_rate_max: float,
) -> dict[str, ZoneAction]:
    """
    Constrain zone TURN_ON actions to keep aggregate flow within the maximum.

    Zones already ON (STAY_ON) are committed and cannot be preempted.
    Closed valves follow by remaining quota descending (front-loading: zones
    needing the most time get priority). Valves in an unknown or unavailable
    state are attempted last. Zones without a nominal_flow_rate pass through
    unconstrained.

    If a single zone's flow exceeds remaining capacity and no other zones are
    running, it turns on anyway (never starve a zone).

    Args:
        desired_actions: Zone ID → ZoneAction from evaluate_zone().
        zones: Zone ID → ZoneRuntime for flow rate and state lookup.
        optimal_flow_rate_max: Upper bound on aggregate flow (L/min).

    Returns:
        Updated actions dict with some TURN_ON demoted to STAY_OFF.

    """
    result = dict(desired_actions)
    total_flow = 0.0
    any_running = False

    def priority(zone_id: str) -> tuple[bool, bool, float]:
        """Open valves first, then closed ones by remaining quota, others last."""
        state = zones[zone_id].state
        return (
            state.valve_state != ValveState.ON,
            state.valve_state != ValveState.OFF,
            -state.remaining_duration,
        )

    for zone_id in sorted(result, key=priority):
        if result[zone_id] not in (ZoneAction.STAY_ON, ZoneAction.TURN_ON):
            continue
        flow_rate = zones[zone_id].config.nominal_flow_rate or 0.0
        exceeds_max = round(total_flow + flow_rate, 3) > optimal_flow_rate_max
        # With no other zone running, a single zone is never starved
        if (
            result[zone_id] == ZoneAction.TURN_ON
            and flow_rate
            and exceeds_max
            and any_running
        ):
            result[zone_id] = ZoneAction.STAY_OFF
        else:
            total_flow += flow_rate
            any_running = True

    return result
