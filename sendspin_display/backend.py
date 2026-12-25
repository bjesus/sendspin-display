"""Asyncio backend that runs a Sendspin player and feeds the QML state store."""

from __future__ import annotations

import asyncio
import colorsys
import contextlib
import logging
import shutil
import tempfile
import threading
import time
from collections.abc import Callable, Coroutine
from dataclasses import replace
from pathlib import Path
from typing import Any

from aiosendspin.client import PairingSupport, SendspinClient
from aiosendspin.models.artwork import ArtworkChannel, ArtworkStatePayload
from aiosendspin.models.core import (
    GroupUpdatePayload,
    ServerCommandPayload,
    ServerStatePayload,
)
from aiosendspin.models.player import ClientHelloPlayerSupport, PlayerCommandPayload
from aiosendspin.models.types import (
    ArtworkSource,
    MediaCommand,
    PairAbortReason,
    PictureFormat,
    PlayerCommand,
    Roles,
    UndefinedField,
)
from aiosendspin_mpris import MPRIS_AVAILABLE, SendspinMpris
from PIL import Image, ImageDraw, ImageFilter, ImageOps, ImageStat

from sendspin.alsa_volume import AVAILABLE as ALSA_AVAILABLE
from sendspin.alsa_volume import AlsaVolumeController
from sendspin.alsa_volume import async_check_alsa_available as alsa_volume_check_available
from sendspin.artwork_connector import ArtworkHandler
from sendspin.audio_connector import AudioStreamHandler
from sendspin.audio_devices import (
    AudioDevice,
    detect_supported_audio_formats,
    resolve_audio_device,
    warn_if_no_required_format,
)
from sendspin.cli import CLIError, _resolve_client_name, _resolve_preferred_format
from sendspin.connections import RETRYABLE_CONNECTION_ERRORS
from sendspin.discovery import ServiceDiscovery
from sendspin.hooks import run_hook
from sendspin.hardware_volume import AVAILABLE as HW_VOLUME_AVAILABLE
from sendspin.hardware_volume import HardwareVolumeController
from sendspin.hardware_volume import UNAVAILABLE_REASON as HW_VOLUME_UNAVAILABLE_REASON
from sendspin.hardware_volume import async_check_available as hw_volume_check_available
from sendspin.hook_volume import HookVolumeController
from sendspin.settings import (
    ClientSettings,
    get_client_identity,
    get_client_pairing_store,
    get_client_settings,
)
from sendspin.utils import create_task, get_device_info
from sendspin.volume_controller import VolumeController

from sendspin_display.bridge import StateStore
from sendspin_display.power import ScreenWakeManager

logger = logging.getLogger(__name__)

DEFAULT_PALETTE: dict[str, str] = {
    "primary": "#7c9cff",
    "accent": "#ff7ac6",
    "background": "#0b0d14",
    "on_dark": "#f7f8ff",
}

ARTWORK_SIZE = 512

DEMO_TRACKS: list[dict[str, Any]] = [
    {
        "title": "Hoppípolla",
        "artist": "Sigur Rós",
        "album": "Takk…",
        "duration_ms": 268_000,
        "start_ms": 78_000,
        "style": 0,
    },
    {
        "title": "夜に駆ける",
        "artist": "YOASOBI",
        "album": "THE BOOK",
        "duration_ms": 261_000,
        "start_ms": 42_000,
        "style": 1,
    },
    {
        "title": "Ünïcødé (Extended Mix)",
        "artist": "Ångström & 星屑",
        "album": "Ωmega",
        "duration_ms": 205_000,
        "start_ms": 120_000,
        "style": 2,
    },
]


def _hex(rgb: tuple[int, int, int]) -> str:
    return f"#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"


def _boost_color(rgb: tuple[int, int, int], *, min_s: float, min_v: float) -> tuple[int, int, int]:
    """Make a color from artwork bright and saturated enough for dark UI accents."""
    r, g, b = (component / 255.0 for component in rgb)
    h, s, v = colorsys.rgb_to_hsv(r, g, b)
    s = max(s, min_s)
    v = max(v, min_v)
    r, g, b = colorsys.hsv_to_rgb(h, s, v)
    return round(r * 255), round(g * 255), round(b * 255)


def _palette_from_image(image: Image.Image) -> dict[str, str]:
    """Derive a small dark-mode palette from album artwork."""
    rgb = image.convert("RGB")
    small = rgb.resize((48, 48), Image.Resampling.BILINEAR)
    avg = tuple(int(v) for v in ImageStat.Stat(small).mean)

    quant = small.quantize(colors=16, method=Image.Quantize.MEDIANCUT)
    palette_data = quant.getpalette() or []
    candidates: list[tuple[float, tuple[int, int, int], float, float]] = []
    for count, index in quant.getcolors() or []:
        offset = index * 3
        if offset + 2 >= len(palette_data):
            continue
        r, g, b = palette_data[offset : offset + 3]
        _, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
        score = count * (0.15 + s) * (0.25 + v)
        candidates.append((score, (r, g, b), s, v))
    candidates.sort(key=lambda item: item[0], reverse=True)

    primary = candidates[0][1] if candidates else avg
    accent: tuple[int, int, int] | None = None
    best_score = -1.0
    for _, candidate, s, v in candidates[1:12]:
        distance = sum((a - b) ** 2 for a, b in zip(candidate, primary, strict=True)) ** 0.5
        score = s * v * min(distance, 160.0)
        if score > best_score:
            best_score = score
            accent = candidate
    if accent is None:
        accent = (
            min(255, round(primary[0] * 1.35 + 30)),
            min(255, round(primary[1] * 1.20 + 20)),
            min(255, round(primary[2] * 1.35 + 40)),
        )

    primary = _boost_color(primary, min_s=0.35, min_v=0.62)
    accent = _boost_color(accent, min_s=0.40, min_v=0.68)

    mix = tuple(round(0.55 * p + 0.45 * a) for p, a in zip(primary, avg, strict=True))
    h, _, s = colorsys.rgb_to_hls(mix[0] / 255.0, mix[1] / 255.0, mix[2] / 255.0)
    bg_r, bg_g, bg_b = colorsys.hls_to_rgb(h, 0.075, min(0.55, s * 0.8))
    background = (round(bg_r * 255), round(bg_g * 255), round(bg_b * 255))

    return {
        "primary": _hex(primary),
        "accent": _hex(accent),
        "background": _hex(background),
        "on_dark": "#f7f8ff",
    }


