// Session expired mid-visit -> bounce to login instead of every request
// silently failing.
const _rawFetch = window.fetch;
window.fetch = function (...args) {
    return _rawFetch(...args).then(res => {
        if (res.status === 401) { window.location.href = '/login'; }
        return res;
    });
};

let currentStatus = { override_active: false, override_message: '', brightness: 80, scroll_speed: 0.025, colors: {} };
let feeds = { general: {}, sports: {} };
let savedMessages = [];

// ---------------- clock ----------------
setInterval(() => { document.getElementById('clock').textContent = new Date().toLocaleString(); }, 1000);

// ---------------- toast ----------------
function toast(msg, type = 'ok') {
    const t = document.createElement('div');
    t.className = `toast-msg ${type}`;
    const icons = { ok: 'bi-check-circle-fill', err: 'bi-x-circle-fill', info: 'bi-info-circle-fill' };
    const icon = document.createElement('i');
    icon.className = `bi ${icons[type] || icons.info}`;
    t.appendChild(icon);
    t.appendChild(document.createTextNode(' ' + msg));
    document.getElementById('toast-container').appendChild(t);
    setTimeout(() => t.remove(), 3500);
}

// ---------------- section navigation ----------------
function switchSection(name) {
    document.querySelectorAll('.section-tab-btn').forEach(b => b.classList.toggle('active', b.dataset.section === name));
    document.querySelectorAll('.section').forEach(s => s.classList.remove('active'));
    document.getElementById('section-' + name).classList.add('active');
    // Other tabs (brightness, feed timeout...) write the same config - pick up
    // their changes when opening Settings, unless there are unsaved edits.
    if (name === 'settings' && settingsGroups.length && !Object.keys(settingsChanges()).length) loadSettings();
}

function setConn(on) {
    document.getElementById('status-dot').className = 'dot ' + (on ? 'on' : 'off');
    document.getElementById('status-label').textContent = on ? 'Live' : 'Offline';
}

// ---------------- status + preview ----------------
function loadStatus() {
    fetch('/api/status').then(r => r.json()).then(data => {
        currentStatus = data;
        applyStatus(data);
        setConn(true);
    }).catch(() => setConn(false));
}

// Sliders sync from server on every 2s poll - without this guard, dragging
// the slider (or even having just clicked Apply and waiting on the round
// trip) would get silently overwritten by the next poll's stale value before
// the user had a chance to save it. "Dirty" means "don't let polling touch
// this until the user's own change has been sent."
let brightnessDirty = false;
let speedDirty = false;

function applyStatus(data) {
    const badge = document.getElementById('override-badge');
    const remainingWrap = document.getElementById('override-remaining-wrap');
    if (data.override_active) {
        badge.textContent = 'Override Active';
        badge.classList.add('active');
        remainingWrap.style.display = '';
        document.getElementById('override-remaining').textContent = (data.override_remaining || 0) + 's';
    } else {
        badge.textContent = 'Normal';
        badge.classList.remove('active');
        remainingWrap.style.display = 'none';
    }
    renderMatrixPreview(data);

    if (!brightnessDirty) {
        document.getElementById('brightness').value = data.brightness;
        document.getElementById('brightnessValue').textContent = data.brightness;
    }
    if (!speedDirty) {
        document.getElementById('scrollSpeed').value = data.scroll_speed;
        document.getElementById('speedValue').textContent = data.scroll_speed;
    }
}

let lastTicker = { events: [], news: [], sports: [] };

function loadTicker() {
    fetch('/api/ticker').then(r => r.json()).then(data => {
        lastTicker = data;
        if (data.updated) {
            const ago = Math.max(0, Math.floor(Date.now() / 1000 - data.updated));
            document.getElementById('ticker-updated').textContent =
                ago < 5 ? 'Updated just now' : `Updated ${ago}s ago`;
        }
        renderMatrixPreview(currentStatus);
    });
}

const _rowLastText = {};

