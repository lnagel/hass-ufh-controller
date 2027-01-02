"""
Flow-rate-aware zone scheduling for Underfloor Heating Controller.

This module provides post-processing of zone actions to constrain aggregate
flow rate to the configured maximum. It is called in heat mode on the actions
of all circuits, whatever their reason to open.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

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
    TURN_ON candidates are sorted by remaining quota descending (front-loading:
    zones needing the most time get priority). Zones without a nominal_flow_rate
    pass through unconstrained.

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

    # Committed flow from zones that are staying on
    any_running = any(action == ZoneAction.STAY_ON for action in result.values())
    committed_flow = 0.0
    for zone_id, action in result.items():
        if action == ZoneAction.STAY_ON:
            flow_rate = zones[zone_id].config.nominal_flow_rate
            if flow_rate is not None:
                committed_flow += flow_rate

    # Collect TURN_ON candidates that have a flow rate
    candidates: list[tuple[str, float, float]] = []
    for zone_id, action in result.items():
        if action != ZoneAction.TURN_ON:
            continue
        flow_rate = zones[zone_id].config.nominal_flow_rate
        if flow_rate is None:
            continue
        remaining_quota = (
            zones[zone_id].state.requested_duration - zones[zone_id].state.used_duration
        )
        candidates.append((zone_id, remaining_quota, flow_rate))

    # Sort by remaining quota descending (front-load high-demand zones)
    candidates.sort(key=lambda c: c[1], reverse=True)

    for zone_id, _remaining_quota, flow_rate in candidates:
        # With no other zone running, a single zone is never starved
        if (
            round(committed_flow + flow_rate, 3) <= optimal_flow_rate_max
            or not any_running
        ):
            committed_flow += flow_rate
            any_running = True
        else:
            result[zone_id] = ZoneAction.STAY_OFF

    return result
