"""Tests for Coordinator failure handling."""

import logging
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.core import HomeAssistant, ServiceCall
from pytest_homeassistant.common import MockConfigEntry
from sqlalchemy.exc import OperationalError

from custom_components.ufh_controller.const import (
    FAIL_SAFE_TIMEOUT,
    INITIALIZING_TIMEOUT,
    ControllerStatus,
    OperationMode,
    SummerMode,
    ValveState,
    ZoneStatus,
)
from custom_components.ufh_controller.coordinator import (
    UFHControllerDataUpdateCoordinator,
)


class TestCoordinatorStatus:
    """Test coordinator status tracking."""

    async def test_initial_status_is_initializing(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        """Test that coordinator starts in initializing status."""
        mock_config_entry.add_to_hass(hass)
        coordinator = UFHControllerDataUpdateCoordinator(hass, mock_config_entry)

        assert coordinator.status == ControllerStatus.INITIALIZING

    async def test_state_dict_includes_controller_status(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        """Test that state dict includes controller status information."""
        mock_config_entry.add_to_hass(hass)
        hass.states.async_set("sensor.zone1_temp", "20.5")
        hass.states.async_set("switch.zone1_valve", "off")

        coordinator = UFHControllerDataUpdateCoordinator(hass, mock_config_entry)

        state_dict = coordinator._build_state_dict()

        assert "controller" in state_dict
        controller_data = state_dict["controller"]
        assert "status" in controller_data
        # Before first update, zones are initializing
        assert controller_data["status"] == "initializing"
        assert "zones_degraded" in controller_data
        assert "zones_fail_safe" in controller_data


class TestCoordinatorUpdateZoneFailure:
    """Test coordinator _update_zone failure handling."""

    async def test_zone_stays_initializing_on_first_failure(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        """Test that zone stays initializing on first failure (no false alarms)."""
        mock_config_entry.add_to_hass(hass)
        # Temperature unavailable - this is a failure condition
        hass.states.async_set("sensor.zone1_temp", "unavailable")
        hass.states.async_set("switch.zone1_valve", "off")

        coordinator = UFHControllerDataUpdateCoordinator(hass, mock_config_entry)

        # Zone starts in INITIALIZING
        runtime = coordinator._controller.get_zone_runtime("zone1")
        assert runtime is not None
        assert runtime.state.zone_status == ZoneStatus.INITIALIZING

        # Set observation_start to make it timezone-aware
        now = datetime.now(UTC)
        coordinator._controller.state.observation_start = now - timedelta(hours=1)

        mock_recorder = MagicMock()
        mock_recorder.async_add_executor_job = AsyncMock(return_value={})

        with patch(
            "homeassistant.components.recorder.get_instance",
            return_value=mock_recorder,
        ):
            await coordinator._update_zone("zone1", now, 60.0)

        # Zone should STILL be initializing (not degraded) - no false alarm
        # before first success
        assert runtime.state.zone_status == ZoneStatus.INITIALIZING

    async def test_temp_unavailable_sets_zone_degraded_after_normal(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        """Test that temp unavailable sets zone to degraded after normal."""
        mock_config_entry.add_to_hass(hass)
        hass.states.async_set("sensor.zone1_temp", "20.5")
        hass.states.async_set("switch.zone1_valve", "off")

        coordinator = UFHControllerDataUpdateCoordinator(hass, mock_config_entry)

        # First, set zone to NORMAL (as if it had a successful update)
        runtime = coordinator._controller.get_zone_runtime("zone1")
        assert runtime is not None
        runtime.state.zone_status = ZoneStatus.NORMAL
        runtime.state.last_successful_update = datetime.now(UTC)

        # Set observation_start to make it timezone-aware
        now = datetime.now(UTC)
        coordinator._controller.state.observation_start = now - timedelta(hours=1)

        # Make temp unavailable
        hass.states.async_set("sensor.zone1_temp", "unavailable")

        mock_recorder = MagicMock()
        mock_recorder.async_add_executor_job = AsyncMock(return_value={})

        with patch(
            "homeassistant.components.recorder.get_instance",
            return_value=mock_recorder,
        ):
            await coordinator._update_zone("zone1", now, 60.0)

        # Zone should be in degraded state now
        assert runtime.state.zone_status == ZoneStatus.DEGRADED

    async def test_temp_unavailable_pauses_pid(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        """Test that PID state is frozen while temp is unavailable, then resumes."""
        mock_config_entry.add_to_hass(hass)
        hass.states.async_set("sensor.zone1_temp", "20.5")
        hass.states.async_set("switch.zone1_valve", "off")

        coordinator = UFHControllerDataUpdateCoordinator(hass, mock_config_entry)
        runtime = coordinator._controller.get_zone_runtime("zone1")
        now = datetime.now(UTC)

        mock_recorder = MagicMock()
        mock_recorder.async_add_executor_job = AsyncMock(return_value={})

        with patch(
            "homeassistant.components.recorder.get_instance",
            return_value=mock_recorder,
        ):
            await coordinator._update_zone("zone1", now, 60.0)
            initial_state = runtime.pid.state
            assert initial_state is not None
            assert initial_state.duty_cycle > 0

            hass.states.async_set("sensor.zone1_temp", "unavailable")
            for minute in range(1, 61):
                await coordinator._update_zone(
                    "zone1", now + timedelta(minutes=minute), 60.0
                )
            assert runtime.pid.state == initial_state

            hass.states.async_set("sensor.zone1_temp", "20.5")
            await coordinator._update_zone("zone1", now + timedelta(minutes=61), 60.0)

        assert runtime.pid.state is not None
        assert runtime.pid.state.integral > initial_state.integral

    async def test_valve_unavailable_holds_integral(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        """Test that only the integral is held while the valve is unavailable."""
        mock_config_entry.add_to_hass(hass)
        hass.states.async_set("sensor.zone1_temp", "20.5")
        hass.states.async_set("switch.zone1_valve", "unavailable")

        coordinator = UFHControllerDataUpdateCoordinator(hass, mock_config_entry)
        runtime = coordinator._controller.get_zone_runtime("zone1")
        now = datetime.now(UTC)

        mock_recorder = MagicMock()
        mock_recorder.async_add_executor_job = AsyncMock(return_value={})

        with patch(
            "homeassistant.components.recorder.get_instance",
            return_value=mock_recorder,
        ):
            await coordinator._update_zone("zone1", now, 60.0)
            initial_state = runtime.pid.state
            assert initial_state is not None

            hass.states.async_set("sensor.zone1_temp", "20.0")
            await coordinator._update_zone("zone1", now + timedelta(minutes=1), 60.0)
            held_state = runtime.pid.state
            assert held_state is not None
            assert held_state.integral == initial_state.integral
            assert held_state.duty_cycle > initial_state.duty_cycle

            hass.states.async_set("switch.zone1_valve", "off")
            for minute in (2, 3):
                await coordinator._update_zone(
                    "zone1", now + timedelta(minutes=minute), 60.0
                )

        assert runtime.pid.state is not None
        assert runtime.pid.state.integral > held_state.integral

    @pytest.mark.parametrize(
        ("valve_state", "expected_fallback"),
        [
            ("on", 1.0),
            ("off", 0.0),
            ("unavailable", 0.0),
        ],
    )
    async def test_open_state_failure_uses_fallback(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        valve_state: str,
        expected_fallback: float,
    ) -> None:
        """Test that open_state query failure uses fallback from current valve state."""
        mock_config_entry.add_to_hass(hass)
        hass.states.async_set("sensor.zone1_temp", "20.5")
        hass.states.async_set("switch.zone1_valve", valve_state)

        coordinator = UFHControllerDataUpdateCoordinator(hass, mock_config_entry)

        now = datetime.now(UTC)
        coordinator._controller.state.observation_start = now - timedelta(hours=1)

        # Make recorder query fail - non-critical, should use fallback
        mock_recorder = MagicMock()
        mock_recorder.async_add_executor_job = AsyncMock(
            side_effect=OperationalError("statement", {}, Exception("DB unavailable"))
        )

        with patch(
            "homeassistant.components.recorder.get_instance",
            return_value=mock_recorder,
        ):
            await coordinator._update_zone("zone1", now, 60.0)

        runtime = coordinator._controller.get_zone_runtime("zone1")
        assert runtime is not None
        # Recorder failure alone doesn't cause degraded - only valve_unavailable does
        if valve_state == "unavailable":
            assert runtime.state.zone_status == ZoneStatus.INITIALIZING
        else:
            assert runtime.state.zone_status == ZoneStatus.NORMAL
        assert runtime.state.valve_position == expected_fallback


class TestFailSafeActions:
    """Test the actions executed in fail-safe."""

    async def test_fail_safe_closes_valves_and_clears_requests(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        """Test that fail-safe closes all valves and publishes requests as off."""
        mock_config_entry.add_to_hass(hass)
        hass.states.async_set("sensor.zone1_temp", "unavailable")
        hass.states.async_set("switch.zone1_valve", "on")

        # Mock switch service
        turn_off = AsyncMock()
        hass.services.async_register("switch", "turn_off", turn_off)
        hass.services.async_register("switch", "turn_on", AsyncMock())

        coordinator = UFHControllerDataUpdateCoordinator(hass, mock_config_entry)

        # The only zone has been failing for longer than the fail-safe timeout
        runtime = coordinator.controller.get_zone_runtime("zone1")
        assert runtime is not None
        runtime.state.last_successful_update = datetime.now(UTC) - timedelta(
            seconds=FAIL_SAFE_TIMEOUT + 60
        )

        # Requests left on by the last evaluation before fail-safe
        coordinator.controller.state.pump_request = True
        coordinator.controller.state.heat_request = True
        coordinator.controller.state.flush_request = True

        mock_recorder = MagicMock()
        mock_recorder.async_add_executor_job = AsyncMock(return_value={})

        with patch(
            "homeassistant.components.recorder.get_instance",
            return_value=mock_recorder,
        ):
            await coordinator.async_refresh()

        assert coordinator.status == ControllerStatus.FAIL_SAFE
        turn_off.assert_awaited_once()
        assert turn_off.call_args.args[0].data["entity_id"] == "switch.zone1_valve"
        assert runtime.state.valve_state == ValveState.OFF
        assert coordinator.data["controller"]["pump_request"] is False
        assert coordinator.data["controller"]["heat_request"] is False
        assert coordinator.data["controller"]["flush_request"] is False


class TestFailSafeCommandResend:
    """
    Test which commands fail-safe sends once every output is already off.

    Relays with a dead-man timeout only need a refresh once per observation
    period, so a relay already in its target state gets no command in between.
    """

    @staticmethod
    async def _setup_fail_safe_with_outputs_off(
        hass: HomeAssistant, entry: MockConfigEntry
    ) -> tuple[UFHControllerDataUpdateCoordinator, list[str]]:
        """Set up a fail-safe controller whose outputs already report off."""
        entry.add_to_hass(hass)
        hass.states.async_set("sensor.zone1_temp", "20.5")
        hass.states.async_set("switch.zone1_valve", "off")
        hass.states.async_set("switch.pump_request", "off")
        hass.states.async_set("switch.heat_request", "off")
        hass.states.async_set("select.summer_mode", "auto")
        hass.states.async_set("binary_sensor.dhw_active", "off")

        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        service_calls: list[str] = []

        async def track_call(call: ServiceCall) -> None:
            service_calls.append(f"{call.domain}.{call.service}")

        hass.services.async_register("switch", "turn_on", track_call)
        hass.services.async_register("switch", "turn_off", track_call)
        hass.services.async_register("select", "select_option", track_call)

        coordinator = entry.runtime_data.coordinator

        # The only zone has been failing for longer than the fail-safe timeout
        hass.states.async_set("sensor.zone1_temp", "unavailable")
        zone1 = coordinator.controller.get_zone_runtime("zone1")
        zone1.state.last_successful_update = datetime.now(UTC) - timedelta(
            seconds=FAIL_SAFE_TIMEOUT + 60
        )

        return coordinator, service_calls

    async def test_no_commands_within_observation_period(
        self,
        hass: HomeAssistant,
        mock_config_entry_all_entities: MockConfigEntry,
    ) -> None:
        """Test outputs already off get no command during the period."""
        coordinator, service_calls = await self._setup_fail_safe_with_outputs_off(
            hass, mock_config_entry_all_entities
        )

        await coordinator.async_refresh()
        await hass.async_block_till_done()

        assert coordinator.status == ControllerStatus.FAIL_SAFE
        assert service_calls == []

    async def test_all_outputs_resent_at_period_boundary(
        self,
        hass: HomeAssistant,
        mock_config_entry_all_entities: MockConfigEntry,
    ) -> None:
        """Test every output is resent once when a new period starts."""
        coordinator, service_calls = await self._setup_fail_safe_with_outputs_off(
            hass, mock_config_entry_all_entities
        )
        coordinator.controller.state.last_force_update = None

        await coordinator.async_refresh()
        await hass.async_block_till_done()

        assert coordinator.status == ControllerStatus.FAIL_SAFE
        assert service_calls == [
            "switch.turn_off",
            "switch.turn_off",
            "switch.turn_off",
            "select.select_option",
        ]


class TestCriticalFailureDuringUpdate:
    """Test critical failure handling during _async_update_data."""

    async def test_degraded_zone_continues_operating(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        """Test that degraded zone continues operating with fallback values."""
        mock_config_entry.add_to_hass(hass)
        hass.states.async_set("sensor.zone1_temp", "20.5")
        hass.states.async_set("switch.zone1_valve", "off")

        coordinator = UFHControllerDataUpdateCoordinator(hass, mock_config_entry)

        # Track if valve service was called
        valve_calls: list[str] = []

        async def track_switch_call(call: ServiceCall) -> None:
            valve_calls.append(call.service)

        hass.services.async_register("switch", "turn_on", track_switch_call)
        hass.services.async_register("switch", "turn_off", track_switch_call)

        # First, do a successful update to get zone to NORMAL
        mock_recorder = MagicMock()
        mock_recorder.async_add_executor_job = AsyncMock(return_value={})

        with patch(
            "homeassistant.components.recorder.get_instance",
            return_value=mock_recorder,
        ):
            await coordinator.async_refresh()

        # Verify zone is now NORMAL
        zone1 = coordinator._controller.get_zone_runtime("zone1")
        assert zone1 is not None
        assert zone1.state.zone_status == ZoneStatus.NORMAL
        assert coordinator.status == ControllerStatus.NORMAL

        # Now make temp unavailable to trigger degraded mode
        hass.states.async_set("sensor.zone1_temp", "unavailable")

        with patch(
            "homeassistant.components.recorder.get_instance",
            return_value=mock_recorder,
        ):
            await coordinator.async_refresh()

        # Status should be degraded
        assert coordinator.status == ControllerStatus.DEGRADED

        # Zone should be degraded
        assert zone1.state.zone_status == ZoneStatus.DEGRADED

        # Valve actions SHOULD still happen - this is the key change from old behavior
        # Zone continues operating with fallback values
        # (valve may turn on/off based on zone evaluation)

    async def test_zone_fail_safe_closes_valve_during_update(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        """Test that zone fail-safe mode forces valve closed during update."""
        mock_config_entry.add_to_hass(hass)
        hass.states.async_set("sensor.zone1_temp", "unavailable")
        hass.states.async_set("switch.zone1_valve", "on")

        coordinator = UFHControllerDataUpdateCoordinator(hass, mock_config_entry)

        # Put zone into fail-safe by setting last_successful_update >1 hour ago
        zone1 = coordinator._controller.get_zone_runtime("zone1")
        assert zone1 is not None
        zone1.state.last_successful_update = datetime.now(UTC) - timedelta(
            seconds=FAIL_SAFE_TIMEOUT + 60
        )
        # Also set zone_status to ensure it's in fail-safe
        zone1.state.zone_status = ZoneStatus.FAIL_SAFE

        # Track valve service calls
        valve_calls: list[str] = []

        async def track_switch_call(call: ServiceCall) -> None:
            valve_calls.append(call.service)

        hass.services.async_register("switch", "turn_on", track_switch_call)
        hass.services.async_register("switch", "turn_off", track_switch_call)

        # Make recorder succeed to allow update to complete
        mock_recorder = MagicMock()
        mock_recorder.async_add_executor_job = AsyncMock(return_value={})

        with patch(
            "homeassistant.components.recorder.get_instance",
            return_value=mock_recorder,
        ):
            await coordinator.async_refresh()

        # Controller should be fail-safe because the single zone is in fail-safe
        assert coordinator.status == ControllerStatus.FAIL_SAFE

        # Zone fail-safe should have turned off the valve
        assert "turn_off" in valve_calls


class TestZoneIsolation:
    """Test zone-level fault isolation."""

    async def test_single_zone_failure_does_not_affect_other_zones(
        self,
        hass: HomeAssistant,
        mock_config_entry_multiple_zones: MockConfigEntry,
    ) -> None:
        """Test that one zone's failure doesn't block other zones."""
        mock_config_entry_multiple_zones.add_to_hass(hass)
        # Zone 1 has valid temp, zone 2 has unavailable temp
        hass.states.async_set("sensor.zone1_temp", "20.5")
        hass.states.async_set("sensor.zone2_temp", "unavailable")
        hass.states.async_set("switch.zone1_valve", "off")
        hass.states.async_set("switch.zone2_valve", "off")

        coordinator = UFHControllerDataUpdateCoordinator(
            hass, mock_config_entry_multiple_zones
        )

        now = datetime.now(UTC)
        coordinator._controller.state.observation_start = now - timedelta(hours=1)

        # Make recorder succeed for both zones
        mock_recorder = MagicMock()
        mock_recorder.async_add_executor_job = AsyncMock(return_value={})

        with patch(
            "homeassistant.components.recorder.get_instance",
            return_value=mock_recorder,
        ):
            await coordinator._update_zone("zone1", now, 60.0)
            await coordinator._update_zone("zone2", now, 60.0)

        # Zone 1 should be normal (has valid temp, first successful update)
        zone1 = coordinator._controller.get_zone_runtime("zone1")
        assert zone1 is not None
        assert zone1.state.zone_status == ZoneStatus.NORMAL

        # Zone 2 should still be initializing (temp unavailable, no successful update)
        # Zones don't report "degraded" until they've had a successful update
        zone2 = coordinator._controller.get_zone_runtime("zone2")
        assert zone2 is not None
        assert zone2.state.zone_status == ZoneStatus.INITIALIZING

    async def test_zone_fail_safe_after_one_hour(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        """Test that a NORMAL zone enters fail-safe after 1 hour of failures."""
        mock_config_entry.add_to_hass(hass)
        hass.states.async_set("sensor.zone1_temp", "unavailable")
        hass.states.async_set("switch.zone1_valve", "off")

        coordinator = UFHControllerDataUpdateCoordinator(hass, mock_config_entry)

        # Zone must be NORMAL to use the full FAIL_SAFE_TIMEOUT
        zone1 = coordinator._controller.get_zone_runtime("zone1")
        assert zone1 is not None
        zone1.state.zone_status = ZoneStatus.NORMAL
        zone1.state.last_successful_update = datetime.now(UTC) - timedelta(
            seconds=FAIL_SAFE_TIMEOUT + 60
        )

        now = datetime.now(UTC)
        coordinator._controller.state.observation_start = now - timedelta(hours=1)

        mock_recorder = MagicMock()
        mock_recorder.async_add_executor_job = AsyncMock(return_value={})

        with patch(
            "homeassistant.components.recorder.get_instance",
            return_value=mock_recorder,
        ):
            await coordinator._update_zone("zone1", now, 60.0)

        # Zone should be in fail-safe
        assert zone1.state.zone_status == ZoneStatus.FAIL_SAFE

    async def test_zone_fail_safe_closes_only_that_zone(
        self,
        hass: HomeAssistant,
        mock_config_entry_multiple_zones: MockConfigEntry,
    ) -> None:
        """Test that zone fail-safe only closes that zone's valve."""
        mock_config_entry_multiple_zones.add_to_hass(hass)
        hass.states.async_set("sensor.zone1_temp", "20.5")
        hass.states.async_set("sensor.zone2_temp", "unavailable")
        hass.states.async_set("switch.zone1_valve", "off")
        hass.states.async_set("switch.zone2_valve", "on")

        coordinator = UFHControllerDataUpdateCoordinator(
            hass, mock_config_entry_multiple_zones
        )

        # Set zone2's last_successful_update to more than 1 hour ago
        zone2 = coordinator._controller.get_zone_runtime("zone2")
        assert zone2 is not None
        zone2.state.last_successful_update = datetime.now(UTC) - timedelta(
            seconds=FAIL_SAFE_TIMEOUT + 60
        )

        now = datetime.now(UTC)
        coordinator._controller.state.observation_start = now - timedelta(hours=1)

        mock_recorder = MagicMock()
        mock_recorder.async_add_executor_job = AsyncMock(return_value={})

        with patch(
            "homeassistant.components.recorder.get_instance",
            return_value=mock_recorder,
        ):
            await coordinator._update_zone("zone1", now, 60.0)
            await coordinator._update_zone("zone2", now, 60.0)

        # Zone 1 should be normal
        zone1 = coordinator._controller.get_zone_runtime("zone1")
        assert zone1 is not None
        assert zone1.state.zone_status == ZoneStatus.NORMAL

        # Zone 2 should be in fail-safe
        assert zone2.state.zone_status == ZoneStatus.FAIL_SAFE

    async def test_zone_recovery_from_degraded(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        """Test zone recovers from degraded status when temp becomes available."""
        mock_config_entry.add_to_hass(hass)
        # Start with valid temp for first successful update
        hass.states.async_set("sensor.zone1_temp", "20.5")
        hass.states.async_set("switch.zone1_valve", "off")

        coordinator = UFHControllerDataUpdateCoordinator(hass, mock_config_entry)

        now = datetime.now(UTC)
        coordinator._controller.state.observation_start = now - timedelta(hours=1)

        mock_recorder = MagicMock()
        mock_recorder.async_add_executor_job = AsyncMock(return_value={})

        with patch(
            "homeassistant.components.recorder.get_instance",
            return_value=mock_recorder,
        ):
            # First update - successful, zone goes to NORMAL
            await coordinator._update_zone("zone1", now, 60.0)

        zone1 = coordinator._controller.get_zone_runtime("zone1")
        assert zone1 is not None
        assert zone1.state.zone_status == ZoneStatus.NORMAL

        # Now make temp unavailable
        hass.states.async_set("sensor.zone1_temp", "unavailable")

        with patch(
            "homeassistant.components.recorder.get_instance",
            return_value=mock_recorder,
        ):
            # Second update - failure, zone goes to DEGRADED
            await coordinator._update_zone("zone1", now + timedelta(seconds=60), 60.0)

        assert zone1.state.zone_status == ZoneStatus.DEGRADED

        # Fix the temperature sensor
        hass.states.async_set("sensor.zone1_temp", "21.0")

        with patch(
            "homeassistant.components.recorder.get_instance",
            return_value=mock_recorder,
        ):
            # Third update - zone should recover to NORMAL
            await coordinator._update_zone("zone1", now + timedelta(seconds=120), 60.0)

        assert zone1.state.zone_status == ZoneStatus.NORMAL

    async def test_state_dict_includes_zone_status(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        """Test state dict includes zone status."""
        mock_config_entry.add_to_hass(hass)
        hass.states.async_set("sensor.zone1_temp", "20.5")
        hass.states.async_set("switch.zone1_valve", "off")

        coordinator = UFHControllerDataUpdateCoordinator(hass, mock_config_entry)

        state_dict = coordinator._build_state_dict()

        # Check zone status is included
        assert "zones" in state_dict
        assert "zone1" in state_dict["zones"]
        assert "zone_status" in state_dict["zones"]["zone1"]
        # Before first update, zone is initializing
        assert state_dict["zones"]["zone1"]["zone_status"] == "initializing"

        # Check zone counts are in controller data
        assert "controller" in state_dict
        controller_data = state_dict["controller"]
        assert "zones_degraded" in controller_data
        assert "zones_fail_safe" in controller_data


class TestValveUnavailability:
    """Test valve entity unavailability triggers degraded/fail-safe."""

    async def test_valve_unavailable_sets_zone_degraded(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        """Test that valve entity state 'unavailable' sets zone to degraded."""
        mock_config_entry.add_to_hass(hass)
        hass.states.async_set("sensor.zone1_temp", "20.5")
        hass.states.async_set("switch.zone1_valve", "unavailable")

        coordinator = UFHControllerDataUpdateCoordinator(hass, mock_config_entry)

        # First, set zone to NORMAL (as if it had a successful update)
        runtime = coordinator._controller.get_zone_runtime("zone1")
        assert runtime is not None
        runtime.state.zone_status = ZoneStatus.NORMAL
        runtime.state.last_successful_update = datetime.now(UTC)

        now = datetime.now(UTC)
        coordinator._controller.state.observation_start = now - timedelta(hours=1)

        mock_recorder = MagicMock()
        mock_recorder.async_add_executor_job = AsyncMock(return_value={})

        with patch(
            "homeassistant.components.recorder.get_instance",
            return_value=mock_recorder,
        ):
            await coordinator._update_zone("zone1", now, 60.0)

        assert runtime.state.zone_status == ZoneStatus.DEGRADED

    async def test_valve_not_found_sets_zone_degraded(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        """Test that valve entity not found (None) sets zone to degraded."""
        mock_config_entry.add_to_hass(hass)
        hass.states.async_set("sensor.zone1_temp", "20.5")
        # Do NOT set valve entity - hass.states.get will return None

        coordinator = UFHControllerDataUpdateCoordinator(hass, mock_config_entry)

        # Set zone to NORMAL
        runtime = coordinator._controller.get_zone_runtime("zone1")
        assert runtime is not None
        runtime.state.zone_status = ZoneStatus.NORMAL
        runtime.state.last_successful_update = datetime.now(UTC)

        now = datetime.now(UTC)
        coordinator._controller.state.observation_start = now - timedelta(hours=1)

        mock_recorder = MagicMock()
        mock_recorder.async_add_executor_job = AsyncMock(return_value={})

        with patch(
            "homeassistant.components.recorder.get_instance",
            return_value=mock_recorder,
        ):
            await coordinator._update_zone("zone1", now, 60.0)

        # Valve not found maps to UNAVAILABLE via ValveState.from_ha_state(None)
        assert runtime.state.valve_state == ValveState.UNAVAILABLE
        assert runtime.state.zone_status == ZoneStatus.DEGRADED

    async def test_valve_unknown_sets_zone_degraded(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        """Test that valve entity state 'unknown' sets zone to degraded."""
        mock_config_entry.add_to_hass(hass)
        hass.states.async_set("sensor.zone1_temp", "20.5")
        hass.states.async_set("switch.zone1_valve", "unknown")

        coordinator = UFHControllerDataUpdateCoordinator(hass, mock_config_entry)

        # Set zone to NORMAL
        runtime = coordinator._controller.get_zone_runtime("zone1")
        assert runtime is not None
        runtime.state.zone_status = ZoneStatus.NORMAL
        runtime.state.last_successful_update = datetime.now(UTC)

        now = datetime.now(UTC)
        coordinator._controller.state.observation_start = now - timedelta(hours=1)

        mock_recorder = MagicMock()
        mock_recorder.async_add_executor_job = AsyncMock(return_value={})

        with patch(
            "homeassistant.components.recorder.get_instance",
            return_value=mock_recorder,
        ):
            await coordinator._update_zone("zone1", now, 60.0)

        assert runtime.state.valve_state == ValveState.UNKNOWN
        assert runtime.state.zone_status == ZoneStatus.DEGRADED

    async def test_valve_unavailable_fail_safe_after_one_hour(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        """Test that valve unavailable for >1 hour triggers fail-safe."""
        mock_config_entry.add_to_hass(hass)
        hass.states.async_set("sensor.zone1_temp", "20.5")
        hass.states.async_set("switch.zone1_valve", "unavailable")

        coordinator = UFHControllerDataUpdateCoordinator(hass, mock_config_entry)

        # Zone must be NORMAL to use the full FAIL_SAFE_TIMEOUT
        runtime = coordinator._controller.get_zone_runtime("zone1")
        assert runtime is not None
        runtime.state.zone_status = ZoneStatus.NORMAL
        runtime.state.last_successful_update = datetime.now(UTC) - timedelta(
            seconds=FAIL_SAFE_TIMEOUT + 60
        )

        now = datetime.now(UTC)
        coordinator._controller.state.observation_start = now - timedelta(hours=1)

        mock_recorder = MagicMock()
        mock_recorder.async_add_executor_job = AsyncMock(return_value={})

        with patch(
            "homeassistant.components.recorder.get_instance",
            return_value=mock_recorder,
        ):
            await coordinator._update_zone("zone1", now, 60.0)

        assert runtime.state.zone_status == ZoneStatus.FAIL_SAFE

    async def test_valve_recovery_from_unavailable(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        """Test zone recovers from degraded when valve becomes available."""
        mock_config_entry.add_to_hass(hass)
        hass.states.async_set("sensor.zone1_temp", "20.5")
        hass.states.async_set("switch.zone1_valve", "off")

        coordinator = UFHControllerDataUpdateCoordinator(hass, mock_config_entry)

        now = datetime.now(UTC)
        coordinator._controller.state.observation_start = now - timedelta(hours=1)

        mock_recorder = MagicMock()
        mock_recorder.async_add_executor_job = AsyncMock(return_value={})

        with patch(
            "homeassistant.components.recorder.get_instance",
            return_value=mock_recorder,
        ):
            # First update: successful, zone goes to NORMAL
            await coordinator._update_zone("zone1", now, 60.0)

        runtime = coordinator._controller.get_zone_runtime("zone1")
        assert runtime is not None
        assert runtime.state.zone_status == ZoneStatus.NORMAL

        # Make valve unavailable
        hass.states.async_set("switch.zone1_valve", "unavailable")

        with patch(
            "homeassistant.components.recorder.get_instance",
            return_value=mock_recorder,
        ):
            # Second update: valve unavailable → degraded
            await coordinator._update_zone("zone1", now + timedelta(seconds=60), 60.0)

        assert runtime.state.zone_status == ZoneStatus.DEGRADED

        # Restore valve
        hass.states.async_set("switch.zone1_valve", "off")

        with patch(
            "homeassistant.components.recorder.get_instance",
            return_value=mock_recorder,
        ):
            # Third update: valve available again → recovered to NORMAL
            await coordinator._update_zone("zone1", now + timedelta(seconds=120), 60.0)

        assert runtime.state.zone_status == ZoneStatus.NORMAL


class TestTempEntityNotFound:
    """Test temperature entity not found warning."""

    async def test_temp_entity_not_found_logs_warning(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Test that temp entity not found logs a warning."""
        mock_config_entry.add_to_hass(hass)
        # Do NOT set temp sensor entity - hass.states.get will return None
        hass.states.async_set("switch.zone1_valve", "off")

        coordinator = UFHControllerDataUpdateCoordinator(hass, mock_config_entry)

        now = datetime.now(UTC)
        coordinator._controller.state.observation_start = now - timedelta(hours=1)

        mock_recorder = MagicMock()
        mock_recorder.async_add_executor_job = AsyncMock(return_value={})

        with (
            patch(
                "homeassistant.components.recorder.get_instance",
                return_value=mock_recorder,
            ),
            caplog.at_level(logging.WARNING),
        ):
            await coordinator._update_zone("zone1", now, 60.0)

        assert any(
            "Temperature entity sensor.zone1_temp not found for zone zone1"
            in record.message
            for record in caplog.records
        )


class TestInitializingTimeout:
    """Test shorter fail-safe timeout during initialization."""

    async def test_initializing_timeout_triggers_fail_safe(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        """Zone never gets successful update, enters FAIL_SAFE."""
        mock_config_entry.add_to_hass(hass)
        hass.states.async_set("sensor.zone1_temp", "unavailable")
        hass.states.async_set("switch.zone1_valve", "off")

        coordinator = UFHControllerDataUpdateCoordinator(hass, mock_config_entry)

        zone1 = coordinator._controller.get_zone_runtime("zone1")
        assert zone1 is not None
        assert zone1.state.zone_status == ZoneStatus.INITIALIZING

        now = datetime.now(UTC)
        coordinator._controller.state.observation_start = now - timedelta(hours=1)

        mock_recorder = MagicMock()
        mock_recorder.async_add_executor_job = AsyncMock(return_value={})

        with patch(
            "homeassistant.components.recorder.get_instance",
            return_value=mock_recorder,
        ):
            # First update: starts failure tracking
            await coordinator._update_zone("zone1", now, 60.0)

        assert zone1.state.zone_status == ZoneStatus.INITIALIZING

        # After INITIALIZING_TIMEOUT: should enter fail-safe
        later = now + timedelta(seconds=INITIALIZING_TIMEOUT + 1)
        with patch(
            "homeassistant.components.recorder.get_instance",
            return_value=mock_recorder,
        ):
            await coordinator._update_zone("zone1", later, 60.0)

        assert zone1.state.zone_status == ZoneStatus.FAIL_SAFE

    async def test_initializing_timeout_logs_correct_timeout(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Fail-safe log message reports the initializing timeout, not 1 hour."""
        mock_config_entry.add_to_hass(hass)
        hass.states.async_set("sensor.zone1_temp", "unavailable")
        hass.states.async_set("switch.zone1_valve", "off")

        coordinator = UFHControllerDataUpdateCoordinator(hass, mock_config_entry)

        now = datetime.now(UTC)
        coordinator._controller.state.observation_start = now - timedelta(hours=1)

        mock_recorder = MagicMock()
        mock_recorder.async_add_executor_job = AsyncMock(return_value={})

        with patch(
            "homeassistant.components.recorder.get_instance",
            return_value=mock_recorder,
        ):
            await coordinator._update_zone("zone1", now, 60.0)

        later = now + timedelta(seconds=INITIALIZING_TIMEOUT + 1)
        with (
            patch(
                "homeassistant.components.recorder.get_instance",
                return_value=mock_recorder,
            ),
            caplog.at_level(logging.ERROR),
        ):
            await coordinator._update_zone("zone1", later, 60.0)

        assert any(
            f"after {INITIALIZING_TIMEOUT} seconds" in record.message
            for record in caplog.records
        )


class TestSummerModeFallbackRespectsMode:
    """
    Test the summer mode fallback honours the active operation mode.

    Handing heating authority to the boiler with 'auto' is only appropriate in
    heat mode, where the controller is actively heating and valve-controller
    fallback thermostats may physically open a valve that needs supply. In every
    explicit mode the user has already stated the intent, so a zone failure must
    not silently override it.
    """

    @staticmethod
    async def _run_loop_with_failed_zone(
        hass: HomeAssistant,
        entry: MockConfigEntry,
        mode: OperationMode,
    ) -> list[str]:
        """
        Run one control loop with zone2 in fail-safe and zone1 healthy.

        Returns the summer mode options requested during that loop.
        """
        entry.add_to_hass(hass)
        hass.states.async_set("sensor.zone1_temp", "20.5")
        hass.states.async_set("sensor.zone2_temp", "unavailable")
        hass.states.async_set("switch.zone1_valve", "on")
        hass.states.async_set("switch.zone2_valve", "on")
        hass.states.async_set("select.summer_mode", "winter")
        hass.states.async_set("binary_sensor.dhw_active", "off")

        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        summer_mode_calls: list[str] = []

        async def track_select_call(call: ServiceCall) -> None:
            summer_mode_calls.append(call.data["option"])

        hass.services.async_register("select", "select_option", track_select_call)
        hass.services.async_register("switch", "turn_on", AsyncMock())
        hass.services.async_register("switch", "turn_off", AsyncMock())

        coordinator = entry.runtime_data.coordinator
        coordinator.controller.mode = mode

        # Zone2 has been failing for longer than the fail-safe timeout
        zone2 = coordinator.controller.get_zone_runtime("zone2")
        assert zone2 is not None
        zone2.state.last_successful_update = datetime.now(UTC) - timedelta(
            seconds=FAIL_SAFE_TIMEOUT + 60
        )

        await coordinator.async_refresh()
        await hass.async_block_till_done()

        # Precondition: exactly one zone failed, so the controller is degraded
        assert zone2.state.zone_status == ZoneStatus.FAIL_SAFE
        assert coordinator.status == ControllerStatus.DEGRADED

        return summer_mode_calls

    async def test_flush_mode_keeps_summer(
        self,
        hass: HomeAssistant,
        mock_config_entry_multiple_zones: MockConfigEntry,
    ) -> None:
        """
        Test flush mode keeps summer when a zone fails.

        Flush means circulate without firing the boiler. Delegating to 'auto'
        here lets the boiler heat on its own curve, and with the failed zones'
        valves forced shut all of that heat is driven into whichever loops
        remain open.
        """
        calls = await self._run_loop_with_failed_zone(
            hass, mock_config_entry_multiple_zones, OperationMode.FLUSH
        )

        assert SummerMode.AUTO not in calls
        assert calls[-1] == SummerMode.SUMMER

    async def test_all_off_mode_keeps_summer(
        self,
        hass: HomeAssistant,
        mock_config_entry_multiple_zones: MockConfigEntry,
    ) -> None:
        """Test all_off mode keeps summer when a zone fails."""
        calls = await self._run_loop_with_failed_zone(
            hass, mock_config_entry_multiple_zones, OperationMode.ALL_OFF
        )

        assert SummerMode.AUTO not in calls
        assert calls[-1] == SummerMode.SUMMER

    async def test_all_on_mode_keeps_winter(
        self,
        hass: HomeAssistant,
        mock_config_entry_multiple_zones: MockConfigEntry,
    ) -> None:
        """
        Test all_on mode keeps winter when a zone fails.

        Winter is already the seeded state, so the correct behaviour is to leave
        it alone rather than to request anything.
        """
        calls = await self._run_loop_with_failed_zone(
            hass, mock_config_entry_multiple_zones, OperationMode.ALL_ON
        )

        assert SummerMode.AUTO not in calls
        assert all(option == SummerMode.WINTER for option in calls)

    async def test_heat_mode_still_delegates_to_auto(
        self,
        hass: HomeAssistant,
        mock_config_entry_multiple_zones: MockConfigEntry,
    ) -> None:
        """
        Test heat mode still delegates to auto when a zone fails.

        This is the behaviour the fallback exists for and must be preserved.
        """
        calls = await self._run_loop_with_failed_zone(
            hass, mock_config_entry_multiple_zones, OperationMode.HEAT
        )

        assert calls[-1] == SummerMode.AUTO


class TestOffModeSkipsFailSafeActions:
    """
    Test off mode writes no outputs when the controller enters fail-safe.

    Off mode means the integration takes no actions at all, leaving the manifold
    to whatever else is managing it. Zone failure tracking still runs in off
    mode, so the controller can reach fail-safe there; doing so must not start
    driving valves, pump, heat request or summer mode.
    """

    async def test_off_mode_writes_nothing_in_fail_safe(
        self,
        hass: HomeAssistant,
        mock_config_entry_all_entities: MockConfigEntry,
    ) -> None:
        """Test no service calls are made in off mode once all zones fail."""
        mock_config_entry_all_entities.add_to_hass(hass)
        hass.states.async_set("sensor.zone1_temp", "20.5")
        hass.states.async_set("switch.zone1_valve", "on")
        hass.states.async_set("switch.pump_request", "on")
        hass.states.async_set("switch.heat_request", "on")
        hass.states.async_set("select.summer_mode", "winter")
        hass.states.async_set("binary_sensor.dhw_active", "off")

        await hass.config_entries.async_setup(mock_config_entry_all_entities.entry_id)
        await hass.async_block_till_done()

        service_calls: list[str] = []

        async def track_call(call: ServiceCall) -> None:
            service_calls.append(f"{call.domain}.{call.service}")

        hass.services.async_register("switch", "turn_on", track_call)
        hass.services.async_register("switch", "turn_off", track_call)
        hass.services.async_register("select", "select_option", track_call)

        coordinator = mock_config_entry_all_entities.runtime_data.coordinator
        coordinator.controller.mode = OperationMode.OFF

        # The only zone has been failing for longer than the fail-safe timeout
        hass.states.async_set("sensor.zone1_temp", "unavailable")
        zone1 = coordinator.controller.get_zone_runtime("zone1")
        assert zone1 is not None
        zone1.state.last_successful_update = datetime.now(UTC) - timedelta(
            seconds=FAIL_SAFE_TIMEOUT + 60
        )

        await coordinator.async_refresh()
        await hass.async_block_till_done()

        assert coordinator.status == ControllerStatus.FAIL_SAFE
        assert service_calls == []

    async def test_heat_mode_still_executes_fail_safe(
        self,
        hass: HomeAssistant,
        mock_config_entry_all_entities: MockConfigEntry,
    ) -> None:
        """Test the fail-safe path still runs in heat mode."""
        mock_config_entry_all_entities.add_to_hass(hass)
        hass.states.async_set("sensor.zone1_temp", "20.5")
        hass.states.async_set("switch.zone1_valve", "on")
        hass.states.async_set("switch.pump_request", "on")
        hass.states.async_set("switch.heat_request", "on")
        hass.states.async_set("select.summer_mode", "winter")
        hass.states.async_set("binary_sensor.dhw_active", "off")

        await hass.config_entries.async_setup(mock_config_entry_all_entities.entry_id)
        await hass.async_block_till_done()

        service_calls: list[str] = []

        async def track_call(call: ServiceCall) -> None:
            service_calls.append(f"{call.domain}.{call.service}")

        hass.services.async_register("switch", "turn_on", track_call)
        hass.services.async_register("switch", "turn_off", track_call)
        hass.services.async_register("select", "select_option", track_call)

        coordinator = mock_config_entry_all_entities.runtime_data.coordinator

        hass.states.async_set("sensor.zone1_temp", "unavailable")
        zone1 = coordinator.controller.get_zone_runtime("zone1")
        assert zone1 is not None
        zone1.state.last_successful_update = datetime.now(UTC) - timedelta(
            seconds=FAIL_SAFE_TIMEOUT + 60
        )

        await coordinator.async_refresh()
        await hass.async_block_till_done()

        assert coordinator.status == ControllerStatus.FAIL_SAFE
        assert "switch.turn_off" in service_calls
        assert "select.select_option" in service_calls