function setRow(id, text) {
    // Rebuilding the element restarts its CSS scroll animation from the
    // beginning - previously this ran on every 2s status poll regardless of
    // whether anything changed, so the preview never got through one full
    // scroll before jumping back to the start. Only touch the DOM when the
    // text actually changed.
    if (_rowLastText[id] === text) return;
    _rowLastText[id] = text;

    const row = document.getElementById(id);
    row.innerHTML = '';
    const span = document.createElement('span');
    span.className = 'marquee';
    span.textContent = text;
    // Scale scroll duration to text length so a 10-word headline and a
    // 200-character joined ticker line both move at a comfortably readable
    // pace, rather than one fixed duration that's too fast for long text.
    const seconds = Math.max(10, Math.round(text.length / 9));
    span.style.animationDuration = seconds + 's';
    row.appendChild(span);
    // Short text doesn't need to scroll
    row.classList.toggle('short', text.length < 40);
}

function renderMatrixPreview(status) {
    const dateRow = document.getElementById('row-date');
    if (status.override_active && status.override_message) {
        dateRow.style.visibility = 'hidden';
        setRow('row-events', status.override_message);
        setRow('row-news', status.override_message);
        setRow('row-sports', status.override_message);
        return;
    }
    dateRow.style.visibility = 'visible';
    dateRow.textContent = new Date().toString().replace(/ GMT.*/, '');
    setRow('row-events', (lastTicker.events || []).join(' | ') || 'No events available');
    setRow('row-news', (lastTicker.news || []).join(' | ') || 'No general news available');
    setRow('row-sports', (lastTicker.sports || []).join(' | ') || 'No sports news available');
}

// ---------------- system stats ----------------
function loadSystemStats() {
    fetch('/api/system-stats').then(r => r.json()).then(data => {
        document.getElementById('uptime').textContent = data.uptime || 'N/A';
        document.getElementById('cpuTemp').textContent = data.cpu_temp ? data.cpu_temp + '°C' : 'N/A';
    }).catch(() => {});
}

// ---------------- display controls ----------------
function applySettings() {
    const brightness = parseInt(document.getElementById('brightness').value);
    const speed = parseFloat(document.getElementById('scrollSpeed').value);
    Promise.all([
        fetch('/api/brightness', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ brightness }) }),
        fetch('/api/scroll-speed', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ speed }) })
    ]).then(() => {
        brightnessDirty = false;
        speedDirty = false;
        toast('Settings applied');
        loadStatus();
    }).catch(() => toast('Error applying settings', 'err'));
}

// ---------------- override ----------------
function sendOverride() {
    const message = document.getElementById('overrideMessage').value.trim();
    const duration = parseInt(document.getElementById('overrideDuration').value) || 60;
    if (!message) { toast('Enter a message first', 'err'); return; }
    fetch('/api/override', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ message, duration })
    }).then(r => r.json()).then(data => {
        if (data.success) {
            toast('Override sent');
            document.getElementById('overrideMessage').value = '';
            loadStatus();
        } else {
            toast('Error: ' + (data.error || 'unknown'), 'err');
        }
    }).catch(() => toast('Error sending message', 'err'));
}

function clearOverride() {
    fetch('/api/override/clear', { method: 'POST' })
        .then(r => r.json())
        .then(data => { if (data.success) { toast('Override cleared'); loadStatus(); } })
        .catch(() => toast('Error clearing override', 'err'));
}

// ---------------- colors ----------------
function loadColors() {
    fetch('/api/config').then(r => r.json()).then(config => renderColorSettings(config.colors || {}));
}

function rgbToHex(r, g, b) {
    return '#' + [r, g, b].map(x => x.toString(16).padStart(2, '0')).join('');
}
function hexToRgb(hex) {
    const m = /^#?([a-f\d]{2})([a-f\d]{2})([a-f\d]{2})$/i.exec(hex);
    return m ? [parseInt(m[1], 16), parseInt(m[2], 16), parseInt(m[3], 16)] : null;
}

function renderColorSettings(colors) {
    const container = document.getElementById('colorSettings');
    container.innerHTML = '';
    Object.entries(colors).forEach(([key, rgb]) => {
        const item = document.createElement('div');
        item.className = 'color-item';
        const label = document.createElement('label');
        label.textContent = key;
        const input = document.createElement('input');
        input.type = 'color';
        input.value = rgbToHex(rgb[0], rgb[1], rgb[2]);
        input.dataset.key = key;
        item.appendChild(label);
        item.appendChild(input);
        container.appendChild(item);
    });
}