COVER_CONTENT_SIZE = 512
COVER_SHADOW_PAD = 40
COVER_IMAGE_SCALE = (COVER_CONTENT_SIZE + COVER_SHADOW_PAD * 2) / COVER_CONTENT_SIZE


def _render_cover(image: Image.Image, path: Path) -> None:
    """Render a rounded, shadowed cover PNG (transparent outside the card)."""
    content = ImageOps.fit(
        image.convert("RGB"),
        (COVER_CONTENT_SIZE, COVER_CONTENT_SIZE),
        method=Image.Resampling.LANCZOS,
    )
    radius = round(COVER_CONTENT_SIZE * 0.04)
    pad = COVER_SHADOW_PAD
    canvas_size = COVER_CONTENT_SIZE + pad * 2

    mask = Image.new("L", (COVER_CONTENT_SIZE, COVER_CONTENT_SIZE), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, COVER_CONTENT_SIZE - 1, COVER_CONTENT_SIZE - 1),
        radius=radius,
        fill=255,
    )
    cover = content.convert("RGBA")
    cover.putalpha(mask)

    shadow_mask = Image.new("L", (canvas_size, canvas_size), 0)
    ImageDraw.Draw(shadow_mask).rounded_rectangle(
        (
            pad,
            pad + round(COVER_CONTENT_SIZE * 0.028),
            pad + COVER_CONTENT_SIZE - 1,
            pad + round(COVER_CONTENT_SIZE * 0.028) + COVER_CONTENT_SIZE - 1,
        ),
        radius=radius,
        fill=155,
    )
    shadow_mask = shadow_mask.filter(ImageFilter.GaussianBlur(round(COVER_CONTENT_SIZE * 0.032)))
    shadow = Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 255))
    shadow.putalpha(shadow_mask)

    canvas = Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 0))
    canvas = Image.alpha_composite(canvas, shadow)
    canvas.alpha_composite(cover, (pad, pad))
    canvas.save(path, "PNG", optimize=True)


def _render_backdrop(image: Image.Image, path: Path) -> None:
    """Render a tiny pre-blurred backdrop; Qt scales it smoothly to fullscreen."""
    small = ImageOps.fit(
        image.convert("RGB"),
        (80, 80),
        method=Image.Resampling.BILINEAR,
    )
    small = small.filter(ImageFilter.GaussianBlur(8))
    small.save(path, "JPEG", quality=88)


def _make_demo_cover(style: int) -> Image.Image:
    """Create procedural album art for demo mode."""
    import numpy as np

    size = 512
    yy, xx = np.mgrid[0:size, 0:size].astype(np.float32) / (size - 1)

    if style == 0:
        top = np.array([26, 16, 56], dtype=np.float32)
        mid = np.array([196, 60, 104], dtype=np.float32)
        bot = np.array([250, 150, 62], dtype=np.float32)
        t = np.clip(xx * 0.35 + yy * 0.75, 0.0, 1.0)
        first = np.clip(t / 0.55, 0.0, 1.0)[..., None]
        second = np.clip((t - 0.55) / 0.45, 0.0, 1.0)[..., None]
        arr = top * (1 - first) + mid * first
        arr = arr * (1 - second) + bot * second

        cx, cy, radius = 0.70, 0.44, 0.20
        dist = np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2)
        glow = np.exp(-((dist / (radius * 1.8)) ** 2))[..., None]
        sun = np.clip((radius - dist) / 0.012, 0.0, 1.0)[..., None]
        arr = arr * (1 - glow * 0.55) + np.array([255, 214, 140], dtype=np.float32) * glow * 0.55
        arr = arr * (1 - sun) + np.array([255, 232, 178], dtype=np.float32) * sun

        horizon = 0.72 + 0.05 * np.sin(xx * 7.0 + 0.6) + 0.025 * np.sin(xx * 17.0)
        mask = np.clip((yy - horizon) / 0.004, 0.0, 1.0)[..., None]
        arr = arr * (1 - mask) + np.array([14, 9, 26], dtype=np.float32) * mask
    elif style == 1:
        top = np.array([8, 14, 44], dtype=np.float32)
        mid = np.array([58, 26, 104], dtype=np.float32)
        bot = np.array([178, 36, 112], dtype=np.float32)
        t = yy[..., None]
        first = np.clip(t / 0.6, 0.0, 1.0)
        second = np.clip((t - 0.6) / 0.4, 0.0, 1.0)
        arr = top * (1 - first) + mid * first
        arr = arr * (1 - second) + bot * second

        rng = np.random.default_rng(7)
        glow_layer = np.zeros((size, size, 3), dtype=np.float32)
        for _ in range(34):
            cx = rng.uniform(0.05, 0.95)
            cy = rng.uniform(0.15, 0.95)
            rad = rng.uniform(0.025, 0.085)
            color = np.array(
                rng.choice([[64, 224, 255], [255, 92, 196], [255, 208, 96], [150, 120, 255]]),
                dtype=np.float32,
            )
            dist = np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2)
            falloff = np.exp(-((dist / rad) ** 2)) * 0.55
            core = np.clip((rad * 0.55 - dist) / 0.01, 0.0, 1.0) * 0.5
            glow_layer += (falloff + core)[..., None] * color
        arr = np.clip(arr + glow_layer * 0.6, 0.0, 255.0)
    else:
        base = np.array([7, 34, 42], dtype=np.float32)
        arr = np.zeros((size, size, 3), dtype=np.float32) + base
        dist = np.sqrt((xx - 0.5) ** 2 + (yy - 0.5) ** 2)
        glow = np.exp(-((dist / 0.55) ** 2))[..., None]
        arr += glow * np.array([18, 86, 82], dtype=np.float32)
        rings = [
            (0.20, [255, 196, 86], 0.035),
            (0.32, [72, 220, 196], 0.022),
            (0.43, [196, 100, 255], 0.018),
        ]
        for radius, color, width in rings:
            ring = np.exp(-(((dist - radius) / width) ** 2))[..., None]
            arr = arr * (1 - ring * 0.85) + np.array(color, dtype=np.float32) * ring * 0.85
        sweep = np.clip((xx + yy - 0.9) / 0.5, 0.0, 1.0)[..., None]
        arr = arr * (1 - sweep * 0.35) + np.array([255, 120, 92], dtype=np.float32) * sweep * 0.35

    rng = np.random.default_rng(style + 11)
    arr += rng.normal(0, 2.2, (size, size, 1)).astype(np.float32)
    arr = np.clip(arr, 0, 255).astype(np.uint8)
    return Image.fromarray(arr, "RGB")


