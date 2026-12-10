#!/usr/bin/env python3
import sys
from functools import wraps
from flask import Flask, render_template, request, jsonify, session, redirect, url_for
from werkzeug.security import check_password_hash
import json
import os
import glob
import logging
from display_controller import DisplayController
from datetime import datetime, timedelta
import subprocess
import copy
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

app = Flask(__name__)
# Old Flask defaults to caching static files (JS/CSS) for 12 hours, which
# previously caused a stale dashboard.js to run against a freshly-deployed
# index.html - looking up element IDs that no longer existed and silently
# doing nothing. Static files are also served with a ?v= query string
# (bump it on future deploys) as a second layer of cache-busting.
app.config['SEND_FILE_MAX_AGE_DEFAULT'] = 0
controller = DisplayController()

# Setup logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# File paths for persistent storage
MESSAGES_FILE = '/home/pi/led_matrix_dashboard/saved_messages.json'
SCHEDULE_FILE = '/home/pi/led_matrix_dashboard/schedule.json'
REFRESH_TRIGGER_FILE = '/home/pi/led_matrix_dashboard/updates/refresh_now.txt'
SECRET_KEY_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.flask_secret')

# --------------------------------------------------------------------------- auth

# Configured via environment variables (see the systemd unit) rather than
# hardcoded, since this dashboard has a Shutdown Pi button.
AUTH_USERNAME = os.environ.get('MATRIX_AUTH_USERNAME')
AUTH_PASSWORD_HASH = os.environ.get('MATRIX_AUTH_PASSWORD_HASH')
if not AUTH_USERNAME or not AUTH_PASSWORD_HASH:
    print(
        'WARNING: MATRIX_AUTH_USERNAME / MATRIX_AUTH_PASSWORD_HASH are not set - '
        'dashboard login will reject every attempt until both are configured.',
        file=sys.stderr
    )


