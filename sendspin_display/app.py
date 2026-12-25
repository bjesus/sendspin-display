"""Application entry point: CLI parsing, Qt/QML bootstrap, backend lifecycle."""

from __future__ import annotations

import argparse
import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QFontDatabase, QGuiApplication
from PySide6.QtQml import QQmlApplicationEngine

from sendspin.cli import parse_args as parse_sendspin_args

from sendspin_display.backend import COVER_IMAGE_SCALE, DisplayBackend
from sendspin_display.bridge import Bridge, StateStore

logger = logging.getLogger(__name__)

HELP_TEXT = """\
sendspin-display - sleek fullscreen now-playing display for Sendspin

Extra options (all Sendspin player options are also accepted):
  --demo                 Show built-in demo tracks and artwork (no audio/network)
  --demo-track N         Start on demo track N (0-2)
  --windowed             Start in a window instead of fullscreen
  --fullscreen           Start fullscreen (default)
  --no-keep-awake        Do not wake the screen or inhibit idle while playing
  --screenshot PATH      Render one frame to PATH and exit (implies --windowed)
  --screenshot-size WxH  Window size used for --screenshot (default: 1600x1000)
  --screenshot-delay MS  Delay before taking the screenshot (default: 1500)

Examples:
  sendspin-display --demo
  sendspin-display --url ws://192.168.1.50:8927/sendspin --name "Living Room"
  sendspin-display --settings-dir ~/.config/sendspin-kitchen --name "Kitchen"

Sendspin options:
"""


def _build_ui_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(add_help=False, prog="sendspin-display")
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--demo-track", type=int, default=0)
    parser.add_argument("--windowed", dest="windowed", action="store_true")
    parser.add_argument("--fullscreen", dest="windowed", action="store_false")
    parser.add_argument("--no-keep-awake", dest="no_keep_awake", action="store_true")
    parser.add_argument("--screenshot", metavar="PATH", default=None)
    parser.add_argument("--screenshot-size", metavar="WxH", default="1600x1000")
    parser.add_argument("--screenshot-delay", type=int, default=1500)
    parser.set_defaults(windowed=False)
    return parser


def _parse_size(value: str) -> tuple[int, int]:
    parts = value.lower().split("x")
    if len(parts) != 2:
        raise ValueError(f"Expected WxH, got {value!r}")
    width, height = int(parts[0]), int(parts[1])
    if width <= 0 or height <= 0:
        raise ValueError(f"Size must be positive, got {value!r}")
    return width, height


def _setup_logging(level_name: str | None) -> None:
    level = getattr(logging, str(level_name or "INFO").upper(), logging.INFO)
    state_home = Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local" / "state"))
    log_dir = state_home / "sendspin-display"
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        handler: logging.Handler = logging.FileHandler(log_dir / "sendspin-display.log")
    except OSError:
        handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.basicConfig(level=level, handlers=[handler], force=True)


def _pick_font(candidates: list[str], fallback: str) -> str:
    try:
        available = set(QFontDatabase.families())
    except Exception:
        return fallback
    for candidate in candidates:
        if candidate in available:
            return candidate
    return fallback


def _register_fallback_fonts() -> None:
    """Register script fallback fonts so Qt can render Unicode titles and emoji.

    On Linux, fonts visible only through fontconfig are not always picked up by
    Qt's text fallback (especially CJK and colour emoji). Loading the matching
    font files into Qt's font database fixes fallback for any font.family.
    """
    paths: list[str] = []
    if sys.platform.startswith("linux"):
        paths.extend(
            [
                "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
                "/usr/share/fonts/droid/DroidSansFallbackFull.ttf",
                "/usr/share/fonts/truetype/droid/DroidSansJapanese.ttf",
                "/usr/share/fonts/droid/DroidSansJapanese.ttf",
                "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
                "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
                "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
                "/usr/share/fonts/google-noto-cjk/NotoSansCJK-Regular.ttc",
                "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
                "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
                "/usr/share/fonts/noto/NotoColorEmoji.ttf",
                "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf",
                "/usr/share/fonts/google-noto-emoji/NotoColorEmoji.ttf",
            ]
        )
        if shutil.which("fc-match"):
            queries = [
                ":charset=591c",  # CJK
                ":charset=ac00",  # Hangul
                ":charset=0627",  # Arabic
                ":charset=05d0",  # Hebrew
                ":charset=0905",  # Devanagari
                ":charset=0e01",  # Thai
            ]
            for query in queries:
                try:
                    result = subprocess.run(
                        ["fc-match", "-f", "%{file}", query],
                        capture_output=True,
                        text=True,
                        timeout=2,
                        check=False,
                    )
                except (OSError, subprocess.SubprocessError):
                    continue
                candidate = result.stdout.strip()
                if candidate:
                    paths.append(candidate)

    seen: set[str] = set()
    for path in paths:
        if path in seen or not os.path.isfile(path):
            continue
        seen.add(path)
        font_id = QFontDatabase.addApplicationFont(path)
        if font_id >= 0:
            logger.info("Registered fallback font: %s", path)


