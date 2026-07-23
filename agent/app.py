#!/usr/bin/env python3
"""
Server Monitoring Dashboard
----------------------------
Lightweight Flask + psutil dashboard for Linux servers.
Serves a single-page web UI and a JSON API polled every few seconds.

Run:
    python3 app.py            # dev server on 0.0.0.0:5000
    gunicorn -w 2 -b 0.0.0.0:5000 app:app   # production
"""

import fnmatch
import json
import os
import platform
import re
import shutil
import socket
import sqlite3
import stat as stat_mod
import subprocess
import threading
import time
from collections import deque
from datetime import datetime, timedelta

import psutil

# When running in a container with the host's /proc bind-mounted somewhere
# other than /proc (see docker-compose.yml), point psutil at it so CPU/
# memory/process stats reflect the HOST, not just this container.
if os.environ.get("PROCFS_PATH") and hasattr(psutil, "PROCFS_PATH"):
    psutil.PROCFS_PATH = os.environ["PROCFS_PATH"]
from flask import Flask, jsonify, render_template, request
from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

IS_POSIX = os.name == "posix"
if IS_POSIX:
    import grp
    import pwd

app = Flask(__name__)

# ---------------------------------------------------------------------------
# Filesystem activity monitoring: create / delete / modify / move, plus
# permission (chmod) and ownership (chown) changes detected by diffing a
# stat cache. Configure the watched directory with MONITOR_WATCH_DIR.
# Pick a specific, bounded directory rather than "/" - watching huge trees
# is slow to index on startup and noisy in the event log.
# ---------------------------------------------------------------------------
WATCH_DIR = os.environ.get("MONITOR_WATCH_DIR", os.path.expanduser("~"))
stat_cache = {}  # path -> (mode, uid, gid)

# Paths matching any of these glob patterns are skipped entirely - never
# scanned, never watched, never logged. These are near-universal sources of
# noise (browser caches, VCS internals, build artifacts). Add more via
# MONITOR_IGNORE as a comma-separated list of extra glob patterns.
DEFAULT_IGNORE_PATTERNS = [
    "*/.cache/*",
    "*/cache2/*",
    "*/Cache/*",
    "*/Code Cache/*",
    "*/.mozilla/*/cache2/*",
    "*/snap/*/common/.cache/*",
    "*/.git/*",
    "*/node_modules/*",
    "*/__pycache__/*",
    "*/.local/share/Trash/*",
    "*/venv/*",
    "*.tmp",
    "*.swp",
    "*.log",
]
_extra_ignores = [p.strip() for p in os.environ.get("MONITOR_IGNORE", "").split(",") if p.strip()]
IGNORE_PATTERNS = DEFAULT_IGNORE_PATTERNS + _extra_ignores


def is_ignored(path):
    return any(fnmatch.fnmatch(path, pat) for pat in IGNORE_PATTERNS)


