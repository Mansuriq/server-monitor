# Server Monitoring Dashboard

A lightweight Flask + `psutil` dashboard — no database, no external agents.
It polls live system metrics every 3 seconds and renders them in a terminal-style web UI.

## Files

- `app.py` — Flask backend, collects metrics via `psutil`, exposes `/api/metrics`
- `templates/index.html` — the dashboard UI (single page, polls the API)
- `requirements.txt` — Python deps
- `monitor.service` — systemd unit to run it as a persistent service

## 1. Deploy on your Ubuntu VM

```bash
# copy the folder onto the Ubuntu VM, then:
sudo mkdir -p /opt/server-monitor
sudo cp -r server-monitor/* /opt/server-monitor/
cd /opt/server-monitor

python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

# quick test
python3 app.py
# visit http://<ubuntu-vm-ip>:5000
```

## 2. Run it permanently (systemd)

```bash
sudo cp monitor.service /etc/systemd/system/monitor.service
sudo systemctl daemon-reload
sudo systemctl enable --now monitor.service
sudo systemctl status monitor.service
```

Edit `User=` and `WorkingDirectory=` in `monitor.service` first if your deploy path differs.

## 3. Access it

- Locally on the VM: `http://localhost:5000`
- From your Fedora machine (same Parallels network): `http://<ubuntu-vm-ip>:5000`
  - Find the VM's IP with `ip addr show` on Ubuntu
  - If you can't reach it, open the port: `sudo ufw allow 5000/tcp`

For internet-facing use, put it behind nginx with basic auth or a VPN — the dashboard itself has no login.

---

## What to actually monitor (and why)

**CPU**
- Overall % and per-core % — a high overall average hiding one pegged core points to a single-threaded bottleneck.
- Load average (1/5/15 min) — compare to core count. Load consistently above your core count means processes are queuing for CPU time.

**Memory**
- Used % and available (not "free" — Linux uses free RAM for cache, which isn't a problem).
- Swap usage — any sustained swap use on a server usually means you're memory-constrained; swapping kills latency.

**Disk**
- Usage % per mounted partition — alert before you hit 90%, since many services (databases, logs) fail ungracefully when the disk fills.
- Disk I/O rate (read/write bytes/sec) — sudden spikes can explain slow queries or high load with low CPU use.

**Network**
- Throughput (sent/recv) — baseline it so you can spot anomalies (data exfiltration, backup jobs running mid-day, DDoS).
- Connection count — a fast-climbing count can indicate a leak (app not closing sockets) or a connection flood.

**Processes**
- Top CPU/memory consumers — the fastest way to find what's actually causing a spike.
- Total process count — a slow climb over days usually means something is leaking (zombie processes, forked workers not reaped).

**Filesystem activity** (new)
- File/directory creation, deletion, modification, and moves — via `watchdog` (inotify under the hood).
- Permission changes (`chmod`) and ownership changes (`chown`/`chgrp`) — detected by comparing each file's mode/uid/gid against a cached snapshot every time a modify event fires, since inotify itself doesn't label *which kind* of attribute changed.
- Configure what's watched with the `MONITOR_WATCH_DIR` environment variable (defaults to the run user's home directory):
  ```bash
  export MONITOR_WATCH_DIR=/var/www
  python3 app.py
  ```
  or uncomment the line in `monitor.service` if running under systemd.
- **Pick a bounded, meaningful directory** — e.g. a web root, a config directory, or `/home/<user>` — rather than `/`. Watching huge trees is slow to index on startup (it walks the whole tree once to build the initial stat cache) and floods the event log with noise from logs, caches, and temp files.
- If you see `OSError` related to inotify limits in the console, raise the watch limit: `sudo sysctl fs.inotify.max_user_watches=524288`.

**Security events** (new)
- SSH login attempts (failed and successful) and sudo command usage — on Linux, tailed live from the systemd journal (`journalctl -f`), which both Ubuntu and Fedora use, so no log-file-path guessing needed.
- Account changes — user/group creation, deletion, modification (`useradd`, `usermod`, `passwd`, etc.).
- On Windows, the same categories are pulled from the **Security** event log (logon success/failure, account/group changes) via `pywin32`. Install it in the venv with `pip install pywin32` if it wasn't already pulled in by `requirements.txt`.
- If the underlying log source isn't available (no `journalctl`, no `pywin32`), a single `watcher_status` event explains why instead of the feature just silently doing nothing.

**Event history** (new)
- Every filesystem and security event is now also written to a local SQLite database (`events.db`, next to `app.py`), so it survives restarts — not just the last few seconds shown in the live panels.
- Retention defaults to **7 days**; older rows are pruned automatically every hour. Change it with `MONITOR_RETENTION_DAYS` (e.g. `export MONITOR_RETENTION_DAYS=30`).
- The dashboard's "Event history" panel lets you filter by category (filesystem/security), event type, time range (last hour / 24h / 7 days / entire retention), and free-text search across path and detail — backed by `/api/events/history` if you want to query it directly, e.g.:
  ```bash
  curl "http://localhost:5000/api/events/history?category=security&type=ssh_failed_login&range=24h"
  ```

**Uptime / reboots**
- Unexpected uptime resets are worth alerting on — they often mean an OOM-killer event or a crash, not a planned reboot.

**Not covered by this dashboard, but worth adding as you grow:**
- **Log monitoring** — `journalctl`/app logs for error-rate spikes (this needs log aggregation, e.g. `Loki` or `journalctl --since`).
- **Failed login attempts** — `journalctl -u ssh` or `/var/log/auth.log`, useful for catching brute-force attempts.
- **Service health** — whether specific systemd units (nginx, postgres, docker) are actually active, not just whether the box is up.
- **Temperature** — included if your VM exposes sensors, but Parallels VMs typically don't pass through hardware sensors, so this panel may stay empty — that's expected in a VM, not a bug.

## Extending it

- Add alert thresholds by comparing values in `collect_metrics()` and pushing to a webhook (Slack, email) when they're crossed.
- Add per-service systemd status by shelling out to `systemctl is-active <unit>` and surfacing it as a panel.
- For multi-server monitoring (both your Fedora and Ubuntu VMs), point a second instance at a different port, or extend `/api/metrics` to accept a `?host=` param and fan out over SSH — for anything beyond 2-3 hosts, consider graduating to Netdata or Prometheus + Grafana instead of scaling this by hand.

## Docker

Build and run just the agent:
```bash
docker build -t server-monitor-agent .
docker run -d --name monitor-agent \
  -p 5000:5000 \
  --pid host \
  -e MONITOR_WATCH_DIR=/watch -e PROCFS_PATH=/host/proc \
  -v /proc:/host/proc:ro \
  -v "$HOME":/watch:ro \
  -v /var/log/journal:/var/log/journal:ro \
  server-monitor-agent
```
See the repo-root `docker-compose.yml` for the same setup with comments
explaining each mount. `--pid host` and the `/proc` mount are what let
`psutil` see the *host's* real stats instead of just the container's own.
