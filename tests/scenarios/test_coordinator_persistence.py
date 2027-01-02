"""Tests for Underfloor Heating Controller coordinator persistence."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry

from custom_components.ufh_controller.const import (
    DEFAULT_PID,
    DEFAULT_SETPOINT,
    DEFAULT_TIMING,
    DOMAIN,
    SUBENTRY_TYPE_ZONE,
    ControllerStatus,
    OperationMode,
    ValveState,
)
from custom_components.ufh_controller.coordinator import UFHControllerStore
from custom_components.ufh_controller.core.pid import PIDState


async def test_coordinator_saves_state_on_unload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test coordinator saves state when entry is unloaded."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data.coordinator

    # Mock the save method
    with patch.object(
        coordinator, "async_save_state", new_callable=AsyncMock
    ) as mock_save:
        await hass.config_entries.async_unload(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        mock_save.assert_called_once()


async def test_coordinator_loads_stored_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test coordinator loads stored state on first update."""
    stored_data = {
        "controller": {"mode": "flush", "flush_enabled": False},
        "last_update_success_time": "2025-06-15T12:30:00+00:00",
        "zones": {
            "zone1": {
                # Full PID state to be restored
                "pid_error": 2.0,
                "pid_proportional": 30.0,
                "pid_integral": 45.5,
                "pid_derivative": 1.5,
                "duty_cycle": 55.0,
                "current": 20.8,  # EMA-filtered temperature
                "display_temp": 20.8,  # Display temperature for climate availability
                "preset_mode": "comfort",
            },
        },
    }

    # Set raw sensor to a different value to verify EMA restoration works
    hass.states.async_set("sensor.zone1_temp", "21.5")

    with patch(
        "homeassistant.helpers.storage.Store.async_load",
        return_value=stored_data,
    ):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data.coordinator

    # Check mode was restored
    assert coordinator.controller.mode == OperationMode.FLUSH

    # Check full PID state was restored (prevents sensors being unavailable)
    runtime = coordinator.controller.get_zone_runtime("zone1")
    assert runtime is not None
    assert runtime.pid.state is not None
    assert runtime.pid.state.current == 20.8
    assert runtime.pid.state.error == 2.0
    assert runtime.pid.state.proportional == 30.0
    assert runtime.pid.state.integral == 45.5
    assert runtime.pid.state.derivative == 1.5
    assert runtime.pid.state.duty_cycle == 55.0

    # Check EMA temperature was restored (value between stored and raw)
    assert runtime.state.current is not None
    assert 20.8 <= runtime.state.current <= 21.5

    # Check display temperature was restored (for climate entity availability)
    assert runtime.state.display_temp is not None

    # Check preset_mode was restored into ZoneState
    assert runtime.state.preset_mode == "comfort"


async def test_coordinator_loads_stored_state_without_pid_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test restart in heat mode when PID never ran before the save."""
    stored_data = {
        "controller": {"mode": "heat"},
        "zones": {
            "zone1": {
                "current": 20.0,
                "duty_cycle": None,
                "pid_error": None,
                "pid_proportional": None,
                "pid_integral": None,
                "pid_derivative": None,
            },
        },
    }
    hass.states.async_set("sensor.zone1_temp", "20.0")

    with patch(
        "homeassistant.helpers.storage.Store.async_load",
        return_value=stored_data,
    ):
        mock_config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data.coordinator
    runtime = coordinator.controller.get_zone_runtime("zone1")
    assert runtime.pid.state.error == pytest.approx(1.0)


async def test_coordinator_save_state_format(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test coordinator saves state in expected format."""
    hass.states.async_set("sensor.zone1_temp", "21.5")

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data.coordinator

    # Trigger refresh to set last_update_success_time
    await coordinator.async_refresh()

    # Set some state
    coordinator.controller.mode = OperationMode.CYCLE
    runtime = coordinator.controller.get_zone_runtime("zone1")
    assert runtime is not None

    # Set PID state that should be persisted
    runtime.pid.set_state(
        PIDState(
            current=21.5,
            error=1.5,
            proportional=25.0,
            integral=75.0,
            derivative=0.8,
            duty_cycle=65.0,
        )
    )

    # Set EMA-filtered temperature that should be persisted
    runtime.state.current = 21.5
    # Set display temperature that should be persisted
    runtime.state.display_temp = 21.5
    # Set preset_mode that should be persisted
    runtime.state.preset_mode = "eco"
    # Set used_duration that should be persisted
    runtime.state.used_duration = 1234.5

    # Refresh to update self.data with the new state
    await coordinator.async_refresh()

    saved_data = None

    async def capture_save(data: dict) -> None:
        nonlocal saved_data
        saved_data = data

    # Patch the coordinator's store instance directly
    with patch.object(coordinator._store, "async_save", side_effect=capture_save):
        await coordinator.async_save_state()

    assert saved_data is not None
    assert "zones" in saved_data
    assert "zone1" in saved_data["zones"]

    # Verify V2 format structure
    assert "controller" in saved_data
    assert saved_data["controller"]["mode"] == OperationMode.CYCLE

    # Verify last_update_success_time is saved
    assert "last_update_success_time" in saved_data

    # Verify full PID state is saved
    assert saved_data["zones"]["zone1"]["pid_error"] == pytest.approx(1.5)
    assert saved_data["zones"]["zone1"]["pid_proportional"] == pytest.approx(25.0)
    assert saved_data["zones"]["zone1"]["pid_integral"] == pytest.approx(75.0)
    assert saved_data["zones"]["zone1"]["pid_derivative"] == pytest.approx(0.8)
    assert saved_data["zones"]["zone1"]["duty_cycle"] == pytest.approx(65.0)

    # Verify EMA temperature is saved (V2 uses 'current' key)
    assert saved_data["zones"]["zone1"]["current"] == pytest.approx(21.5)
    # Verify display temperature is saved
    assert saved_data["zones"]["zone1"]["display_temp"] == pytest.approx(21.5)
    # Verify preset_mode is saved
    assert saved_data["zones"]["zone1"]["preset_mode"] == "eco"
    # Verify used_duration is saved
    assert saved_data["zones"]["zone1"]["used_duration"] == pytest.approx(1234.5)


