"""The MultiCast integration."""

from __future__ import annotations

import logging
import re

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import entity_registry as er

from .cast_manager import CastManager
from .const import CONF_DEVICES, DOMAIN, PlaylistMode
from .coordinator import SyncCoordinator
from .playlist import MediaItem, PlaylistManager

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.MEDIA_PLAYER]

_YT_PATTERNS = [
    re.compile(r"(?:https?://)?(?:www\.)?youtube\.com/watch\?v=([a-zA-Z0-9_-]{11})"),
    re.compile(r"(?:https?://)?youtu\.be/([a-zA-Z0-9_-]{11})"),
    re.compile(r"(?:https?://)?(?:www\.)?youtube\.com/embed/([a-zA-Z0-9_-]{11})"),
    re.compile(r"(?:https?://)?(?:www\.)?youtube\.com/shorts/([a-zA-Z0-9_-]{11})"),
]

# Service schemas — #3: entity_id optional field for targeting specific groups
SCHEMA_PLAY_MEDIA = vol.Schema({
    vol.Required("media_url"): str,
    vol.Optional("entity_id"): str,
})
SCHEMA_ADD_TO_PLAYLIST = vol.Schema({
    vol.Required("media_url"): str,
    vol.Optional("title", default=""): str,
    vol.Optional("entity_id"): str,
})
SCHEMA_SET_PLAYLIST_MODE = vol.Schema({
    vol.Required("mode"): vol.In(["single", "repeat", "shuffle"]),
    vol.Optional("entity_id"): str,
})


def _extract_youtube_id(url: str) -> str | None:
    for pattern in _YT_PATTERNS:
        match = pattern.search(url)
        if match:
            return match.group(1)
    return None


def _is_external_url(url: str) -> bool:
    """Check if URL is an external http(s) URL (not local path)."""
    return url.startswith("http://") or url.startswith("https://")


def _process_media_url(hass: HomeAssistant, url: str) -> str:
    """Process media URL: sign local paths, skip external URLs (#7, #12)."""
    if _is_external_url(url):
        return url  # Don't sign external URLs

    # Local path — use HA's processor (signs with auth token)
    from homeassistant.components.media_player import async_process_play_media_url
    return async_process_play_media_url(hass, url)


from .ownership import claim_devices, release_devices, get_owned_devices


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN].setdefault("_device_owner", {})

    # #5: Get HA's shared Zeroconf instance
    zconf = None
    try:
        from homeassistant.components.zeroconf import async_get_instance
        zconf = await async_get_instance(hass)
    except Exception:
        _LOGGER.debug("Could not get shared Zeroconf, pychromecast will create its own")

    cast_manager = CastManager(hass, zconf=zconf)
    playlist = PlaylistManager()

    device_uuids = entry.data.get(CONF_DEVICES, [])
    _LOGGER.info("MultiCast: connecting to %d device(s)", len(device_uuids))
    try:
        await cast_manager.connect_devices(device_uuids)
    except Exception as err:
        _LOGGER.warning("Could not connect to Cast devices: %s", err)

    coordinator = SyncCoordinator(hass, cast_manager, entry)

    hass.data[DOMAIN][entry.entry_id] = {
        "cast_manager": cast_manager,
        "coordinator": coordinator,
        "playlist": playlist,
    }

    await coordinator.async_config_entry_first_refresh()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    if not hass.services.has_service(DOMAIN, "play_media"):
        _register_services(hass)

    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        release_devices(hass, entry.entry_id)
        data = hass.data[DOMAIN].pop(entry.entry_id, None)
        if data:
            await data["cast_manager"].disconnect_all()

    # Only remove services if no entries left (skip internal keys)
    remaining = {k: v for k, v in hass.data.get(DOMAIN, {}).items() if not k.startswith("_")}
    if not remaining:
        for svc in ("play_media", "add_to_playlist", "clear_playlist",
                     "set_playlist_mode", "sync_now"):
            hass.services.async_remove(DOMAIN, svc)
    return unload_ok


