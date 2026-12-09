#!/usr/bin/env python3

import feedparser
import time
import os
import socket
import json
import signal
import threading
import logging
from logging.handlers import RotatingFileHandler
from datetime import datetime, date
from zoneinfo import ZoneInfo
from googleapiclient.errors import HttpError
from rgbmatrix import RGBMatrix, RGBMatrixOptions, graphics
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from google.auth.transport.requests import Request
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# --- Logging Setup ---
logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)
formatter = logging.Formatter('%(asctime)s - %(levelname)s - %(message)s')
file_handler = RotatingFileHandler('/home/pi/matrix_display_log.txt', maxBytes=5*1024*1024, backupCount=2)
file_handler.setFormatter(formatter)
logger.addHandler(file_handler)
console_handler = logging.StreamHandler()
console_handler.setFormatter(formatter)
logger.addHandler(console_handler)

# --- Signal Handling ---
shutdown_event = threading.Event()

def signal_handler(sig, frame):
    logger.info("Received shutdown signal")
    shutdown_event.set()

signal.signal(signal.SIGINT, signal_handler)
signal.signal(signal.SIGTERM, signal_handler)

# --- Load Configuration ---
def load_config():
    """Load config with error handling - returns None if invalid"""
    try:
        with open('/home/pi/matrix_config.json', 'r') as f:
            content = f.read().strip()
            if not content:
                logger.error("Config file is empty")
                return None
            return json.loads(content)
    except json.JSONDecodeError as e:
        logger.error(f"Invalid JSON in config file: {e}")
        return None
    except Exception as e:
        logger.error(f"Error loading config file: {e}")
        return None

# Initial config load with validation
CONFIG = load_config()
if CONFIG is None:
    logger.error("Failed to load initial config, using defaults")
    # Provide minimal defaults
    CONFIG = {
        "matrix": {
            # 4x 64x64 P2.5 panels in one daisy chain -> 256x64 display
            "rows": 64,
            "cols": 64,
            "chain_length": 4,
            "parallel": 1,
            "gpio_slowdown": 4,
            "brightness": 80,
            "hardware_mapping": "regular",
            "pwm_bits": 11,
            "pwm_lsb_nanoseconds": 130,
            "limit_refresh_rate_hz": 150,
            "panel_type": "FM6126A",
            "drop_privileges": False
        },
        "font": {
            "primary": "/home/pi/fonts/clR6x12.bdf",
            "fallback": "/home/pi/fonts/4x6.bdf",
            "char_width": 6
        },
        "scrolling": {
            "speed": 0.025,
            "data_update_interval": 300
        },
        "positions": {
            "date_y": 8,
            "calendar_y": 24,
            "news_y": 38,
            "sports_y": 52
        },
        "colors": {
            "date": [255, 255, 0],
            "calendar": [255, 255, 255],
            "news": [255, 255, 0],
            "sports": [0, 255, 0]
        },
        "calendar": {
            "scopes": ["https://www.googleapis.com/auth/calendar.readonly"],
            "credentials_file": "/home/pi/client_secret.json",
            "token_file": "/home/pi/token.json",
            "timezone": "America/New_York",
            "max_events": 3
        },
        "rss_feeds": {
            "general": {},
            "sports": {},
            "sf_keywords": ["49ers", "Niners", "Giants", "San Francisco"]
        },
        "network": {
            "timeout": 10,
            "retry_attempts": 3,
            "retry_backoff": 1,
            "feed_timeout": 5
        }
    }

last_config_load = os.path.getmtime('/home/pi/matrix_config.json') if os.path.exists('/home/pi/matrix_config.json') else 0

# --- Network Configuration ---
socket.setdefaulttimeout(CONFIG['network']['timeout'])

# --- Matrix Initialization ---
def initialize_matrix():
    logger.info("Initializing matrix...")
    options = RGBMatrixOptions()
    matrix_config = CONFIG.get('matrix', {})
    
    options.rows = matrix_config.get('rows', 64)
    options.cols = matrix_config.get('cols', 64)
    options.chain_length = matrix_config.get('chain_length', 4)
    options.parallel = matrix_config.get('parallel', 1)
    options.hardware_mapping = matrix_config.get('hardware_mapping', 'regular')
    options.brightness = matrix_config.get('brightness', 80)
    options.gpio_slowdown = matrix_config.get('gpio_slowdown', 4)
    options.pwm_bits = matrix_config.get('pwm_bits', 11)
    options.pwm_lsb_nanoseconds = matrix_config.get('pwm_lsb_nanoseconds', 130)
    options.limit_refresh_rate_hz = matrix_config.get('limit_refresh_rate_hz', 150)
    
    if 'panel_type' in matrix_config:
        options.panel_type = matrix_config['panel_type']
    
    options.drop_privileges = False

    try:
        matrix = RGBMatrix(options=options)
        total_panels = options.chain_length * options.parallel
        logger.info(f"✅ Matrix ready → {options.chain_length}×{options.parallel} panels ({total_panels} total) | Size: {matrix.width}x{matrix.height}")
        return matrix, matrix.height
    except Exception as e:
        logger.exception(f"Error initializing RGB matrix: {e}")
        exit(1)