function saveColors() {
    const colors = {};
    document.querySelectorAll('#colorSettings input').forEach(input => {
        const rgb = hexToRgb(input.value);
        if (rgb) colors[input.dataset.key] = rgb;
    });
    fetch('/api/config', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ colors })
    }).then(r => r.json()).then(data => {
        if (data.success) toast('Colors saved — updates within a second');
        else toast('Error saving colors', 'err');
    }).catch(() => toast('Error saving colors', 'err'));
}

// ---------------- feeds ----------------
let feedHealth = { general: {}, sports: {} };

function loadFeeds() {
    fetch('/api/feeds').then(r => r.json()).then(data => {
        feeds = data;
        renderFeeds('general');
        renderFeeds('sports');
    });
}

function loadFeedHealth() {
    fetch('/api/feed-health').then(r => r.json()).then(data => {
        feedHealth = data;
        renderFeeds('general');
        renderFeeds('sports');
    }).catch(() => {});
}

function loadFeedTimeout() {
    fetch('/api/config').then(r => r.json()).then(config => {
        const t = (config.network && config.network.feed_timeout) || 5;
        document.getElementById('feedTimeout').value = t;
        document.getElementById('feedTimeoutValue').textContent = t;
    });
}

function saveFeedTimeout() {
    const timeout = parseInt(document.getElementById('feedTimeout').value) || 5;
    fetch('/api/config', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ network: { feed_timeout: timeout } })
    }).then(r => r.json()).then(data => {
        toast(data.success ? 'Feed timeout saved' : 'Error saving', data.success ? 'ok' : 'err');
    }).catch(() => toast('Error saving', 'err'));
}

function switchTab(tabName) {
    document.querySelectorAll('.tab-btn').forEach(b => b.classList.toggle('active', b.dataset.tab === tabName));
    document.querySelectorAll('.tab-content').forEach(c => c.classList.remove('active'));
    document.getElementById(`${tabName}-tab`).classList.add('active');
    renderFeeds(tabName);
}

function feedHealthTitle(stat) {
    if (!stat) return 'Not checked yet';
    const when = stat.checked ? new Date(stat.checked * 1000).toLocaleTimeString() : 'unknown time';
    if (stat.ok) return `Up — ${stat.count} headline(s) in ${stat.elapsed}s (checked ${when})`;
    return `Down — ${stat.error || 'unknown error'} (checked ${when})`;
}

function renderFeeds(type) {
    const container = document.getElementById(`${type}-feeds`);
    if (!container) return;
    container.innerHTML = '';

    const entries = Object.entries(feeds[type] || {});
    if (!entries.length) {
        const hint = document.createElement('div');
        hint.className = 'empty-hint';
        hint.textContent = 'No feeds configured.';
        container.appendChild(hint);
    }

    entries.forEach(([name, url]) => {
        const item = document.createElement('div');
        item.className = 'feed-item';

        const stat = (feedHealth[type] || {})[name];
        const dot = document.createElement('span');
        dot.className = 'feed-health-dot' + (stat ? (stat.ok ? ' up' : ' down') : '');
        dot.title = feedHealthTitle(stat);

        const nameInput = document.createElement('input');
        nameInput.type = 'text'; nameInput.value = name; nameInput.placeholder = 'Name';
        nameInput.className = 'feed-name'; nameInput.dataset.original = name;

        const urlInput = document.createElement('input');
        urlInput.type = 'url'; urlInput.value = url; urlInput.placeholder = 'URL'; urlInput.className = 'feed-url';

        const remove = document.createElement('span');
        remove.className = 'remove-feed';
        remove.innerHTML = '&times;';
        remove.addEventListener('click', () => { delete feeds[type][name]; renderFeeds(type); });

        item.appendChild(dot);
        item.appendChild(nameInput);
        item.appendChild(urlInput);
        item.appendChild(remove);
        container.appendChild(item);
    });
}

function addFeed(type) {
    if (!feeds[type]) feeds[type] = {};
    const newName = `feed${Object.keys(feeds[type]).length + 1}`;
    feeds[type][newName] = '';
    renderFeeds(type);
}