# ---------------------------------------------------------------------------
# Persistent event store (SQLite). Every filesystem and security event is
# written here so it survives restarts and can be queried by date range /
# type / free-text - not just tailed live. In-memory deques (below) still
# exist alongside this purely so the live "last few seconds" panels don't
# need to hit the database on every 2-3s poll.
# ---------------------------------------------------------------------------
DB_PATH = os.environ.get("MONITOR_DB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "events.db"))
# The database lives inside the watched tree by default (same folder as app.py).
# Without this, every write to it would be logged as a filesystem event, which
# would trigger another write, which would get logged again - an infinite
# feedback loop. Glob-ignore the db file and its -journal/-wal/-shm sidecars.
IGNORE_PATTERNS.append(DB_PATH + "*")
RETENTION_DAYS = float(os.environ.get("MONITOR_RETENTION_DAYS", "7"))
_db_lock = threading.Lock()
_db_conn = None


def db():
    global _db_conn
    if _db_conn is None:
        _db_conn = sqlite3.connect(DB_PATH, check_same_thread=False)
        _db_conn.execute("""
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                category TEXT NOT NULL,
                type TEXT NOT NULL,
                path TEXT,
                detail TEXT
            )
        """)
        _db_conn.execute("CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts)")
        _db_conn.execute("CREATE INDEX IF NOT EXISTS idx_events_category ON events(category)")
        _db_conn.commit()
    return _db_conn


MAX_LIVE_EVENTS = 200
fs_events = deque(maxlen=MAX_LIVE_EVENTS)
fs_events_lock = threading.Lock()
security_events = deque(maxlen=MAX_LIVE_EVENTS)
security_events_lock = threading.Lock()


def record_event(category, event_type, path="", detail=""):
    """Single entry point for every event: writes to SQLite (durable, filterable,
    7-day+ history) and to the matching in-memory deque (fast live tail)."""
    now = time.time()
    with _db_lock:
        conn = db()
        conn.execute(
            "INSERT INTO events (ts, category, type, path, detail) VALUES (?, ?, ?, ?, ?)",
            (now, category, event_type, path, detail),
        )
        conn.commit()

    entry = {
        "ts": now,
        "time": datetime.fromtimestamp(now).strftime("%H:%M:%S"),
        "type": event_type,
        "path": path,
        "detail": detail,
    }
    if category == "file":
        with fs_events_lock:
            fs_events.appendleft(entry)
    elif category == "security":
        with security_events_lock:
            security_events.appendleft(entry)


def query_events(category="all", event_type="all", q=None, since_ts=None, limit=500):
    """Filtered, paginated query against the durable event store."""
    limit = max(1, min(int(limit), 2000))
    clauses, params = [], []
    if category and category != "all":
        clauses.append("category = ?")
        params.append(category)
    if event_type and event_type != "all":
        clauses.append("type = ?")
        params.append(event_type)
    if q:
        clauses.append("(path LIKE ? OR detail LIKE ?)")
        like = f"%{q}%"
        params.extend([like, like])
    if since_ts is not None:
        clauses.append("ts >= ?")
        params.append(since_ts)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    sql = f"SELECT ts, category, type, path, detail FROM events {where} ORDER BY ts DESC LIMIT ?"
    params.append(limit)
    with _db_lock:
        rows = db().execute(sql, params).fetchall()
    return [
        {
            "ts": r[0],
            "time": datetime.fromtimestamp(r[0]).strftime("%Y-%m-%d %H:%M:%S"),
            "category": r[1],
            "type": r[2],
            "path": r[3],
            "detail": r[4],
        }
        for r in rows
    ]


def distinct_event_types():
    with _db_lock:
        rows = db().execute("SELECT DISTINCT category, type FROM events ORDER BY category, type").fetchall()
    return [{"category": r[0], "type": r[1]} for r in rows]


def prune_old_events():
    cutoff = time.time() - RETENTION_DAYS * 86400
    with _db_lock:
        conn = db()
        conn.execute("DELETE FROM events WHERE ts < ?", (cutoff,))
        conn.commit()


def retention_loop():
    while True:
        try:
            prune_old_events()
        except sqlite3.Error:
            pass
        time.sleep(3600)  # prune hourly - cheap, no need to run more often


def resolve_user(uid):
    if not IS_POSIX:
        return str(uid)
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return str(uid)


def resolve_group(gid):
    if not IS_POSIX:
        return str(gid)
    try:
        return grp.getgrgid(gid).gr_name
    except KeyError:
        return str(gid)


def snapshot_stat(path):
    try:
        st = os.stat(path)
        return (stat_mod.S_IMODE(st.st_mode), st.st_uid, st.st_gid)
    except (FileNotFoundError, PermissionError, OSError):
        return None


def log_fs_event(event_type, path, detail=""):
    record_event("file", event_type, path, detail)


class ChangeHandler(FileSystemEventHandler):
    def on_created(self, event):
        if is_ignored(event.src_path):
            return
        snap = snapshot_stat(event.src_path)
        detail = ""
        if snap:
            stat_cache[event.src_path] = snap
            mode, uid, gid = snap
            detail = f"owner {resolve_user(uid)}:{resolve_group(gid)}, mode {oct(mode)}"
        kind = "directory" if event.is_directory else "file"
        log_fs_event("created", event.src_path, f"{kind} · {detail}" if detail else kind)

    def on_deleted(self, event):
        if is_ignored(event.src_path):
            return
        stat_cache.pop(event.src_path, None)
        kind = "directory" if event.is_directory else "file"
        log_fs_event("deleted", event.src_path, kind)

    def on_moved(self, event):
        if is_ignored(event.src_path) and is_ignored(event.dest_path):
            return
        stat_cache.pop(event.src_path, None)
        snap = snapshot_stat(event.dest_path)
        if snap:
            stat_cache[event.dest_path] = snap
        log_fs_event("moved", event.dest_path, f"from {event.src_path}")

    def on_modified(self, event):
        if event.is_directory:
            return  # directory "modified" fires on every child change - too noisy
        if is_ignored(event.src_path):
            return
        snap = snapshot_stat(event.src_path)
        if snap is None:
            return
        mode, uid, gid = snap
        old = stat_cache.get(event.src_path)
        stat_cache[event.src_path] = snap
        if old is None:
            log_fs_event("modified", event.src_path)
            return
        old_mode, old_uid, old_gid = old
        logged = False
        if IS_POSIX:
            if old_mode != mode:
                log_fs_event("permission", event.src_path, f"{oct(old_mode)} → {oct(mode)}")
                logged = True
            if old_uid != uid or old_gid != gid:
                log_fs_event(
                    "ownership", event.src_path,
                    f"{resolve_user(old_uid)}:{resolve_group(old_gid)} → {resolve_user(uid)}:{resolve_group(gid)}"
                )
                logged = True
        if not logged:
            log_fs_event("modified", event.src_path)


# ---------------------------------------------------------------------------
# Security event monitoring: SSH logins, sudo usage, and account changes.
# On Linux (Ubuntu/Fedora both use systemd) this tails `journalctl -f` and
# classifies lines by syslog identifier + message pattern. On Windows it
# polls the Security event log via pywin32 for logon and account-change
# events. Either path is best-effort: if the underlying log source isn't
# available, a single "watcher_status" event explains why instead of the
# thread crashing silently.
# ---------------------------------------------------------------------------
SSH_FAILED_RE = re.compile(r"Failed password for (?:invalid user )?(?P<user>\S+) from (?P<ip>\S+)")
SSH_ACCEPTED_RE = re.compile(r"Accepted (?:password|publickey) for (?P<user>\S+) from (?P<ip>\S+)")
SUDO_COMMAND_RE = re.compile(r"(?P<user>\S+)\s*:.*COMMAND=(?P<command>.+)")
SUDO_FAIL_RE = re.compile(r"authentication failure.*user=(?P<user>\S+)")
ACCOUNT_IDENTIFIERS = {"useradd", "userdel", "usermod", "passwd", "groupadd", "groupdel", "gpasswd"}


def classify_journal_line(identifier, message):
    """Return (event_type, detail) for a journal line, or (None, None) if uninteresting."""
    if identifier in ("sshd",):
        m = SSH_FAILED_RE.search(message)
        if m:
            return "ssh_failed_login", f"user={m.group('user')} from {m.group('ip')}"
        m = SSH_ACCEPTED_RE.search(message)
        if m:
            return "ssh_login_success", f"user={m.group('user')} from {m.group('ip')}"
    if identifier == "sudo":
        m = SUDO_FAIL_RE.search(message)
        if m:
            return "sudo_failed", message
        m = SUDO_COMMAND_RE.search(message)
        if m:
            return "sudo_command", f"{m.group('user')} ran: {m.group('command')}"
    if identifier in ACCOUNT_IDENTIFIERS:
        return "account_change", f"{identifier}: {message}"
    return None, None


def journal_watcher_loop():
    if not shutil.which("journalctl"):
        record_event("security", "watcher_status", "",
                      "journalctl not found - security event monitoring unavailable on this host")
        return
    try:
        proc = subprocess.Popen(
            ["journalctl", "-f", "-o", "json", "--no-pager"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1,
        )
    except OSError as e:
        record_event("security", "watcher_status", "", f"failed to start journalctl: {e}")
        return

    for line in proc.stdout:
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        message = entry.get("MESSAGE", "")
        if not isinstance(message, str):
            continue  # binary/non-utf8 payload, skip
        identifier = entry.get("SYSLOG_IDENTIFIER") or entry.get("_COMM", "")
        event_type, detail = classify_journal_line(identifier, message)
        if event_type:
            record_event("security", event_type, "", detail)


def windows_security_watcher_loop():
    try:
        import win32evtlog
    except ImportError:
        record_event("security", "watcher_status", "",
                      "pywin32 not installed - run 'pip install pywin32' to enable Windows security event monitoring")
        return

    EVENT_MAP = {
        4624: ("windows_logon_success", "logon success"),
        4625: ("windows_logon_failed", "logon failed"),
        4720: ("account_change", "user account created"),
        4726: ("account_change", "user account deleted"),
        4732: ("account_change", "member added to security-enabled group"),
        4735: ("account_change", "security-enabled group changed"),
        4740: ("account_change", "account locked out"),
    }
    flags = win32evtlog.EVENTLOG_SEQUENTIAL_READ | win32evtlog.EVENTLOG_FORWARDS_READ
    seen_records = set()
    try:
        hand = win32evtlog.OpenEventLog(None, "Security")
    except Exception as e:  # pywin32 raises its own error types
        record_event("security", "watcher_status", "", f"could not open Windows Security log: {e}")
        return

    while True:
        try:
            events = win32evtlog.ReadEventLog(hand, flags, 0)
        except Exception:
            time.sleep(5)
            continue
        for ev in events:
            if ev.RecordNumber in seen_records:
                continue
            seen_records.add(ev.RecordNumber)
            eid = ev.EventID & 0xFFFF
            mapped = EVENT_MAP.get(eid)
            if not mapped:
                continue
            event_type, label = mapped
            inserts = " | ".join(s for s in (ev.StringInserts or []) if s)
            record_event("security", event_type, "", f"{label}: {inserts}" if inserts else label)
        if len(seen_records) > 5000:
            seen_records.clear()  # crude cap so this doesn't grow forever
        time.sleep(5)


_security_watcher_started = False
_security_watcher_lock = threading.Lock()


def ensure_security_watcher():
    global _security_watcher_started
    with _security_watcher_lock:
        if _security_watcher_started:
            return
        target = journal_watcher_loop if IS_POSIX else windows_security_watcher_loop
        t = threading.Thread(target=target, daemon=True)
        t.start()
        _security_watcher_started = True


def start_watcher():
    """Build an initial stat cache, then watch WATCH_DIR for changes in a background thread."""
    for root, dirs, files in os.walk(WATCH_DIR):
        dirs[:] = [d for d in dirs if not is_ignored(os.path.join(root, d) + "/")]
        for name in files:
            p = os.path.join(root, name)
            if is_ignored(p):
                continue
            snap = snapshot_stat(p)
            if snap:
                stat_cache[p] = snap

    observer = Observer()
    observer.schedule(ChangeHandler(), WATCH_DIR, recursive=True)
    observer.daemon = True
    observer.start()
    return observer


_watcher_started = False
_watcher_lock = threading.Lock()


def ensure_watcher():
    global _watcher_started
    with _watcher_lock:
        if not _watcher_started:
            try:
                start_watcher()
                _watcher_started = True
            except OSError:
                # e.g. inotify watch limit reached - surface this via the API instead of crashing
                pass

# ---------------------------------------------------------------------------
# Rolling history so the dashboard can draw sparklines without a database.
# Each deque holds the last N samples (default: 120 samples).
# ---------------------------------------------------------------------------
HISTORY_LEN = 120
history = {
    "cpu": deque(maxlen=HISTORY_LEN),
    "mem": deque(maxlen=HISTORY_LEN),
    "net_sent": deque(maxlen=HISTORY_LEN),
    "net_recv": deque(maxlen=HISTORY_LEN),
    "disk_read": deque(maxlen=HISTORY_LEN),
    "disk_write": deque(maxlen=HISTORY_LEN),
}

_last_net = psutil.net_io_counters()
_last_disk = psutil.disk_io_counters()
_last_sample_time = time.time()

BOOT_TIME = psutil.boot_time()


def bytes_fmt(n):
    """Human readable bytes."""
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if abs(n) < 1024.0:
            return f"{n:3.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} PB"


def collect_metrics():
    """Gather a fresh snapshot of system metrics."""
    global _last_net, _last_disk, _last_sample_time

    now = time.time()
    elapsed = max(now - _last_sample_time, 1e-6)

    # --- CPU -----------------------------------------------------------
    cpu_percent = psutil.cpu_percent(interval=0.3)
    per_cpu = psutil.cpu_percent(interval=None, percpu=True)
    if hasattr(os, "getloadavg"):
        load1, load5, load15 = os.getloadavg()
    else:
        load1 = load5 = load15 = None  # not available on Windows
    cpu_count = psutil.cpu_count(logical=True)

    # --- Memory ----------------------------------------------------------
    vm = psutil.virtual_memory()
    swap = psutil.swap_memory()

    # --- Disk usage (all mounted physical partitions) ---------------------
    partitions = []
    for p in psutil.disk_partitions(all=False):
        try:
            usage = psutil.disk_usage(p.mountpoint)
        except PermissionError:
            continue
        partitions.append({
            "device": p.device,
            "mountpoint": p.mountpoint,
            "fstype": p.fstype,
            "total": usage.total,
            "used": usage.used,
            "percent": usage.percent,
            "total_h": bytes_fmt(usage.total),
            "used_h": bytes_fmt(usage.used),
        })

    # --- Disk IO rate ------------------------------------------------------
    disk_io = psutil.disk_io_counters()
    read_rate = (disk_io.read_bytes - _last_disk.read_bytes) / elapsed
    write_rate = (disk_io.write_bytes - _last_disk.write_bytes) / elapsed
    _last_disk = disk_io

    # --- Network IO rate -----------------------------------------------
    net_io = psutil.net_io_counters()
    sent_rate = (net_io.bytes_sent - _last_net.bytes_sent) / elapsed
    recv_rate = (net_io.bytes_recv - _last_net.bytes_recv) / elapsed
    _last_net = net_io
    _last_sample_time = now

    # --- Processes (top 8 by CPU) ---------------------------------------
    procs = []
    for p in psutil.process_iter(["pid", "name", "username", "cpu_percent", "memory_percent"]):
        try:
            procs.append(p.info)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    top_cpu = sorted(procs, key=lambda x: x.get("cpu_percent") or 0, reverse=True)[:8]

    # --- Uptime ------------------------------------------------------------
    uptime_seconds = now - BOOT_TIME
    uptime_str = str(timedelta(seconds=int(uptime_seconds)))

    # --- Temperature (best-effort; not all VMs/hypervisors expose this) ---
    temps = {}
    try:
        raw = psutil.sensors_temperatures()
        for name, entries in raw.items():
            if entries:
                temps[name] = entries[0].current
    except (AttributeError, OSError):
        pass

    # --- Network connection count ------------------------------------------
    try:
        conn_count = len(psutil.net_connections(kind="inet"))
    except (psutil.AccessDenied, PermissionError):
        conn_count = None

    snapshot = {
        "hostname": socket.gethostname(),
        "platform": platform.system(),  # "Linux", "Windows", "Darwin"
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "uptime": uptime_str,
        "cpu": {
            "percent": cpu_percent,
            "per_core": per_cpu,
            "count": cpu_count,
            "load1": round(load1, 2) if load1 is not None else None,
            "load5": round(load5, 2) if load5 is not None else None,
            "load15": round(load15, 2) if load15 is not None else None,
        },
        "memory": {
            "total": vm.total,
            "used": vm.used,
            "available": vm.available,
            "percent": vm.percent,
            "total_h": bytes_fmt(vm.total),
            "used_h": bytes_fmt(vm.used),
            "swap_total": swap.total,
            "swap_used": swap.used,
            "swap_percent": swap.percent,
        },
        "disks": partitions,
        "disk_io": {
            "read_rate": read_rate,
            "write_rate": write_rate,
            "read_rate_h": bytes_fmt(read_rate) + "/s",
            "write_rate_h": bytes_fmt(write_rate) + "/s",
        },
        "network": {
            "sent_rate": sent_rate,
            "recv_rate": recv_rate,
            "sent_rate_h": bytes_fmt(sent_rate) + "/s",
            "recv_rate_h": bytes_fmt(recv_rate) + "/s",
            "connections": conn_count,
        },
        "processes": {
            "total": len(procs),
            "top_cpu": top_cpu,
        },
        "temperatures": temps,
    }

    # push into rolling history
    history["cpu"].append(cpu_percent)
    history["mem"].append(vm.percent)
    history["net_sent"].append(sent_rate)
    history["net_recv"].append(recv_rate)
    history["disk_read"].append(read_rate)
    history["disk_write"].append(write_rate)

    snapshot["history"] = {k: list(v) for k, v in history.items()}
    return snapshot


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/metrics")
def api_metrics():
    return jsonify(collect_metrics())


@app.route("/api/file-events")
def api_file_events():
    with fs_events_lock:
        events = list(fs_events)
    return jsonify({"watch_dir": WATCH_DIR, "events": events})


@app.route("/api/security-events")
def api_security_events():
    with security_events_lock:
        events = list(security_events)
    return jsonify({"events": events})


@app.route("/api/events/history")
def api_events_history():
    """Filtered, paginated query over the durable (SQLite-backed) event store.
    Query params: category=all|file|security, type=all|<event type>,
    q=<substring search over path/detail>, range=1h|24h|7d|all, limit=<int>.
    """
    category = request.args.get("category", "all")
    event_type = request.args.get("type", "all")
    q = (request.args.get("q") or "").strip() or None
    range_param = request.args.get("range", "7d")
    limit = request.args.get("limit", 500)

    since_ts = None
    if range_param != "all":
        m = re.match(r"^(\d+)([hd])$", range_param)
        if m:
            amount, unit = int(m.group(1)), m.group(2)
            since_ts = time.time() - amount * (3600 if unit == "h" else 86400)

    events = query_events(category=category, event_type=event_type, q=q, since_ts=since_ts, limit=limit)
    return jsonify({"events": events, "count": len(events), "retention_days": RETENTION_DAYS})


@app.route("/api/events/types")
def api_events_types():
    return jsonify({"types": distinct_event_types()})


# Start background watchers when the module loads, so they run whether the
# app is launched directly or via gunicorn.
ensure_watcher()
ensure_security_watcher()
threading.Thread(target=retention_loop, daemon=True).start()

if __name__ == "__main__":
    # warm up cpu_percent (first call always returns 0.0)
    psutil.cpu_percent(interval=None)
    app.run(host="0.0.0.0", port=5000, debug=False)
