"""Playlist manager for mixed media queues."""

from __future__ import annotations

import logging
import random
import re
from dataclasses import dataclass

from .const import PlaylistMode

_LOGGER = logging.getLogger(__name__)

# Patterns to detect and extract YouTube video IDs
_YT_PATTERNS = [
    re.compile(r"(?:https?://)?(?:www\.)?youtube\.com/watch\?v=([a-zA-Z0-9_-]{11})"),
    re.compile(r"(?:https?://)?youtu\.be/([a-zA-Z0-9_-]{11})"),
    re.compile(r"(?:https?://)?(?:www\.)?youtube\.com/embed/([a-zA-Z0-9_-]{11})"),
    re.compile(r"(?:https?://)?(?:www\.)?youtube\.com/shorts/([a-zA-Z0-9_-]{11})"),
]


@dataclass
class MediaItem:
    """A single media item in the playlist."""

    url: str
    title: str = ""
    content_type: str = "video/mp4"
    is_youtube: bool = False
    youtube_id: str = ""

    @staticmethod
    def from_url(url: str, title: str = "") -> MediaItem:
        """Create a MediaItem from a URL, auto-detecting YouTube links."""
        for pattern in _YT_PATTERNS:
            match = pattern.search(url)
            if match:
                video_id = match.group(1)
                return MediaItem(
                    url=url,
                    title=title or f"YouTube: {video_id}",
                    is_youtube=True,
                    youtube_id=video_id,
                )

        # Guess content type from extension
        content_type = _guess_content_type(url)
        return MediaItem(
            url=url,
            title=title or url.rsplit("/", 1)[-1],
            content_type=content_type,
        )


def _guess_content_type(url: str) -> str:
    """Guess MIME type from URL extension."""
    lower = url.lower().split("?")[0]
    if lower.endswith((".mp3",)):
        return "audio/mp3"
    if lower.endswith((".flac",)):
        return "audio/flac"
    if lower.endswith((".wav",)):
        return "audio/wav"
    if lower.endswith((".aac",)):
        return "audio/aac"
    if lower.endswith((".ogg",)):
        return "audio/ogg"
    if lower.endswith((".mp4", ".m4v")):
        return "video/mp4"
    if lower.endswith((".mkv",)):
        return "video/x-matroska"
    if lower.endswith((".webm",)):
        return "video/webm"
    return "video/mp4"


class PlaylistManager:
    """Manages an ordered playlist with multiple playback modes."""

    def __init__(self) -> None:
        self._items: list[MediaItem] = []
        self._current_index: int = -1
        self._mode: PlaylistMode = PlaylistMode.SINGLE
        self._shuffle_order: list[int] = []
        self._shuffle_pos: int = 0

    @property
    def mode(self) -> PlaylistMode:
        """Current playlist mode."""
        return self._mode

    @property
    def items(self) -> list[MediaItem]:
        """All items in the playlist."""
        return list(self._items)

    @property
    def current_index(self) -> int:
        """Index of the currently playing item."""
        if self._mode == PlaylistMode.SHUFFLE and self._shuffle_order:
            return self._shuffle_order[self._shuffle_pos]
        return self._current_index

    @property
    def current(self) -> MediaItem | None:
        """Currently active media item."""
        idx = self.current_index
        if 0 <= idx < len(self._items):
            return self._items[idx]
        return None

    @property
    def is_empty(self) -> bool:
        """Whether the playlist is empty."""
        return len(self._items) == 0

    def set_mode(self, mode: PlaylistMode) -> None:
        """Set the playback mode."""
        self._mode = mode
        if mode == PlaylistMode.SHUFFLE:
            self._reshuffle()
        _LOGGER.debug("Playlist mode set to %s", mode)

    def add(self, item: MediaItem) -> None:
        """Add an item to the end of the playlist."""
        self._items.append(item)
        if self._mode == PlaylistMode.SHUFFLE:
            self._shuffle_order.append(len(self._items) - 1)
        if self._current_index == -1:
            self._current_index = 0
            self._shuffle_pos = 0
        _LOGGER.debug("Added to playlist: %s", item.title)

    def add_url(self, url: str, title: str = "") -> MediaItem:
        """Add a URL to the playlist, auto-detecting type."""
        item = MediaItem.from_url(url, title)
        self.add(item)
        return item

    def remove(self, index: int) -> None:
        """Remove item at index."""
        if 0 <= index < len(self._items):
            self._items.pop(index)
            if self._current_index >= len(self._items):
                self._current_index = max(0, len(self._items) - 1)
            if self._mode == PlaylistMode.SHUFFLE:
                self._reshuffle()

    def clear(self) -> None:
        """Clear the entire playlist."""
        self._items.clear()
        self._current_index = -1
        self._shuffle_order.clear()
        self._shuffle_pos = 0

    def next(self) -> MediaItem | None:
        """Advance to the next item and return it."""
        if not self._items:
            return None

        if self._mode == PlaylistMode.SHUFFLE:
            self._shuffle_pos += 1
            if self._shuffle_pos >= len(self._shuffle_order):
                self._reshuffle()
                self._shuffle_pos = 0
            return self.current

        self._current_index += 1
        if self._current_index >= len(self._items):
            if self._mode == PlaylistMode.REPEAT:
                self._current_index = 0
            else:
                # SINGLE mode: stop at end
                self._current_index = len(self._items) - 1
                return None

        return self.current

    def previous(self) -> MediaItem | None:
        """Go to the previous item and return it."""
        if not self._items:
            return None

        if self._mode == PlaylistMode.SHUFFLE:
            self._shuffle_pos = max(0, self._shuffle_pos - 1)
            return self.current

        self._current_index -= 1
        if self._current_index < 0:
            if self._mode == PlaylistMode.REPEAT:
                self._current_index = len(self._items) - 1
            else:
                self._current_index = 0
                return None

        return self.current

    def jump_to(self, index: int) -> MediaItem | None:
        """Jump to a specific index."""
        if 0 <= index < len(self._items):
            self._current_index = index
            return self.current
        return None

    def _reshuffle(self) -> None:
        """Regenerate the shuffle order."""
        self._shuffle_order = list(range(len(self._items)))
        random.shuffle(self._shuffle_order)
        self._shuffle_pos = 0

    def to_dict(self) -> dict:
        """Serialize playlist state."""
        return {
            "items": [
                {
                    "url": item.url,
                    "title": item.title,
                    "content_type": item.content_type,
                    "is_youtube": item.is_youtube,
                    "youtube_id": item.youtube_id,
                }
                for item in self._items
            ],
            "current_index": self._current_index,
            "mode": self._mode.value,
        }