async def test_coordinator_handles_invalid_timestamp_format(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test coordinator handles invalid timestamp format gracefully."""
    stored_data = {
        "controller": {"mode": "heat", "flush_enabled": False},
        "last_update_success_time": "not-a-valid-timestamp",
        "zones": {
            "zone1": {
                "setpoint": 21.0,
                "enabled": True,
            },
        },
    }

    with patch(
        "homeassistant.helpers.storage.Store.async_load",
        return_value=stored_data,
    ):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data.coordinator

    # Invalid timestamp should be handled gracefully - coordinator starts fresh
    # (timestamp will be set after first successful refresh)
    assert coordinator.controller.mode == OperationMode.HEAT


async def test_coordinator_caps_dt_after_long_downtime(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """
    Test dt is capped to prevent integral windup after long downtime.

    When restoring state from a timestamp that is very old (e.g., 1 day ago),
    dt should be capped to 2x the normal update interval to prevent massive
    integral accumulation in PID controllers.
    """
    hass.states.async_set("sensor.zone1_temp", "20.0")

    # Stored timestamp from 1 day ago
    stored_data = {
        "controller": {"mode": "heat", "flush_enabled": False},
        "last_update_success_time": "2020-01-01T00:00:00+00:00",  # Very old
        "zones": {
            "zone1": {
                "pid_error": 1.0,
                "pid_proportional": 10.0,
                "pid_integral": 5.0,  # Some existing integral
                "pid_derivative": 0.0,
                "duty_cycle": 50.0,
                "setpoint": 22.0,
                "enabled": True,
                "current": 20.0,
                "display_temp": 20.0,
            },
        },
    }

    with patch(
        "homeassistant.helpers.storage.Store.async_load",
        return_value=stored_data,
    ):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data.coordinator
    runtime = coordinator.controller.get_zone_runtime("zone1")

    # With a 1-day-old timestamp and uncapped dt, integral would explode
    # (error * ki * dt = 2.0 * 0.001 * 86400 = 172.8 added to integral)
    # With capped dt (2 * 60 = 120 seconds), max addition is 2.0 * 0.001 * 120 = 0.24

    # Verify integral hasn't exploded (should be close to restored value)
    # Restored integral was 5.0, max addition with capped dt is ~0.24
    assert runtime.pid.state is not None
    assert runtime.pid.state.integral < 10.0  # Would be ~177 if uncapped


async def test_coordinator_no_stored_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test coordinator handles no stored state gracefully."""
    with patch(
        "homeassistant.helpers.storage.Store.async_load",
        return_value=None,
    ):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data.coordinator

    # Should use default mode
    assert coordinator.controller.mode == OperationMode.HEAT

    # PID state should be None (no stored state, no updates yet)
    runtime = coordinator.controller.get_zone_runtime("zone1")
    assert runtime is not None
    assert runtime.pid.state is None


# =============================================================================
# Crash Recovery Tests
# =============================================================================


async def test_crash_recovery_mid_update_valve_remains_safe(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """
    Test valve state safety when crash occurs between evaluate and execute.

    Scenario: HA crashes after evaluate_zones() but before execute_valve_actions()
    Expected: On restart, valves should be recalculated and controlled safely.

    Key insight: evaluate_zones() updates in-memory valve_state, but the
    actual switch service call happens in execute_valve_actions(). If a crash
    occurs between these, the physical valve state may differ from the stored
    state. On restart, the system should recover correctly.
    """
    # Setup initial state with accumulated integral (zone wants heat)
    stored_data = {
        "controller": {"mode": "heat", "flush_enabled": False},
        "zones": {
            "zone1": {
                "pid_error": 1.0,
                "pid_proportional": 50.0,
                "pid_integral": 50.0,  # Significant integral = heating demand
                "pid_derivative": 0.0,
                "duty_cycle": 100.0,
                "current": 21.0,
                "setpoint": 22.0,
                "enabled": True,
            },
        },
    }

    # Set up temperature sensor (cold room = needs heat)
    hass.states.async_set("sensor.zone1_temp", "19.0")

    with patch(
        "homeassistant.helpers.storage.Store.async_load",
        return_value=stored_data,
    ):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data.coordinator
    runtime = coordinator.controller.get_zone_runtime("zone1")
    assert runtime is not None

    # After setup and first refresh, integral should be close to the stored value
    # (some increase expected due to PID update with positive error)
    # The key point is that the stored integral was successfully restored
    # and used as the starting point for continued integration
    assert runtime.pid.state.integral >= 50.0  # Started from stored value

    # The system should recalculate and determine valve action
    # Since temperature (19°C) is below setpoint (22°C) and integral is positive,
    # the controller will produce a positive duty cycle
    # Key safety check: the system doesn't crash and handles the recovery
    assert runtime.pid.state.duty_cycle is not None
    # Duty cycle should be positive given the temperature error
    assert runtime.pid.state.duty_cycle > 0

    # Additional safety check: another refresh cycle completes successfully
    await coordinator.async_refresh()
    assert runtime.pid.state.duty_cycle is not None
    assert runtime.pid.state.duty_cycle > 0


async def test_crash_recovery_preserves_valve_off_when_duty_cycle_zero(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """
    Test that valves stay off after restart when duty cycle is zero.

    Scenario: Room is already warm, duty cycle is 0, system restarts.
    Expected: Valve should remain off, preventing unnecessary heating.
    """
    # Setup: room at setpoint, no heating needed
    stored_data = {
        "controller": {"mode": "heat", "flush_enabled": False},
        "zones": {
            "zone1": {
                "pid_error": 0.0,
                "pid_proportional": 0.0,
                "pid_integral": 0.0,
                "pid_derivative": 0.0,
                "duty_cycle": 0.0,
                "current": 20.0,
                "setpoint": 20.0,
                "enabled": True,
            },
        },
    }

    # Temperature at setpoint
    hass.states.async_set("sensor.zone1_temp", "20.5")
    hass.states.async_set("switch.zone1_valve", "off")

    with patch(
        "homeassistant.helpers.storage.Store.async_load",
        return_value=stored_data,
    ):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data.coordinator
    runtime = coordinator.controller.get_zone_runtime("zone1")
    assert runtime is not None

    # Trigger update
    await coordinator.async_refresh()

    # Temperature is above setpoint, so no heating demand
    assert runtime.pid.state is not None
    assert runtime.pid.state.error < 0  # Negative error = above setpoint
    # Valve should be off
    assert runtime.state.valve_state == ValveState.OFF


async def test_crash_recovery_no_integral_windup_during_disabled_period(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """
    Test that integral doesn't wind up during disabled periods after restart.

    Scenario: Zone was disabled before crash, system restarts with zone still disabled.
    Expected: Integral should not accumulate while zone is disabled.
    """
    stored_data = {
        "controller": {"mode": "heat", "flush_enabled": False},
        "zones": {
            "zone1": {
                "pid_error": 0.5,
                "pid_proportional": 25.0,
                "pid_integral": 25.0,
                "pid_derivative": 0.0,
                "duty_cycle": 50.0,
                "current": 21.5,
                "setpoint": 22.0,
                "enabled": False,  # Zone was disabled
            },
        },
    }

    # Cold room - would accumulate integral if enabled
    hass.states.async_set("sensor.zone1_temp", "18.0")

    with patch(
        "homeassistant.helpers.storage.Store.async_load",
        return_value=stored_data,
    ):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data.coordinator
    runtime = coordinator.controller.get_zone_runtime("zone1")
    assert runtime is not None

    # Verify zone is disabled
    assert runtime.state.enabled is False

    # Record integral before update
    integral_before = runtime.pid.state.integral

    # Trigger multiple updates
    for _ in range(3):
        await coordinator.async_refresh()

    # Integral should NOT have increased (PID paused for disabled zones)
    assert runtime.pid.state.integral == integral_before


async def test_crash_recovery_no_integral_windup_with_window_open(
    hass: HomeAssistant,
) -> None:
    """
    Test that integral doesn't wind up when window is open after restart.

    Scenario: Window was open before crash, still open after restart.
    Expected: Integral should not accumulate while window is open.
    """
    # Create config entry with window sensor
    zone_data = {
        "id": "zone1",
        "name": "Test Zone 1",
        "circuit_type": "regular",
        "temp_sensor": "sensor.zone1_temp",
        "valve_switch": "switch.zone1_valve",
        "setpoint": DEFAULT_SETPOINT,
        "pid": DEFAULT_PID,
        "window_sensors": ["binary_sensor.zone1_window"],
    }

    config_entry = MockConfigEntry(
        domain=DOMAIN,
        title="Test Controller",
        data={
            "name": "Test Controller",
            "controller_id": "test_controller_window",
        },
        options={"timing": DEFAULT_TIMING},
        entry_id="test_entry_window",
        unique_id="test_controller_window",
        subentries_data=[
            {
                "data": zone_data,
                "subentry_id": "subentry_zone1_window",
                "subentry_type": SUBENTRY_TYPE_ZONE,
                "title": "Test Zone 1",
                "unique_id": "zone1",
            }
        ],
    )

    stored_data = {
        "controller": {"mode": "heat", "flush_enabled": False},
        "zones": {
            "zone1": {
                "pid_error": 1.0,
                "pid_proportional": 50.0,
                "pid_integral": 30.0,
                "pid_derivative": 0.0,
                "duty_cycle": 80.0,
                "current": 21.0,
                "setpoint": 22.0,
                "enabled": True,
            },
        },
    }

    # Cold room but window is open
    hass.states.async_set("sensor.zone1_temp", "18.0")
    hass.states.async_set("binary_sensor.zone1_window", "on")  # Window open

    with patch(
        "homeassistant.helpers.storage.Store.async_load",
        return_value=stored_data,
    ):
        config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    coordinator = config_entry.runtime_data.coordinator
    runtime = coordinator.controller.get_zone_runtime("zone1")
    assert runtime is not None

    # Record integral before update
    integral_before = runtime.pid.state.integral

    # Trigger multiple updates
    for _ in range(3):
        await coordinator.async_refresh()

    # Integral should NOT have increased (PID paused when window open)
    assert runtime.pid.state.integral == integral_before

    # Clean up
    await hass.config_entries.async_unload(config_entry.entry_id)


async def test_crash_recovery_state_consistency_after_multiple_restarts(
    hass: HomeAssistant,
) -> None:
    """
    Test state consistency after multiple simulated restarts.

    Scenario: Multiple restart cycles with state persistence.
    Expected: State should remain consistent and not drift.
    """
    zone_data = {
        "id": "zone1",
        "name": "Test Zone 1",
        "circuit_type": "regular",
        "temp_sensor": "sensor.zone1_temp",
        "valve_switch": "switch.zone1_valve",
        "setpoint": DEFAULT_SETPOINT,
        "pid": DEFAULT_PID,
        "window_sensors": [],
    }

    config_entry = MockConfigEntry(
        domain=DOMAIN,
        title="Test Controller",
        data={
            "name": "Test Controller",
            "controller_id": "test_controller_restart",
        },
        options={"timing": DEFAULT_TIMING},
        entry_id="test_entry_restart",
        unique_id="test_controller_restart",
        subentries_data=[
            {
                "data": zone_data,
                "subentry_id": "subentry_zone1_restart",
                "subentry_type": SUBENTRY_TYPE_ZONE,
                "title": "Test Zone 1",
                "unique_id": "zone1",
            }
        ],
    )

    hass.states.async_set("sensor.zone1_temp", "19.5")

    # First "boot" - no stored state
    with patch(
        "homeassistant.helpers.storage.Store.async_load",
        return_value=None,
    ):
        config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    coordinator = config_entry.runtime_data.coordinator
    runtime = coordinator.controller.get_zone_runtime("zone1")
    assert runtime is not None

    # Run several update cycles to build up some state
    for _ in range(5):
        await coordinator.async_refresh()

    # Capture state after first "session"
    integral_session1 = runtime.pid.state.integral
    setpoint_session1 = runtime.state.setpoint
    pid_state = runtime.pid.state

    # Prepare state for "second boot"
    saved_state = {
        "controller": {
            "mode": coordinator.controller.mode,
            "flush_enabled": False,
        },
        "zones": {
            "zone1": {
                "pid_error": pid_state.error,
                "pid_proportional": pid_state.proportional,
                "pid_integral": pid_state.integral,
                "pid_derivative": pid_state.derivative,
                "duty_cycle": pid_state.duty_cycle,
                "current": pid_state.current,
                "setpoint": setpoint_session1,
                "enabled": runtime.state.enabled,
            },
        },
    }

    # Unload to simulate shutdown
    await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()

    # "Second boot" - restore from saved state
    with patch(
        "homeassistant.helpers.storage.Store.async_load",
        return_value=saved_state,
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    coordinator = config_entry.runtime_data.coordinator
    runtime = coordinator.controller.get_zone_runtime("zone1")
    assert runtime is not None

    # Verify state was restored correctly
    # After the second boot, the integral should be >= the saved value
    # (it may have increased slightly during the first refresh)
    assert runtime.pid.state.integral >= integral_session1
    assert runtime.state.setpoint == setpoint_session1

    # Cleanup
    await hass.config_entries.async_unload(config_entry.entry_id)


async def test_crash_recovery_valve_action_sequence_integrity(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """
    Test that valve action sequence completes atomically.

    This tests that evaluate_zones() and execute_valve_actions() work together
    correctly, and that the state saved after the update reflects the actual
    actions taken.
    """
    hass.states.async_set("sensor.zone1_temp", "18.0")  # Cold room

    stored_data = {
        "controller": {"mode": "heat", "flush_enabled": False},
        "zones": {
            "zone1": {
                "pid_error": 2.0,
                "pid_proportional": 100.0,
                "pid_integral": 60.0,  # High demand
                "pid_derivative": 0.0,
                "duty_cycle": 100.0,
                "current": 20.0,
                "setpoint": 22.0,
                "enabled": True,
            },
        },
    }

    saved_states: list[dict] = []

    async def capture_save(data: dict) -> None:
        saved_states.append(data.copy())

    with (
        patch(
            "homeassistant.helpers.storage.Store.async_load",
            return_value=stored_data,
        ),
        patch(
            "homeassistant.helpers.storage.Store.async_save",
            side_effect=capture_save,
        ),
    ):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        coordinator = mock_config_entry.runtime_data.coordinator

        # Trigger update cycle which will evaluate and execute
        await coordinator.async_refresh()

    # At least one save should have occurred
    assert len(saved_states) >= 1

    # The saved state should reflect the post-update state
    last_saved = saved_states[-1]
    assert "zones" in last_saved
    assert "zone1" in last_saved["zones"]

    # Integral should have been updated (accumulated more error)
    runtime = coordinator.controller.get_zone_runtime("zone1")
    assert runtime is not None

    # Verify the saved integral matches the current state
    # (proving state was saved AFTER the full update completed)
    assert last_saved["zones"]["zone1"]["pid_integral"] == runtime.pid.state.integral


async def test_crash_recovery_mode_preserved_across_restart(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """
    Test that operation mode is preserved across restarts.

    Scenario: Mode was set to 'flush' before crash.
    Expected: Mode should be 'flush' after restart.
    """
    for test_mode in [
        OperationMode.HEAT,
        OperationMode.FLUSH,
        OperationMode.CYCLE,
        OperationMode.ALL_ON,
        OperationMode.ALL_OFF,
    ]:
        stored_data = {
            "controller": {"mode": test_mode, "flush_enabled": False},
            "zones": {
                "zone1": {
                    "pid_error": 0.0,
                    "pid_proportional": 0.0,
                    "pid_integral": 0.0,
                    "pid_derivative": 0.0,
                    "duty_cycle": 0.0,
                    "current": 21.0,
                    "setpoint": 21.0,
                    "enabled": True,
                },
            },
        }

        hass.states.async_set("sensor.zone1_temp", "20.0")

        with patch(
            "homeassistant.helpers.storage.Store.async_load",
            return_value=stored_data,
        ):
            mock_config_entry.add_to_hass(hass)
            await hass.config_entries.async_setup(mock_config_entry.entry_id)
            await hass.async_block_till_done()

        coordinator = mock_config_entry.runtime_data.coordinator
        assert coordinator.controller.mode == test_mode

        await hass.config_entries.async_unload(mock_config_entry.entry_id)
        await hass.async_block_till_done()


async def test_crash_recovery_partial_zone_state_restoration(
    hass: HomeAssistant,
) -> None:
    """
    Test recovery when stored state has partial/missing zone data.

    Scenario: Stored state has incomplete zone information.
    Expected: System should use defaults for missing values.
    """
    zone_data = {
        "id": "zone1",
        "name": "Test Zone 1",
        "circuit_type": "regular",
        "temp_sensor": "sensor.zone1_temp",
        "valve_switch": "switch.zone1_valve",
        "setpoint": DEFAULT_SETPOINT,
        "pid": DEFAULT_PID,
        "window_sensors": [],
    }

    config_entry = MockConfigEntry(
        domain=DOMAIN,
        title="Test Controller",
        data={
            "name": "Test Controller",
            "controller_id": "test_controller_partial",
        },
        options={"timing": DEFAULT_TIMING},
        entry_id="test_entry_partial",
        unique_id="test_controller_partial",
        subentries_data=[
            {
                "data": zone_data,
                "subentry_id": "subentry_zone1_partial",
                "subentry_type": SUBENTRY_TYPE_ZONE,
                "title": "Test Zone 1",
                "unique_id": "zone1",
            }
        ],
    )

    # Stored state with only some PID fields (uses defaults for missing)
    stored_data = {
        "controller": {"mode": "heat", "flush_enabled": False},
        "zones": {
            "zone1": {
                "pid_integral": 35.0,
                "duty_cycle": 35.0,  # Required to trigger restore
                "current": 20.0,
                # Missing: pid_error, pid_proportional, pid_derivative, setpoint
            },
        },
    }

    hass.states.async_set("sensor.zone1_temp", "20.0")

    with patch(
        "homeassistant.helpers.storage.Store.async_load",
        return_value=stored_data,
    ):
        config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    coordinator = config_entry.runtime_data.coordinator
    runtime = coordinator.controller.get_zone_runtime("zone1")
    assert runtime is not None

    # Integral should be restored and then possibly updated by first refresh
    # The key point is it started from the stored value (35.0)
    assert runtime.pid.state.integral >= 35.0

    # setpoint should be the default from config
    assert runtime.state.setpoint == 21.0  # DEFAULT_SETPOINT["default"]

    # enabled should default to True
    assert runtime.state.enabled is True

    # Cleanup
    await hass.config_entries.async_unload(config_entry.entry_id)


async def test_flush_enabled_saved_in_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that flush_enabled is saved in coordinator state (V2 format)."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data.coordinator

    # Set flush_enabled to True
    coordinator.controller.state.flush_enabled = True
    # Refresh to update self.data
    await coordinator.async_refresh()

    saved_data = None

    async def capture_save(data: dict) -> None:
        nonlocal saved_data
        saved_data = data

    # Patch the coordinator's store instance directly
    with patch.object(coordinator._store, "async_save", side_effect=capture_save):
        await coordinator.async_save_state()

    assert saved_data is not None
    assert "controller" in saved_data
    assert saved_data["controller"]["flush_enabled"] is True

    # Also test with False
    coordinator.controller.state.flush_enabled = False
    # Refresh to update self.data
    await coordinator.async_refresh()

    # Patch the coordinator's store instance directly
    with patch.object(coordinator._store, "async_save", side_effect=capture_save):
        await coordinator.async_save_state()

    assert saved_data is not None
    assert saved_data["controller"]["flush_enabled"] is False


async def test_flush_enabled_restored_from_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that flush_enabled is restored from stored state (V2 format)."""
    stored_data = {
        "controller": {"mode": "heat", "flush_enabled": True},
        "zones": {
            "zone1": {
                "pid_error": 0.0,
                "pid_proportional": 0.0,
                "pid_integral": 0.0,
                "pid_derivative": 0.0,
                "duty_cycle": 0.0,
                "current": 21.0,
            },
        },
    }

    with patch(
        "homeassistant.helpers.storage.Store.async_load",
        return_value=stored_data,
    ):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data.coordinator

    # Check flush_enabled was restored
    assert coordinator.controller.state.flush_enabled is True


async def test_flush_enabled_defaults_to_false_when_not_stored(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that flush_enabled defaults to False when not in stored state."""
    # Stored data without flush_enabled in controller dict
    stored_data = {
        "controller": {"mode": "heat"},
        "zones": {
            "zone1": {
                "pid_error": 0.0,
                "pid_proportional": 0.0,
                "pid_integral": 0.0,
                "pid_derivative": 0.0,
                "duty_cycle": 0.0,
                "current": 21.0,
            },
        },
    }

    with patch(
        "homeassistant.helpers.storage.Store.async_load",
        return_value=stored_data,
    ):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data.coordinator

    # flush_enabled should remain at default (False)
    assert coordinator.controller.state.flush_enabled is False


async def test_no_valve_actions_during_initializing(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """
    Test that no valve actions are executed while controller is initializing.

    When the controller first starts and zones don't have temperature readings
    yet, the controller should skip valve actions to avoid spurious actuations.
    """
    # NOTE: No temperature sensor set up - zone will stay in INITIALIZING

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data.coordinator

    # Verify controller is in INITIALIZING state
    assert coordinator.status == ControllerStatus.INITIALIZING

    # Mock the _call_switch_service method to track calls
    with patch.object(
        coordinator,
        "_call_switch_service",
        new_callable=AsyncMock,
    ) as mock_call:
        await coordinator.async_refresh()

        # No switch should have been commanded during INITIALIZING
        mock_call.assert_not_called()

    # Controller should still be initializing (no temp sensor)
    assert coordinator.status == ControllerStatus.INITIALIZING


async def test_supply_target_temp_preserved_during_initializing(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """
    Test supply_target_temp from state is preserved during INITIALIZING.

    When the controller starts with a stored supply_target_temp and the
    outdoor sensor hasn't reported yet (None), the restored value should
    be preserved instead of being recalculated to the config default.
    """
    stored_data = {
        "controller": {
            "mode": "heat",
            "supply_target_temp": 35.0,
        },
        "zones": {
            "zone1": {
                "pid_error": 0.0,
                "pid_proportional": 0.0,
                "pid_integral": 0.0,
                "pid_derivative": 0.0,
                "duty_cycle": 0.0,
                "current": 21.0,
            },
        },
    }

    # NOTE: No temperature sensor — zone stays INITIALIZING
    # NOTE: No outdoor sensor — outdoor temp is None

    with patch(
        "homeassistant.helpers.storage.Store.async_load",
        return_value=stored_data,
    ):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data.coordinator

    # Controller should be INITIALIZING (no temp sensor)
    assert coordinator.status == ControllerStatus.INITIALIZING

    # supply_target_temp should be the restored value, not overwritten
    assert coordinator.controller.state.supply_target_temp == 35.0

    # Run another refresh — should still preserve the value
    await coordinator.async_refresh()
    assert coordinator.status == ControllerStatus.INITIALIZING
    assert coordinator.controller.state.supply_target_temp == 35.0


async def test_valve_actions_execute_after_initialization(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """
    Test that valve actions execute once controller exits INITIALIZING state.

    After temperature sensors provide readings and zones transition to NORMAL,
    the controller should evaluate and execute valve actions.
    """
    # Set up temperature sensor and valve - zone will transition to NORMAL
    hass.states.async_set("sensor.zone1_temp", "18.0")  # Cold room
    hass.states.async_set("switch.zone1_valve", "off")

    # Set up stored state with high duty cycle to ensure valve should turn on
    stored_data = {
        "controller": {"mode": "heat", "flush_enabled": False},
        "zones": {
            "zone1": {
                "pid_error": 2.0,
                "pid_proportional": 100.0,
                "pid_integral": 50.0,
                "pid_derivative": 0.0,
                "duty_cycle": 100.0,
                "current": 20.0,
                "setpoint": 22.0,
                "enabled": True,
            },
        },
    }

    with patch(
        "homeassistant.helpers.storage.Store.async_load",
        return_value=stored_data,
    ):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data.coordinator

    # After setup with temp sensor, controller should be NORMAL
    assert coordinator.status == ControllerStatus.NORMAL

    # Mock the _execute_valve_actions method to track calls
    with patch.object(
        coordinator,
        "_execute_valve_actions",
        new_callable=AsyncMock,
    ) as mock_execute:
        await coordinator.async_refresh()

        # Valve actions should have been executed now that we're out of INITIALIZING
        mock_execute.assert_called_once()


async def test_crash_recovery_stale_zone_in_stored_state(
    hass: HomeAssistant,
) -> None:
    """
    Test recovery when stored state has zone that no longer exists.

    Scenario: A zone was removed from config but still exists in stored state.
    Expected: System should ignore the stale zone data gracefully.
    """
    zone_data = {
        "id": "zone1",
        "name": "Test Zone 1",
        "circuit_type": "regular",
        "temp_sensor": "sensor.zone1_temp",
        "valve_switch": "switch.zone1_valve",
        "setpoint": DEFAULT_SETPOINT,
        "pid": DEFAULT_PID,
        "window_sensors": [],
    }

    config_entry = MockConfigEntry(
        domain=DOMAIN,
        title="Test Controller",
        data={
            "name": "Test Controller",
            "controller_id": "test_controller_stale",
        },
        options={"timing": DEFAULT_TIMING},
        entry_id="test_entry_stale",
        unique_id="test_controller_stale",
        subentries_data=[
            {
                "data": zone_data,
                "subentry_id": "subentry_zone1_stale",
                "subentry_type": SUBENTRY_TYPE_ZONE,
                "title": "Test Zone 1",
                "unique_id": "zone1",
            }
        ],
    )

    # Stored state has a zone that doesn't exist in current config
    stored_data = {
        "controller": {"mode": "heat", "flush_enabled": False},
        "zones": {
            "zone1": {
                "pid_error": 0.5,
                "pid_proportional": 10.0,
                "pid_integral": 20.0,
                "pid_derivative": 0.0,
                "duty_cycle": 30.0,
                "current": 20.5,
                "setpoint": 21.0,
                "enabled": True,
            },
            "zone_deleted": {  # This zone no longer exists
                "pid_error": 1.0,
                "pid_proportional": 50.0,
                "pid_integral": 50.0,
                "pid_derivative": 0.0,
                "duty_cycle": 100.0,
                "current": 21.0,
                "setpoint": 22.0,
                "enabled": True,
            },
        },
    }

    hass.states.async_set("sensor.zone1_temp", "20.0")

    with patch(
        "homeassistant.helpers.storage.Store.async_load",
        return_value=stored_data,
    ):
        config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    coordinator = config_entry.runtime_data.coordinator

    # Should only have zone1
    assert coordinator.controller.zone_ids == ["zone1"]

    # zone1 should be restored correctly
    # (integral may have increased after first refresh)
    runtime = coordinator.controller.get_zone_runtime("zone1")
    assert runtime.pid.state.integral >= 20.0  # Started from stored value

    # zone_deleted should not exist
    assert "zone_deleted" not in coordinator.controller.zone_ids

    # Cleanup
    await hass.config_entries.async_unload(config_entry.entry_id)


async def test_coordinator_handles_timestamp_type_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test coordinator handles TypeError in timestamp restoration (None)."""
    stored_data = {
        "controller": {"mode": "heat", "flush_enabled": False},
        "last_update_success_time": None,  # None causes TypeError in fromisoformat
        "zones": {
            "zone1": {
                "setpoint": 21.0,
                "enabled": True,
            },
        },
    }

    with patch(
        "homeassistant.helpers.storage.Store.async_load",
        return_value=stored_data,
    ):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data.coordinator

    # TypeError from None should be handled gracefully - coordinator starts fresh
    assert coordinator.controller.mode == OperationMode.HEAT
    # last_update_success_time should remain None (not set from invalid value)


async def test_no_state_save_on_failed_refresh(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """
    Test that state is NOT saved when a refresh fails.

    The _async_refresh_finished hook should only trigger async_save_state
    when last_update_success is True. This prevents corrupting saved state
    with error data.
    """
    hass.states.async_set("sensor.zone1_temp", "20.0")

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data.coordinator

    # Track calls to async_save_state
    save_call_count = 0
    original_save = coordinator.async_save_state

    async def counting_save() -> None:
        nonlocal save_call_count
        save_call_count += 1
        await original_save()

    with patch.object(coordinator, "async_save_state", side_effect=counting_save):
        # Simulate a failed refresh by making _async_update_data raise
        with patch.object(
            coordinator,
            "_async_update_data",
            side_effect=Exception("Simulated failure"),
        ):
            # Reset counter before the failed refresh
            save_call_count = 0

            # This refresh should fail
            await coordinator.async_refresh()

            # State should NOT be saved on failed refresh
            assert save_call_count == 0

        # Now do a successful refresh
        save_call_count = 0
        await coordinator.async_refresh()

        # State SHOULD be saved on successful refresh
        assert save_call_count == 1


async def test_load_stored_state_skipped_when_already_restored(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """
    Test that async_load_stored_state returns early if already restored.

    This tests the early return when _state_restored is True.
    """
    stored_data = {
        "controller": {"mode": "flush", "flush_enabled": False},
        "zones": {
            "zone1": {
                "setpoint": 25.0,
                "enabled": True,
            },
        },
    }

    with patch(
        "homeassistant.helpers.storage.Store.async_load",
        return_value=stored_data,
    ) as mock_load:
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        coordinator = mock_config_entry.runtime_data.coordinator

        # State should be restored (flush mode from stored data)
        assert coordinator.controller.mode == OperationMode.FLUSH

        # async_load was called once during first _async_update_data
        initial_call_count = mock_load.call_count

        # Call async_load_stored_state again - should return early
        await coordinator.async_load_stored_state()

        # async_load should NOT have been called again (early return)
        assert mock_load.call_count == initial_call_count


async def test_used_duration_preserved_across_restart_within_same_period(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """
    Test used_duration is NOT reset when restarting within same observation period.

    Bug scenario: On restart, _last_force_update was None, causing the coordinator
    to think it's a new observation period and reset all used_duration values
    immediately after restoring them.

    Fix: Persist last_force_update timestamp so we can correctly detect whether
    we're still in the same observation period after a restart.
    """
    # Create a timestamp within the current observation period
    now = datetime.now(UTC)
    now_iso = now.isoformat()

    stored_data = {
        "controller": {
            "mode": "heat",
            "flush_enabled": False,
            "last_force_update": now_iso,
        },
        "last_update_success_time": now_iso,
        "zones": {
            "zone1": {
                "setpoint": 21.0,
                "enabled": True,
                "used_duration": 1800.0,  # 30 minutes of accumulated heat time
            },
        },
    }

    hass.states.async_set("sensor.zone1_temp", "20.0")

    with patch(
        "homeassistant.helpers.storage.Store.async_load",
        return_value=stored_data,
    ):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data.coordinator
    runtime = coordinator.controller.get_zone_runtime("zone1")
    assert runtime is not None

    # CRITICAL: used_duration should NOT be reset to 0
    # It should be preserved from the stored value (or close to it)
    assert runtime.state.used_duration >= 1800.0, (
        f"used_duration was reset to {runtime.state.used_duration}, "
        "expected ~1800.0 (preserved from storage)"
    )


async def test_invalid_last_force_update_timestamp_handled_gracefully(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """
    Test coordinator handles invalid last_force_update timestamp gracefully.

    If the stored last_force_update is not a valid ISO timestamp, it should
    be ignored (set to None) and the coordinator should recover normally.
    """
    stored_data = {
        "controller": {
            "mode": "heat",
            "flush_enabled": False,
            "last_force_update": "not-a-valid-timestamp",  # Invalid!
        },
        "last_update_success_time": "2026-01-31T12:00:00+00:00",
        "zones": {
            "zone1": {
                "setpoint": 21.0,
                "enabled": True,
            },
        },
    }

    hass.states.async_set("sensor.zone1_temp", "20.0")

    with patch(
        "homeassistant.helpers.storage.Store.async_load",
        return_value=stored_data,
    ):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data.coordinator

    # Should recover gracefully - last_force_update stays None (invalid parse)
    # OR becomes a datetime if the coordinator ran a refresh that set it
    lfu = coordinator._controller.state.last_force_update
    assert lfu is None or isinstance(lfu, datetime)


async def test_used_duration_reset_when_restarting_in_new_period(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """
    Test used_duration IS reset when restarting in a new observation period.

    If last_force_update is from a previous observation period, the used_duration
    should correctly reset to 0 at the start of the new period.
    """
    # Create a timestamp from a previous observation period (e.g., 3 hours ago)
    now = datetime.now(UTC)
    old_timestamp = (now - timedelta(hours=3)).isoformat()

    stored_data = {
        "controller": {
            "mode": "heat",
            "flush_enabled": False,
            "last_force_update": old_timestamp,
        },
        "last_update_success_time": old_timestamp,
        "zones": {
            "zone1": {
                "setpoint": 21.0,
                "enabled": True,
                "used_duration": 1800.0,  # Old accumulated time from previous period
            },
        },
    }

    hass.states.async_set("sensor.zone1_temp", "20.0")

    with patch(
        "homeassistant.helpers.storage.Store.async_load",
        return_value=stored_data,
    ):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data.coordinator
    runtime = coordinator.controller.get_zone_runtime("zone1")
    assert runtime is not None

    # used_duration SHOULD be reset because we're in a new observation period
    assert runtime.state.used_duration < 100.0, (
        f"used_duration was {runtime.state.used_duration}, "
        "expected ~0 (reset for new observation period)"
    )


async def test_v1_storage_migration_on_load(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """
    Test that V1 storage format is migrated to V2 on load.

    The Store migration automatically converts V1 format to V2 before
    the coordinator sees it. We simulate this by returning already-migrated data.
    """
    # V1 format storage data
    v1_stored_data = {
        "version": 1,
        "controller_mode": "flush",
        "flush_enabled": True,
        "last_update_success_time": "2025-06-15T12:30:00+00:00",
        "zones": {
            "zone1": {
                # V1 PID storage keys (error, p_term, etc.)
                "error": 2.0,
                "p_term": 30.0,
                "i_term": 45.5,
                "d_term": 1.5,
                "duty_cycle": 55.0,
                "temperature": 20.8,  # V1 uses "temperature"
                "display_temp": 20.8,
                "preset_mode": "comfort",
                "setpoint": 22.0,
                "enabled": True,
            },
        },
    }

    # Pre-migrate to V2 format (simulating what Store does internally)
    v2_stored_data = UFHControllerStore._migrate_v1_to_v2(v1_stored_data)

    hass.states.async_set("sensor.zone1_temp", "21.5")

    # Return the migrated V2 data (simulates Store handling the migration)
    with patch(
        "homeassistant.helpers.storage.Store.async_load",
        return_value=v2_stored_data,
    ):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data.coordinator

    # Check mode was restored (from V1 controller_mode -> V2 controller.mode)
    assert coordinator.controller.mode == OperationMode.FLUSH

    # Check flush_enabled was restored (from V1 top-level)
    assert coordinator.controller.state.flush_enabled is True

    # Check full PID state was restored (V1 keys migrated to V2 keys)
    runtime = coordinator.controller.get_zone_runtime("zone1")
    assert runtime is not None
    assert runtime.pid.state is not None
    assert runtime.pid.state.error == 2.0
    assert runtime.pid.state.proportional == 30.0
    assert runtime.pid.state.integral == 45.5
    assert runtime.pid.state.derivative == 1.5
    assert runtime.pid.state.duty_cycle == 55.0

    # Check EMA temperature was restored (V1 "temperature" -> V2 "current")
    assert runtime.state.current is not None
    assert 20.8 <= runtime.state.current <= 21.5

    # Check preset_mode was restored
    assert runtime.state.preset_mode == "comfort"