# --- Config Watching ---
config_lock = threading.Lock()

def reload_config_if_changed():
    """Reload config if it has been modified - with better error handling"""
    global last_config_load, CONFIG
    try:
        config_path = '/home/pi/matrix_config.json'
        if not os.path.exists(config_path):
            return False
            
        current_mtime = os.path.getmtime(config_path)
        if current_mtime > last_config_load:
            logger.info(f"Config file changed (mtime: {current_mtime} > {last_config_load})")
            with config_lock:
                new_config = load_config()
                if new_config is not None:
                    # Store old values for logging
                    old_brightness = CONFIG.get('matrix', {}).get('brightness')
                    old_speed = CONFIG.get('scrolling', {}).get('speed')
                    
                    # Update CONFIG
                    CONFIG = new_config
                    last_config_load = current_mtime
                    
                    # Log changes
                    new_brightness = CONFIG.get('matrix', {}).get('brightness')
                    new_speed = CONFIG.get('scrolling', {}).get('speed')
                    
                    if old_brightness != new_brightness:
                        logger.info(f"📝 Config: brightness changed from {old_brightness} to {new_brightness}")
                    if old_speed != new_speed:
                        logger.info(f"📝 Config: scroll speed changed from {old_speed} to {new_speed}")
                    
                    logger.info("✅ Configuration reloaded from disk")
                    return True
                else:
                    logger.error("⚠️ Config file was invalid, keeping previous config")
                    # Touch the file to prevent continuous retries
                    last_config_load = current_mtime
    except Exception as e:
        logger.error(f"Error checking config: {e}")
    return False

# --- Font Loading ---
def load_font():
    font = graphics.Font()
    font_config = CONFIG['font']
    for path in [font_config['primary'], font_config['fallback']]:
        try:
            if os.path.exists(path):
                font.LoadFont(path)
                logger.info(f"Loaded BDF font: {path}, height: {font.height}")
                return font, path
        except Exception as e:
            logger.warning(f"Failed to load font {path}: {e}")
    logger.error("No valid fonts found. Exiting.")
    exit(1)

# --- Google Calendar Functions ---
def get_calendar_service():
    logger.info("Setting up Google Calendar service...")
    calendar_config = CONFIG['calendar']
    creds = None
    if os.path.exists(calendar_config['token_file']):
        try:
            creds = Credentials.from_authorized_user_file(calendar_config['token_file'], calendar_config['scopes'])
        except Exception as e:
            logger.warning(f"Error loading token file: {e}")
    
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            try:
                session = requests.Session()
                retry_strategy = Retry(total=CONFIG['network']['retry_attempts'], 
                                      backoff_factor=CONFIG['network']['retry_backoff'],
                                      status_forcelist=[429, 500, 502, 503, 504], 
                                      allowed_methods=["POST"])
                adapter = HTTPAdapter(max_retries=retry_strategy)
                session.mount("https://", adapter)
                creds.refresh(Request(session=session))
            except Exception as e:
                logger.error(f"Error refreshing credentials: {e}")
                creds = None
        
        if not creds:
            # This runs headless as a root systemd service - there is no browser to
            # complete an interactive OAuth consent screen here. Attempting
            # flow.run_local_server() in that situation just hangs forever waiting
            # for a callback that can never arrive, silently freezing calendar
            # refreshes. Fail fast and loudly instead, so the real fix (re-running
            # the one-time interactive auth manually, e.g. via test_calendar.py)
            # is obvious from the logs rather than a display that quietly stops
            # updating.
            logger.error(
                "No valid Google Calendar token and no refresh token available - "
                "re-authorize manually (e.g. run the interactive OAuth flow outside "
                "this service) rather than waiting here, since a headless service "
                "can't complete a browser-based consent screen."
            )
            return None
    
    try:
        service = build('calendar', 'v3', credentials=creds)
        return service
    except Exception as e:
        logger.exception(f"Error building calendar service: {e}")
        return None

