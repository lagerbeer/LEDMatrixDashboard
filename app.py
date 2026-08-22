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
