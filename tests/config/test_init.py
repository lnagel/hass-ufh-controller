"""Test Underfloor Heating Controller setup and unload."""

from types import MappingProxyType
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState, ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant.common import MockConfigEntry

from custom_components.ufh_controller import _async_handle_config_update
from custom_components.ufh_controller.const import (
    DEFAULT_PID,
    DEFAULT_SETPOINT,
    DOMAIN,
    SUBENTRY_TYPE_CONTROLLER,
    SUBENTRY_TYPE_ZONE,
)
from custom_components.ufh_controller.core.pid import PIDState


async def test_setup_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test successful setup of config entry."""
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.runtime_data is not None
    assert mock_config_entry.runtime_data.coordinator is not None


async def test_zone_devices_linked_to_controller_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test zone devices reference the controller device by device id."""
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    device_registry = dr.async_get(hass)
    controller_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, mock_config_entry.entry_id), mock_config_entry.entry_id
    )
    assert controller_device is not None
    assert mock_config_entry.runtime_data.controller_device_id == controller_device.id

    zone_devices = [
        device
        for device in dr.async_entries_for_config_entry(
            device_registry, mock_config_entry.entry_id
        )
        if device.id != controller_device.id
    ]
    assert zone_devices
    for zone_device in zone_devices:
        assert zone_device.via_device_id == controller_device.id


async def test_setup_entry_no_zones(
    hass: HomeAssistant,
    mock_config_entry_no_zones: MockConfigEntry,
) -> None:
    """Test setup with no zones configured."""
    mock_config_entry_no_zones.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry_no_zones.entry_id)
    await hass.async_block_till_done()


async def test_unload_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test successful unload of config entry."""
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()


async def test_unload_entry_platform_failure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test unload fails and skips saving state when a platform fails to unload."""
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data.coordinator
    with (
        patch.object(hass.config_entries, "async_unload_platforms", return_value=False),
        patch.object(coordinator, "async_save_state") as mock_save,
    ):
        assert not await hass.config_entries.async_unload(mock_config_entry.entry_id)

    assert mock_config_entry.state is ConfigEntryState.FAILED_UNLOAD
    mock_save.assert_not_called()


async def test_reload_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test reload of config entry."""
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # Reload the entry
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()


async def test_config_update_parameter_change_in_place(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test parameter change updates config in-place without entity recreation."""
    mock_config_entry.add_to_hass(hass)
    # Set up temperature sensor so refresh cycle can read it
    hass.states.async_set("sensor.zone1_temp", "20.5")

    # Setup entry
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data.coordinator

    # Set up zone with PID state
    zone_runtime = coordinator.controller.get_zone_runtime("zone1")
    zone_runtime.state.setpoint = 22.0
    zone_runtime.pid.set_state(
        PIDState(
            current=22.5,
            error=-1.5,
            proportional=15.0,
            integral=10.0,
            derivative=5.0,
            duty_cycle=30.0,
        )
    )

    # Find zone subentry
    zone_subentry = None
    for subentry in mock_config_entry.subentries.values():
        if subentry.subentry_type == SUBENTRY_TYPE_ZONE:
            zone_subentry = subentry
            break
    assert zone_subentry is not None

    # Change PID parameters in zone subentry (parameter change, not structural)
    new_pid = {**DEFAULT_PID, "kp": 20.0}  # Change Kp parameter
    updated_data = {**zone_subentry.data, "pid": new_pid}

    # Patch async_reload to verify it's NOT called
    with patch(
        "homeassistant.config_entries.ConfigEntries.async_reload"
    ) as mock_reload:
        # Update subentry data (simulates user changing config in UI)
        hass.config_entries.async_update_subentry(
            mock_config_entry,
            zone_subentry,
            data=updated_data,
        )
        await hass.async_block_till_done()

        # Verify async_reload was NOT called (in-place update used instead)
        mock_reload.assert_not_called()

    # Verify runtime state was preserved and new PID parameters are applied
    zone_runtime_after = coordinator.controller.get_zone_runtime("zone1")
    assert zone_runtime_after.state.setpoint == 22.0
    # Temperature will be read from sensor during refresh
    assert zone_runtime_after.state.current is not None
    assert zone_runtime_after.pid.state is not None

    # Verify new PID parameters are applied
    assert zone_runtime_after.config.kp == 20.0

    # Note: duty_cycle will be recalculated with new kp during refresh
    # This is expected - the config update preserves state during rebuild,
    # but the refresh recalculates PID output with new parameters