def get_calendar_events():
    logger.info("Fetching calendar events...")
    calendar_config = CONFIG['calendar']
    try:
        service = get_calendar_service()
        if service is None:
            return ["Calendar service unavailable"]
        
        local_tz = ZoneInfo(calendar_config['timezone'])
        today = date.today()
        start_time = datetime(today.year, today.month, today.day, 0, 0, 0, tzinfo=local_tz)
        end_time = datetime(today.year, today.month, today.day, 23, 59, 59, tzinfo=local_tz)
        
        for attempt in range(CONFIG['network']['retry_attempts']):
            try:
                events_result = service.events().list(
                    calendarId='primary',
                    timeMin=start_time.isoformat(),
                    timeMax=end_time.isoformat(),
                    singleEvents=True,
                    orderBy='startTime',
                    timeZone=calendar_config['timezone']
                ).execute()
                events = events_result.get('items', [])
                break
            except HttpError as error:
                if error.resp.status in [429, 503] and attempt < CONFIG['network']['retry_attempts'] - 1:
                    sleep_time = CONFIG['network']['retry_backoff'] * (2 ** attempt)
                    time.sleep(sleep_time)
                else:
                    logger.error(f"Error fetching Google Calendar events: {error}")
                    return ["Error fetching events"]
        
        if not events:
            return ["No events today"]
        
        event_list = []
        for event in events:
            start_data = event['start']
            end_data = event['end']

            if 'dateTime' in start_data:
                start_dt = datetime.fromisoformat(start_data['dateTime'].replace('Z', '+00:00')).astimezone(local_tz)
                event_time = start_dt.strftime("%H:%M")
            else:
                start_dt = datetime.combine(datetime.fromisoformat(start_data['date']).date(), datetime.min.time(), tzinfo=local_tz)
                event_time = "All Day"

            if start_dt.date() != today:
                continue
            if 'date' in start_data and 'date' in end_data:
                end_date = datetime.fromisoformat(end_data['date']).date()
                if (end_date - start_dt.date()).days > 1:
                    continue

            title = event.get('summary', 'No Title')
            event_list.append(f"{event_time} - {title}")
            if len(event_list) >= calendar_config['max_events']:
                break
        
        return event_list if event_list else ["No relevant events today"]
    except Exception as e:
        logger.exception(f"Unexpected error fetching calendar events: {e}")
        return ["Error fetching events"]

# --- RSS Feed Functions ---
_RSS_HEADERS = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'}

def fetch_rss_feed(url, feed_name, timeout):
    """Fetches with a real per-call timeout via requests (feedparser.parse(url)
    only honors the process-wide socket default, so one slow/dead feed used to
    block for the full general network timeout - 10s by default - before the
    fetcher could move on to the next feed)."""
    start = time.monotonic()
    try:
        response = requests.get(url, timeout=timeout, headers=_RSS_HEADERS)
        response.raise_for_status()
        feed = feedparser.parse(response.content)
        titles = [entry.title for entry in feed.entries] if feed.entries else []
        return titles, {'ok': True, 'elapsed': round(time.monotonic() - start, 2), 'count': len(titles), 'error': None}
    except Exception as e:
        logger.error(f"Error fetching {feed_name}: {e}")
        return [], {'ok': False, 'elapsed': round(time.monotonic() - start, 2), 'count': 0, 'error': str(e)}

def get_news_headlines(news_sources, filter_keywords=None, feed_timeout=5):
    """Returns (headlines, per_feed_stats) - the stats let the dashboard show
    which feeds are actually working instead of just the combined result."""
    all_headlines = []
    feed_stats = {}
    for name, url in news_sources.items():
        titles, stats = fetch_rss_feed(url, name, feed_timeout)
        stats['checked'] = time.time()
        feed_stats[name] = stats
        if filter_keywords and name not in ['mlbsfg', '49ersnews']:
            titles = [title for title in titles if any(keyword.lower() in title.lower() for keyword in filter_keywords)]
        all_headlines.extend(titles)
    # Feeds are processed in the order they're listed in the dashboard, and
    # each feed's own headlines stay in the order the feed provided them
    # (dict insertion order is preserved) - previously shuffled randomly
    # every refresh cycle.
    unique_headlines = list(dict.fromkeys(all_headlines))
    return unique_headlines[:10], feed_stats