def _load_or_create_secret_key():
    try:
        with open(SECRET_KEY_FILE, 'r') as f:
            key = f.read().strip()
            if key:
                return key
    except OSError:
        pass
    key = os.urandom(32).hex()
    try:
        fd = os.open(SECRET_KEY_FILE, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as f:
            f.write(key)
    except OSError:
        pass
    return key


app.config['SECRET_KEY'] = _load_or_create_secret_key()
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.permanent_session_lifetime = timedelta(days=30)


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get('authed'):
            if request.path.startswith('/api/'):
                return jsonify({'success': False, 'error': 'Not authenticated'}), 401
            return redirect(url_for('login', next=request.path))
        return view(*args, **kwargs)
    return wrapped


@app.route('/login', methods=['GET', 'POST'])
def login():
    error = None
    if request.method == 'POST':
        username = request.form.get('username', '')
        password = request.form.get('password', '')
        if AUTH_USERNAME and AUTH_PASSWORD_HASH and username == AUTH_USERNAME \
                and check_password_hash(AUTH_PASSWORD_HASH, password):
            session.clear()
            session['authed'] = True
            session.permanent = True
            dest = request.args.get('next') or url_for('index')
            if not dest.startswith('/'):
                dest = url_for('index')
            return redirect(dest)
        error = 'Incorrect username or password.'
    return render_template('login.html', error=error)


@app.route('/logout', methods=['POST'])
def logout():
    session.clear()
    return redirect(url_for('login'))


# ----------------------------------------------------------------------- system

def get_uptime():
    try:
        with open('/proc/uptime') as f:
            return str(timedelta(seconds=float(f.readline().split()[0])))
    except OSError:
        return 'N/A'


def get_cpu_temp():
    for zone in sorted(glob.glob('/sys/class/thermal/thermal_zone*')):
        try:
            with open(os.path.join(zone, 'temp')) as f:
                milli = int(f.read().strip())
            if 0 < milli < 150000:
                return round(milli / 1000, 1)
        except (OSError, ValueError):
            continue
    return None


@app.route('/api/system-stats')
@login_required
def get_system_stats():
    """Real uptime/CPU temp - the dashboard previously had fields for these
    that nothing ever populated."""
    return jsonify({'uptime': get_uptime(), 'cpu_temp': get_cpu_temp()})


# ------------------------------------------------------------------------ pages

@app.route('/')
@login_required
def index():
    """Main dashboard page"""
    return render_template('index.html')


@app.route('/api/status')
@login_required
def get_status():
    """Get current display status"""
    return jsonify(controller.get_display_status())


@app.route('/api/ticker')
@login_required
def get_ticker():
    """What's actually on the display right now (or most recently fetched) -
    powers the Live Display preview panel."""
    return jsonify(controller.get_ticker_snapshot())


@app.route('/api/config', methods=['GET'])
@login_required
def get_config():
    """Get full configuration"""
    return jsonify(controller.config)


@app.route('/api/config', methods=['POST'])
@login_required
def update_config():
    """Update configuration"""
    data = request.json
    success = controller.update_config(data)
    return jsonify({'success': success})


# --------------------------------------------------------------------- settings

# Every matrix_config.json value the Settings tab can edit. "restart" marks
# values matrix_display.py only reads at startup - saving those takes effect
# after the display service restarts. Everything else is picked up live
# (the display re-reads the config file whenever its mtime changes).
# RSS feed URLs and colors are deliberately left to their own tabs.
HARDWARE_MAPPINGS = ['regular', 'adafruit-hat', 'adafruit-hat-pwm', 'regular-pi1',
                     'classic', 'classic-pi1', 'compute-module']

SETTINGS_SCHEMA = [
    {'id': 'matrix', 'title': 'Panels', 'icon': 'bi-grid-3x3', 'fields': [
        {'key': 'matrix.rows', 'label': 'Panel rows (height)', 'type': 'select',
         'options': [16, 32, 64], 'default': 64, 'restart': True},
        {'key': 'matrix.cols', 'label': 'Panel columns (width)', 'type': 'select',
         'options': [32, 64, 128], 'default': 64, 'restart': True},
        {'key': 'matrix.chain_length', 'label': 'Panels per chain', 'type': 'int',
         'min': 1, 'max': 8, 'default': 4, 'restart': True,
         'help': 'Panels daisy-chained off one output.'},
        {'key': 'matrix.parallel', 'label': 'Parallel chains', 'type': 'int',
         'min': 1, 'max': 3, 'default': 1, 'restart': True,
         'help': 'Separate outputs used on the HAT.'},
        {'key': 'matrix.hardware_mapping', 'label': 'Hardware mapping', 'type': 'select',
         'options': HARDWARE_MAPPINGS, 'default': 'regular', 'restart': True},
        {'key': 'matrix.panel_type', 'label': 'Panel driver init', 'type': 'select',
         'options': ['', 'FM6126A', 'FM6127'], 'default': '', 'restart': True,
         'help': 'Blank = none. Only needed for panels that stay dark without it.'},
        {'key': 'matrix.gpio_slowdown', 'label': 'GPIO slowdown', 'type': 'int',
         'min': 0, 'max': 5, 'default': 4, 'restart': True,
         'help': 'Raise if the image flickers or shows noise.'},
        {'key': 'matrix.pwm_bits', 'label': 'PWM bits', 'type': 'int',
         'min': 1, 'max': 11, 'default': 11, 'restart': True,
         'help': 'Lower = higher refresh rate, fewer colors.'},
        {'key': 'matrix.pwm_lsb_nanoseconds', 'label': 'PWM LSB (ns)', 'type': 'int',
         'min': 50, 'max': 3000, 'default': 130, 'restart': True},
        {'key': 'matrix.limit_refresh_rate_hz', 'label': 'Refresh rate limit (Hz)', 'type': 'int',
         'min': 0, 'max': 1000, 'default': 150, 'restart': True, 'help': '0 = unlimited.'},
        {'key': 'matrix.brightness', 'label': 'Brightness (%)', 'type': 'int',
         'min': 0, 'max': 100, 'default': 80},
    ]},
    {'id': 'scrolling', 'title': 'Scrolling & Refresh', 'icon': 'bi-arrow-left-right', 'fields': [
        {'key': 'scrolling.speed', 'label': 'Seconds per scroll step', 'type': 'float',
         'min': 0.005, 'max': 0.1, 'step': 0.001, 'default': 0.025,
         'help': 'Lower = faster scrolling.'},
        {'key': 'scrolling.data_update_interval', 'label': 'Data refresh interval (s)', 'type': 'int',
         'min': 30, 'max': 3600, 'default': 300,
         'help': 'How often calendar and news are re-fetched. Takes effect after the current wait.'},
    ]},
    {'id': 'positions', 'title': 'Text Positions', 'icon': 'bi-text-paragraph', 'fields': [
        {'key': 'positions.date_y', 'label': 'Date line Y', 'type': 'int', 'min': 0, 'max': 256, 'default': 8,
         'help': 'Pixel row of the text baseline, from the top.'},
        {'key': 'positions.calendar_y', 'label': 'Calendar line Y', 'type': 'int', 'min': 0, 'max': 256, 'default': 24},
        {'key': 'positions.news_y', 'label': 'News line Y', 'type': 'int', 'min': 0, 'max': 256, 'default': 38},
        {'key': 'positions.sports_y', 'label': 'Sports line Y', 'type': 'int', 'min': 0, 'max': 256, 'default': 52},
    ]},
    {'id': 'calendar', 'title': 'Calendar', 'icon': 'bi-calendar-event', 'fields': [
        {'key': 'calendar.timezone', 'label': 'Timezone', 'type': 'timezone',
         'default': 'America/New_York', 'restart': True, 'help': 'e.g. America/Los_Angeles'},
        {'key': 'calendar.max_events', 'label': 'Max events shown', 'type': 'int',
         'min': 1, 'max': 20, 'default': 3},
        {'key': 'calendar.credentials_file', 'label': 'OAuth client file', 'type': 'path',
         'default': '/home/pi/client_secret.json'},
        {'key': 'calendar.token_file', 'label': 'OAuth token file', 'type': 'path',
         'default': '/home/pi/token.json'},
    ]},
    {'id': 'network', 'title': 'Network', 'icon': 'bi-wifi', 'fields': [
        {'key': 'network.timeout', 'label': 'Socket timeout (s)', 'type': 'int',
         'min': 1, 'max': 60, 'default': 10, 'restart': True},
        {'key': 'network.feed_timeout', 'label': 'Per-feed timeout (s)', 'type': 'int',
         'min': 2, 'max': 20, 'default': 5},
        {'key': 'network.retry_attempts', 'label': 'Calendar retry attempts', 'type': 'int',
         'min': 1, 'max': 10, 'default': 3},
        {'key': 'network.retry_backoff', 'label': 'Retry backoff (s)', 'type': 'float',
         'min': 0, 'max': 30, 'step': 0.5, 'default': 1},
    ]},
    {'id': 'font', 'title': 'Font', 'icon': 'bi-fonts', 'fields': [
        {'key': 'font.primary', 'label': 'Primary BDF font', 'type': 'path',
         'default': '/home/pi/fonts/clR6x12.bdf', 'restart': True},
        {'key': 'font.fallback', 'label': 'Fallback BDF font', 'type': 'path',
         'default': '/home/pi/fonts/4x6.bdf', 'restart': True},
    ]},
    {'id': 'keywords', 'title': 'Sports Filter', 'icon': 'bi-funnel', 'fields': [
        {'key': 'rss_feeds.sf_keywords', 'label': 'Sports keywords', 'type': 'list',
         'default': [], 'help': 'Comma-separated. Only sports headlines containing one of these are shown.'},
    ]},
]

SETTINGS_FIELDS = {f['key']: f for g in SETTINGS_SCHEMA for f in g['fields']}


def _get_path(cfg, key, default=None):
    node = cfg
    for part in key.split('.'):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node


def _set_path(cfg, key, value):
    parts = key.split('.')
    node = cfg
    for part in parts[:-1]:
        if not isinstance(node.get(part), dict):
            node[part] = {}
        node = node[part]
    if value is None:
        node.pop(parts[-1], None)
    else:
        node[parts[-1]] = value


def _validate_setting(field, raw):
    """Returns (value, error). A value of None means 'remove this key'."""
    t = field['type']
    try:
        if t in ('int', 'float'):
            if isinstance(raw, bool):
                raise ValueError
            value = int(raw) if t == 'int' else float(raw)
            if t == 'int' and float(raw) != value:
                return None, 'must be a whole number'
            if value < field['min'] or value > field['max']:
                return None, f"must be between {field['min']} and {field['max']}"
            return value, None
        if t == 'select':
            for opt in field['options']:
                if str(opt) == str(raw):
                    return (None if opt == '' else opt), None
            return None, 'not an allowed option'
        if t == 'timezone':
            value = str(raw).strip()
            try:
                ZoneInfo(value)
            except (ZoneInfoNotFoundError, ValueError):
                return None, 'unknown timezone'
            return value, None
        if t == 'path':
            value = str(raw).strip()
            if not value.startswith('/'):
                return None, 'must be an absolute path'
            return value, None
        if t == 'list':
            items = raw if isinstance(raw, list) else str(raw).split(',')
            return [str(i).strip() for i in items if str(i).strip()], None
    except (TypeError, ValueError):
        return None, 'invalid value'
    return None, 'unsupported field'


@app.route('/settings')
@login_required
def settings_page():
    """Deep link straight to the Settings tab."""
    return redirect(url_for('index') + '#settings')


@app.route('/api/settings', methods=['GET'])
@login_required
def get_settings():
    groups = []
    for g in SETTINGS_SCHEMA:
        fields = []
        for f in g['fields']:
            field = dict(f)
            value = _get_path(controller.config, f['key'], None)
            field['value'] = ('' if f['type'] == 'select' and '' in f['options'] else f['default']) \
                if value is None else value
            field['restart'] = bool(f.get('restart'))
            fields.append(field)
        groups.append({'id': g['id'], 'title': g['title'], 'icon': g['icon'], 'fields': fields})
    return jsonify({'groups': groups, 'config': controller.config, 'config_path': controller.config_path})


@app.route('/api/settings', methods=['POST'])
@login_required
def save_settings():
    """Validate every submitted value first; nothing is written unless all pass."""
    values = (request.json or {}).get('values', {})
    if not isinstance(values, dict) or not values:
        return jsonify({'success': False, 'error': 'No settings submitted'}), 400

    errors, cleaned = {}, {}
    for key, raw in values.items():
        field = SETTINGS_FIELDS.get(key)
        if field is None:
            errors[key] = 'unknown setting'
            continue
        value, err = _validate_setting(field, raw)
        if err:
            errors[key] = f"{field['label']}: {err}"
        else:
            cleaned[key] = value
    if errors:
        return jsonify({'success': False, 'errors': errors}), 400

    new_config = copy.deepcopy(controller.config)
    changed, restart_needed = [], False
    for key, value in cleaned.items():
        if _get_path(new_config, key) != value:
            _set_path(new_config, key, value)
            changed.append(key)
            restart_needed = restart_needed or bool(SETTINGS_FIELDS[key].get('restart'))
    if not changed:
        return jsonify({'success': True, 'changed': [], 'restart_needed': False})

    old_config = controller.config
    controller.config = new_config
    if not controller.save_config():
        controller.config = old_config
        return jsonify({'success': False, 'error': 'Could not write config file'}), 500
    logger.info(f"Settings updated via dashboard: {', '.join(changed)}")
    return jsonify({'success': True, 'changed': changed, 'restart_needed': restart_needed})


@app.route('/api/override', methods=['POST'])
@login_required
def set_override():
    """Set temporary message override"""
    data = request.json
    message = data.get('message', '')
    duration = int(data.get('duration', 60))

    if not message:
        return jsonify({'success': False, 'error': 'Message required'})

    success = controller.set_override_message(message, duration)
    return jsonify({'success': success})


@app.route('/api/override/clear', methods=['POST'])
@login_required
def clear_override():
    """Clear current override"""
    success = controller.clear_override()
    return jsonify({'success': success})


@app.route('/api/brightness', methods=['POST'])
@login_required
def set_brightness():
    """Set display brightness"""
    data = request.json
    brightness = int(data.get('brightness', 80))

    if 0 <= brightness <= 100:
        success = controller.update_config({
            'matrix': {'brightness': brightness}
        })
        return jsonify({'success': success})
    return jsonify({'success': False, 'error': 'Brightness must be 0-100'})


@app.route('/api/scroll-speed', methods=['POST'])
@login_required
def set_scroll_speed():
    """Set scrolling speed"""
    data = request.json
    speed = float(data.get('speed', 0.025))

    if 0.005 <= speed <= 0.1:
        success = controller.update_config({
            'scrolling': {'speed': speed}
        })
        return jsonify({'success': success})
    return jsonify({'success': False, 'error': 'Speed must be 0.005-0.1'})


@app.route('/api/feeds', methods=['GET'])
@login_required
def get_feeds():
    """Get RSS feeds configuration"""
    return jsonify(controller.get_rss_feeds())


@app.route('/api/feeds/<feed_type>', methods=['POST'])
@login_required
def update_feeds(feed_type):
    """Update RSS feeds for a specific type"""
    data = request.json
    success = controller.update_rss_feeds(feed_type, data)
    return jsonify({'success': success})


@app.route('/api/test-feeds', methods=['POST'])
@login_required
def test_feeds():
    """Test RSS feed connections"""
    results = controller.test_connection()
    return jsonify(results)


@app.route('/api/feed-health')
@login_required
def get_feed_health():
    """Automatic per-feed status from the display's own real fetches, not just
    the on-demand test button."""
    return jsonify(controller.get_feed_health())


@app.route('/api/calendar/refresh', methods=['POST'])
@login_required
def refresh_calendar():
    """Force the display's background data fetcher to refresh calendar/news
    immediately instead of waiting for its normal interval. Previously this
    endpoint was a stub that did nothing but report success."""
    try:
        os.makedirs(os.path.dirname(REFRESH_TRIGGER_FILE), exist_ok=True)
        with open(REFRESH_TRIGGER_FILE, 'w') as f:
            f.write(datetime.now().isoformat())
        os.chmod(REFRESH_TRIGGER_FILE, 0o666)
        return jsonify({'success': True, 'message': 'Refresh requested'})
    except OSError as e:
        return jsonify({'success': False, 'error': str(e)})


@app.route('/api/messages', methods=['GET'])
@login_required
def get_saved_messages():
    """Get saved messages"""
    if os.path.exists(MESSAGES_FILE):
        with open(MESSAGES_FILE, 'r') as f:
            messages = json.load(f)
    else:
        messages = []
    return jsonify(messages)


@app.route('/api/messages', methods=['POST'])
@login_required
def save_message():
    """Save a message for later use"""
    data = request.json
    messages = []

    if os.path.exists(MESSAGES_FILE):
        with open(MESSAGES_FILE, 'r') as f:
            messages = json.load(f)

    # Generate a new ID
    new_id = 1
    if messages:
        new_id = max(m.get('id', 0) for m in messages) + 1

    messages.append({
        'text': data.get('text', ''),
        'created': datetime.now().isoformat(),
        'id': new_id
    })

    with open(MESSAGES_FILE, 'w') as f:
        json.dump(messages, f)

    return jsonify({'success': True})


@app.route('/api/messages/<int:message_id>', methods=['DELETE'])
@login_required
def delete_message(message_id):
    """Delete a saved message"""
    if os.path.exists(MESSAGES_FILE):
        with open(MESSAGES_FILE, 'r') as f:
            messages = json.load(f)

        messages = [m for m in messages if m.get('id') != message_id]

        with open(MESSAGES_FILE, 'w') as f:
            json.dump(messages, f)

    return jsonify({'success': True})


@app.route('/api/restart-display', methods=['POST'])
@login_required
def restart_display():
    """Restart the display service"""
    try:
        subprocess.run(['sudo', 'systemctl', 'restart', 'matrix-display'], check=True)
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)})


@app.route('/api/shutdown', methods=['POST'])
@login_required
def shutdown_pi():
    """Shutdown the Raspberry Pi"""
    try:
        subprocess.run(['sudo', 'shutdown', '-h', 'now'], check=True)
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)})


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=False)