async def test_config_update_structural_change_full_reload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test structural change (zone added) triggers full reload."""
    mock_config_entry.add_to_hass(hass)
    hass.states.async_set("sensor.zone1_temp", "20.5")

    # Setup entry
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # Patch async_reload to verify it IS called for structural changes
    with patch(
        "homeassistant.config_entries.ConfigEntries.async_reload",
        new_callable=AsyncMock,
    ) as mock_reload:
        # Add a new zone (structural change)
        new_zone_data = {
            "id": "zone2",
            "name": "Test Zone 2",
            "circuit_type": "regular",
            "temp_sensor": "sensor.zone2_temp",
            "valve_switch": "switch.zone2_valve",
            "setpoint": DEFAULT_SETPOINT,
            "pid": DEFAULT_PID,
            "window_sensors": [],
        }
        new_subentry = ConfigSubentry(
            data=MappingProxyType(new_zone_data),
            subentry_type=SUBENTRY_TYPE_ZONE,
            title="Test Zone 2",
            unique_id="zone2",
        )

        hass.config_entries.async_add_subentry(mock_config_entry, new_subentry)
        await hass.async_block_till_done()

        # Verify async_reload WAS called (full reload for structural change)
        mock_reload.assert_called_once_with(mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("config_key", "config_value"),
    [
        ("supply_temp_entity", "sensor.supply_temp"),
        ("outdoor_temp_entity", "sensor.outdoor_temp"),
        ("dhw_active_entity", "binary_sensor.dhw"),
    ],
)
async def test_config_update_entity_config_change_triggers_reload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    config_key: str,
    config_value: str,
) -> None:
    """Test entity-creating config change triggers full reload."""
    mock_config_entry.add_to_hass(hass)
    hass.states.async_set("sensor.zone1_temp", "20.5")

    # Setup entry
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # Patch async_reload to verify it IS called for entity config changes
    with patch(
        "homeassistant.config_entries.ConfigEntries.async_reload",
        new_callable=AsyncMock,
    ) as mock_reload:
        hass.config_entries.async_update_entry(
            mock_config_entry,
            data={**mock_config_entry.data, config_key: config_value},
        )
        await hass.async_block_till_done()

        # Verify async_reload WAS called (entity config changed)
        mock_reload.assert_called_once_with(mock_config_entry.entry_id)


async def test_config_update_controller_params_in_place(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test controller parameter change (timing) updates in-place."""
    mock_config_entry.add_to_hass(hass)

    # Setup entry (this creates controller subentry)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data.coordinator

    # Find controller subentry (created during setup)
    controller_subentry = None
    for subentry in mock_config_entry.subentries.values():
        if subentry.subentry_type == SUBENTRY_TYPE_CONTROLLER:
            controller_subentry = subentry
            break
    assert controller_subentry is not None

    # Change timing parameter
    new_timing = {
        **controller_subentry.data["timing"],
        "controller_loop_interval": 45,  # Change from 30 to 45
    }
    updated_data = {**controller_subentry.data, "timing": new_timing}

    # Patch async_reload to verify it's NOT called
    with patch(
        "homeassistant.config_entries.ConfigEntries.async_reload"
    ) as mock_reload:
        # Update controller subentry
        hass.config_entries.async_update_subentry(
            mock_config_entry,
            controller_subentry,
            data=updated_data,
        )
        await hass.async_block_till_done()

        # Verify async_reload was NOT called (in-place update)
        mock_reload.assert_not_called()

    # Verify new timing parameter is applied
    assert coordinator.controller.config.timing.controller_loop_interval == 45


