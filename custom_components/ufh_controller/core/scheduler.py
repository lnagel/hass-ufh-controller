"""
Flow-rate-aware zone scheduling for Underfloor Heating Controller.

This module provides post-processing of zone actions to constrain aggregate
flow rate within configured bounds. It is called in heat mode on the regular
zone actions, before flush circuits are evaluated.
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


def _enforce_max_flow(
    result: dict[str, ZoneAction],
    zones: dict[str, ZoneRuntime],
    max_flow: float,
) -> None:
    """Demote TURN_ON candidates that would exceed max aggregate flow (in-place)."""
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

    if not candidates:
        return

    # Sort by remaining quota descending (front-load high-demand zones)
    candidates.sort(key=lambda c: c[1], reverse=True)

    for zone_id, _remaining_quota, flow_rate in candidates:
        # With no other zone running, a single zone is never starved
        if round(committed_flow + flow_rate, 3) <= max_flow or not any_running:
            committed_flow += flow_rate
            any_running = True
        else:
            result[zone_id] = ZoneAction.STAY_OFF


def apply_flow_constraint(
    desired_actions: dict[str, ZoneAction],
    zones: dict[str, ZoneRuntime],
    optimal_flow_rate_min: float | None,
    optimal_flow_rate_max: float | None,
) -> dict[str, ZoneAction]:
    """
    Constrain zone TURN_ON actions to keep aggregate flow within bounds.

    Max-flow: Zones already ON (STAY_ON) are committed and cannot be preempted.
    TURN_ON candidates are sorted by remaining quota descending (front-loading:
    zones needing the most time get priority). Zones without a nominal_flow_rate
    pass through unconstrained.

    If a single zone's flow exceeds remaining capacity and no other zones are
    running, it turns on anyway (never starve a zone).

    Min-flow: After max-flow admission, if total prospective flow (STAY_ON +
    admitted TURN_ON) is below the minimum, all TURN_ON are demoted to STAY_OFF.
    Opening valves when the boiler won't fire (insufficient flow) is wasteful.
    If a prospective zone has no nominal_flow_rate the total is unknown, and
    nothing is demoted.

    Args:
        desired_actions: Zone ID → ZoneAction from evaluate_zone().
        zones: Zone ID → ZoneRuntime for flow rate and state lookup.
        optimal_flow_rate_min: Lower bound on aggregate flow (L/min).
        optimal_flow_rate_max: Upper bound on aggregate flow (L/min).

    Returns:
        Updated actions dict with some TURN_ON demoted to STAY_OFF.

    """
    result = dict(desired_actions)

    if optimal_flow_rate_max is not None:
        _enforce_max_flow(result, zones, optimal_flow_rate_max)

    # Min-flow: if total prospective flow < min, don't open new zones.
    # Boiler won't fire with insufficient flow — opening valves is wasteful.
    if optimal_flow_rate_min is not None:
        total_flow = aggregate_flow(
            (
                zid
                for zid, action in result.items()
                if action in (ZoneAction.TURN_ON, ZoneAction.STAY_ON)
            ),
            zones,
        )
        if total_flow is not None and total_flow < optimal_flow_rate_min:
            result = {
                zid: (ZoneAction.STAY_OFF if a == ZoneAction.TURN_ON else a)
                for zid, a in result.items()
            }

    return result
