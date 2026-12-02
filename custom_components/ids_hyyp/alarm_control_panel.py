"""Support for IDS Hyyp alarms."""

from __future__ import annotations

import json
import logging
from typing import Any

from homeassistant.components.alarm_control_panel import (
    AlarmControlPanelEntity,
    AlarmControlPanelEntityFeature,
    AlarmControlPanelState,
    CodeFormat,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.exceptions import ServiceValidationError
from pyhyypapihawkmod.exceptions import HTTPError, HyypApiError

from .const import ATTR_ARM_CODE, DATA_COORDINATOR, DOMAIN
from .coordinator import HyypDataUpdateCoordinator
from .entity import HyypPartitionEntity

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 1
async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up alarm control panel."""
    coordinator: HyypDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id][
        DATA_COORDINATOR
    ]
    arm_code = entry.options.get(ATTR_ARM_CODE)

    async_add_entities(
        [
            HyypAlarm(coordinator, site_id, partition_id, arm_code)
            for site_id in coordinator.data
            for partition_id in coordinator.data[site_id]["partitions"]
        ],
    )


class HyypAlarm(HyypPartitionEntity, AlarmControlPanelEntity):
    """Representation of a Hyyp alarm control panel."""

    coordinator: HyypDataUpdateCoordinator
    _attr_supported_features = (
        AlarmControlPanelEntityFeature.ARM_HOME
        | AlarmControlPanelEntityFeature.ARM_AWAY
        | AlarmControlPanelEntityFeature.TRIGGER
    )
    _attr_code_format = CodeFormat.NUMBER

    def __init__(
        self,
        coordinator: HyypDataUpdateCoordinator,
        site_id: int,
        partition_id: int,
        arm_code: str | None,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, site_id, partition_id)
        self._attr_name = self.partition_data["name"]
        self._arm_code = arm_code
        self._attr_unique_id = f"{self._site_id}_{partition_id}"
        self._attr_code_arm_required = not bool(arm_code)
        self._last_arm_failure: dict[str, Any] | None = None
        self._arm_home_profile_id = (
            (list(self.partition_data["stayProfiles"])[0])
            if self.partition_data["stayProfiles"]
            else 0
        )  # Supports multiple stay profiles. Assume first is arm home.

    async def async_added_to_hass(self) -> None:
        """Subscribe to arm/disarm failure notifications from IDS (via FCM)."""
        await super().async_added_to_hass()
        self.coordinator._register_arm_fail_cause_callback(self._arm_failure_callback)

    def _arm_failure_callback(self, message: str) -> None:
        """Store the latest arm/disarm failure reason for this panel."""
        try:
            self._last_arm_failure = json.loads(message)
        except (TypeError, ValueError):
            self._last_arm_failure = {"body": message}
        self.schedule_update_ha_state()

    @property
    def available(self) -> bool:
        """Check if device is reporting online from api."""
        return bool(self.data["isOnline"])

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose the most recent arm/disarm failure reason, if any.

        IDS confirms arm/disarm asynchronously: arm_site returns only that the
        command was accepted, and the real reason for a failure arrives later
        over FCM. Surfacing it here means automations can see why an arm failed
        without a separate sensor.
        """
        failure = self._last_arm_failure or {}
        return {
            "last_arm_failure_reason": failure.get("body"),
            "last_arm_failure_title": failure.get("title"),
            "last_arm_failure_time": failure.get("timestamp"),
        }

    @property
    def alarm_state(self) -> StateType:
        """Update alarm state."""
        if self.partition_data["alarm"]:
            return AlarmControlPanelState.TRIGGERED

        if self.partition_data["armed"]:
            if "stayArmed" in self.partition_data and self.partition_data["stayArmed"]:
                return AlarmControlPanelState.ARMED_HOME
            return AlarmControlPanelState.ARMED_AWAY

        return AlarmControlPanelState.DISARMED

    async def async_alarm_disarm(self, code: str | None = None) -> None:
        """Send disarm command."""
        _code = code if not bool(self._arm_code) else self._arm_code

        try:
            update_ok = await self.hass.async_add_executor_job(
                self.coordinator.hyyp_client.arm_site,
                self._site_id,
                False,
                _code,
                self._partition_id,
            )

        except (HTTPError, HyypApiError) as err:
            raise HyypApiError("Cannot disarm alarm") from err

        await self.coordinator.async_request_refresh()
        if update_ok["status"] != "SUCCESS":
            raise ServiceValidationError("Cannot disarm alarm. Refresh, confirm and try again")

    async def async_alarm_arm_away(self, code: str | None = None) -> None:
        """Send arm away command."""
        _code = code if not bool(self._arm_code) else self._arm_code

        try:
            update_ok = await self.hass.async_add_executor_job(
                self.coordinator.hyyp_client.arm_site,
                self._site_id,
                True,
                _code,
                self._partition_id,
            )

        except (HTTPError, HyypApiError) as err:
            raise HyypApiError("Cannot arm alarm") from err

        await self.coordinator.async_request_refresh()
        if update_ok["status"] != "SUCCESS":
            raise ServiceValidationError("Cannot arm alarm. Check for violated zones or refresh, confirm and try again")

    async def async_alarm_arm_home(self, code: str | None = None) -> None:
        """Send arm home command."""
        _code = code if not bool(self._arm_code) else self._arm_code

        try:
            update_ok = await self.hass.async_add_executor_job(
                self.coordinator.hyyp_client.arm_site,
                self._site_id,
                True,
                _code,
                self._partition_id,
                self._arm_home_profile_id,
            )

        except (HTTPError, HyypApiError) as err:
            raise HyypApiError("Cannot arm home alarm") from err

        await self.coordinator.async_request_refresh()
        if update_ok["status"] != "SUCCESS":
            raise ServiceValidationError("Cannot arm alarm. Check for violated zones or refresh, confirm and try again")

    async def async_alarm_trigger(self, code: str | None = None) -> None:
        """Send alarm trigger."""
        _code = code if not bool(self._arm_code) else self._arm_code

        try:
            update_ok = await self.hass.async_add_executor_job(
                self.coordinator.hyyp_client.trigger_alarm,
                self._site_id,
                _code,
                self._partition_id,
            )

        except (HTTPError, HyypApiError) as err:
            raise HyypApiError("Cannot trigger alarm") from err

        await self.coordinator.async_request_refresh()
        if update_ok["status"] != "SUCCESS":
            raise ServiceValidationError("Cannot trigger alarm, confirm and try again")