class DisplayBackend:
    """Runs the Sendspin client in a background asyncio thread."""

    def __init__(
        self,
        args: Any,
        store: StateStore,
        *,
        demo: bool = False,
        demo_track: int = 0,
        keep_awake: bool = True,
    ) -> None:
        self._args = args
        self._store = store
        self._demo = demo
        self._demo_track = demo_track
        self._power = ScreenWakeManager(enabled=keep_awake)

        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread = threading.Thread(target=self._thread_main, name="sendspin-display", daemon=True)
        self._main_task: asyncio.Task[None] | None = None
        self._stop_event: asyncio.Event | None = None
        self._stopping = False
        self._tasks: set[asyncio.Task[Any]] = set()

        self._settings: ClientSettings | None = None
        self._client: SendspinClient | None = None
        self._audio_handler: AudioStreamHandler | None = None
        self._artwork_handler: ArtworkHandler | None = None
        self._discovery: ServiceDiscovery | None = None
        self._mpris: SendspinMpris | None = None
        self._listener_unsubscribes: list[Callable[[], None]] = []
        self._position_task: asyncio.Task[None] | None = None

        self._supported_commands: set[MediaCommand] = set()
        self._seek_max_ms: int | None = None
        self._playback_state = "stopped"
        self._group_state_received = False
        self._stream_active = False
        self._raw_speed = 0
        self._has_progress = False
        self._server_label = ""
        self._current_url: str | None = None
        self._client_id: str | None = None
        self._client_name: str | None = None
        self._applied_delay_ms = 0.0

        self._server_palette: dict[str, str] = {}
        self._artwork_palette: dict[str, str] | None = None
        self._artwork_dir: Path | None = None
        self._artwork_path: Path | None = None
        self._backdrop_path: Path | None = None

        self._demo_index = 0
        self._demo_volume = 60
        self._demo_muted = False
        self._demo_covers: dict[int, Image.Image] = {}

    # ------------------------------------------------------------------ lifecycle

    def start(self) -> None:
        """Start the asyncio backend thread."""
        self._thread.start()

    def stop(self, timeout: float = 8.0) -> None:
        """Ask the backend to shut down and wait for its thread to finish."""
        self._stopping = True
        loop = self._loop
        if loop is not None and loop.is_running():
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(self._cancel_main)
        if self._thread.is_alive():
            self._thread.join(timeout=timeout)
        self._power.shutdown()

    def _cancel_main(self) -> None:
        if self._main_task is not None and not self._main_task.done():
            self._main_task.cancel()

    def _thread_main(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._main())
        except Exception:  # pragma: no cover - last-resort logging
            logger.exception("Unhandled error in display backend")
        finally:
            try:
                pending = [task for task in asyncio.all_tasks(loop) if not task.done()]
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            except Exception:  # pragma: no cover
                pass
            loop.close()

    async def _main(self) -> None:
        self._main_task = asyncio.current_task()
        self._stop_event = asyncio.Event()
        try:
            if self._demo:
                await self._run_demo()
            else:
                await self._run_client()
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.exception("Display backend failed")
            self._store.update(connection="error", status_text=f"Error: {exc}")
            with contextlib.suppress(asyncio.CancelledError):
                assert self._stop_event is not None
                await self._stop_event.wait()
        finally:
            await self._cleanup()

    async def _cleanup(self) -> None:
        self._power.set_playing(False)
        if self._position_task is not None:
            self._position_task.cancel()
            self._position_task = None
        for task in list(self._tasks):
            task.cancel()
        self._tasks.clear()
        for unsubscribe in self._listener_unsubscribes:
            with contextlib.suppress(Exception):
                unsubscribe()
        self._listener_unsubscribes = []
        if self._artwork_handler is not None:
            with contextlib.suppress(Exception):
                self._artwork_handler.detach()
            self._artwork_handler = None
        if self._mpris is not None:
            with contextlib.suppress(Exception):
                self._mpris.stop()
            self._mpris = None
        if self._audio_handler is not None:
            with contextlib.suppress(Exception):
                await self._audio_handler.shutdown()
            self._audio_handler = None
        if self._client is not None:
            with contextlib.suppress(Exception):
                await self._client.disconnect()
            self._client = None
        if self._discovery is not None:
            with contextlib.suppress(Exception):
                await self._discovery.stop()
            self._discovery = None
        if self._settings is not None:
            with contextlib.suppress(Exception):
                await self._settings.flush()
            self._settings = None
        if self._artwork_dir is not None:
            shutil.rmtree(self._artwork_dir, ignore_errors=True)
            self._artwork_dir = None
            self._artwork_path = None
            self._backdrop_path = None

    def _schedule(self, factory: Callable[[], Coroutine[Any, Any, None]]) -> None:
        loop = self._loop
        if loop is None or not loop.is_running() or self._stopping:
            return

        def create() -> None:
            if self._stopping:
                return
            task = loop.create_task(factory())
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(create)

    # ------------------------------------------------------------------ actions (called from Qt thread)

    def seek_to(self, position_ms: int) -> None:
        self._schedule(lambda: self._do_seek_to(position_ms))

    def seek_relative(self, offset_ms: int) -> None:
        self._schedule(lambda: self._do_seek_relative(offset_ms))

    def toggle_play_pause(self) -> None:
        self._schedule(self._do_toggle_play_pause)

    def next_track(self) -> None:
        self._schedule(lambda: self._do_media_command(MediaCommand.NEXT))

    def previous_track(self) -> None:
        self._schedule(lambda: self._do_media_command(MediaCommand.PREVIOUS))

    def change_volume(self, delta: int) -> None:
        self._schedule(lambda: self._do_change_volume(delta))

    def toggle_mute(self) -> None:
        self._schedule(self._do_toggle_mute)

    async def _do_seek_to(self, position_ms: int) -> None:
        if self._demo:
            self._demo_seek_to(position_ms)
            return
        client = self._client
        if client is None or not client.connected:
            return
        if MediaCommand.SEEK not in self._supported_commands:
            return
        target = max(0, int(position_ms))
        if self._seek_max_ms is not None:
            target = min(target, self._seek_max_ms)
        duration = self._store.snapshot().duration_ms
        if duration > 0:
            target = min(target, duration)
        try:
            await client.send_group_command(MediaCommand.SEEK, position_ms=target)
        except Exception:
            logger.exception("Seek to %d ms failed", target)
            return
        self._store.update(position_ms=target, position_anchor_ms=time.time() * 1000.0)

    async def _do_seek_relative(self, offset_ms: int) -> None:
        if self._demo:
            self._demo_seek_to(self._demo_position_now() + offset_ms)
            return
        client = self._client
        if client is None or not client.connected:
            return
        now = time.time() * 1000.0
        if MediaCommand.SEEK_RELATIVE in self._supported_commands:
            try:
                await client.send_group_command(
                    MediaCommand.SEEK_RELATIVE, offset_ms=int(offset_ms)
                )
            except Exception:
                logger.exception("Relative seek failed")
                return
            target = int(self._position_at(now)) + int(offset_ms)
            duration = self._store.snapshot().duration_ms
            if duration > 0:
                target = min(max(0, target), duration)
            else:
                target = max(0, target)
            self._store.update(position_ms=target, position_anchor_ms=now)
        elif MediaCommand.SEEK in self._supported_commands:
            await self._do_seek_to(int(self._position_at(now)) + offset_ms)

    async def _do_toggle_play_pause(self) -> None:
        if self._demo:
            self._demo_toggle_play_pause()
            return
        client = self._client
        if client is None or not client.connected:
            return
        if self._store.snapshot().playback_state == "playing":
            command = MediaCommand.PAUSE
        else:
            command = MediaCommand.PLAY
        if command not in self._supported_commands:
            return
        try:
            await client.send_group_command(command)
        except Exception:
            logger.exception("Play/pause command failed")

    async def _do_media_command(self, command: MediaCommand) -> None:
        if self._demo:
            if command is MediaCommand.NEXT:
                self._load_demo_track(self._demo_index + 1)
            elif command is MediaCommand.PREVIOUS:
                self._load_demo_track(self._demo_index - 1)
            return
        client = self._client
        if client is None or not client.connected:
            return
        if command not in self._supported_commands:
            return
        try:
            await client.send_group_command(command)
        except Exception:
            logger.exception("Media command %s failed", command.value)

    async def _do_change_volume(self, delta: int) -> None:
        if self._demo:
            self._demo_volume = max(0, min(100, self._demo_volume + delta))
            self._store.update(volume=self._demo_volume, muted=self._demo_muted)
            return
        handler = self._audio_handler
        if handler is None:
            return
        target = max(0, min(100, handler.volume + delta))
        handler.set_volume(target, muted=handler.muted)

    async def _do_toggle_mute(self) -> None:
        if self._demo:
            self._demo_muted = not self._demo_muted
            self._store.update(volume=self._demo_volume, muted=self._demo_muted)
            return
        handler = self._audio_handler
        if handler is None:
            return
        handler.set_volume(handler.volume, muted=not handler.muted)

    # ------------------------------------------------------------------ demo mode

    async def _run_demo(self) -> None:
        self._load_demo_track(self._demo_track)
        assert self._stop_event is not None
        await self._stop_event.wait()

    def _load_demo_track(self, index: int) -> None:
        self._demo_index = index % len(DEMO_TRACKS)
        track = DEMO_TRACKS[self._demo_index]
        cover = self._demo_covers.get(self._demo_index)
        if cover is None:
            cover = _make_demo_cover(int(track["style"]))
            self._demo_covers[self._demo_index] = cover

        now = time.time() * 1000.0
        self._raw_speed = 1000
        self._playback_state = "playing"
        self._group_state_received = True
        self._has_progress = True
        self._server_palette = {}
        self._store.update(
            connection="connected",
            status_text="Connected to Demo Server",
            server_name="Demo Server",
            title=track["title"],
            artist=track["artist"],
            album=track["album"],
            playback_state="playing",
            has_progress=True,
            duration_ms=int(track["duration_ms"]),
            position_ms=int(track["start_ms"]),
            position_anchor_ms=now,
            playback_speed=1000,
            can_seek=True,
            can_seek_relative=True,
            can_play_pause=True,
            can_next=True,
            can_prev=True,
            volume=self._demo_volume,
            muted=self._demo_muted,
            group_volume=60,
            group_muted=False,
            pairing_code="",
            pairing_error="",
        )
        self._update_power()
        self._set_artwork(cover)

    def _demo_position_now(self) -> int:
        return int(self._position_at(time.time() * 1000.0))

    def _demo_seek_to(self, position_ms: int) -> None:
        duration = self._store.snapshot().duration_ms
        target = max(0, int(position_ms))
        if duration > 0:
            target = min(target, duration)
        self._store.update(position_ms=target, position_anchor_ms=time.time() * 1000.0)

    def _demo_toggle_play_pause(self) -> None:
        now = time.time() * 1000.0
        if self._playback_state == "playing":
            position = self._demo_position_now()
            self._playback_state = "stopped"
            self._store.update(
                playback_state="stopped",
                position_ms=position,
                position_anchor_ms=now,
                playback_speed=0,
            )
        else:
            self._playback_state = "playing"
            self._raw_speed = 1000
            self._store.update(
                playback_state="playing",
                position_anchor_ms=now,
                playback_speed=1000,
            )
        self._update_power()

    # ------------------------------------------------------------------ client mode

    async def _run_client(self) -> None:
        args = self._args
        settings_dir = getattr(args, "settings_dir", None)
        settings = await get_client_settings("tui", settings_dir)
        self._settings = settings
        identity = await get_client_identity("tui", settings_dir)
        pairing_store = await get_client_pairing_store("tui", settings_dir)

        if args.url is None and settings.last_server_url:
            args.url = settings.last_server_url
        if args.name is None:
            args.name = settings.name
        if args.audio_device is None:
            args.audio_device = settings.audio_device
        if args.output_delay_ms is None and settings.output_delay_ms != 0.0:
            args.output_delay_ms = settings.output_delay_ms
        if args.audio_format is None:
            args.audio_format = settings.audio_format
        args.force_audio_format = bool(args.force_audio_format or settings.force_audio_format)
        if args.force_audio_format and args.audio_format is None:
            raise CLIError(
                "Forcing the audio format requires --audio-format or audio_format in the settings file",
                1,
            )
        if args.hardware_volume is None:
            args.hardware_volume = (
                settings.use_hardware_volume
                if settings.use_hardware_volume is not None
                else False
            )
        if args.max_volume is None:
            args.max_volume = 100 if settings.max_volume is None else settings.max_volume
            if type(args.max_volume) is not int or not 1 <= args.max_volume <= 100:
                raise CLIError(
                    "max_volume in the settings file must be a whole number from 1 to 100", 1
                )
        if args.keep_device_open is None:
            args.keep_device_open = (
                0 if settings.keep_device_open is None else settings.keep_device_open
            )
            if args.keep_device_open != "always" and (
                type(args.keep_device_open) is not int or args.keep_device_open < 0
            ):
                raise CLIError(
                    "keep_device_open in the settings file must be a whole number of seconds "
                    'from 0 up, or "always"',
                    1,
                )
        if args.hook_set_volume is None:
            args.hook_set_volume = settings.hook_set_volume
        if args.hook_start is None:
            args.hook_start = settings.hook_start
        if args.hook_stop is None:
            args.hook_stop = settings.hook_stop
        if args.manufacturer is None:
            args.manufacturer = settings.manufacturer
        if args.product_name is None:
            args.product_name = settings.product_name
        if args.interface is None:
            args.interface = settings.interface
        if args.unpaired_access is None:
            args.unpaired_access = settings.unpaired_access
            if not isinstance(args.unpaired_access, bool):
                raise CLIError("unpaired_access in the settings file must be true or false", 1)
        args.use_mpris = not getattr(args, "disable_mpris", False) and settings.use_mpris

        if (
            not args.hook_set_volume
            and args.hardware_volume
            and not HW_VOLUME_AVAILABLE
            and not ALSA_AVAILABLE
        ):
            raise CLIError(
                "Hardware volume control is not available on this system. "
                f"{HW_VOLUME_UNAVAILABLE_REASON or 'Use --hardware-volume false to disable.'}"
            )

        pairing_config = await pairing_store.get_pairing_config()
        if pairing_config.unpaired_access_enabled != args.unpaired_access:
            await pairing_store.store_pairing_config(
                replace(pairing_config, unpaired_access_enabled=args.unpaired_access)
            )

        delay = (
            args.output_delay_ms
            if args.output_delay_ms is not None
            else settings.output_delay_ms
        )
        self._applied_delay_ms = max(0.0, min(5000.0, float(delay)))

        audio_device = resolve_audio_device(args.audio_device)
        volume_controller = await self._resolve_volume_controller(args, settings, audio_device)

        audio_handler = AudioStreamHandler(
            audio_device=audio_device,
            volume=settings.player_volume,
            muted=settings.player_muted,
            on_event=self._on_stream_event,
            on_format_change=self._on_format_change,
            on_volume_change=self._on_volume_change,
            volume_controller=volume_controller,
            max_volume=args.max_volume,
            keep_device_open=args.keep_device_open,
        )
        self._audio_handler = audio_handler
        await audio_handler.read_initial_volume()
        await audio_handler.start_volume_monitor()
        self._store.update(volume=audio_handler.volume, muted=audio_handler.muted)

        supported_formats = detect_supported_audio_formats(audio_device)
        preferred_format = _resolve_preferred_format(args.audio_format, audio_device)
        if preferred_format is not None and args.force_audio_format:
            supported_formats = [preferred_format]
        elif preferred_format is not None:
            supported_formats = [fmt for fmt in supported_formats if fmt != preferred_format]
            supported_formats.insert(0, preferred_format)
        warn_if_no_required_format(supported_formats)

        client_name = _resolve_client_name(args.name)
        self._client_id = identity.peer_id
        self._client_name = client_name
        client = SendspinClient(
            identity=identity,
            client_name=client_name,
            roles=[
                Roles.CONTROLLER,
                Roles.PLAYER,
                Roles.METADATA,
                Roles.COLOR,
                Roles.ARTWORK,
            ],
            pairing_store=pairing_store,
            pairing_support=PairingSupport(
                pairing_code_display=self._show_pairing_code,
                offer_static_pairing_code=True,
            ),
            device_info=get_device_info(
                manufacturer=args.manufacturer,
                product_name=args.product_name,
            ),
            player_support=ClientHelloPlayerSupport(
                supported_formats=supported_formats,
                buffer_capacity=32_000_000,
            ),
            artwork_state=ArtworkStatePayload(
                channels=[
                    ArtworkChannel(
                        source=ArtworkSource.ALBUM,
                        format=PictureFormat.PNG,
                        width=ARTWORK_SIZE,
                        height=ARTWORK_SIZE,
                    )
                ]
            ),
            output_delay_ms=self._applied_delay_ms,
            state_supported_commands=[
                PlayerCommand.VOLUME,
                PlayerCommand.MUTE,
                PlayerCommand.SET_OUTPUT_DELAY,
            ],
            initial_volume=audio_handler.volume,
            initial_muted=audio_handler.muted,
        )
        self._client = client
        self._attach_client(client)

        interfaces = [args.interface] if args.interface else None
        discovery = ServiceDiscovery(interfaces=interfaces)
        self._discovery = discovery
        await discovery.start()

        self._position_task = asyncio.create_task(
            self._position_ticker(), name="sendspin-display-position"
        )

        await self._connection_loop(
            client,
            discovery,
            initial_url=args.url,
        )

    async def _resolve_volume_controller(
        self,
        args: Any,
        settings: ClientSettings,
        audio_device: AudioDevice,
    ) -> VolumeController | None:
        if args.hook_set_volume:
            logger.info("Using hook-based external volume control via %s", args.hook_set_volume)
            return HookVolumeController(args.hook_set_volume, settings)
        if args.hardware_volume:
            alsa_info = await alsa_volume_check_available(audio_device)
            if alsa_info is not None:
                card, element = alsa_info
                logger.info("Using ALSA mixer volume control: card %r, element %r", card, element)
                return AlsaVolumeController(card=card, element=element)
            if await hw_volume_check_available(audio_device):
                return HardwareVolumeController(audio_device)
            logger.warning(
                "No volume control available for device %r "
                "(no ALSA mixer controls and PulseAudio/PipeWire not reachable), "
                "falling back to software volume control",
                audio_device.name,
            )
            args.hardware_volume = False
        return None

    def _attach_client(self, client: SendspinClient) -> None:
        assert self._audio_handler is not None
        self._listener_unsubscribes = [
            client.add_metadata_listener(self._handle_metadata_update),
            client.add_group_update_listener(self._handle_group_update),
            client.add_controller_state_listener(self._handle_controller_state),
            client.add_server_command_listener(self._handle_server_command),
            client.add_color_listener(self._handle_color_update),
            client.add_pairing_abort_listener(self._handle_pairing_abort),
        ]
        self._audio_handler.attach_client(client)
        self._artwork_handler = ArtworkHandler(on_image=self._handle_artwork_update)
        self._artwork_handler.attach_client(client)
        if MPRIS_AVAILABLE and getattr(self._args, "use_mpris", False):
            try:
                self._mpris = SendspinMpris(client)
                self._mpris.start()
            except Exception:
                logger.warning("MPRIS integration unavailable", exc_info=True)
                self._mpris = None

    async def _connection_loop(
        self,
        client: SendspinClient,
        discovery: ServiceDiscovery,
        *,
        initial_url: str | None,
    ) -> None:
        # A configured URL (CLI --url or saved last_server_url) must always be
        # retried directly: mDNS discovery can be unavailable (e.g. multicast is
        # blocked on some WiFi networks), and dropping the URL strands the app
        # waiting for a server that will never be discovered.
        configured_url = initial_url is not None
        url = initial_url
        backoff = 1.0

        while True:
            if url is None:
                self._store.update(
                    connection="searching",
                    status_text="Searching for a Sendspin server…",
                )
                server = await discovery.wait_for_server()
                url = server.url
                self._server_label = server.name
            else:
                match = next((s for s in discovery.get_servers() if s.url == url), None)
                if match is not None:
                    self._server_label = match.name
                elif not self._server_label:
                    self._server_label = _label_from_url(url)

            self._store.update(
                connection="connecting",
                status_text=f"Connecting to {self._server_label}…",
                server_name=self._server_label,
            )

            disconnect_event = asyncio.Event()
            unsubscribe = client.add_disconnect_listener(disconnect_event.set)
            try:
                await client.connect(url)
            except RETRYABLE_CONNECTION_ERRORS as exc:
                unsubscribe()
                logger.warning(
                    "Connection error (%s) connecting to %s; retrying in %.0fs",
                    type(exc).__name__,
                    url,
                    backoff,
                )
                self._store.update(
                    connection="reconnecting",
                    status_text=f"Waiting for {self._server_label}…",
                )
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2.0, 30.0)
                if not configured_url:
                    servers = discovery.get_servers()
                    if servers:
                        url = servers[0].url
                        self._server_label = servers[0].name
                    else:
                        url = None
                        self._server_label = ""
                continue
            except asyncio.CancelledError:
                unsubscribe()
                raise

            backoff = 1.0
            info = client.server_info
            if info is not None and getattr(info, "name", None):
                self._server_label = info.name
            self._current_url = url
            self._store.update(
                connection="connected",
                status_text=f"Connected to {self._server_label}",
                server_name=self._server_label,
            )
            if self._settings is not None:
                self._settings.update(last_server_url=url)
            logger.info("Connected to %s (%s)", self._server_label, url)

            try:
                await disconnect_event.wait()
            finally:
                unsubscribe()

            logger.info("Disconnected from %s; reconnecting…", self._server_label)
            await self._handle_disconnect()
            self._store.update(
                connection="reconnecting",
                status_text="Connection lost — reconnecting…",
            )
            if not configured_url:
                servers = discovery.get_servers()
                if servers:
                    url = servers[0].url
                    self._server_label = servers[0].name
                else:
                    url = None
                    self._server_label = ""
            await asyncio.sleep(1.0)

    async def _handle_disconnect(self) -> None:
        if self._audio_handler is not None:
            await self._audio_handler.handle_disconnect()
        self._supported_commands = set()
        self._seek_max_ms = None
        now = time.time() * 1000.0
        position = int(self._position_at(now))
        self._playback_state = "stopped"
        self._group_state_received = False
        self._stream_active = False
        self._raw_speed = 0
        self._server_palette = {}
        self._publish_palette()
        self._store.update(
            pairing_code="",
            pairing_error="",
            can_seek=False,
            can_seek_relative=False,
            can_play_pause=False,
            can_next=False,
            can_prev=False,
            playback_state="stopped",
            position_ms=position,
            position_anchor_ms=now,
            playback_speed=0,
        )
        self._update_power()

    # ------------------------------------------------------------------ position helpers

    def _effective_speed(self) -> int:
        return self._raw_speed if self._playback_state == "playing" else 0

    def _update_power(self) -> None:
        """Inhibit idle and wake the display while audio is actively playing."""
        progress_active = not self._has_progress or self._raw_speed > 0
        if self._group_state_received:
            active = self._playback_state == "playing" and progress_active
        else:
            active = self._stream_active and progress_active
        self._power.set_playing(active)

    def _position_at(self, now_ms: float) -> float:
        snap = self._store.snapshot()
        if not snap.has_progress:
            return 0.0
        elapsed = max(0.0, now_ms - snap.position_anchor_ms)
        position = snap.position_ms + elapsed * (snap.playback_speed / 1000.0)
        if snap.duration_ms > 0:
            position = min(position, snap.duration_ms)
        return max(0.0, position)

    async def _position_ticker(self) -> None:
        while True:
            await asyncio.sleep(0.5)
            client = self._client
            if client is None or not client.connected:
                continue
            if not self._has_progress or self._playback_state != "playing":
                continue
            current = client.current_track_position()
            if current is None:
                continue
            now = time.time() * 1000.0
            snap = self._store.snapshot()
            if (
                abs(current - self._position_at(now)) > 30.0
                or now - snap.position_anchor_ms > 1500.0
            ):
                self._store.update(position_ms=int(current), position_anchor_ms=now)

    def _set_playback_state(self, state: str) -> None:
        if state == self._playback_state:
            return
        now = time.time() * 1000.0
        position = int(self._position_at(now))
        self._playback_state = state
        self._store.update(
            playback_state=state,
            position_ms=position,
            position_anchor_ms=now,
            playback_speed=self._effective_speed(),
        )
        if state == "playing":
            client = self._client
            if client is not None and client.connected:
                current = client.current_track_position()
                if current is not None:
                    self._store.update(
                        position_ms=int(current),
                        position_anchor_ms=time.time() * 1000.0,
                    )
        self._update_power()

    # ------------------------------------------------------------------ server listeners

    async def _show_pairing_code(
        self, pairing_code: str | None, *, grouped: str | None
    ) -> None:
        if grouped is not None:
            self._store.update(pairing_code=grouped, pairing_error="")
        else:
            self._store.update(pairing_code="")

    def _handle_pairing_abort(self, reason: PairAbortReason) -> None:
        message = f"Pairing failed: {reason.value}"
        self._store.update(
            pairing_code="",
            pairing_error=message,
            toast=message,
            toast_rev=self._store.snapshot().toast_rev + 1,
        )

    def _handle_metadata_update(self, payload: ServerStatePayload | None) -> None:
        now = time.time() * 1000.0
        if payload is None:
            self._has_progress = False
            self._raw_speed = 0
            self._store.update(
                title="",
                artist="",
                album="",
                has_progress=False,
                duration_ms=0,
                position_ms=0,
                position_anchor_ms=now,
                playback_speed=0,
            )
            self._update_power()
            return

        metadata = payload.metadata
        if isinstance(metadata, UndefinedField):
            return

        title = metadata.title or ""
        artist = metadata.artist or ""
        album = metadata.album or ""
        progress = metadata.progress

        if progress is None:
            self._has_progress = False
            self._raw_speed = 0
            self._store.update(
                title=title,
                artist=artist,
                album=album,
                has_progress=False,
                duration_ms=0,
                position_ms=0,
                position_anchor_ms=now,
                playback_speed=0,
            )
            self._update_power()
            return

        duration = int(progress.track_duration or 0)
        position = int(progress.track_progress or 0)
        raw_speed = int(progress.playback_speed or 0)
        if self._client is not None:
            current = self._client.current_track_position()
            if current is not None:
                position = int(current)
        self._has_progress = True
        self._raw_speed = raw_speed
        self._store.update(
            title=title,
            artist=artist,
            album=album,
            has_progress=True,
            duration_ms=duration,
            position_ms=position,
            position_anchor_ms=now,
            playback_speed=self._effective_speed(),
            playback_state=self._playback_state,
        )
        self._update_power()

    def _handle_group_update(self, payload: GroupUpdatePayload) -> None:
        if payload.playback_state is not None:
            self._group_state_received = True
            self._set_playback_state(payload.playback_state.value)

    def _handle_controller_state(self, payload: ServerStatePayload | None) -> None:
        if payload is None:
            self._supported_commands = set()
            self._seek_max_ms = None
            self._store.update(
                can_seek=False,
                can_seek_relative=False,
                can_play_pause=False,
                can_next=False,
                can_prev=False,
            )
            return
        controller = payload.controller
        if isinstance(controller, UndefinedField):
            return
        commands = set(controller.supported_commands)
        self._supported_commands = commands
        self._seek_max_ms = controller.seek_max_ms
        self._store.update(
            can_seek=MediaCommand.SEEK in commands,
            can_seek_relative=MediaCommand.SEEK_RELATIVE in commands,
            can_play_pause=(
                MediaCommand.PLAY in commands or MediaCommand.PAUSE in commands
            ),
            can_next=MediaCommand.NEXT in commands,
            can_prev=MediaCommand.PREVIOUS in commands,
            group_volume=controller.volume,
            group_muted=controller.muted,
        )

    def _handle_color_update(self, payload: ServerStatePayload | None) -> None:
        if payload is None:
            self._server_palette = {}
            self._publish_palette()
            return
        color = payload.color
        if isinstance(color, UndefinedField):
            return
        palette: dict[str, str] = {}
        for attribute, key in (
            ("background_dark", "background"),
            ("primary", "primary"),
            ("accent", "accent"),
            ("on_dark", "on_dark"),
        ):
            value = getattr(color, attribute, None)
            if value is not None:
                palette[key] = _hex(value)
        self._server_palette = palette
        self._publish_palette()

    def _handle_server_command(self, payload: ServerCommandPayload) -> None:
        if payload.player is None:
            return
        command: PlayerCommandPayload = payload.player
        handler = self._audio_handler
        if handler is None:
            return
        if command.command == PlayerCommand.VOLUME and command.volume is not None:
            handler.set_volume(command.volume, muted=handler.muted)
        elif command.command == PlayerCommand.MUTE and command.mute is not None:
            handler.set_volume(handler.volume, muted=command.mute)
        elif (
            command.command == PlayerCommand.SET_OUTPUT_DELAY
            and command.output_delay_ms is not None
            and self._client is not None
        ):
            self._applied_delay_ms = self._client.output_delay_ms
            if self._settings is not None:
                self._settings.update(output_delay_ms=self._applied_delay_ms)
                # Persist server-pushed delay immediately; otherwise a quick
                # close can leave a stale delay that makes playback start early.
                create_task(self._settings.flush())

    def _on_stream_event(self, event: str) -> None:
        logger.debug("Stream event: %s", event)
        self._stream_active = event == "start"
        self._update_power()
        hook = self._args.hook_start if event == "start" else self._args.hook_stop
        if not hook:
            return
        server_info = self._client.server_info if self._client is not None else None
        create_task(
            run_hook(
                hook,
                event=event,
                server_id=getattr(server_info, "server_id", None),
                server_name=getattr(server_info, "name", None),
                server_url=self._current_url,
                client_id=self._client_id,
                client_name=self._client_name,
            )
        )

    def _on_format_change(
        self, codec: str | None, sample_rate: int, bit_depth: int, channels: int
    ) -> None:
        logger.debug(
            "Audio format: %s %dHz %dbit %dch", codec, sample_rate, bit_depth, channels
        )

    def _on_volume_change(self, volume: int, muted: bool) -> None:
        self._store.update(volume=volume, muted=muted)
        if (
            self._settings is not None
            and self._audio_handler is not None
            and not self._audio_handler.uses_external_volume_controller
        ):
            self._settings.update(player_volume=volume, player_muted=muted)

    # ------------------------------------------------------------------ artwork & palette

    def _handle_artwork_update(self, image: Image.Image | None) -> None:
        self._set_artwork(image)

    def _set_artwork(self, image: Image.Image | None) -> None:
        previous_cover = self._artwork_path
        previous_backdrop = self._backdrop_path
        snapshot = self._store.snapshot()
        revision = snapshot.artwork_rev + 1
        if image is None:
            self._artwork_path = None
            self._backdrop_path = None
            self._artwork_palette = None
            self._store.update(
                artwork_url="",
                backdrop_url="",
                artwork_rev=revision,
                has_artwork=False,
            )
            for previous in (previous_cover, previous_backdrop):
                if previous is not None:
                    with contextlib.suppress(OSError):
                        previous.unlink()
            self._publish_palette()
            return

        if self._artwork_dir is None:
            self._artwork_dir = Path(tempfile.mkdtemp(prefix="sendspin-display-"))
        cover_path = self._artwork_dir / f"cover-{revision}.png"
        backdrop_path = self._artwork_dir / f"backdrop-{revision}.jpg"
        try:
            _render_cover(image, cover_path)
            _render_backdrop(image, backdrop_path)
        except Exception:
            logger.exception("Failed to render artwork")
            return

        self._artwork_path = cover_path
        self._backdrop_path = backdrop_path
        try:
            self._artwork_palette = _palette_from_image(image)
        except Exception:
            logger.warning("Failed to derive palette from artwork", exc_info=True)
            self._artwork_palette = None
        self._store.update(
            artwork_url=cover_path.as_uri(),
            backdrop_url=backdrop_path.as_uri(),
            artwork_rev=revision,
            has_artwork=True,
        )
        for previous, current in (
            (previous_cover, cover_path),
            (previous_backdrop, backdrop_path),
        ):
            if previous is not None and previous != current:
                with contextlib.suppress(OSError):
                    previous.unlink()
        self._publish_palette()

    def _publish_palette(self) -> None:
        palette = dict(DEFAULT_PALETTE)
        if self._artwork_palette:
            palette.update(self._artwork_palette)
        for key, value in self._server_palette.items():
            if value:
                palette[key] = value
        self._store.update(
            palette_primary=palette["primary"],
            palette_accent=palette["accent"],
            palette_background=palette["background"],
            palette_on_dark=palette["on_dark"],
        )


def _label_from_url(url: str) -> str:
    from urllib.parse import urlparse

    parsed = urlparse(url)
    if parsed.hostname:
        return parsed.hostname
    return url
