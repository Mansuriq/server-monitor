# Server Monitor Hub

Centralized dashboard for multiple machines. Architecture:

```
  Ubuntu VM  ──agent (port 5000)──┐
  Fedora     ──agent (port 5000)──┼──► Hub (port 6000, runs on Ubuntu VM)
  Windows PC ──agent (port 5000)──┘         │
                                             ▼
                                    you, in a browser
```

Each machine runs the same lightweight **agent** (`server-monitor/app.py` — the one you already deployed on Ubuntu). The **hub** is a new, separate app that polls all three agents every few seconds and serves:

- `/` — an overview grid: one card per server, status dot, CPU/mem/disk at a glance
- `/host/<id>` — the full per-server dashboard (same detail view as before — CPU history, disk usage, filesystem activity, etc.), reached by clicking a card

The hub never touches the machines directly — it only calls each agent's existing `/api/metrics` and `/api/file-events` endpoints over HTTP. Nothing changes about how the agents work.

## 1. Deploy an agent on Fedora and Windows

**Fedora** — same steps as Ubuntu:
```bash
sudo mkdir -p /opt/server-monitor
sudo cp -r server-monitor/* /opt/server-monitor/
cd /opt/server-monitor
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```
Then either run directly (`python3 app.py`) or set it up as a systemd service the same way as Ubuntu (copy `monitor.service` to `/etc/systemd/system/`, fix `User=`/`WorkingDirectory=`, `daemon-reload`, `enable --now`). Open the firewall port if needed:
```bash
sudo firewall-cmd --add-port=5000/tcp --permanent && sudo firewall-cmd --reload
```

**Windows** — the agent code itself is unchanged (it's cross-platform via `psutil`/`watchdog`), but the deployment mechanics differ:
1. Install Python 3.11+ from python.org (check "Add to PATH" during install).
2. Copy the `server-monitor` folder onto the Windows machine.
3. Open PowerShell in that folder:
   ```powershell
   python -m venv venv
   .\venv\Scripts\activate
   pip install -r requirements.txt
   python app.py
   ```
4. Allow the port through Windows Firewall (run as Administrator):
   ```powershell
   New-NetFirewallRule -DisplayName "ServerMonitor" -Direction Inbound -LocalPort 5000 -Protocol TCP -Action Allow
   ```
5. To keep it running in the background permanently, use **Task Scheduler**: create a task triggered "At startup," action = run `venv\Scripts\python.exe app.py` with "Start in" set to the project folder. (A proper Windows service wrapper like [NSSM](https://nssm.cc/) works too, if you want automatic restarts on crash.)

Note: on Windows, permission (`chmod`) and ownership (`chown`) change detection is skipped automatically — Windows uses ACLs, not POSIX mode/uid/gid, so that concept doesn't map over. File create/delete/modify/move still work normally. Also, load average isn't a Windows concept, so that field shows "n/a (Windows)" on the dashboard.

## 2. Find each machine's IP address

```bash
# Linux (Ubuntu/Fedora)
ip addr show
```
```powershell
# Windows
ipconfig
```

## 3. Configure the hub

```bash
cd server-monitor-hub
cp servers.json.example servers.json
nano servers.json
```

Fill in the real IPs:
```json
[
  { "id": "ubuntu-vm", "name": "Ubuntu VM",   "url": "http://localhost:5000",    "os": "ubuntu"  },
  { "id": "fedora",    "name": "Fedora Host", "url": "http://192.168.0.50:5000", "os": "fedora"  },
  { "id": "windows",   "name": "Windows PC",  "url": "http://192.168.0.60:5000", "os": "windows" }
]
```
`id` is used in URLs, so keep it short and hyphen-safe. `os` is just a label shown on the card. Since the hub runs on the Ubuntu VM itself, its own agent is reachable at `localhost`.

## 4. Deploy the hub (on the Ubuntu VM)

```bash
sudo mkdir -p /opt/server-monitor-hub
sudo cp -r server-monitor-hub/* /opt/server-monitor-hub/
sudo chown -R admin:admin /opt/server-monitor-hub   # match your actual username

cd /opt/server-monitor-hub
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

python3 hub.py   # quick test — visit http://<ubuntu-ip>:6000
```

Then run it permanently:
```bash
sudo cp hub.service /etc/systemd/system/hub.service
sudo nano /etc/systemd/system/hub.service   # confirm User= matches your username
sudo systemctl daemon-reload
sudo systemctl enable --now hub.service
sudo systemctl status hub.service
sudo ufw allow 6000/tcp
```

## 5. Use it

From your Fedora machine (or anywhere on the same network), open:
```
http://<ubuntu-vm-ip>:6000
```

You'll see all three servers as cards. If a server is offline or unreachable, its card shows a red status dot and the connection error instead of stale numbers — the hub never guesses; it always reflects live agent state.

## Notes

- **Both agents and the hub need to stay running independently.** The hub doesn't start or manage the agents — if an agent's machine reboots, that agent needs to come back up on its own (systemd `enable`, or the Windows Task Scheduler "at startup" trigger handle this).
- **Timeouts**: the hub gives each agent 4 seconds to respond before marking it offline, so one slow/down machine won't freeze the whole overview.
- **Adding a 4th server later**: just add another entry to `servers.json` and restart the hub — no code changes needed.
- **Security**: none of this has authentication. It's fine on a trusted home/lab network; don't expose port 5000 or 6000 directly to the internet without putting them behind a VPN or reverse proxy with auth in front.

## Docker

```bash
cp servers.json.example servers.json   # fill in real agent URLs first
docker build -t server-monitor-hub .
docker run -d --name monitor-hub \
  -p 8080:8080 \
  -v "$(pwd)/servers.json:/app/servers.json:ro" \
  server-monitor-hub
```
