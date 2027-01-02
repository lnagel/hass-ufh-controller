"""
Tests for coordinator external state change tracking.

Verifies that the coordinator properly tracks expected states for entities it
controls and triggers refreshes when external changes occur.
"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant, ServiceCall
from pytest_homeassistant.common import MockConfigEntry, async_mock_service

from custom_components.ufh_controller.const import (
    FAIL_SAFE_TIMEOUT,
    OperationMode,
    SummerMode,
)
from custom_components.ufh_controller.coordinator import (
    UFHControllerDataUpdateCoordinator,
)


@pytest.mark.parametrize(
    ("entity_id", "initial_state", "new_state"),
    [
        ("binary_sensor.dhw_active", "off", "on"),
        ("switch.pump_request", "off", "on"),
        ("switch.heat_request", "off", "on"),
        ("select.summer_mode", "winter", "summer"),
        ("switch.zone1_valve", "off", "on"),
    ],
)
async def test_external_state_change_triggers_refresh(
    hass: HomeAssistant,
    mock_config_entry_all_entities: MockConfigEntry,
    entity_id: str,
    initial_state: str,
    new_state: str,
) -> None:
    """
    Test that external entity state changes trigger coordinator refresh.

    Any state change to a monitored entity that doesn't match a coordinator-set
    expectation should trigger a refresh to pick up the new state.
    """
    mock_config_entry_all_entities.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry_all_entities.entry_id)
    await hass.async_block_till_done()

    coordinator = mock_config_entry_all_entities.runtime_data.coordinator

    hass.states.async_set(entity_id, initial_state)
    await hass.async_block_till_done()

    with patch.object(
        coordinator, "async_request_refresh", new_callable=AsyncMock
    ) as mock_refresh:
        hass.states.async_set(entity_id, new_state)
        await hass.async_block_till_done()

        mock_refresh.assert_called_once()


@pytest.mark.parametrize(
    ("entity_id", "expected_state"),
    [
        ("switch.pump_request", "on"),
        ("switch.heat_request", "on"),
        ("switch.zone1_valve", "on"),
    ],
)
async def test_self_initiated_change_no_extra_refresh(
    hass: HomeAssistant,
    mock_config_entry_all_entities: MockConfigEntry,
    entity_id: str,
    expected_state: str,
) -> None:
    """
    Test that self-initiated changes don't trigger extra refresh.

    When the coordinator sets an expected state before calling a service,
    the resulting state change event should be recognized as self-initiated.
    """
    mock_config_entry_all_entities.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry_all_entities.entry_id)
    await hass.async_block_till_done()

    coordinator = mock_config_entry_all_entities.runtime_data.coordinator

    hass.states.async_set(entity_id, "off")
    await hass.async_block_till_done()

    # Simulate coordinator setting expected state before service call
    coordinator._entities_expected_states[entity_id] = expected_state

    with patch.object(
        coordinator, "async_request_refresh", new_callable=AsyncMock
    ) as mock_refresh:
        hass.states.async_set(entity_id, expected_state)
        await hass.async_block_till_done()

        mock_refresh.assert_not_called()
        assert coordinator._entities_expected_states.get(entity_id) is None


async def test_entity_removed_no_refresh(
    hass: HomeAssistant,
    mock_config_entry_all_entities: MockConfigEntry,
) -> None:
    """Test that entity removal (new_state=None) does not trigger refresh."""
    mock_config_entry_all_entities.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry_all_entities.entry_id)
    await hass.async_block_till_done()

    coordinator = mock_config_entry_all_entities.runtime_data.coordinator

    hass.states.async_set("switch.heat_request", "off")
    await hass.async_block_till_done()

    with patch.object(
        coordinator, "async_request_refresh", new_callable=AsyncMock
    ) as mock_refresh:
        hass.states.async_remove("switch.heat_request")
        await hass.async_block_till_done()

        mock_refresh.assert_not_called()


async def test_fail_safe_sets_expected_state_for_summer_mode(
    hass: HomeAssistant,
    mock_config_entry_all_entities: MockConfigEntry,
) -> None:
    """
    Test that fail-safe actions set expected state for summer mode.

    During fail-safe in heat mode, the coordinator resets summer mode to 'auto'.
    The expected state must be set so this self-initiated change isn't treated
    as external.
    """
    mock_config_entry_all_entities.add_to_hass(hass)
    hass.states.async_set("sensor.zone1_temp", "unavailable")
    hass.states.async_set("switch.zone1_valve", "on")
    hass.states.async_set("select.summer_mode", "winter")

    # Register services needed by fail-safe actions
    hass.services.async_register("switch", "turn_off", AsyncMock())
    hass.services.async_register("switch", "turn_on", AsyncMock())
    hass.services.async_register("select", "select_option", AsyncMock())

    coordinator = UFHControllerDataUpdateCoordinator(
        hass, mock_config_entry_all_entities
    )

    # The only zone has been failing for longer than the fail-safe timeout
    zone1 = coordinator.controller.get_zone_runtime("zone1")
    zone1.state.last_successful_update = datetime.now(UTC) - timedelta(
        seconds=FAIL_SAFE_TIMEOUT + 60
    )

    mock_recorder = MagicMock()
    mock_recorder.async_add_executor_job = AsyncMock(return_value={})

    with patch(
        "homeassistant.components.recorder.get_instance",
        return_value=mock_recorder,
    ):
        await coordinator.async_refresh()

    assert (
        coordinator._entities_expected_states.get("select.summer_mode")
        == SummerMode.AUTO
    )


async def test_dhw_off_transition_sets_flush_until_when_enabled(
    hass: HomeAssistant,
    mock_config_entry_all_entities: MockConfigEntry,
) -> None:
    """
    Test that DHW OFF transition sets flush_until when flush is enabled.

    When DHW transitions from on to off and flush is enabled with a non-zero
    flush_duration, the coordinator should set flush_until to schedule the
    post-DHW flush period.
    """
    mock_config_entry_all_entities.add_to_hass(hass)
    hass.states.async_set("sensor.zone1_temp", "20.5")

    await hass.config_entries.async_setup(mock_config_entry_all_entities.entry_id)
    await hass.async_block_till_done()

    coordinator = mock_config_entry_all_entities.runtime_data.coordinator

    # Enable flush mode
    coordinator._controller.state.flush_enabled = True

    # Simulate DHW being on (previous state)
    hass.states.async_set("binary_sensor.dhw_active", "on")
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    # Verify flush_until is not set while DHW is active
    assert coordinator._controller.state.flush_until is None

    # Transition DHW to off
    hass.states.async_set("binary_sensor.dhw_active", "off")
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    # flush_until should now be set (post-DHW flush period started)
    assert coordinator._controller.state.flush_until is not None


async def test_off_mode_skips_heat_request_and_summer_mode(
    hass: HomeAssistant,
    mock_config_entry_with_heat_request: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that OFF mode skips heat request and summer mode execution."""
    freezer.move_to("2026-01-14 02:00:00+00:00")

    mock_config_entry_with_heat_request.add_to_hass(hass)
    hass.states.async_set("sensor.zone1_temp", "20.0")
    hass.states.async_set("switch.zone1_valve", "off")
    hass.states.async_set("switch.heat_request", "on")

    switch_calls: list[tuple[str, str]] = []

    async def track_switch_call(call: ServiceCall) -> None:
        switch_calls.append((call.service, call.data.get("entity_id", "")))

    hass.services.async_register("switch", "turn_on", track_switch_call)
    hass.services.async_register("switch", "turn_off", track_switch_call)

    coordinator = UFHControllerDataUpdateCoordinator(
        hass, mock_config_entry_with_heat_request
    )
    coordinator._controller.mode = OperationMode.OFF

    mock_recorder = MagicMock()
    mock_recorder.async_add_executor_job = AsyncMock(return_value={})

    with patch(
        "homeassistant.components.recorder.get_instance",
        return_value=mock_recorder,
    ):
        await coordinator.async_refresh()

    # OFF mode returns heat_request=None, so no switch calls should be made
    assert switch_calls == []


async def test_undelivered_heat_lowers_integral_at_period_end(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A zone told to heat whose valve never opens is back-calculated."""
    mock_config_entry.add_to_hass(hass)
    hass.states.async_set("sensor.zone1_temp", "20.0")
    hass.states.async_set("switch.zone1_valve", "off")
    async_mock_service(hass, "switch", "turn_on")
    coordinator = UFHControllerDataUpdateCoordinator(hass, mock_config_entry)
    runtime = coordinator.controller.get_zone_runtime("zone1")

    freezer.move_to("2026-01-14 02:00:30+00:00")
    await coordinator.async_refresh()

    assert runtime.pid.state is not None
    runtime.pid.set_state(replace(runtime.pid.state, integral=30.0))
    freezer.move_to("2026-01-14 04:00:30+00:00")
    await coordinator.async_refresh()

    # 30 - 0.00002 * 50 * 7200, plus 0.12 from the refresh itself
    assert runtime.pid.state.integral == pytest.approx(22.92, abs=0.05)