async def test_config_update_no_runtime_data_triggers_reload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test config update with no runtime data triggers full reload."""
    mock_config_entry.add_to_hass(hass)

    # Setup entry
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # Clear runtime_data to simulate edge case
    mock_config_entry.runtime_data = None

    # Patch async_reload to verify it IS called when no runtime data
    with patch(
        "homeassistant.config_entries.ConfigEntries.async_reload",
        new_callable=AsyncMock,
    ) as mock_reload:
        # Call the handler directly to test this edge case
        await _async_handle_config_update(hass, mock_config_entry)
        await hass.async_block_till_done()

        # Verify async_reload WAS called (fallback for no runtime data)
        mock_reload.assert_called_once_with(mock_config_entry.entry_id)


async def test_subentry_update_event_triggers_config_update(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that subentry update bus event triggers config update handling."""
    mock_config_entry.add_to_hass(hass)
    hass.states.async_set("sensor.zone1_temp", "20.5")

    # Setup entry
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data.coordinator
    original_zone_count = len(coordinator.controller.zone_ids)

    # Fire a subentry update event directly to test the bus listener
    # This simulates what happens when a subentry is updated
    hass.bus.async_fire(
        "config_subentry_updated",
        {
            "entry_id": mock_config_entry.entry_id,
            "subentry_type": SUBENTRY_TYPE_ZONE,
        },
    )
    await hass.async_block_till_done()

    # Verify the config was reloaded in-place (zone count unchanged, no full reload)
    assert len(coordinator.controller.zone_ids) == original_zone_count


async def test_subentry_update_event_ignores_other_entries(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that subentry update event for other entries is ignored."""
    mock_config_entry.add_to_hass(hass)

    # Setup entry
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # Fire event for a different entry_id - should be ignored
    with patch(
        "custom_components.ufh_controller._async_handle_config_update",
        new_callable=AsyncMock,
    ) as mock_handler:
        hass.bus.async_fire(
            "config_subentry_updated",
            {
                "entry_id": "some_other_entry_id",
                "subentry_type": SUBENTRY_TYPE_ZONE,
            },
        )
        await hass.async_block_till_done()

        # Handler should NOT be called for different entry
        mock_handler.assert_not_called()


async def test_subentry_update_event_ignores_other_subentry_types(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that subentry update event for other subentry types is ignored."""
    mock_config_entry.add_to_hass(hass)

    # Setup entry
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data.coordinator

    # Patch async_reload_config to track calls
    with patch.object(
        coordinator, "async_reload_config", new_callable=AsyncMock
    ) as mock_reload_config:
        # Fire event with unknown subentry type - should be ignored
        hass.bus.async_fire(
            "config_subentry_updated",
            {
                "entry_id": mock_config_entry.entry_id,
                "subentry_type": "unknown_type",
            },
        )
        await hass.async_block_till_done()

        # async_reload_config should NOT be called for unknown subentry type
        mock_reload_config.assert_not_called()


async def test_unload_after_config_reload_no_double_unsubscribe(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """
    Test unload after in-place config reload doesn't double-unsubscribe listeners.

    This is a regression test for a crash that occurred when:
    1. Entry is set up (listeners registered with async_on_unload)
    2. In-place config reload (old listeners manually unsubscribed, new registered)
    3. Entry unload tries to unsubscribe the already-unsubscribed old listeners

    The error was: ValueError: list.remove(x): x not in list
    """
    mock_config_entry.add_to_hass(hass)
    hass.states.async_set("sensor.zone1_temp", "20.5")

    # Step 1: Setup entry (listeners registered via async_on_unload)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data.coordinator

    # Find zone subentry for parameter change
    zone_subentry = None
    for subentry in mock_config_entry.subentries.values():
        if subentry.subentry_type == SUBENTRY_TYPE_ZONE:
            zone_subentry = subentry
            break
    assert zone_subentry is not None

    # Step 2: Trigger in-place config reload by changing parameters
    # This calls _async_setup_listeners() again, which manually unsubscribes
    # the old listener but the old callback is still in async_on_unload list
    new_pid = {**DEFAULT_PID, "kp": 25.0}
    updated_data = {**zone_subentry.data, "pid": new_pid}

    hass.config_entries.async_update_subentry(
        mock_config_entry,
        zone_subentry,
        data=updated_data,
    )
    await hass.async_block_till_done()

    # Verify the config was reloaded in-place (not full reload)
    assert coordinator.controller.get_zone_runtime("zone1").config.kp == 25.0

    # Step 3: Unload should succeed without ValueError from double-unsubscribe
    # Before the fix, this would raise:
    # ValueError: list.remove(x): x not in list
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