# --- Dashboard Override ---
last_override_check = 0
current_override_message = None
override_check_interval = 0.1  # Check 10 times per second for better responsiveness
last_override_file_mtime = 0

def check_for_overrides():
    """Check if there's an active override message from the dashboard"""
    global last_override_check, current_override_message, last_override_file_mtime
    
    current_time = time.time()
    
    # Rate limit checks
    if current_time - last_override_check < override_check_interval:
        return current_override_message
    
    last_override_check = current_time
    override_file = '/home/pi/led_matrix_dashboard/updates/current_update.txt'
    status_file = '/home/pi/led_matrix_dashboard/updates/override_active.txt'
    
    try:
        # Check if file exists
        if os.path.exists(override_file):
            file_mtime = os.path.getmtime(override_file)
            
            # Always read the file if it's new or we don't have a message
            if file_mtime > last_override_file_mtime or current_override_message is None:
                logger.debug(f"Reading override file (mtime: {file_mtime})")
                
                with open(override_file, 'r') as f:
                    data = json.load(f)
                    
                if data.get('active', False):
                    elapsed = current_time - data.get('start_time', 0)
                    duration = data.get('duration', 60)
                    
                    if elapsed < duration:
                        # Override is still active
                        current_override_message = data.get('message', '')
                        last_override_file_mtime = file_mtime
                        
                        # Update status file for dashboard
                        try:
                            with open(status_file, 'w') as sf:
                                json.dump({
                                    'message': current_override_message,
                                    'duration': duration,
                                    'start_time': data.get('start_time', 0),
                                    'active': True,
                                    'remaining': duration - elapsed
                                }, sf)
                        except:
                            pass
                            
                        logger.info(f"📱 Dashboard override ACTIVE: '{current_override_message[:30]}...' ({int(duration-elapsed)}s left)")
                        return current_override_message
                    else:
                        # Override expired - clean up
                        logger.info("Override expired, cleaning up")
                        try:
                            os.remove(override_file)
                            if os.path.exists(status_file):
                                os.remove(status_file)
                        except:
                            pass
                        current_override_message = None
                        last_override_file_mtime = 0
                else:
                    # Override file exists but active=false
                    if current_override_message is not None:
                        logger.info("Override deactivated")
                    current_override_message = None
                    last_override_file_mtime = 0
            else:
                # File exists but hasn't changed, return current message
                return current_override_message
        else:
            # No override file
            if current_override_message is not None:
                logger.info("Override file removed, returning to normal")
                current_override_message = None
                last_override_file_mtime = 0
                
            # Clean up status file if it exists
            if os.path.exists(status_file):
                try:
                    os.remove(status_file)
                except:
                    pass
                    
    except Exception as e:
        logger.error(f"Error checking overrides: {e}")
        current_override_message = None
        
    return current_override_message

# --- Drawing Functions ---
def get_text_width(text, font):
    return sum(font.CharacterWidth(ord(c)) for c in text)

def draw_text(canvas, font, text, x, y, color):
    graphics.DrawText(canvas, font, x, y, color, text)

# --- Data Fetching Thread ---
data_fetcher_running = False
data_fetcher_lock = threading.Lock()
REFRESH_TRIGGER_FILE = '/home/pi/led_matrix_dashboard/updates/refresh_now.txt'

def _refresh_requested():
    """The dashboard's 'Refresh calendar' button writes this file - previously
    that button was a no-op stub that claimed success without doing anything."""
    if os.path.exists(REFRESH_TRIGGER_FILE):
        try:
            os.remove(REFRESH_TRIGGER_FILE)
        except OSError:
            pass
        return True
    return False

TICKER_SNAPSHOT_FILE = '/home/pi/led_matrix_dashboard/updates/current_ticker.json'

def _write_ticker_snapshot(events, news, sports):
    """Lets the dashboard's 'Live Display' panel show what's actually on the
    matrix right now, instead of a static placeholder - the web process has
    no other way to see this thread's in-memory ticker content."""
    try:
        os.makedirs(os.path.dirname(TICKER_SNAPSHOT_FILE), exist_ok=True)
        with open(TICKER_SNAPSHOT_FILE, 'w') as f:
            json.dump({
                'events': events, 'news': news, 'sports': sports,
                'updated': time.time()
            }, f)
        os.chmod(TICKER_SNAPSHOT_FILE, 0o666)
    except OSError as e:
        logger.warning(f"Could not write ticker snapshot: {e}")

