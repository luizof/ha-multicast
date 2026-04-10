"""Constants for the MultiCast integration."""

from enum import StrEnum

DOMAIN = "multicast"

# Config keys
CONF_DEVICES = "devices"
CONF_SYNC_ENABLED = "sync_enabled"
CONF_SYNC_INTERVAL = "sync_interval"
CONF_DRIFT_THRESHOLD = "drift_threshold"
CONF_HARD_SYNC_THRESHOLD = "hard_sync_threshold"

# Defaults
DEFAULT_SYNC_ENABLED = True
DEFAULT_SYNC_INTERVAL = 10  # seconds
DEFAULT_DRIFT_THRESHOLD = 1.5  # seconds
DEFAULT_HARD_SYNC_THRESHOLD = 5.0  # seconds
DEFAULT_DISCOVERY_TIMEOUT = 15  # seconds


class PlaylistMode(StrEnum):
    """Playlist playback mode."""

    SINGLE = "single"
    REPEAT = "repeat"
    SHUFFLE = "shuffle"
