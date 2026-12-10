#!/usr/bin/env python3
import json
import os
import threading
import time
from datetime import datetime
import logging
import signal
import requests

class DisplayController:
    def __init__(self, config_path='/home/pi/matrix_config.json'):
        self.config_path = config_path
        self.update_file = '/home/pi/led_matrix_dashboard/updates/current_update.txt'
        self.override_file = '/home/pi/led_matrix_dashboard/updates/override_active.txt'
        self.ticker_file = '/home/pi/led_matrix_dashboard/updates/current_ticker.json'
        self.message_queue = []
        self.override_active = False
        self.override_message = ""
        self.override_duration = 0
        self.override_start_time = 0
        self.setup_directories()
        self.config = self.load_config()

    def setup_directories(self):
        os.makedirs(os.path.dirname(self.update_file), exist_ok=True)
        # Ensure permissions are set
        os.chmod(os.path.dirname(self.update_file), 0o777)

    def load_config(self):
        """Loads the actual config from matrix_config.json"""
        try:
            with open(self.config_path, 'r') as f:
                return json.load(f)
        except Exception as e:
            logging.error(f"Error loading config: {e}")
            return {}

    def save_config(self):
        """Write atomically (temp file + rename). matrix_display.py polls this
        file by mtime, and if it ever reads a half-written file it logs it as
        invalid and skips that mtime - so a non-atomic write could make a
        saved change silently never reach the display."""
        tmp_path = self.config_path + '.tmp'
        try:
            try:
                mode = os.stat(self.config_path).st_mode & 0o777
            except OSError:
                mode = 0o644
            with open(tmp_path, 'w') as f:
                json.dump(self.config, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp_path, mode)
            os.replace(tmp_path, self.config_path)
            return True
        except Exception as e:
            logging.error(f"Error saving config: {e}")
            try:
                os.remove(tmp_path)
            except OSError:
                pass
            return False

    def update_config(self, updates):
        for key, value in updates.items():
            if key in self.config:
                if isinstance(value, dict) and isinstance(self.config[key], dict):
                    self.config[key].update(value)
                else:
                    self.config[key] = value
        success = self.save_config()
        if success:
            try:
                os.utime(self.config_path, None)
            except:
                pass
        return success

    def test_connection(self):
        """Test RSS feed connections"""
        results = {}
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'
        }
        
        feed_timeout = self.config.get('network', {}).get('feed_timeout', 5)
        feeds = self.config.get('rss_feeds', {})
        for category, feed_list in feeds.items():
            if isinstance(feed_list, dict):
                for name, url in feed_list.items():
                    try:
                        response = requests.get(url, timeout=feed_timeout, headers=headers, allow_redirects=True)
                        results[f"{category}.{name}"] = response.status_code < 400
                        logging.info(f"Connection to {name}: {response.status_code}")
                    except Exception as e:
                        logging.error(f"Connection failed for {name}: {e}")
                        results[f"{category}.{name}"] = False
        return results

    def get_display_status(self):
        """Get current display status including any active override"""
        status = {
            'override_active': False,
            'override_message': '',
            'override_remaining': 0,
            'brightness': self.config.get('matrix', {}).get('brightness', 80),
            'scroll_speed': self.config.get('scrolling', {}).get('speed', 0.025),
            'colors': self.config.get('colors', {}),
            'timestamp': datetime.now().isoformat()
        }
        
        # Check if override is active by reading the file
        if os.path.exists(self.override_file):
            try:
                with open(self.override_file, 'r') as f:
                    override_data = json.load(f)
                    if override_data.get('active', False):
                        elapsed = time.time() - override_data.get('start_time', 0)
                        if elapsed < override_data.get('duration', 60):
                            status['override_active'] = True
                            status['override_message'] = override_data.get('message', '')
                            status['override_remaining'] = int(override_data.get('duration', 60) - elapsed)
                        else:
                            # Clean up expired override
                            self.clear_override()
            except Exception as e:
                logging.error(f"Error reading override file: {e}")
        
        return status

    def set_override_message(self, message, duration=60):
        """Set a temporary override message"""
        self.override_message = message
        self.override_duration = duration
        self.override_start_time = time.time()
        self.override_active = True
        
        payload = {
            'message': message,
            'duration': duration,
            'start_time': self.override_start_time,
            'active': True
        }
        
        # Write to both files for redundancy
        with open(self.update_file, 'w') as f:
            json.dump(payload, f)
        with open(self.override_file, 'w') as f:
            json.dump(payload, f)
        
        # Ensure permissions
        os.chmod(self.update_file, 0o666)
        os.chmod(self.override_file, 0o666)
        
        logging.info(f"Override set: '{message}' for {duration} seconds")
        return True

    def clear_override(self):
        """Clear the current override"""
        self.override_active = False
        self.override_message = ""
        
        # Remove both files
        for f_path in [self.update_file, self.override_file]:
            if os.path.exists(f_path):
                os.remove(f_path)
        
        logging.info("Override cleared")
        return True

    def add_to_queue(self, message):
        self.message_queue.append({
            'message': message,
            'added': time.time(),
            'displayed': False
        })
        return True

    def get_ticker_snapshot(self):
        """The last calendar/news/sports content the display actually fetched -
        written by matrix_display.py's data fetcher thread, since that's the
        only process that has it."""
        if not os.path.exists(self.ticker_file):
            return {'events': [], 'news': [], 'sports': [], 'updated': None}
        try:
            with open(self.ticker_file, 'r') as f:
                return json.load(f)
        except Exception as e:
            logging.error(f"Error reading ticker snapshot: {e}")
            return {'events': [], 'news': [], 'sports': [], 'updated': None}

    def get_feed_health(self):
        """Per-feed status as of the last real fetch the display process made -
        automatic, unlike the on-demand 'Test Connections' button."""
        health_file = '/home/pi/led_matrix_dashboard/updates/feed_health.json'
        if not os.path.exists(health_file):
            return {'general': {}, 'sports': {}, 'updated': None}
        try:
            with open(health_file, 'r') as f:
                return json.load(f)
        except Exception as e:
            logging.error(f"Error reading feed health: {e}")
            return {'general': {}, 'sports': {}, 'updated': None}

    def get_rss_feeds(self):
        return self.config.get('rss_feeds', {})

    def update_rss_feeds(self, feed_type, feeds):
        if feed_type in self.config.get('rss_feeds', {}):
            self.config['rss_feeds'][feed_type] = feeds
            return self.save_config()
        return False