function saveFeeds() {
    ['general', 'sports'].forEach(type => {
        const container = document.getElementById(`${type}-feeds`);
        if (!container) return;
        const newFeeds = {};
        container.querySelectorAll('.feed-item').forEach(item => {
            const name = item.querySelector('.feed-name').value.trim();
            const url = item.querySelector('.feed-url').value.trim();
            if (name && url) newFeeds[name] = url;
        });
        feeds[type] = newFeeds;
    });

    fetch('/api/feeds/general', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(feeds.general) })
        .then(() => fetch('/api/feeds/sports', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(feeds.sports) }))
        .then(() => toast('Feeds saved'))
        .catch(() => toast('Error saving feeds', 'err'));
}

function testFeeds() {
    toast('Testing feed connections…', 'info');
    fetch('/api/test-feeds', { method: 'POST' }).then(r => r.json()).then(results => {
        const entries = Object.entries(results);
        const ok = entries.filter(([, working]) => working).length;
        toast(`${ok}/${entries.length} feeds reachable`, ok === entries.length ? 'ok' : 'info');
    }).catch(() => toast('Feed test failed', 'err'));
}

// ---------------- calendar ----------------
function refreshCalendar() {
    fetch('/api/calendar/refresh', { method: 'POST' }).then(r => r.json()).then(data => {
        toast(data.success ? 'Calendar refresh requested' : (data.error || 'Failed'), data.success ? 'ok' : 'err');
    }).catch(() => toast('Refresh failed', 'err'));
}

// ---------------- saved messages ----------------
function loadSavedMessages() {
    fetch('/api/messages').then(r => r.json()).then(messages => { savedMessages = messages; renderSavedMessages(); });
}

function renderSavedMessages() {
    const container = document.getElementById('savedMessages');
    container.innerHTML = '';
    if (!savedMessages.length) {
        const hint = document.createElement('div');
        hint.className = 'empty-hint';
        hint.textContent = 'No saved messages yet.';
        container.appendChild(hint);
        return;
    }
    savedMessages.forEach(message => {
        const item = document.createElement('div');
        item.className = 'message-item';

        const text = document.createElement('span');
        text.className = 'message-text';
        text.textContent = message.text;
        text.title = message.text;

        const actions = document.createElement('div');
        actions.className = 'message-actions';

        const useBtn = document.createElement('button');
        useBtn.className = 'icon-btn'; useBtn.title = 'Use this message';
        useBtn.innerHTML = '<i class="bi bi-arrow-up-right-square"></i>';
        useBtn.addEventListener('click', () => {
            document.getElementById('overrideMessage').value = message.text;
            toast('Message ready to send');
        });

        const delBtn = document.createElement('button');
        delBtn.className = 'icon-btn danger'; delBtn.title = 'Delete';
        delBtn.innerHTML = '<i class="bi bi-trash"></i>';
        delBtn.addEventListener('click', () => {
            fetch(`/api/messages/${message.id}`, { method: 'DELETE' })
                .then(() => { loadSavedMessages(); toast('Message deleted'); });
        });

        actions.appendChild(useBtn);
        actions.appendChild(delBtn);
        item.appendChild(text);
        item.appendChild(actions);
        container.appendChild(item);
    });
}

function saveMessage() {
    const input = document.getElementById('newMessage');
    const text = input.value.trim();
    if (!text) return;
    fetch('/api/messages', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ text }) })
        .then(r => r.json())
        .then(data => { if (data.success) { input.value = ''; loadSavedMessages(); toast('Message saved'); } });
}

// ---------------- system actions ----------------
function restartDisplay() {
    if (!confirm('Restart the display service? The screen will go blank for a few seconds.')) return;
    fetch('/api/restart-display', { method: 'POST' }).then(() => toast('Display restarting…'));
}

function shutdownPi() {
    if (!confirm('Shut down the Raspberry Pi? You will need physical access to power it back on.')) return;
    fetch('/api/shutdown', { method: 'POST' }).then(() => toast('Shutting down…'));
}

// ---------------- settings ----------------
let settingsGroups = [];
let settingsOriginal = {};   // key -> value as loaded from the server

function settingToInputValue(field, value) {
    if (field.type === 'list') return (value || []).join(', ');
    return value === null || value === undefined ? '' : String(value);
}

