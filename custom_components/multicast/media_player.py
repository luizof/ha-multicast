"""Media player entity for MultiCast groups."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.media_player import (
    BrowseMedia,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    MediaType,
    RepeatMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .ownership import claim_devices, release_devices
from .cast_manager import CastManager
from .const import CONF_DEVICES, DOMAIN, PlaylistMode
from .coordinator import SyncCoordinator
from .playlist import MediaItem, PlaylistManager

_LOGGER = logging.getLogger(__name__)

_STATE_MAP: dict[str, MediaPlayerState] = {
    "PLAYING": MediaPlayerState.PLAYING,
    "PAUSED": MediaPlayerState.PAUSED,
    "IDLE": MediaPlayerState.IDLE,
    "BUFFERING": MediaPlayerState.BUFFERING,
    "UNKNOWN": MediaPlayerState.IDLE,
}


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    data = hass.data[DOMAIN][config_entry.entry_id]
    async_add_entities([
        MultiCastMediaPlayer(
            coordinator=data["coordinator"],
            cast_manager=data["cast_manager"],
            playlist=data["playlist"],
            config_entry=config_entry,
        )
    ])


class MultiCastMediaPlayer(CoordinatorEntity[SyncCoordinator], MediaPlayerEntity):
    """A virtual media player that controls multiple Cast devices."""

    _attr_has_entity_name = True
    _attr_supported_features = (
        MediaPlayerEntityFeature.PLAY
        | MediaPlayerEntityFeature.PAUSE
        | MediaPlayerEntityFeature.STOP
        | MediaPlayerEntityFeature.SEEK
        | MediaPlayerEntityFeature.VOLUME_SET
        | MediaPlayerEntityFeature.VOLUME_MUTE
        | MediaPlayerEntityFeature.NEXT_TRACK
        | MediaPlayerEntityFeature.PREVIOUS_TRACK
        | MediaPlayerEntityFeature.PLAY_MEDIA
        | MediaPlayerEntityFeature.SHUFFLE_SET
        | MediaPlayerEntityFeature.REPEAT_SET
        | MediaPlayerEntityFeature.BROWSE_MEDIA
    )

    def __init__(self, coordinator, cast_manager, playlist, config_entry) -> None:
        super().__init__(coordinator)
        self._cast_manager: CastManager = cast_manager
        self._playlist: PlaylistManager = playlist
        self._config_entry = config_entry
        self._attr_unique_id = f"{DOMAIN}_{config_entry.entry_id}"
        self._attr_name = config_entry.title
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, config_entry.entry_id)},
            name=config_entry.title,
            manufacturer="Google",
            model="Cast Group",
            entry_type="service",
        )

    @property
    def _first_uuid(self) -> str | None:
        """UUID of first device (used for state reporting)."""
        uuids = self._config_entry.data.get(CONF_DEVICES, [])
        return uuids[0] if uuids else None

    @property
    def state(self) -> MediaPlayerState:
        uuid = self._first_uuid
        if uuid:
            status = self._cast_manager.get_device_status(uuid)
            if status and status.is_connected:
                return _STATE_MAP.get(status.player_state, MediaPlayerState.IDLE)
        return MediaPlayerState.IDLE

    @property
    def volume_level(self) -> float | None:
        uuid = self._first_uuid
        if uuid:
            s = self._cast_manager.get_device_status(uuid)
            return s.volume_level if s else None
        return None

    @property
    def is_volume_muted(self) -> bool | None:
        uuid = self._first_uuid
        if uuid:
            s = self._cast_manager.get_device_status(uuid)
            return s.volume_muted if s else None
        return None

    @property
    def media_duration(self) -> float | None:
        uuid = self._first_uuid
        if uuid:
            s = self._cast_manager.get_device_status(uuid)
            return s.duration if s and s.duration > 0 else None
        return None

    @property
    def media_position(self) -> float | None:
        uuid = self._first_uuid
        if uuid:
            s = self._cast_manager.get_device_status(uuid)
            return s.current_time if s else None
        return None

    @property
    def media_content_id(self) -> str | None:
        item = self._playlist.current
        return item.url if item else None

    @property
    def media_title(self) -> str | None:
        item = self._playlist.current
        return item.title if item else None

    @property
    def shuffle(self) -> bool:
        return self._playlist.mode == PlaylistMode.SHUFFLE

    @property
    def repeat(self) -> RepeatMode:
        mode = self._playlist.mode
        if mode == PlaylistMode.REPEAT:
            return RepeatMode.ALL
        if mode == PlaylistMode.SHUFFLE:
            return RepeatMode.ALL
        return RepeatMode.OFF

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        devices = self._config_entry.data.get(CONF_DEVICES, [])
        statuses = self._cast_manager.get_all_statuses()
        device_names = {uuid: s.friendly_name for uuid, s in statuses.items()}
        return {
            "device_count": len(devices),
            "device_names": device_names,
            "connected_devices": sum(1 for s in statuses.values() if s.is_connected),
            "sync_enabled": self.coordinator.sync_enabled,
            "playlist_mode": self._playlist.mode.value,
            "playlist_length": len(self._playlist.items),
            "playlist_index": self._playlist.current_index,
        }

    async def async_browse_media(
        self, media_content_type: str | None = None,
        media_content_id: str | None = None,
    ) -> BrowseMedia:
        """Browse media from HA's media sources (local media, cameras, etc)."""
        from homeassistant.components.media_player.browse_media import (
            async_process_play_media_url,
        )
        from homeassistant.components.media_source import async_browse_media as ms_browse

        return await ms_browse(self.hass, media_content_id)

    # ── Controls ──────────────────────────────────────────────────────────

    async def async_play_media(
        self, media_type: MediaType | str, media_id: str, **kwargs: Any
    ) -> None:
        # Resolve media source URIs (media-source://...)
        if media_id.startswith("media-source://"):
            try:
                from homeassistant.components.media_source import async_resolve_media
                resolved = await async_resolve_media(self.hass, media_id, self.entity_id)
                media_id = resolved.url
                media_type = resolved.mime_type
            except Exception as err:
                _LOGGER.error("Failed to resolve media source: %s", err)
                return

        # Claim devices for this group (handles overlapping groups)
        device_uuids = self._config_entry.data.get(CONF_DEVICES, [])
        claim_devices(self.hass, self._config_entry.entry_id, device_uuids)

        # #12: Only sign local paths, skip external URLs
        if not media_id.startswith("http://") and not media_id.startswith("https://"):
            from homeassistant.components.media_player import async_process_play_media_url
            media_id = async_process_play_media_url(self.hass, media_id)
        _LOGGER.info("Media URL: %s", media_id[:80])

        item = MediaItem.from_url(media_id)
        # Override content_type if HA provided one
        if media_type and not item.is_youtube:
            item.content_type = str(media_type)

        if item.is_youtube:
            await self._cast_manager.play_youtube(item.youtube_id)
        else:
            await self._cast_manager.play_media(item.url, item.content_type)
        if self._playlist.is_empty or self._playlist.current is None:
            self._playlist.add(item)
        self.coordinator.notify_play_started()

    async def async_media_play(self) -> None:
        await self._cast_manager.play()

    async def async_media_pause(self) -> None:
        await self._cast_manager.pause()

    async def async_media_stop(self) -> None:
        """Stop playback and quit the cast app on all devices."""
        await self._cast_manager.stop()
        await self._cast_manager.quit_app()
        release_devices(self.hass, self._config_entry.entry_id)
        self.coordinator.notify_play_stopped()

    async def async_media_seek(self, position: float) -> None:
        await self._cast_manager.seek(position)

    async def async_set_volume_level(self, volume: float) -> None:
        await self._cast_manager.set_volume(volume)

    async def async_mute_volume(self, mute: bool) -> None:
        await self._cast_manager.set_volume_muted(mute)

    async def async_media_next_track(self) -> None:
        item = self._playlist.next()
        if item:
            await self._play_item(item)

    async def async_media_previous_track(self) -> None:
        item = self._playlist.previous()
        if item:
            await self._play_item(item)

    async def async_set_shuffle(self, shuffle: bool) -> None:
        if shuffle:
            self._playlist.set_mode(PlaylistMode.SHUFFLE)
        elif self._playlist.mode == PlaylistMode.SHUFFLE:
            self._playlist.set_mode(PlaylistMode.SINGLE)

    async def async_set_repeat(self, repeat: RepeatMode) -> None:
        if repeat == RepeatMode.ALL:
            self._playlist.set_mode(PlaylistMode.REPEAT)
        elif repeat == RepeatMode.OFF:
            self._playlist.set_mode(PlaylistMode.SINGLE)
        elif repeat == RepeatMode.ONE:
            self._playlist.set_mode(PlaylistMode.REPEAT)

    async def _play_item(self, item: MediaItem) -> None:
        if item.is_youtube:
            await self._cast_manager.play_youtube(item.youtube_id)
        else:
            await self._cast_manager.play_media(item.url, item.content_type)

    @callback
    def _handle_coordinator_update(self) -> None:
        self.async_write_ha_state()
