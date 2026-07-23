# Server Monitor

A lightweight, self-hosted monitoring dashboard for a handful of personal or
homelab servers - no agents-as-a-service, no external accounts, no data
leaving your network. Built from two small Flask apps:

```
  Ubuntu VM  ──agent (port 5000)──┐
  Fedora     ──agent (port 5000)──┼──► Hub (port 8080)  ◄── you, in a browser
  Windows PC ──agent (port 5000)──┘
```

- **`agent/`** runs on every machine you want to monitor. Collects CPU,
  memory, disk, network, and process metrics (`psutil`); filesystem
  create/delete/modify/permission/ownership events (`watchdog` + a stat-diff
  cache); and security events - SSH logins, sudo usage, account changes (via
  `journalctl` on Linux, the Windows Security event log via `pywin32` on
  Windows). Everything is persisted to a local SQLite database with a
  configurable retention window (default 7 days) and queryable through a
  filterable event-history API.

- **`hub/`** runs once, anywhere on your network (commonly alongside one of
  the agents). Polls every configured agent's `/api/metrics` and serves an
  overview grid of all servers plus a full per-server drill-down, proxying
  each agent's API through itself so you only need to expose one port to
  your browser.

Both are plain Flask + `gunicorn` apps with no database server, message
queue, or cloud dependency - just Python and SQLite.

## Quick start

### Option A: Docker (single machine, try it out)
```bash
docker compose up --build
```
Visit `http://localhost:8080`. See [`docker-compose.yml`](./docker-compose.yml)
for what's mounted and why (host monitoring from inside a container needs a
few specific bind mounts - documented inline).

### Option B: Bare metal (real multi-server deployment)
1. Deploy `agent/` on every machine you want metrics from - see
   [`agent/README.md`](./agent/README.md) for Linux and Windows setup.
2. Deploy `hub/` once, pointed at all your agents - see
   [`hub/README.md`](./hub/README.md).

## Repo layout

```
agent/            the per-machine monitoring agent
  app.py
  templates/index.html
  requirements.txt
  monitor.service       systemd unit for running it as a service
  Dockerfile

hub/              the centralized dashboard
  hub.py
  templates/{overview,host}.html
  static/style.css
  requirements.txt
  servers.json.example  copy to servers.json and fill in real agent URLs
  hub.service            systemd unit
  Dockerfile

docker-compose.yml   local single-machine try-it-out setup
ROADMAP.md            what's built, what's planned
LICENSE
```

## Security note

Neither app has authentication built in. This is designed for a trusted
home/lab network. Don't expose ports 5000 or 8080 directly to the internet -
put them behind a VPN (Tailscale/WireGuard) or a reverse proxy with auth in
front if you need remote access.

## License

MIT - see [`LICENSE`](./LICENSE).