function loadSettings() {
    return fetch('/api/settings').then(r => r.json()).then(data => {
        settingsGroups = data.groups;
        settingsOriginal = {};
        settingsGroups.forEach(g => g.fields.forEach(f => {
            settingsOriginal[f.key] = settingToInputValue(f, f.value);
        }));
        document.getElementById('configPath').textContent = data.config_path;
        document.getElementById('rawConfig').textContent = JSON.stringify(data.config, null, 2);
        renderSettings();
    }).catch(() => toast('Could not load settings', 'err'));
}

function renderSettings() {
    const container = document.getElementById('settingsGroups');
    container.innerHTML = '';
    settingsGroups.forEach(group => {
        const card = document.createElement('div');
        card.className = 'card';
        const head = document.createElement('div');
        head.className = 'card-head';
        const h2 = document.createElement('h2');
        const icon = document.createElement('i');
        icon.className = 'bi ' + group.icon;
        h2.appendChild(icon);
        h2.appendChild(document.createTextNode(' ' + group.title));
        head.appendChild(h2);
        card.appendChild(head);

        group.fields.forEach(field => card.appendChild(renderSettingRow(field)));
        container.appendChild(card);
    });
    updateSettingsDirty();
}

function renderSettingRow(field) {
    const row = document.createElement('div');
    row.className = 'setting-row' + (['path', 'list'].includes(field.type) ? ' wide' : '');
    row.dataset.key = field.key;

    const label = document.createElement('label');
    label.className = 'setting-label';
    label.htmlFor = 'set-' + field.key;
    label.appendChild(document.createTextNode(field.label));
    if (field.restart) {
        const tag = document.createElement('span');
        tag.className = 'restart-tag';
        tag.innerHTML = '<i class="bi bi-arrow-repeat"></i> restart';
        tag.title = 'Takes effect after the display restarts';
        label.appendChild(tag);
    }
    row.appendChild(label);

    let input;
    if (field.type === 'select') {
        input = document.createElement('select');
        field.options.forEach(opt => {
            const o = document.createElement('option');
            o.value = String(opt);
            o.textContent = opt === '' ? '(none)' : String(opt);
            input.appendChild(o);
        });
    } else {
        input = document.createElement('input');
        input.className = 'text-input';
        if (field.type === 'int' || field.type === 'float') {
            input.type = 'number';
            input.min = field.min;
            input.max = field.max;
            input.step = field.type === 'int' ? 1 : (field.step || 'any');
        } else {
            input.type = 'text';
            input.spellcheck = false;
        }
    }
    input.id = 'set-' + field.key;
    input.value = settingsOriginal[field.key];
    input.addEventListener('input', updateSettingsDirty);
    input.addEventListener('change', updateSettingsDirty);
    row.appendChild(input);

    if (field.help) {
        const help = document.createElement('div');
        help.className = 'setting-help';
        help.textContent = field.help;
        row.appendChild(help);
    }
    const err = document.createElement('div');
    err.className = 'setting-error';
    row.appendChild(err);
    return row;
}

function settingsChanges() {
    const changes = {};
    document.querySelectorAll('#settingsGroups .setting-row').forEach(row => {
        const key = row.dataset.key;
        const value = row.querySelector('input, select').value;
        const dirty = value !== settingsOriginal[key];
        row.classList.toggle('dirty', dirty);
        if (dirty) changes[key] = value;
    });
    return changes;
}

function updateSettingsDirty() {
    const any = Object.keys(settingsChanges()).length > 0;
    document.getElementById('saveSettingsBtn').disabled = !any;
    document.getElementById('revertSettingsBtn').disabled = !any;
}

function clearSettingErrors() {
    document.querySelectorAll('#settingsGroups .setting-row').forEach(row => {
        row.classList.remove('invalid');
        row.querySelector('.setting-error').textContent = '';
    });
}

