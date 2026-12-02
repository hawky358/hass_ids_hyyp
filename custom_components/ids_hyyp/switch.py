"""Support for IDS Hyyp Switches."""
from __future__ import annotations

from typing import Any

from pyhyypapihawkmod.exceptions import HTTPError, HyypApiError
import voluptuous as vol

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_platform
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.exceptions import ServiceValidationError

from .const import ATTR_BYPASS_CODE, DATA_COORDINATOR, DOMAIN, SERVICE_BYPASS_ZONE
from .coordinator import HyypDataUpdateCoordinator
from .entity import HyypPartitionEntity

PARALLEL_UPDATES = 1
async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up Hyyp switch based on a config entry."""
    coordinator: HyypDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id][
        DATA_COORDINATOR
    ]
    bypass_code = entry.options.get(ATTR_BYPASS_CODE)

    async_add_entities(
        [
            HyypSwitch(coordinator, site_id, partition_id, zone_id, bypass_code)
            for site_id in coordinator.data
            for partition_id in coordinator.data[site_id]["partitions"]
            for zone_id in coordinator.data[site_id]["partitions"][partition_id][
                "zones"
            ]
        ]
    )

    platform = entity_platform.async_get_current_platform()

    platform.async_register_entity_service(
        SERVICE_BYPASS_ZONE,
        {vol.Required(ATTR_BYPASS_CODE): str},
        "perform_zone_bypass_code",
    )


class HyypSwitch(HyypPartitionEntity, SwitchEntity):
    """Representation of a IDS Hyyp entity Switch."""

    _attr_device_class = SwitchDeviceClass.SWITCH

    def __init__(
        self,
        coordinator: HyypDataUpdateCoordinator,
        site_id: int,
        partition_id: int,
        zone_id: str,
        bypass_code: str | None,
    ) -> None:
        """Initialize the switch."""
        super().__init__(coordinator, site_id, partition_id)
        self._bypass_code = bypass_code
        self._zone_id = zone_id
        zone_name = self.partition_data["zones"][zone_id]["name"].title()
        
        self._attr_name = f"{zone_name} Bypass"
        self._attr_unique_id = (
            f"{self._site_id}_{partition_id}_{zone_id}_bypass"
        )

    @property
    def available(self) -> bool:
        """Check if device is reporting online from api."""
        return bool(self.data["isOnline"])

    @property
    def is_on(self) -> bool:
        """Return the state of the switch."""
        return bool(
            self.partition_data["zones"][self._zone_id].get("bypassed", False)
        )
    
    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return extra IDS zone state for dashboards and automations."""
        zone = self.partition_data["zones"][self._zone_id]
        return {
            "violated": bool(zone.get("openviolated", False)),
            "tampered": bool(zone.get("tampered", False)),
            "triggered": bool(zone.get("triggered", False)),
            "stay_bypassed": bool(zone.get("stay_bypassed", False)),
        }

    async def _async_set_bypass(self, desired_bypassed: bool, code: str | None) -> None:
        """Toggle IDS zone bypass to reach the desired state.

        The IDS API only exposes a single toggle, so only send it when the
        current state differs from what is requested. This keeps the HA switch
        and the panel from drifting out of sync.
        """
        action = "bypass" if desired_bypassed else "un-bypass"

        if bool(self.partition_data["zones"][self._zone_id].get("bypassed", False)) == desired_bypassed:
            # Already in the requested state; nothing to toggle.
            await self.coordinator.async_request_refresh()
            return

        try:
            update_ok = await self.hass.async_add_executor_job(
                self.coordinator.hyyp_client.set_zone_bypass,
                self._zone_id,
                self._partition_id,
                0,
                code,
            )

        except (HTTPError, HyypApiError) as err:
            raise HyypApiError(f"Failed to {action} zone {self._attr_name}") from err

        if update_ok["status"] == "SUCCESS":
            await self.coordinator.async_request_refresh()

        elif update_ok["status"] == "PENDING":
            raise ServiceValidationError(
                f"Zone: {self._attr_name} - IDS Server did not verify successful zone "
                f"{action}. Please refresh and confirm or try again."
            )

        else:
            raise HyypApiError(
                f"Failed to {action} zone {self._attr_name}, failed with: {update_ok}"
            )

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Bypass the zone (switch on = bypassed)."""
        await self._async_set_bypass(True, self._bypass_code)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Remove the zone bypass (switch off = active)."""
        await self._async_set_bypass(False, self._bypass_code)

    async def perform_zone_bypass_code(self, code: Any = None) -> None:
        """Service to toggle bypass using a code when none is set in options."""
        desired_bypassed = not bool(
            self.partition_data["zones"][self._zone_id].get("bypassed", False)
        )
        await self._async_set_bypass(desired_bypassed, code)
