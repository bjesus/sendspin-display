"""Thread-safe state store and Qt bridge between the backend and QML."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot


def _camel(name: str) -> str:
    head, *rest = name.split("_")
    return head + "".join(part[:1].upper() + part[1:] for part in rest)


@dataclass
class DisplayState:
    """Snapshot of everything the QML UI needs to render."""

    # Connection
    connection: str = "starting"  # starting | searching | connecting | connected | reconnecting | error
    status_text: str = "Starting…"
    server_name: str = ""

    # Track metadata
    title: str = ""
    artist: str = ""
    album: str = ""
    playback_state: str = "stopped"  # playing | stopped

    # Progress (position is anchored at position_anchor_ms wall-clock time)
    has_progress: bool = False
    duration_ms: int = 0
    position_ms: int = 0
    position_anchor_ms: float = 0.0
    playback_speed: int = 0  # per mille, 1000 = 1x, 0 = paused/stopped

    # Capabilities
    can_seek: bool = False
    can_seek_relative: bool = False
    can_play_pause: bool = False
    can_next: bool = False
    can_prev: bool = False

    # Volume
    volume: int = 100
    muted: bool = False
    group_volume: int = 0
    group_muted: bool = False

    # Artwork
    artwork_url: str = ""
    backdrop_url: str = ""
    artwork_rev: int = 0
    has_artwork: bool = False

    # Palette (hex strings, empty when unavailable)
    palette_primary: str = ""
    palette_accent: str = ""
    palette_background: str = ""
    palette_on_dark: str = ""

    # Pairing / transient messages
    pairing_code: str = ""
    pairing_error: str = ""
    toast: str = ""
    toast_rev: int = 0


class StateStore:
    """Holds the latest state snapshot, safe to update from the asyncio thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state = DisplayState()
        self._on_change: Callable[[], None] | None = None

    def set_on_change(self, callback: Callable[[], None] | None) -> None:
        self._on_change = callback

    def snapshot(self) -> DisplayState:
        with self._lock:
            return DisplayState(**asdict(self._state))

    def update(self, **changes: Any) -> bool:
        """Update fields and notify listeners when something changed."""
        changed = False
        with self._lock:
            for key, value in changes.items():
                if not hasattr(self._state, key):
                    raise AttributeError(f"Unknown display state field: {key}")
                if getattr(self._state, key) != value:
                    setattr(self._state, key, value)
                    changed = True
        if changed and self._on_change is not None:
            self._on_change()
        return changed


class Bridge(QObject):
    """QML-facing object exposing state and player actions."""

    stateChanged = Signal()

    def __init__(self, store: StateStore, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._store = store
        self._actions: dict[str, Callable[..., Any]] = {}
        store.set_on_change(self.stateChanged.emit)

    def set_actions(self, actions: dict[str, Callable[..., Any]]) -> None:
        self._actions = actions

    @Property("QVariantMap", notify=stateChanged)
    def state(self) -> dict[str, Any]:
        """Current state snapshot as a QML-friendly camelCase map."""
        return {_camel(key): value for key, value in asdict(self._store.snapshot()).items()}

    def _invoke(self, name: str, *args: Any) -> None:
        action = self._actions.get(name)
        if action is None:
            return
        try:
            action(*args)
        except Exception:  # pragma: no cover - never let a UI call crash Qt
            import logging

            logging.getLogger(__name__).exception("Action %s failed", name)

    @Slot(int)
    def seekTo(self, position_ms: int) -> None:
        """Seek to an absolute track position in milliseconds."""
        self._invoke("seek_to", int(position_ms))

    @Slot(int)
    def seekRelative(self, offset_ms: int) -> None:
        """Seek relative to the current position in milliseconds."""
        self._invoke("seek_relative", int(offset_ms))

    @Slot()
    def togglePlayPause(self) -> None:
        """Toggle play/pause on the Sendspin group."""
        self._invoke("toggle_play_pause")

    @Slot()
    def nextTrack(self) -> None:
        """Skip to the next track."""
        self._invoke("next_track")

    @Slot()
    def previousTrack(self) -> None:
        """Skip to the previous track."""
        self._invoke("previous_track")

    @Slot(int)
    def changeVolume(self, delta: int) -> None:
        """Adjust this player's output volume by a delta percentage."""
        self._invoke("change_volume", int(delta))

    @Slot()
    def toggleMute(self) -> None:
        """Mute or unmute this player."""
        self._invoke("toggle_mute")

    @Slot()
    def quit(self) -> None:
        """Quit the application."""
        self._invoke("quit")