function saveSettings() {
    const values = settingsChanges();
    if (!Object.keys(values).length) return;
    clearSettingErrors();
    const btn = document.getElementById('saveSettingsBtn');
    btn.disabled = true;
    fetch('/api/settings', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ values }) })
        .then(r => r.json())
        .then(data => {
            if (data.success) {
                toast(data.changed.length ? `Saved ${data.changed.length} setting(s)` : 'Nothing changed');
                document.getElementById('restartBanner').style.display = data.restart_needed ? '' : 'none';
                loadSettings();
                loadStatus();
                loadFeedTimeout();
                return;
            }
            if (data.errors) {
                Object.entries(data.errors).forEach(([key, msg]) => {
                    const row = document.querySelector(`#settingsGroups .setting-row[data-key="${CSS.escape(key)}"]`);
                    if (row) { row.classList.add('invalid'); row.querySelector('.setting-error').textContent = msg; }
                });
                toast('Fix the highlighted settings - nothing was saved', 'err');
            } else {
                toast(data.error || 'Save failed', 'err');
            }
            updateSettingsDirty();
        })
        .catch(() => { toast('Save failed', 'err'); updateSettingsDirty(); });
}

function revertSettings() {
    clearSettingErrors();
    renderSettings();
}

function restartDisplayNow() {
    fetch('/api/restart-display', { method: 'POST' }).then(r => r.json()).then(data => {
        if (data.success) {
            toast('Display restarting…');
            document.getElementById('restartBanner').style.display = 'none';
        } else {
            toast(data.error || 'Restart failed', 'err');
        }
    });
}

// ---------------- init ----------------
document.addEventListener('DOMContentLoaded', () => {
    loadStatus();
    loadTicker();
    loadFeeds();
    loadColors();
    loadSavedMessages();
    loadSystemStats();
    loadFeedHealth();
    loadFeedTimeout();
    loadSettings();

    setInterval(loadStatus, 2000);
    setInterval(loadTicker, 15000);
    setInterval(loadSystemStats, 30000);
    setInterval(loadFeedHealth, 30000);

    document.getElementById('brightness').addEventListener('input', e => {
        brightnessDirty = true;
        document.getElementById('brightnessValue').textContent = e.target.value;
    });
    document.getElementById('scrollSpeed').addEventListener('input', e => {
        speedDirty = true;
        document.getElementById('speedValue').textContent = e.target.value;
    });

    document.getElementById('applySettingsBtn').addEventListener('click', applySettings);
    document.getElementById('sendOverrideBtn').addEventListener('click', sendOverride);
    document.getElementById('clearOverrideBtn').addEventListener('click', clearOverride);
    document.getElementById('saveColorsBtn').addEventListener('click', saveColors);
    document.getElementById('saveMessageBtn').addEventListener('click', saveMessage);
    document.getElementById('testFeedsBtn').addEventListener('click', testFeeds);
    document.getElementById('saveFeedsBtn').addEventListener('click', saveFeeds);
    document.getElementById('saveFeedTimeoutBtn').addEventListener('click', saveFeedTimeout);
    document.getElementById('feedTimeout').addEventListener('input', e => {
        document.getElementById('feedTimeoutValue').textContent = e.target.value;
    });
    document.getElementById('refreshCalendarBtn').addEventListener('click', refreshCalendar);
    document.getElementById('restartDisplayBtn').addEventListener('click', restartDisplay);
    document.getElementById('shutdownBtn').addEventListener('click', shutdownPi);

    document.getElementById('saveSettingsBtn').addEventListener('click', saveSettings);
    document.getElementById('revertSettingsBtn').addEventListener('click', revertSettings);
    document.getElementById('restartNowBtn').addEventListener('click', restartDisplayNow);

    document.querySelectorAll('.section-tab-btn').forEach(btn => {
        btn.addEventListener('click', () => switchSection(btn.dataset.section));
    });
    // /settings redirects to /#settings - open that tab directly.
    const hashSection = location.hash.slice(1);
    if (hashSection && document.getElementById('section-' + hashSection)) switchSection(hashSection);
    document.querySelectorAll('.tab-btn').forEach(btn => {
        btn.addEventListener('click', () => switchTab(btn.dataset.tab));
    });
    document.querySelectorAll('[data-add-feed]').forEach(btn => {
        btn.addEventListener('click', () => addFeed(btn.dataset.addFeed));
    });

    document.getElementById('newMessage').addEventListener('keydown', e => {
        if (e.key === 'Enter') saveMessage();
    });
});