async def _async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    data = hass.data[DOMAIN].get(entry.entry_id)
    if data:
        data["coordinator"].update_interval_from_options()


def _register_services(hass: HomeAssistant) -> None:
    """Register custom services."""

    def _get_data(
        entity_id: str | None = None,
    ) -> tuple[CastManager, PlaylistManager, SyncCoordinator, str] | None:
        """Get entry data, optionally targeting a specific group by entity_id.

        Returns (cast_manager, playlist, coordinator, entry_id) or None.
        """
        entries = {
            k: v for k, v in hass.data.get(DOMAIN, {}).items()
            if not k.startswith("_") and isinstance(v, dict)
        }
        if not entries:
            return None

        # #3: If entity_id provided, find which entry owns it
        if entity_id:
            ent_reg = er.async_get(hass)
            entry = ent_reg.async_get(entity_id)
            if entry and entry.config_entry_id in entries:
                edata = entries[entry.config_entry_id]
                return (
                    edata["cast_manager"], edata["playlist"],
                    edata["coordinator"], entry.config_entry_id,
                )

        # Default: first entry
        eid = next(iter(entries))
        edata = entries[eid]
        return edata["cast_manager"], edata["playlist"], edata["coordinator"], eid

    async def handle_play_media(call: ServiceCall) -> None:
        result = _get_data(call.data.get("entity_id"))
        if not result:
            return
        cast_manager, playlist, coordinator, entry_id = result
        url = call.data["media_url"]

        # #12: Only process local paths, skip external URLs
        url = _process_media_url(hass, url)

        # Claim devices
        device_uuids = list(cast_manager.devices.keys())
        claim_devices(hass, entry_id, device_uuids)

        yt_id = _extract_youtube_id(url)
        if yt_id:
            _LOGGER.info("Playing YouTube %s on %d device(s)", yt_id, len(device_uuids))
            await cast_manager.play_youtube(yt_id)
            playlist.add(MediaItem(
                url=url, title=f"YouTube: {yt_id}",
                is_youtube=True, youtube_id=yt_id,
            ))
        else:
            item = MediaItem.from_url(url)
            _LOGGER.info("Playing %s on %d device(s)", url[:60], len(device_uuids))
            await cast_manager.play_media(item.url, item.content_type)
            playlist.add(item)

        coordinator.notify_play_started()

    async def handle_add_to_playlist(call: ServiceCall) -> None:
        result = _get_data(call.data.get("entity_id"))
        if not result:
            return
        _, playlist, _, _ = result
        playlist.add_url(call.data["media_url"], call.data.get("title", ""))

    async def handle_clear_playlist(call: ServiceCall) -> None:
        result = _get_data(call.data.get("entity_id"))
        if not result:
            return
        _, playlist, _, _ = result
        playlist.clear()

    async def handle_set_playlist_mode(call: ServiceCall) -> None:
        result = _get_data(call.data.get("entity_id"))
        if not result:
            return
        _, playlist, _, _ = result
        playlist.set_mode(PlaylistMode(call.data["mode"]))

    async def handle_sync_now(call: ServiceCall) -> None:
        result = _get_data(call.data.get("entity_id"))
        if not result:
            return
        _, _, coordinator, _ = result
        await coordinator.force_sync()

    hass.services.async_register(DOMAIN, "play_media", handle_play_media, schema=SCHEMA_PLAY_MEDIA)
    hass.services.async_register(DOMAIN, "add_to_playlist", handle_add_to_playlist, schema=SCHEMA_ADD_TO_PLAYLIST)
    hass.services.async_register(DOMAIN, "clear_playlist", handle_clear_playlist)
    hass.services.async_register(DOMAIN, "set_playlist_mode", handle_set_playlist_mode, schema=SCHEMA_SET_PLAYLIST_MODE)
    hass.services.async_register(DOMAIN, "sync_now", handle_sync_now)