def _grab_window(app: QGuiApplication, window: Any) -> Any:
    """Capture the QML window contents as a QImage."""
    try:
        import shiboken6
        from PySide6.QtQuick import QQuickWindow

        quick_window = shiboken6.wrapInstance(
            shiboken6.getCppPointer(window)[0], QQuickWindow
        )
        image = quick_window.grabWindow()
        width, height = quick_window.width(), quick_window.height()
        if not image.isNull() and (image.width() != width or image.height() != height):
            image = image.copy(0, 0, width, height)
        if not image.isNull():
            return image
    except Exception:
        pass
    screen = app.primaryScreen()
    pixmap = screen.grabWindow(window.winId()) if screen is not None else None
    if pixmap is not None and not pixmap.isNull():
        return pixmap.toImage()
    return None


def main(argv: list[str] | None = None) -> int:
    """Run sendspin-display."""
    raw_args = list(sys.argv[1:] if argv is None else argv)
    ui_parser = _build_ui_parser()
    ui_args, remaining = ui_parser.parse_known_args(raw_args)

    if "-h" in remaining or "--help" in remaining:
        sys.stdout.write(HELP_TEXT)
        sys.stdout.flush()
        # Let Sendspin print its full option reference (and exit).
        parse_sendspin_args(remaining)

    try:
        args = parse_sendspin_args(remaining)
    except SystemExit as exc:
        return int(exc.code or 0)

    if getattr(args, "command", "player") != "player":
        sys.stderr.write(
            "sendspin-display only supports player mode; run 'sendspin "
            f"{args.command}' for the other modes.\n"
        )
        return 2

    if ui_args.screenshot:
        ui_args.windowed = True
        try:
            initial_width, initial_height = _parse_size(ui_args.screenshot_size)
        except ValueError as exc:
            sys.stderr.write(f"Error: {exc}\n")
            return 2
    else:
        initial_width, initial_height = 1280, 800

    _setup_logging(getattr(args, "log_level", None))

    app = QGuiApplication(sys.argv[:1])
    app.setApplicationName("sendspin-display")
    app.setApplicationDisplayName("Sendspin Display")
    app.setOrganizationName("Sendspin")
    app.setDesktopFileName("sendspin-display")

    _register_fallback_fonts()

    ui_font = _pick_font(
        ["Inter", "SF Pro Display", "Segoe UI", "Noto Sans", "Cantarell", "DejaVu Sans"],
        "sans-serif",
    )
    mono_font = _pick_font(
        ["JetBrains Mono", "Cascadia Code", "SF Mono", "Noto Sans Mono", "DejaVu Sans Mono"],
        "monospace",
    )
    app_font = app.font()
    app_font.setFamily(ui_font)
    app.setFont(app_font)

    store = StateStore()
    bridge = Bridge(store)
    keep_awake = (
        not ui_args.no_keep_awake and not ui_args.demo and not ui_args.screenshot
    )
    backend = DisplayBackend(
        args,
        store,
        demo=ui_args.demo,
        demo_track=ui_args.demo_track,
        keep_awake=keep_awake,
    )
    bridge.set_actions(
        {
            "seek_to": backend.seek_to,
            "seek_relative": backend.seek_relative,
            "toggle_play_pause": backend.toggle_play_pause,
            "next_track": backend.next_track,
            "previous_track": backend.previous_track,
            "change_volume": backend.change_volume,
            "toggle_mute": backend.toggle_mute,
            "quit": app.quit,
        }
    )

    engine = QQmlApplicationEngine()
    engine.warnings.connect(
        lambda warnings: [logger.warning("QML: %s", warning.toString()) for warning in warnings]
    )
    context = engine.rootContext()
    context.setContextProperty("bridge", bridge)
    context.setContextProperty("uiFontFamily", ui_font)
    context.setContextProperty("monoFontFamily", mono_font)
    context.setContextProperty("coverScale", COVER_IMAGE_SCALE)
    context.setContextProperty("startWindowed", bool(ui_args.windowed))
    context.setContextProperty("initialWidth", initial_width)
    context.setContextProperty("initialHeight", initial_height)

    qml_path = Path(__file__).resolve().parent / "qml" / "Main.qml"
    engine.load(QUrl.fromLocalFile(str(qml_path)))
    if not engine.rootObjects():
        sys.stderr.write("Error: failed to load the QML interface.\n")
        backend.stop()
        return 1

    window = engine.rootObjects()[0]
    app.aboutToQuit.connect(backend.stop)
    backend.start()

    if ui_args.screenshot:
        target = Path(ui_args.screenshot).expanduser().resolve()
        target.parent.mkdir(parents=True, exist_ok=True)

        def capture() -> None:
            image = _grab_window(app, window)
            if image is None or image.isNull():
                sys.stderr.write("Error: screenshot captured a null image.\n")
                app.exit(1)
                return
            if image.save(str(target)):
                logger.info("Saved screenshot to %s", target)
            else:
                sys.stderr.write(f"Error: failed to save screenshot to {target}\n")
                app.exit(1)
                return
            app.quit()

        QTimer.singleShot(max(100, int(ui_args.screenshot_delay)), capture)

    return app.exec()
