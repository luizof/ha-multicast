"""Sync coordinator for keeping Cast devices in sync."""

from __future__ import annotations

import asyncio
import logging
import statistics
import time
from datetime import timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .cast_manager import CastManager, DeviceStatus
from .ownership import get_owned_devices
from .const import (
    CONF_DEVICES,
    CONF_DRIFT_THRESHOLD,
    CONF_HARD_SYNC_THRESHOLD,
    CONF_SYNC_ENABLED,
    CONF_SYNC_INTERVAL,
    DEFAULT_DRIFT_THRESHOLD,
    DEFAULT_HARD_SYNC_THRESHOLD,
    DEFAULT_SYNC_ENABLED,
    DEFAULT_SYNC_INTERVAL,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

_HA_STATE_MAP = {
    "playing": "PLAYING",
    "paused": "PAUSED",
    "idle": "IDLE",
    "off": "IDLE",
    "on": "IDLE",
    "buffering": "BUFFERING",
    "standby": "IDLE",
}

# Retry constants
RETRY_GRACE_PERIOD = 30  # seconds before first retry (device boot time)
RETRY_MAX_DURATION = 120  # max seconds to keep retrying (2 minutes)
RECONNECT_INTERVAL = 300  # check for missing devices every 5 minutes


class SyncCoordinator(DataUpdateCoordinator[dict[str, DeviceStatus]]):
    """Coordinator that syncs playback positions across Cast devices."""

    def __init__(
        self,
        hass: HomeAssistant,
        cast_manager: CastManager,
        config_entry: ConfigEntry,
    ) -> None:
        self._cast_manager = cast_manager
        self._config_entry = config_entry

        # Retry state
        self._play_started_at: float = 0  # timestamp when play was initiated
        self._retry_active: bool = False

        # Reconnect state
        self._last_reconnect_check: float = 0

        # Auto-advance state
        self._was_playing: bool = False

        # UUID -> HA entity_id cache (built from device/entity registry)
        self._uuid_entity_map: dict[str, str] = {}
        self._uuid_map_built: bool = False

        interval = config_entry.options.get(CONF_SYNC_INTERVAL, DEFAULT_SYNC_INTERVAL)
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_sync",
            update_interval=timedelta(seconds=interval),
            config_entry=config_entry,
        )

    @property
    def sync_enabled(self) -> bool:
        return self._config_entry.options.get(CONF_SYNC_ENABLED, DEFAULT_SYNC_ENABLED)

    @property
    def drift_threshold(self) -> float:
        return self._config_entry.options.get(CONF_DRIFT_THRESHOLD, DEFAULT_DRIFT_THRESHOLD)

    @property
    def hard_sync_threshold(self) -> float:
        return self._config_entry.options.get(CONF_HARD_SYNC_THRESHOLD, DEFAULT_HARD_SYNC_THRESHOLD)

    def notify_play_started(self) -> None:
        """Called when play_media is initiated. Starts retry tracking."""
        self._play_started_at = time.monotonic()
        self._retry_active = True
        self._was_playing = False

    def notify_play_stopped(self) -> None:
        """Called when stop is initiated. Disables retry."""
        self._retry_active = False
        self._was_playing = False

    async def _async_update_data(self) -> dict[str, DeviceStatus]:
        statuses = self._cast_manager.get_all_statuses()

        # Build UUID->entity map once (fix #2)
        if not self._uuid_map_built:
            self._build_uuid_entity_map()

        # Update statuses from HA state machine using UUID-based matching
        self._update_from_ha_states(statuses)

        # Ownership filter
        entry_id = self._config_entry.entry_id
        owned_uuids = get_owned_devices(self.hass, entry_id, list(statuses.keys()))
        owned = {u: statuses[u] for u in owned_uuids if u in statuses}

        # Retry laggards with grace period and cap (fix #1)
        if owned and self._retry_active:
            await self._ensure_all_playing(owned)

        # Auto-advance playlist on track end (fix #9)
        await self._check_auto_advance(owned)

        # Position sync
        if self.sync_enabled and len(owned) > 1:
            playing = {
                uuid: s for uuid, s in owned.items()
                if s.player_state == "PLAYING" and s.duration > 0
            }
            if len(playing) > 1:
                await self._sync_positions(playing)

        # Periodic reconnect for missing devices (fix #4)
        await self._check_reconnect()

        return statuses

    # ── #2: UUID-based entity matching ────────────────────────────────────

    def _build_uuid_entity_map(self) -> None:
        """Build a map of Cast UUID -> HA entity_id using the device registry."""
        self._uuid_entity_map.clear()
        dev_reg = dr.async_get(self.hass)
        ent_reg = er.async_get(self.hass)

        for uuid in self._config_entry.data.get(CONF_DEVICES, []):
            # Try to find by identifier in device registry
            # HA Cast integration registers devices with ("cast", uuid) identifier
            device = dev_reg.async_get_device(identifiers={("cast", uuid)})
            if device:
                # Find media_player entities for this device
                entities = er.async_entries_for_device(ent_reg, device.id)
                for entity in entities:
                    if entity.domain == "media_player" and not entity.disabled:
                        self._uuid_entity_map[uuid] = entity.entity_id
                        break

        if self._uuid_entity_map:
            _LOGGER.info(
                "UUID->entity map: %s",
                {u[:8]: e for u, e in self._uuid_entity_map.items()},
            )
        self._uuid_map_built = True

    def _update_from_ha_states(self, statuses: dict[str, DeviceStatus]) -> None:
        """Update device statuses from HA entities (UUID-matched or name-fallback)."""
        # Gather all media_player states
        ha_entities: dict[str, dict[str, Any]] = {}
        for state in self.hass.states.async_all("media_player"):
            if state.state in ("unavailable", "unknown"):
                continue
            attrs = state.attributes
            ha_entities[state.entity_id] = {
                "state": state.state,
                "friendly": attrs.get("friendly_name", ""),
                "content_id": attrs.get("media_content_id", "") or "",
                "content_type": attrs.get("media_content_type", "") or "",
                "position": attrs.get("media_position", 0) or 0,
                "duration": attrs.get("media_duration", 0) or 0,
                "app_name": attrs.get("app_name", ""),
            }

        for uuid, device_status in statuses.items():
            ha = None

            # Try UUID-based match first (reliable)
            mapped_eid = self._uuid_entity_map.get(uuid)
            if mapped_eid and mapped_eid in ha_entities:
                ha = ha_entities[mapped_eid]
            else:
                # Fallback: match by friendly name, prefer playing entity
                name = device_status.friendly_name
                matches = [
                    (eid, h) for eid, h in ha_entities.items()
                    if h["friendly"] == name
                ]
                if matches:
                    best = None
                    for eid, h in matches:
                        if h["state"] in ("playing", "paused", "buffering"):
                            best = h
                            break
                    ha = best if best else matches[0][1]

            if ha:
                device_status.player_state = _HA_STATE_MAP.get(ha["state"], "UNKNOWN")
                device_status.content_id = ha["content_id"]
                device_status.content_type = ha["content_type"]
                device_status.current_time = float(ha["position"])
                device_status.duration = float(ha["duration"])

    # ── #1: Retry with grace period and cap ───────────────────────────────

    async def _ensure_all_playing(self, statuses: dict[str, DeviceStatus]) -> None:
        if len(statuses) < 2:
            return

        elapsed = time.monotonic() - self._play_started_at

        # Grace period: don't retry for the first 30s (device boot time)
        if elapsed < RETRY_GRACE_PERIOD:
            return

        # Cap: stop retrying after 2 minutes
        if elapsed > RETRY_MAX_DURATION:
            if self._retry_active:
                _LOGGER.info("Retry timeout reached (%.0fs), giving up", elapsed)
                self._retry_active = False
            return

        playing = {u: s for u, s in statuses.items() if s.player_state == "PLAYING"}
        not_playing = {
            u: s for u, s in statuses.items()
            if s.player_state not in ("PLAYING", "BUFFERING")
        }

        if not playing or not not_playing:
            if playing and len(playing) == len(statuses):
                # All playing - retry succeeded
                self._retry_active = False
            return

        ref = next(iter(playing.values()))
        if not ref.content_id:
            return

        names = [not_playing[u].friendly_name for u in not_playing]
        _LOGGER.info(
            "Retry (%.0fs): resending to %s", elapsed, ", ".join(names),
        )
        await self._cast_manager.play_media(
            ref.content_id, ref.content_type or "video/mp4", list(not_playing.keys())
        )

    # ── #9: Auto-advance playlist ─────────────────────────────────────────

    async def _check_auto_advance(self, statuses: dict[str, DeviceStatus]) -> None:
        """Detect track end and auto-play next item."""
        if not statuses:
            return

        any_playing = any(
            s.player_state in ("PLAYING", "BUFFERING") for s in statuses.values()
        )
        all_idle = all(
            s.player_state == "IDLE" for s in statuses.values()
        )

        if any_playing:
            self._was_playing = True
        elif all_idle and self._was_playing:
            # Transition from playing to all idle = track ended
            self._was_playing = False
            entry_data = self.hass.data.get(DOMAIN, {}).get(
                self._config_entry.entry_id, {}
            )
            playlist = entry_data.get("playlist")
            if playlist and not playlist.is_empty:
                next_item = playlist.next()
                if next_item:
                    _LOGGER.info("Auto-advance: playing next item: %s", next_item.title)
                    if next_item.is_youtube:
                        await self._cast_manager.play_youtube(next_item.youtube_id)
                    else:
                        await self._cast_manager.play_media(
                            next_item.url, next_item.content_type
                        )
                    self.notify_play_started()

    # ── #4: Periodic reconnect ────────────────────────────────────────────

    async def _check_reconnect(self) -> None:
        now = time.monotonic()
        if now - self._last_reconnect_check < RECONNECT_INTERVAL:
            return
        self._last_reconnect_check = now

        configured = set(self._config_entry.data.get(CONF_DEVICES, []))
        connected = set(self._cast_manager.devices.keys())
        missing = configured - connected

        if missing:
            _LOGGER.info(
                "Reconnect: %d missing device(s), attempting...", len(missing)
            )
            try:
                await self._cast_manager.connect_devices(list(missing))
            except Exception:
                _LOGGER.debug("Reconnect failed, will retry later")

    # ── Position sync ─────────────────────────────────────────────────────

    async def _sync_positions(self, playing: dict[str, DeviceStatus]) -> None:
        positions = [s.current_time for s in playing.values()]
        reference = statistics.median(positions)

        soft: list[str] = []
        hard_needed = False

        for uuid, status in playing.items():
            drift = abs(status.current_time - reference)
            if drift > self.hard_sync_threshold:
                hard_needed = True
                break
            if drift > self.drift_threshold:
                soft.append(uuid)

        if hard_needed:
            _LOGGER.info("Hard sync to %.1fs", reference)
            uuids = list(playing.keys())
            await self._cast_manager.pause(uuids)
            await asyncio.sleep(0.5)
            await self._cast_manager.seek(reference, uuids)
            await asyncio.sleep(0.3)
            await self._cast_manager.play(uuids)
        elif soft:
            await self._cast_manager.seek(reference, soft)

    async def force_sync(self) -> None:
        await self.async_request_refresh()

    def update_interval_from_options(self) -> None:
        interval = self._config_entry.options.get(CONF_SYNC_INTERVAL, DEFAULT_SYNC_INTERVAL)
        self.update_interval = timedelta(seconds=interval)
