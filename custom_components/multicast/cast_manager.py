"""Cast device manager wrapping pychromecast."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any

from homeassistant.core import HomeAssistant

from .const import DEFAULT_DISCOVERY_TIMEOUT

_LOGGER = logging.getLogger(__name__)


@dataclass
class DeviceStatus:
    """Snapshot of a Cast device's current state."""

    friendly_name: str = ""
    uuid: str = ""
    player_state: str = "UNKNOWN"
    current_time: float = 0.0
    duration: float = 0.0
    content_id: str = ""
    content_type: str = ""
    volume_level: float = 1.0
    volume_muted: bool = False
    is_connected: bool = False


@dataclass
class ManagedDevice:
    """A Cast device managed by this integration."""

    chromecast: Any  # pychromecast.Chromecast
    youtube_controller: Any  # YouTubeController
    status: DeviceStatus = field(default_factory=DeviceStatus)


class CastManager:
    """Manages connections to multiple Cast devices."""

    def __init__(self, hass: HomeAssistant, zconf: Any = None) -> None:
        self.hass = hass
        self._devices: dict[str, ManagedDevice] = {}
        self._zconf = zconf  # Shared HA Zeroconf instance

    @property
    def devices(self) -> dict[str, ManagedDevice]:
        """Return managed devices keyed by UUID string."""
        return self._devices

    async def discover_devices(
        self, timeout: int = DEFAULT_DISCOVERY_TIMEOUT
    ) -> dict[str, str]:
        """Discover Cast devices on the network."""

        def _discover() -> dict[str, str]:
            import pychromecast
            casts, browser = pychromecast.get_chromecasts(timeout=timeout)
            result = {}
            for cast in casts:
                uuid_str = str(cast.uuid)
                result[uuid_str] = str(cast.cast_info.friendly_name)
            browser.stop_discovery()
            return result

        return await self.hass.async_add_executor_job(_discover)

    async def connect_devices(self, device_uuids: list[str]) -> None:
        """Connect to specific Cast devices by UUID."""

        def _connect() -> list[tuple[Any, str, str]]:
            import pychromecast
            from pychromecast.controllers.youtube import YouTubeController

            _LOGGER.info(
                "Attempting to connect to %d Cast device(s)...",
                len(device_uuids),
            )

            target_uuids = set(device_uuids)

            # Discover all devices, then filter to our targets
            _LOGGER.debug("Starting mDNS discovery for UUIDs: %s", device_uuids)
            kwargs = {"timeout": 30}
            if self._zconf is not None:
                kwargs["zeroconf_instance"] = self._zconf
            casts, browser = pychromecast.get_chromecasts(**kwargs)
            _LOGGER.info(
                "Discovery found %d total device(s) on network",
                len(casts),
            )

            # Filter to only our target UUIDs
            matching = [c for c in casts if str(c.uuid) in target_uuids]
            _LOGGER.info(
                "Matched %d of %d requested device(s)",
                len(matching), len(device_uuids),
            )
            casts = matching

            results = []
            for cast in casts:
                try:
                    cast.wait(timeout=15)
                    yt = YouTubeController()
                    cast.register_handler(yt)
                    results.append(
                        (cast, str(cast.uuid), str(cast.cast_info.friendly_name), yt)
                    )
                    _LOGGER.info(
                        "Connected to: %s (%s)",
                        cast.cast_info.friendly_name, cast.uuid,
                    )
                except Exception:
                    _LOGGER.warning(
                        "Timeout waiting for device %s", cast.uuid
                    )

            # Don't stop discovery - keep it alive for status updates
            return results

        cast_results = await self.hass.async_add_executor_job(_connect)

        for cast_obj, uuid_str, name, yt in cast_results:
            device = ManagedDevice(
                chromecast=cast_obj,
                youtube_controller=yt,
                status=DeviceStatus(
                    friendly_name=name,
                    uuid=uuid_str,
                    is_connected=True,
                ),
            )

            # Register status listeners
            cast_obj.media_controller.register_status_listener(
                _StatusListener(device)
            )
            cast_obj.register_status_listener(_CastStatusListener(device))

            self._devices[uuid_str] = device

        _LOGGER.info(
            "CastManager ready: %d device(s) connected", len(self._devices)
        )

        if len(self._devices) == 0:
            _LOGGER.error(
                "No Cast devices connected! Check that devices are on "
                "the same network and mDNS/multicast UDP port 5353 is open."
            )

    async def disconnect_all(self) -> None:
        """Disconnect from all Cast devices."""

        def _disconnect() -> None:
            for device in self._devices.values():
                try:
                    device.chromecast.disconnect(timeout=5)
                except Exception:
                    _LOGGER.debug(
                        "Error disconnecting %s", device.status.friendly_name
                    )

        await self.hass.async_add_executor_job(_disconnect)
        self._devices.clear()

    # ── Parallel dispatch helpers ────────────────────────────────────────

    async def _run_on_devices(
        self,
        func_name: str,
        device_uuids: list[str] | None = None,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        """Run a method on multiple devices in parallel."""
        targets = (
            [self._devices[u] for u in device_uuids if u in self._devices]
            if device_uuids
            else list(self._devices.values())
        )

        async def _run_single(device: ManagedDevice) -> None:
            def _execute() -> None:
                mc = device.chromecast.media_controller
                method = getattr(mc, func_name)
                method(*args, **kwargs)

            try:
                await self.hass.async_add_executor_job(_execute)
            except Exception:
                _LOGGER.warning(
                    "Failed to execute %s on %s",
                    func_name,
                    device.status.friendly_name,
                )

        await asyncio.gather(*[_run_single(d) for d in targets])

    async def play_media(
        self,
        url: str,
        content_type: str,
        device_uuids: list[str] | None = None,
    ) -> None:
        """Play a media URL on target devices."""
        targets = (
            [self._devices[u] for u in device_uuids if u in self._devices]
            if device_uuids
            else list(self._devices.values())
        )

        _LOGGER.debug(
            "play_media on %d device(s): %s (%s)",
            len(targets), url, content_type,
        )

        async def _play_single(device: ManagedDevice) -> None:
            def _execute() -> None:
                device.chromecast.media_controller.play_media(url, content_type)

            try:
                await self.hass.async_add_executor_job(_execute)
            except Exception:
                _LOGGER.warning(
                    "Failed to play media on %s", device.status.friendly_name
                )

        await asyncio.gather(*[_play_single(d) for d in targets])

    async def play_youtube(
        self,
        video_id: str,
        device_uuids: list[str] | None = None,
    ) -> None:
        """Play a YouTube video on target devices."""
        targets = (
            [self._devices[u] for u in device_uuids if u in self._devices]
            if device_uuids
            else list(self._devices.values())
        )

        _LOGGER.debug("play_youtube on %d device(s): %s", len(targets), video_id)

        async def _play_single(device: ManagedDevice) -> None:
            def _execute() -> None:
                device.youtube_controller.play_video(video_id)

            try:
                await self.hass.async_add_executor_job(_execute)
            except Exception:
                _LOGGER.warning(
                    "Failed to play YouTube on %s", device.status.friendly_name
                )

        await asyncio.gather(*[_play_single(d) for d in targets])

    async def pause(self, device_uuids: list[str] | None = None) -> None:
        """Pause playback on target devices."""
        await self._run_on_devices("pause", device_uuids)

    async def play(self, device_uuids: list[str] | None = None) -> None:
        """Resume playback on target devices."""
        await self._run_on_devices("play", device_uuids)

    async def stop(self, device_uuids: list[str] | None = None) -> None:
        """Stop playback on target devices."""
        await self._run_on_devices("stop", device_uuids)

    async def quit_app(self, device_uuids: list[str] | None = None) -> None:
        """Quit the running app on target devices (fully stops cast)."""
        targets = (
            [self._devices[u] for u in device_uuids if u in self._devices]
            if device_uuids
            else list(self._devices.values())
        )

        async def _quit_single(device: ManagedDevice) -> None:
            def _execute() -> None:
                device.chromecast.quit_app()

            try:
                await self.hass.async_add_executor_job(_execute)
            except Exception:
                _LOGGER.warning(
                    "Failed to quit app on %s", device.status.friendly_name
                )

        await asyncio.gather(*[_quit_single(d) for d in targets])

    async def seek(
        self, position: float, device_uuids: list[str] | None = None
    ) -> None:
        """Seek to position on target devices."""
        await self._run_on_devices("seek", device_uuids, position)

    async def set_volume(
        self, level: float, device_uuids: list[str] | None = None
    ) -> None:
        """Set volume on target devices."""
        targets = (
            [self._devices[u] for u in device_uuids if u in self._devices]
            if device_uuids
            else list(self._devices.values())
        )

        async def _set_single(device: ManagedDevice) -> None:
            def _execute() -> None:
                device.chromecast.set_volume(level)

            try:
                await self.hass.async_add_executor_job(_execute)
            except Exception:
                _LOGGER.warning(
                    "Failed to set volume on %s", device.status.friendly_name
                )

        await asyncio.gather(*[_set_single(d) for d in targets])

    async def set_volume_muted(
        self, muted: bool, device_uuids: list[str] | None = None
    ) -> None:
        """Mute/unmute target devices."""
        targets = (
            [self._devices[u] for u in device_uuids if u in self._devices]
            if device_uuids
            else list(self._devices.values())
        )

        async def _set_single(device: ManagedDevice) -> None:
            def _execute() -> None:
                device.chromecast.set_volume_muted(muted)

            try:
                await self.hass.async_add_executor_job(_execute)
            except Exception:
                _LOGGER.warning(
                    "Failed to set mute on %s", device.status.friendly_name
                )

        await asyncio.gather(*[_set_single(d) for d in targets])

    def get_device_status(self, uuid: str) -> DeviceStatus | None:
        """Get current status of a device."""
        device = self._devices.get(uuid)
        return device.status if device else None

    def get_all_statuses(self) -> dict[str, DeviceStatus]:
        """Get statuses of all managed devices."""
        return {uuid: d.status for uuid, d in self._devices.items()}


class _StatusListener:
    """Listener that updates a ManagedDevice's status on media changes."""

    def __init__(self, device: ManagedDevice) -> None:
        self._device = device

    def new_media_status(self, status: Any) -> None:
        """Called when media status changes."""
        s = self._device.status
        s.player_state = status.player_state or "UNKNOWN"
        s.current_time = status.current_time or 0.0
        s.duration = status.duration or 0.0
        s.content_id = status.content_id or ""
        s.content_type = status.content_type or ""

    def load_media_failed(self, item: int, error_code: int) -> None:
        """Called when media fails to load."""
        _LOGGER.warning(
            "Load media failed on %s: item=%s error=%s",
            self._device.status.friendly_name,
            item,
            error_code,
        )


class _CastStatusListener:
    """Listener that updates connection/volume info."""

    def __init__(self, device: ManagedDevice) -> None:
        self._device = device

    def new_cast_status(self, status: Any) -> None:
        """Called when cast status changes."""
        s = self._device.status
        s.volume_level = status.volume_level if status.volume_level is not None else 1.0
        s.volume_muted = status.volume_muted or False
        s.is_connected = True
