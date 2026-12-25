"""Keep the screen awake while audio is playing, and wake it when playback starts."""

from __future__ import annotations

import logging
import os
import select
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable

logger = logging.getLogger(__name__)


def _terminate_process(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    try:
        process.terminate()
        process.wait(timeout=1.5)
    except subprocess.TimeoutExpired:
        process.kill()
        try:
            process.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            pass
    except OSError:
        pass


class ScreenWakeManager:
    """Manages idle inhibitors and display wake-up in a dedicated worker thread.

    ``set_playing(True)`` acquires inhibitors and wakes the display; it is a no-op
    while already playing. ``set_playing(False)`` releases the inhibitors so the
    system's normal screen-off/suspend policy applies again.
    """

    def __init__(self, *, enabled: bool = True) -> None:
        self._enabled = enabled
        self._condition = threading.Condition()
        self._playing = False
        self._wake_requested = False
        self._stop = False
        self._thread: threading.Thread | None = None
        if self._enabled:
            self._thread = threading.Thread(
                target=self._worker,
                name="sendspin-display-power",
                daemon=True,
            )
            self._thread.start()

    @property
    def enabled(self) -> bool:
        return self._enabled

    def set_playing(self, playing: bool) -> None:
        """Inhibit idle while playing, release when not, and wake on start."""
        if not self._enabled:
            return
        with self._condition:
            if playing == self._playing:
                return
            self._playing = playing
            if playing:
                self._wake_requested = True
            self._condition.notify_all()

    def shutdown(self) -> None:
        """Release any inhibitor and stop the worker thread."""
        if not self._enabled:
            return
        with self._condition:
            if self._stop:
                return
            self._stop = True
            self._playing = False
            self._condition.notify_all()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=3.0)

    # ------------------------------------------------------------------ worker

    def _worker(self) -> None:
        releases: list[Callable[[], None]] = []
        inhibited = False
        while True:
            with self._condition:
                while not self._stop and not (
                    self._playing != inhibited
                    or (self._playing and self._wake_requested)
                ):
                    self._condition.wait()
                if self._stop:
                    playing = False
                    do_wake = False
                else:
                    playing = self._playing
                    do_wake = self._wake_requested and playing
                    self._wake_requested = False

            if self._stop:
                self._release_all(releases)
                return

            try:
                # Wake first so a slow D-Bus inhibitor query never delays the display.
                if do_wake:
                    self._wake_display()
                if playing and not inhibited:
                    inhibited = True
                    releases = self._acquire_inhibitors()
                    if not releases:
                        logger.debug("No idle inhibitor available on this system")
                elif not playing and inhibited:
                    self._release_all(releases)
                    releases = []
                    inhibited = False
            except Exception:
                logger.exception("Screen wake manager operation failed")

    def _release_all(self, releases: list[Callable[[], None]]) -> None:
        for release in releases:
            try:
                release()
            except Exception:
                logger.debug("Failed to release idle inhibitor", exc_info=True)
        releases.clear()

    # ------------------------------------------------------------------ platform dispatch

    def _acquire_inhibitors(self) -> list[Callable[[], None]]:
        if sys.platform.startswith("linux"):
            return self._acquire_linux()
        if sys.platform == "darwin":
            return self._acquire_macos()
        if os.name == "nt":
            return self._acquire_windows()
        return []

    def _wake_display(self) -> None:
        if sys.platform.startswith("linux"):
            self._wake_linux()
        elif sys.platform == "darwin":
            self._run_quiet(["caffeinate", "-u", "-t", "2"], timeout=None, wait=False)
        elif os.name == "nt":
            self._wake_windows()

    # ------------------------------------------------------------------ Linux

    def _acquire_linux(self) -> list[Callable[[], None]]:
        releases: list[Callable[[], None]] = []

        # logind idle + sleep inhibitor: blocks screen blanking and suspend policy.
        if shutil.which("systemd-inhibit"):
            try:
                process = subprocess.Popen(
                    [
                        "systemd-inhibit",
                        "--what=idle:sleep",
                        "--who=Sendspin Display",
                        "--why=Playing synchronized audio",
                        "--mode=block",
                        "sleep",
                        "infinity",
                    ],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except OSError:
                logger.debug("Failed to start systemd-inhibit", exc_info=True)
            else:
                try:
                    # Catch a fast failure (e.g. logind not running) and fall back.
                    returncode = process.wait(timeout=0.25)
                except subprocess.TimeoutExpired:
                    returncode = None
                if returncode is None:
                    logger.debug("Acquired logind idle/sleep inhibitor")
                    releases.append(lambda p=process: _terminate_process(p))
                else:
                    logger.debug("systemd-inhibit exited immediately (%s)", returncode)

        # Desktop D-Bus idle inhibitors (ScreenSaver and GNOME SessionManager).
        # A persistent D-Bus connection is required: desktops release a cookie as
        # soon as the client connection closes. The helper process holds that
        # connection open while playing and exits (releasing the inhibitors) when
        # stopped or when its stdin pipe closes because the parent died.
        helper = self._start_dbus_inhibitor()
        if helper is not None:
            releases.append(lambda p=helper: _terminate_process(p))
        return releases

    def _start_dbus_inhibitor(self) -> subprocess.Popen[str] | None:
        try:
            process = subprocess.Popen(
                [sys.executable, "-m", "sendspin_display.power", "--hold-idle-inhibitor"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                bufsize=1,
            )
        except OSError:
            logger.debug("Failed to start D-Bus idle inhibitor helper", exc_info=True)
            return None
        line = ""
        try:
            if process.stdout is not None:
                ready, _, _ = select.select([process.stdout], [], [], 2.0)
                if ready:
                    line = process.stdout.readline().strip()
        except (OSError, ValueError):
            line = ""
        if line != "READY" or process.poll() is not None:
            logger.debug("D-Bus idle inhibitor helper unavailable (%r)", line)
            _terminate_process(process)
            return None
        logger.debug("Acquired D-Bus idle inhibitor helper (pid %d)", process.pid)
        return process

    @staticmethod
    def _is_gnome() -> bool:
        desktop = " ".join(
            filter(
                None,
                [
                    os.environ.get("XDG_CURRENT_DESKTOP"),
                    os.environ.get("XDG_SESSION_DESKTOP"),
                ],
            )
        ).lower()
        return any(name in desktop for name in ("gnome", "unity", "ubuntu", "phosh"))

    def _wake_linux(self) -> None:
        env = os.environ
        desktop = " ".join(
            filter(
                None,
                [env.get("XDG_CURRENT_DESKTOP"), env.get("XDG_SESSION_DESKTOP")],
            )
        ).lower()
        wayland = bool(env.get("WAYLAND_DISPLAY")) or env.get("XDG_SESSION_TYPE", "").lower() == "wayland"

        if "sway" in desktop or env.get("SWAYSOCK"):
            self._run_quiet(["swaymsg", "output * dpms on"], timeout=1.5)
        if "hyprland" in desktop or env.get("HYPRLAND_INSTANCE_SIGNATURE"):
            self._run_quiet(["hyprctl", "dispatch", "dpms", "on"], timeout=1.5)
        if "kde" in desktop or "plasma" in desktop:
            self._run_quiet(["kscreen-doctor", "--dpms", "on"], timeout=2.0)
        if self._is_gnome():
            self._run_quiet(
                [
                    "gdbus",
                    "call",
                    "--session",
                    "--dest",
                    "org.gnome.ScreenSaver",
                    "--object-path",
                    "/org/gnome/ScreenSaver",
                    "--method",
                    "org.gnome.ScreenSaver.SetActive",
                    "false",
                ],
                timeout=1.5,
            )
        if wayland:
            self._run_quiet(["wlopm", "--on", "*"], timeout=1.5)

        if shutil.which("gdbus") and not self._is_gnome():
            # KDE and other ScreenSaver providers expose SimulateUserActivity.
            self._run_quiet(
                [
                    "gdbus",
                    "call",
                    "--session",
                    "--dest",
                    "org.freedesktop.ScreenSaver",
                    "--object-path",
                    "/org/freedesktop/ScreenSaver",
                    "--method",
                    "org.freedesktop.ScreenSaver.SimulateUserActivity",
                ],
                timeout=1.5,
            )

        if env.get("DISPLAY") and shutil.which("xset"):
            self._run_quiet(["xset", "dpms", "force", "on"], timeout=1.5)
            self._run_quiet(["xset", "s", "reset"], timeout=1.5)

    # ------------------------------------------------------------------ macOS

    def _acquire_macos(self) -> list[Callable[[], None]]:
        if not shutil.which("caffeinate"):
            return []
        try:
            process = subprocess.Popen(
                ["caffeinate", "-d", "-i", "-s"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            logger.debug("Failed to start caffeinate", exc_info=True)
            return []
        logger.debug("Acquired caffeinate display/idle assertion")
        return [lambda p=process: _terminate_process(p)]

    # ------------------------------------------------------------------ Windows

    def _acquire_windows(self) -> list[Callable[[], None]]:
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            # ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED
            if kernel32.SetThreadExecutionState(0x80000000 | 0x00000001 | 0x00000002) == 0:
                return []
        except Exception:
            logger.debug("SetThreadExecutionState failed", exc_info=True)
            return []
        logger.debug("Acquired Windows display/system execution state")

        def release() -> None:
            import ctypes

            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)

        return [release]

    def _wake_windows(self) -> None:
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            kernel32.SetThreadExecutionState(0x80000000 | 0x00000001 | 0x00000002)
            # A zero-delta relative mouse move counts as user input without moving the cursor.
            ctypes.windll.user32.mouse_event(0x0001, 0, 0, 0, 0)
        except Exception:
            logger.debug("Windows display wake failed", exc_info=True)

    # ------------------------------------------------------------------ helpers

    def _run_quiet(
        self,
        command: list[str],
        *,
        timeout: float | None,
        wait: bool = True,
    ) -> None:
        if not shutil.which(command[0]):
            return
        try:
            if wait:
                subprocess.run(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=timeout,
                    check=False,
                )
            else:
                subprocess.Popen(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
        except (OSError, subprocess.SubprocessError):
            logger.debug("Wake command failed: %s", command[0], exc_info=True)


def _hold_idle_inhibitor() -> int:
    """Hold ScreenSaver and GNOME SessionManager idle inhibitors until stdin closes.

    Runs as a helper process so the D-Bus connection (and therefore the
    inhibitor cookies) stays alive while the parent keeps stdin open.
    """
    import asyncio
    import contextlib
    import signal

    async def run() -> int:
        try:
            from dbus_next import BusType, Message, MessageType
            from dbus_next.aio import MessageBus
        except Exception:
            return 1

        try:
            bus = await MessageBus(bus_type=BusType.SESSION).connect()
        except Exception:
            return 1

        attempts = [
            (
                "org.freedesktop.ScreenSaver",
                "/org/freedesktop/ScreenSaver",
                "org.freedesktop.ScreenSaver",
                "UnInhibit",
                "ss",
                ["Sendspin Display", "Playing synchronized audio"],
            ),
            (
                "org.gnome.SessionManager",
                "/org/gnome/SessionManager",
                "org.gnome.SessionManager",
                "Uninhibit",
                "susu",
                ["sendspin-display", 0, "Playing synchronized audio", 8],
            ),
        ]
        cookies: list[tuple[str, str, str, str, int]] = []
        for destination, path, interface, uninhibit, signature, body in attempts:
            try:
                reply = await bus.call(
                    Message(
                        destination=destination,
                        path=path,
                        interface=interface,
                        member="Inhibit",
                        signature=signature,
                        body=body,
                    )
                )
            except Exception:
                continue
            if (
                reply.message_type == MessageType.METHOD_RETURN
                and reply.body
                and isinstance(reply.body[0], int)
            ):
                cookies.append(
                    (destination, path, interface, uninhibit, reply.body[0])
                )

        if not cookies:
            bus.disconnect()
            return 1

        sys.stdout.write("READY\n")
        sys.stdout.flush()

        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            with contextlib.suppress(NotImplementedError, RuntimeError):
                loop.add_signal_handler(sig, stop.set)
        with contextlib.suppress(Exception):
            loop.add_reader(sys.stdin.fileno(), stop.set)

        await stop.wait()

        for destination, path, interface, uninhibit, cookie in cookies:
            with contextlib.suppress(Exception):
                await bus.call(
                    Message(
                        destination=destination,
                        path=path,
                        interface=interface,
                        member=uninhibit,
                        signature="u",
                        body=[cookie],
                    )
                )
        with contextlib.suppress(Exception):
            bus.disconnect()
        return 0

    try:
        return asyncio.run(run())
    except Exception:
        return 1


if __name__ == "__main__" and "--hold-idle-inhibitor" in sys.argv[1:]:
    raise SystemExit(_hold_idle_inhibitor())