FEED_HEALTH_FILE = '/home/pi/led_matrix_dashboard/updates/feed_health.json'

def _write_feed_health(general_stats, sports_stats):
    """Per-feed up/down status the dashboard can show - previously the only
    way to check a feed was clicking 'Test Connections' by hand; this records
    what actually happened on every real fetch, automatically."""
    try:
        os.makedirs(os.path.dirname(FEED_HEALTH_FILE), exist_ok=True)
        combined = {'general': general_stats, 'sports': sports_stats, 'updated': time.time()}
        with open(FEED_HEALTH_FILE, 'w') as f:
            json.dump(combined, f)
        os.chmod(FEED_HEALTH_FILE, 0o666)
    except OSError as e:
        logger.warning(f"Could not write feed health: {e}")

def data_fetcher(events_list, top_ticker_headlines, bottom_ticker_headlines, lock):
    global data_fetcher_running
    with data_fetcher_lock:
        if data_fetcher_running:
            return
        data_fetcher_running = True
    logger.info("Data fetcher thread started")
    while not shutdown_event.is_set():
        try:
            feed_timeout = CONFIG.get('network', {}).get('feed_timeout', 5)
            new_events = get_calendar_events()
            new_top, top_stats = get_news_headlines(CONFIG['rss_feeds']['general'], feed_timeout=feed_timeout)
            new_bottom, bottom_stats = get_news_headlines(
                CONFIG['rss_feeds']['sports'], CONFIG['rss_feeds']['sf_keywords'], feed_timeout=feed_timeout)
            with lock:
                events_list[:] = new_events
                top_ticker_headlines[:] = new_top
                bottom_ticker_headlines[:] = new_bottom
            _write_ticker_snapshot(new_events, new_top, new_bottom)
            _write_feed_health(top_stats, bottom_stats)
        except Exception as e:
            logger.error(f"Error in data fetcher: {e}")
        for _ in range(CONFIG['scrolling'].get('data_update_interval', 300)):
            if shutdown_event.is_set():
                break
            if _refresh_requested():
                logger.info("🔄 Manual refresh requested from dashboard")
                break
            time.sleep(1)
    data_fetcher_running = False

