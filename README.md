# sendspin-display

A sleek, lightweight, fullscreen graphical display for [Sendspin](https://github.com/Sendspin/sendspin-python-cli) players, built with Qt Quick / QML.

It wraps the Sendspin client so it still plays synchronized audio like the terminal client, but presents what is playing on a big screen: album artwork, title, artist, album, a smooth progress bar, connection status, and pairing codes.

![sendspin-display playing Hoppípolla by Sigur Rós from Music Assistant](docs/preview.jpg)

Interacting with the display reveals the server and volume pills and the shortcut hints; they fade away again after a few seconds:

![sendspin-display with server and volume pills visible](docs/preview-pills.jpg)

Another real example with a different server-provided palette:

![sendspin-display playing One More Time by Daft Punk](docs/preview-daftpunk.jpg)

Portrait displays get a stacked layout automatically (shown with demo artwork):

<img src="docs/preview-portrait.jpg" alt="Portrait layout preview" width="320" />

## Features

- **Fullscreen QML interface** — starts fullscreen, hides the cursor, keyboard hints, and the top server/volume pills after a few seconds of inactivity; `F11` or double-click toggles windowed mode. The top pills reappear on interaction (mouse/touch/keyboard) and stay visible whenever the connection is starting, connecting, reconnecting, or has an error.
- **Album artwork** — fetched via the Sendspin `artwork@v1` role, rendered with rounded corners and a soft shadow. A small pre-blurred copy is used as an ambient fullscreen backdrop.
- **Adaptive colour palette** — uses the server's `color@v1` palette when available, otherwise derives primary/accent/background colours from the artwork.
- **Song details** — title, artist and album with responsive sizing and wrapping for long titles. Live streams without a duration show a `LIVE` indicator instead of a progress bar.
- **Smooth progress bar** — interpolated locally from the server's clock-synchronized track position; click or drag to seek when the server supports `seek`.
- **Unicode ready** — UTF-8 titles in any script (Latin, CJK, Arabic, Hebrew, Indic, Thai, emoji) render through Qt font fallback. On Linux the app registers system fallback fonts (CJK, emoji, etc.) so fallback works even with an explicit display font.
- **Pairing overlay** — when a server requests pairing, the grouped pairing code is shown large and clear until approved.
- **Screen wake / keep-awake** — when playback starts (or resumes) the display is woken and idle/screen-off/suspend inhibition is held while music is actively playing. Pausing, stopping, or disconnecting releases the inhibitor so the screen can turn off normally; resuming wakes it again.
- **Full Sendspin player** — same audio playback, clock sync, mDNS discovery, volume control, hooks and MPRIS support as `sendspin`. It shares the terminal player's settings, identity and pairing records, so existing pairings keep working.
- **Demo mode** — `--demo` shows three built-in tracks with procedurally generated album art, no audio device or network required. Great for testing a display or taking screenshots.

## Installation

Requires Python 3.12+ and Qt 6 (installed automatically through `PySide6-Essentials`).

```bash
git clone https://github.com/bjesus/sendspin-display.git
cd sendspin-display
uv tool install .
```

Then run:

```bash
sendspin-display
```

Or run without installing:

```bash
uvx --from . sendspin-display
```

The package depends on `sendspin` from the [sendspin-python-cli](https://github.com/Sendspin/sendspin-python-cli) repository (`main` branch) and `PySide6-Essentials`.

## Usage

All Sendspin player options are accepted; run `sendspin-display --help` for the full list.

When a server URL is configured via `--url` or saved as `last_server_url` in the settings file, the display always retries that URL directly with exponential backoff (1–30 seconds) after a disconnect or connection error, rather than falling back to mDNS. This lets it recover automatically after WiFi drops, DHCP changes, or server restarts even on networks where multicast/mDNS is blocked. mDNS discovery is used when no URL is configured.

```bash
# Discover a Sendspin server on the LAN via mDNS and start playing/displaying
sendspin-display

# Connect directly to a server
sendspin-display --url ws://192.168.1.50:8927/sendspin

# Give this display a friendly name and pick an audio output device
sendspin-display --name "Living Room" --audio-device 2

# Run a second, independent display on the same computer
sendspin-display --settings-dir ~/.config/sendspin-kitchen --name "Kitchen"

# Preview the UI without a server or audio device
sendspin-display --demo
sendspin-display --demo --demo-track 1 --windowed
```

Display-specific options:

| Option | Description |
| --- | --- |
| `--demo` | Show built-in demo tracks and artwork (no audio or network). |
| `--demo-track N` | Start on demo track `0`–`2`. |
| `--windowed` | Start in a window instead of fullscreen. |
| `--fullscreen` | Start fullscreen (default). |
| `--no-keep-awake` | Do not wake the screen or inhibit idle while playing. |
| `--screenshot PATH` | Render one frame to `PATH` and exit (implies `--windowed`). |
| `--screenshot-size WxH` | Window size for `--screenshot` (default `1600x1000`). |
| `--screenshot-delay MS` | Delay before taking the screenshot (default `1500`). |

Examples:

```bash
sendspin-display --demo --screenshot preview.png --screenshot-size 1600x1000
sendspin-display --demo --demo-track 1 --screenshot portrait.png --screenshot-size 900x1400
```

### Keyboard and mouse controls

| Input | Action |
| --- | --- |
| `F11` / double-click background | Toggle fullscreen |
| `Esc`, `Q`, `Ctrl+Q` | Quit |
| `Space` | Play / pause the Sendspin group |
| `←` / `→` | Seek back / forward 10 seconds (when supported) |
| `↑` / `↓` | Adjust this player's volume by 5% |
| `M` | Mute / unmute this player |
| Click or drag the progress bar | Seek to that position (when the server supports `seek`) |
| Mouse movement | Reveal cursor and shortcut hints again |

### Settings, identity and pairing

`sendspin-display` uses the same `tui` mode settings files as the terminal player in `~/.config/sendspin/`:

- `settings-tui.json` — volume, audio device, server URL, hooks, MPRIS, etc.
- `identity-tui.json` — this device's persistent encrypted identity.
- `pairing-store-tui.json` — pairing records and approvals.

This means a display and the terminal player represent the same Sendspin client. To run multiple displays (or a display alongside the terminal client) on one machine, give each instance its own `--settings-dir`.

If the server requires pairing, a fullscreen card shows the pairing code to enter on the server (for example Music Assistant). Pairing errors are shown briefly as a toast.

Runtime logs are written to `~/.local/state/sendspin-display/sendspin-display.log` (respecting `XDG_STATE_HOME`). Use `--log-level DEBUG` for verbose logging.

### Screen wake and keep-awake

While audio is actively playing (group state `playing` and, when progress metadata is present, a non-zero playback speed), the app:

1. acquires idle inhibitors so the screen does not blank and the system does not suspend, and
2. wakes the display when playback starts or resumes after a pause.

When playback pauses, stops, disconnects, or the app exits, all inhibitors are released and the system's normal screen-off policy takes over. Resuming playback wakes the display again. This is automatic for real playback; it is disabled in `--demo` and `--screenshot` modes, and can be turned off with `--no-keep-awake`.

Platform support is best-effort and uses tools already on the system:

- **Linux**: `systemd-inhibit --what=idle:sleep` (logind) plus `org.freedesktop.ScreenSaver` D-Bus inhibitors (KDE, Xfce, Cinnamon, MATE, Noctalia, …) and `org.gnome.SessionManager` on GNOME-like sessions including **Phosh** (Phosh runs on gnome-session). Waking tries the session's native mechanism: `swaymsg "output * dpms on"` (Sway), `hyprctl dispatch dpms on` (Hyprland), `kscreen-doctor --dpms on` (KDE), `org.gnome.ScreenSaver.SetActive false` (GNOME and Phosh), `wlopm --on '*'` (wlroots), `org.freedesktop.ScreenSaver.SimulateUserActivity`, and `xset dpms force on` on X11. Missing commands are skipped silently.
- **macOS**: `caffeinate -d -i -s` while playing and `caffeinate -u -t 2` to wake the display.
- **Windows**: `SetThreadExecutionState` with display/system required, plus a zero-delta mouse event to wake the display.

If a desktop locks the screen with a password, waking the display may still land on the lock screen — that is controlled by the desktop's lock policy.

On touch-first shells such as **Phosh**, the display runs as a normal Wayland/Qt Quick app and the progress bar can be dragged by touch. Keyboard shortcuts need a keyboard, and there are no on-screen transport buttons yet; close the app from the Phosh overview to quit.

### Audio and MPRIS

Audio playback is handled by the same `sendspin` audio pipeline (PortAudio, FLAC/PCM decoding, hardware or software volume, hooks). MPRIS is enabled by default when available; pass `--disable-mpris` to turn it off. All standard Sendspin flags such as `--audio-device`, `--audio-format`, `--output-delay-ms`, `--hardware-volume`, `--hook-start`, `--hook-stop`, `--unpaired-access` and `--interface` work as usual.

## Unicode and fonts

Text is rendered by Qt Quick with UTF-8 metadata from the server and automatic fallback for scripts missing from the main font. On Linux, Qt does not always pick up fontconfig fallback fonts (notably CJK and colour emoji), so at startup the app registers available system fallback fonts found via `fc-match` and common font locations (`DroidSansFallbackFull`, Noto CJK, Noto Color Emoji, etc.). If a script still shows missing-glyph boxes, install a font for it, for example:

```bash
sudo apt install fonts-noto-cjk fonts-noto-color-emoji
```

The display font is picked from installed families in this order: Inter, SF Pro Display, Segoe UI, Noto Sans, Cantarell, DejaVu Sans. Times use JetBrains Mono, Cascadia Code, SF Mono, Noto Sans Mono, or DejaVu Sans Mono.

## How it works

- **`sendspin_display/backend.py`** — runs the Sendspin client (`aiosendspin`) in a background asyncio thread. It handles mDNS discovery and reconnects, audio playback, metadata/group/controller/colour listeners, artwork decoding and palette extraction, pairing, volume, hooks and MPRIS. Artwork is pre-rendered with Pillow into a rounded/shadowed PNG cover and a tiny blurred backdrop JPEG, so the UI stays light and does not depend on GPU blur shaders.
- **`sendspin_display/power.py`** — `ScreenWakeManager` runs a small worker thread that acquires/releases platform idle inhibitors and wakes the display on playback transitions, without blocking the audio or Qt event loops.
- **`sendspin_display/bridge.py`** — thread-safe `StateStore` snapshot plus a small Qt `Bridge` object exposing `state` as a camelCase `QVariantMap` and player actions as slots.
- **`sendspin_display/qml/Main.qml`, `SeekBar.qml`** — the fullscreen UI: layered palette glows, blurred backdrop, artwork card, typography, seekable progress bar, idle screen with spinning vinyl, pairing overlay and toasts.
- **`sendspin_display/app.py`** — CLI parsing (delegating player options to `sendspin.cli.parse_args`), Qt application setup, fallback-font registration, QML loading and screenshot capture.

## Development

```bash
# Use a venv with access to system PySide6 if it is already installed
uv venv --python /usr/bin/python3 --system-site-packages .venv
uv pip install --python .venv/bin/python -e /path/to/sendspin-python-cli
uv pip install --python .venv/bin/python --no-deps -e .

# Preview / screenshot without a display (Qt offscreen platform)
QT_QPA_PLATFORM=offscreen .venv/bin/sendspin-display --demo --screenshot out.png
```

Without system PySide6, omit `--system-site-packages` and install dependencies normally with `uv pip install --python .venv/bin/python -e .`.

## License

Apache-2.0
