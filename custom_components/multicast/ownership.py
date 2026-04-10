"""Device ownership tracking for overlapping MultiCast groups."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.core import HomeAssistant

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


def claim_devices(hass: HomeAssistant, entry_id: str, device_uuids: list[str]) -> None:
    """Claim ownership of devices for a group."""
    owner_map = hass.data[DOMAIN].setdefault("_device_owner", {})
    for uuid in device_uuids:
        prev = owner_map.get(uuid)
        if prev and prev != entry_id:
            _LOGGER.info("Device %s transferred from group %s to %s", uuid[:8], prev[:8], entry_id[:8])
        owner_map[uuid] = entry_id


def release_devices(hass: HomeAssistant, entry_id: str) -> None:
    """Release all devices owned by this group."""
    owner_map = hass.data[DOMAIN].get("_device_owner", {})
    to_remove = [uuid for uuid, eid in owner_map.items() if eid == entry_id]
    for uuid in to_remove:
        del owner_map[uuid]


def get_owned_devices(hass: HomeAssistant, entry_id: str, all_uuids: list[str]) -> list[str]:
    """Return only device UUIDs owned by this group (or unowned)."""
    owner_map = hass.data[DOMAIN].get("_device_owner", {})
    return [uuid for uuid in all_uuids if owner_map.get(uuid, entry_id) == entry_id]