# --- Main ---
def main():
    matrix = None
    try:
        # Ensure CONFIG has required sections
        if 'matrix' not in CONFIG:
            CONFIG['matrix'] = {"rows": 64, "cols": 64, "chain_length": 4, "parallel": 1, "brightness": 80}
        if 'scrolling' not in CONFIG:
            CONFIG['scrolling'] = {"speed": 0.025, "data_update_interval": 300}
            
        matrix, effective_height = initialize_matrix()
        font, _ = load_font()
        
        positions = CONFIG.get('positions', {})
        raw_colors = CONFIG.get('colors', {})
        colors = {k: graphics.Color(*v) for k, v in raw_colors.items()}

        # Separate lists (important!)
        events_list = []
        top_ticker_headlines = []
        bottom_ticker_headlines = []
        lock = threading.Lock()

        # Initial data fetch (direct assignment)
        feed_timeout = CONFIG.get('network', {}).get('feed_timeout', 5)
        events_list = get_calendar_events()
        top_ticker_headlines, top_stats = get_news_headlines(CONFIG['rss_feeds']['general'], feed_timeout=feed_timeout)
        bottom_ticker_headlines, bottom_stats = get_news_headlines(
            CONFIG['rss_feeds']['sports'], CONFIG['rss_feeds']['sf_keywords'], feed_timeout=feed_timeout)
        _write_ticker_snapshot(events_list, top_ticker_headlines, bottom_ticker_headlines)
        _write_feed_health(top_stats, bottom_stats)
        logger.info("Initial data fetch complete")

        data_thread = threading.Thread(target=data_fetcher, args=(events_list, top_ticker_headlines, bottom_ticker_headlines, lock))
        data_thread.daemon = True
        data_thread.start()

        canvas = matrix.CreateFrameCanvas()
        events_pos = top_pos = bottom_pos = matrix.width
        local_tz = ZoneInfo(CONFIG['calendar']['timezone'])

        previous_override = None
        events_text = top_text = bottom_text = ""

        logger.info("🚀 Display running — dashboard overrides should now work")

        frame_count = 0
        last_brightness_check = time.time()
        last_speed_check = time.time()
        last_style_check = time.time()
        current_scroll_speed = CONFIG['scrolling'].get('speed', 0.025)

        while not shutdown_event.is_set():
            frame_start = time.monotonic()

            # Check for config changes every 30 frames
            if frame_count % 30 == 0:
                reload_config_if_changed()

            # Check brightness more frequently (every 0.5 seconds)
            if time.time() - last_brightness_check > 0.5:
                new_brightness = CONFIG.get('matrix', {}).get('brightness', 80)
                if matrix.brightness != new_brightness:
                    matrix.brightness = new_brightness
                    logger.info(f"💡 Brightness updated to {new_brightness}")
                last_brightness_check = time.time()

            # Check scroll speed more frequently
            if time.time() - last_speed_check > 0.5:
                new_speed = CONFIG.get('scrolling', {}).get('speed', 0.025)
                if current_scroll_speed != new_speed:
                    current_scroll_speed = new_speed
                    logger.info(f"⚡ Scroll speed updated to {new_speed}")
                last_speed_check = time.time()

            # Colors/positions used to only be read once at startup, so saving
            # new colors from the dashboard silently did nothing until the
            # service was manually restarted. Re-derive them the same way
            # brightness/speed already do.
            if time.time() - last_style_check > 0.5:
                new_raw_colors = CONFIG.get('colors', {})
                if new_raw_colors != raw_colors:
                    raw_colors = new_raw_colors
                    colors = {k: graphics.Color(*v) for k, v in raw_colors.items()}
                    logger.info("🎨 Colors updated")
                new_positions = CONFIG.get('positions', {})
                if new_positions != positions:
                    positions = new_positions
                    logger.info("📐 Positions updated")
                last_style_check = time.time()

            # Check for overrides (always check every frame)
            override_message = check_for_overrides()

            # Get current text with lock
            with lock:
                if override_message:
                    new_events_text = new_top_text = new_bottom_text = override_message
                else:
                    new_events_text = " | ".join(events_list) if events_list else "No events available"
                    new_top_text = " | ".join(top_ticker_headlines) if top_ticker_headlines else "No general news available"
                    new_bottom_text = " | ".join(bottom_ticker_headlines) if bottom_ticker_headlines else "No SF sports news available"

            # Reset ALL scroll positions on any change
            if (override_message != previous_override or
                new_events_text != events_text or
                new_top_text != top_text or
                new_bottom_text != bottom_text):
                events_pos = top_pos = bottom_pos = matrix.width
                previous_override = override_message
                events_text = new_events_text
                top_text = new_top_text
                bottom_text = new_bottom_text

            # Calculate text widths
            events_width = get_text_width(events_text, font)
            top_width = get_text_width(top_text, font)
            bottom_width = get_text_width(bottom_text, font)

            # Update positions
            events_pos -= 1
            top_pos -= 1
            bottom_pos -= 1
            
            # Reset if text is fully scrolled
            if events_pos + events_width < 0:
                events_pos = matrix.width
            if top_pos + top_width < 0:
                top_pos = matrix.width
            if bottom_pos + bottom_width < 0:
                bottom_pos = matrix.width

            # Draw frame
            canvas.Clear()

            if not override_message:
                dt = datetime.now(local_tz).strftime("%a %b %d, %Y %I:%M %p")
                date_x = max(0, (matrix.width - get_text_width(dt, font)) // 2)
                draw_text(canvas, font, dt, date_x, positions.get('date_y', 8),
                         colors.get('date', graphics.Color(255,255,0)))

            draw_text(canvas, font, events_text, events_pos, positions.get('calendar_y', 24), 
                     colors.get('calendar', graphics.Color(255,255,255)))
            draw_text(canvas, font, top_text, top_pos, positions.get('news_y', 38), 
                     colors.get('news', graphics.Color(255,255,0)))
            draw_text(canvas, font, bottom_text, bottom_pos, positions.get('sports_y', 52), 
                     colors.get('sports', graphics.Color(0,255,0)))

            canvas = matrix.SwapOnVSync(canvas)

            frame_count += 1
            
            # Use the current scroll speed for timing
            frame_duration = time.monotonic() - frame_start
            sleep_time = current_scroll_speed - frame_duration
            if sleep_time > 0:
                time.sleep(sleep_time)
            else:
                time.sleep(0.001)  # Minimal sleep to prevent CPU spinning

    except Exception as e:
        logger.exception(f"Fatal error: {e}")
    finally:
        logger.info("Shutting down...")
        if matrix is not None:
            try:
                matrix.Clear()
            except:
                pass

if __name__ == '__main__':
    main()
