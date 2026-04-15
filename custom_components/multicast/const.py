"""Constants for the MultiCast integration."""

import re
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


# YouTube URL patterns for video ID extraction
YT_PATTERNS = [
    re.compile(r"(?:https?://)?(?:www\.)?youtube\.com/watch\?v=([a-zA-Z0-9_-]{11})"),
    re.compile(r"(?:https?://)?youtu\.be/([a-zA-Z0-9_-]{11})"),
    re.compile(r"(?:https?://)?(?:www\.)?youtube\.com/embed/([a-zA-Z0-9_-]{11})"),
    re.compile(r"(?:https?://)?(?:www\.)?youtube\.com/shorts/([a-zA-Z0-9_-]{11})"),
]


class PlaylistMode(StrEnum):
    """Playlist playback mode."""

    SINGLE = "single"
    REPEAT = "repeat"
    SHUFFLE = "shuffle"
