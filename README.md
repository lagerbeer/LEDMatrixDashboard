# LED Matrix Dashboard

A scrolling news/calendar sign for a physical RGB LED matrix panel (driven by
[rpi-rgb-led-matrix](https://github.com/hzeller/rpi-rgb-led-matrix)), plus a
web dashboard to control it from anywhere on the network.

![LED Matrix Control web dashboard: live display preview, brightness and scroll speed, temporary message and calendar refresh](docs/dashboard.png)

## How it works

Two long-running processes:

- **`matrix_display.py`** (runs as root - required for GPIO access) - fetches
  today's Google Calendar events and headlines from configured RSS feeds on a
  timer, then continuously scrolls them across the panel using the matrix
  library's Python bindings.
- **`app.py`** (Flask dashboard, runs as an unprivileged user) - lets you
  adjust brightness/scroll speed, send a temporary override message, manage
  RSS feeds, tweak colors, and restart/shut down the Pi.

The two talk to each other entirely through small JSON files under
`updates/` and a shared `matrix_config.json` - the dashboard writes, the
display process polls and picks up changes within about a second (or
immediately for things like the temporary-message override and forced
calendar/news refresh, which use a live IPC-style trigger file rather than
waiting for the next poll).

## Features

- **Live preview** - the dashboard's "Live Display" panel mirrors what's
  actually scrolling on the panel right now (date/calendar/news/sports),
  not a static placeholder - a snapshot file bridges the two processes.
- **Per-feed health** - every real fetch the display makes is recorded, so
  the dashboard shows a green/red dot per feed (hover for response time or
  error) instead of only an on-demand "Test Connections" check. A
  configurable per-feed timeout keeps one dead feed from stalling the whole
  refresh cycle.
- **Headlines in feed order** - each feed's headlines appear in the order
  the feed lists them; feeds are processed in the order they're configured.
- **Live color/brightness/speed updates** - changes from the dashboard
  apply within about a second, no restart needed.
- **Temporary override message** - push an arbitrary message to the display
  for N seconds (e.g. for an announcement), with a library of saved messages
  to reuse.
- **Login-gated** - the whole dashboard sits behind a single username/
  password (see Configuration below) - it has a Shutdown Pi button, so this
  matters.

## Directory layout

```
app.py                     Flask dashboard - routes/API, auth
display_controller.py       Reads/writes matrix_config.json and the updates/ files
matrix_display.py            The actual LED matrix renderer (run as root)
templates/
  index.html                 Dashboard UI
  login.html                  Login page
static/
  css/style.css
  js/dashboard.js
deploy/
  matrix-dashboard.service     systemd unit for the dashboard (reference)
  matrix-display.service        systemd unit for the display (reference)
  matrix-dashboard.env.example   Template for the auth credentials env file
requirements.txt
```

Not included (device-specific, created/provided separately): Google
Calendar OAuth credentials (`client_secret.json`, `token.json`),
`matrix_config.json` (see below), fonts, logs, and the `rgbmatrix` Python
bindings (built from source).

## Setup

Built and tested on Raspberry Pi OS. System dependencies:

1. Build [rpi-rgb-led-matrix](https://github.com/hzeller/rpi-rgb-led-matrix)
   from source and install its Python bindings (`rgbmatrix`) - this isn't on
   PyPI.
2. `pip install -r requirements.txt` (see the file for an important note on
   Flask/Werkzeug version compatibility with password hashing).
3. Set up Google Calendar API credentials: create an OAuth client in Google
   Cloud Console, download it as `client_secret.json`, and run the one-time
   interactive auth flow to produce `token.json` on a machine with a
   browser - `matrix_display.py` runs headless and deliberately does **not**
   attempt an interactive OAuth flow itself (it used to, and would hang
   forever if the token ever expired without a refresh token).
4. Create `matrix_config.json` (see `display_controller.py`'s
   `DisplayController.__init__` / `matrix_display.py`'s default config
   dict for the full schema) with your matrix dimensions, RSS feed URLs,
   font paths, and calendar settings.

### Panel layout

The defaults target **four 64x64 P2.5 panels in a single daisy chain**
(256x64 total). Set the `matrix` section of `matrix_config.json` to match:

```json
"matrix": {
  "rows": 64,
  "cols": 64,
  "chain_length": 4,
  "parallel": 1,
  "hardware_mapping": "regular",
  "gpio_slowdown": 4,
  "brightness": 80
}
```

64x64 panels are 1:32 scan and need the **E address line**. On an
Adafruit HAT/Bonnet (`adafruit-hat` / `adafruit-hat-pwm` mapping) you must
solder the E jumper's center pad to pad 8 or 16, whichever HUB75 pin your
panel labels E; with direct/`regular` wiring, connect E to GPIO 24. If the display shows
doubled/garbled halves, the E line isn't connected. If it stays dark or
flickers, try `"panel_type": "FM6126A"` or remove it, depending on the
panel's driver chip. A Pi 4 typically needs `gpio_slowdown` 4 or higher.

### Configuration

The dashboard login is read from environment variables, not hardcoded:

```
MATRIX_AUTH_USERNAME=<username>
MATRIX_AUTH_PASSWORD_HASH=<werkzeug password hash>
```

Generate the hash with the **same Flask/Werkzeug version you're deploying**
(see `deploy/matrix-dashboard.env.example` for why - older Werkzeug can't
verify a hash generated by a newer one). Copy the example env file to
`/etc/matrix-dashboard.env`, fill in both values, and `chmod 600` it - the
shipped systemd unit loads it via `EnvironmentFile=`.

### Running

Install the two units from `deploy/` (adjust `User=`/paths for your
install location), then:

```
sudo systemctl daemon-reload
sudo systemctl enable --now matrix-display.service matrix-dashboard.service
```

The dashboard listens on port 5000.

## Security notes

- This was built for a trusted LAN. It's served over plain HTTP - the
  login password crosses the network unencrypted. Don't expose it directly
  to the internet without TLS in front of it.
- `matrix_display.py` runs as root (required by the LED matrix library for
  GPIO timing). Keep that in mind if you extend it.
- Never commit `client_secret.json` or `token.json` - `.gitignore` already
  excludes them, but double-check before pushing if you add new files.

## License

[MIT](LICENSE) © 2026 lagerbeer
