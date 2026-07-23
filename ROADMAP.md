# Roadmap

## Shipped

**v0.1 - Single-host dashboard**
- CPU (overall + per-core), memory/swap, disk usage per partition, disk I/O
  rate, network I/O rate, load average, uptime, top processes by CPU
- Terminal-styled live dashboard, 2-3s polling, no external JS frameworks

**v0.2 - Filesystem activity monitoring**
- Create/delete/modify/move via `watchdog`, permission (chmod) and
  ownership (chown) change detection via a stat-diff cache
- Configurable watch directory and ignore-glob patterns (browser caches,
  `.git`, `node_modules`, etc. excluded by default)

**v0.3 - Multi-server hub**
- Hub app polls N agents, serves an overview grid + per-server drill-down
- Agent made cross-platform (Windows support: `psutil`/`watchdog` both work
  there; POSIX-only features like permission/ownership diffing and load
  average auto-disable gracefully on Windows instead of crashing)

**v0.4 - Security events + persistent history**
- SSH login attempts, sudo usage, account changes - via `journalctl` on
  Linux, Windows Security event log via `pywin32` on Windows
- SQLite-backed durable event store (filesystem + security events),
  configurable retention (default 7 days), filterable history API and UI
  (category / type / time range / free-text search)

**v0.5 - Packaging**
- Dockerfiles for agent and hub, `docker-compose.yml` for local testing
- Monorepo layout, MIT license, this roadmap

## Now / Next

- [ ] **Alerting** - webhook (Slack/Discord/generic) or email notification
      when a metric crosses a threshold (disk >90%, repeated SSH failures
      from one IP, swap usage sustained, etc.)
- [ ] **Basic auth** on both agent and hub - even a single shared token
      would meaningfully reduce risk for anyone who does want to expose
      this beyond a fully trusted LAN
- [ ] **TLS** - documented reverse-proxy (Caddy/nginx) recipe for HTTPS,
      since neither app terminates TLS itself today
- [ ] **Windows agent installer script** - wrap the Task Scheduler setup
      steps into a single PowerShell script instead of manual clicking

## Later

- [ ] Longer-lived metrics history (today's CPU/memory sparklines are an
      in-memory ~4-minute window; persisting periodic snapshots to SQLite
      the way events already work would let "last 24h CPU" be a real query)
- [ ] Per-service status panel (`systemctl is-active <unit>` for a
      configurable list of services per host, surfaced on the overview card)
- [ ] Mobile-responsive layout for the dashboard (currently desktop-oriented)
- [ ] Agent auto-discovery on the local network (mDNS) instead of hand-typing
      IPs into `servers.json`
- [ ] Disk health (SMART) where available
- [ ] Structured export (Prometheus `/metrics` endpoint) for anyone who
      wants to feed this into Grafana instead of / alongside the built-in UI

## Explicitly not planned (for now)

- **Multi-user / RBAC** - out of scope for a homelab-sized tool; a shared
  token (see "Basic auth" above) is the right amount of complexity here
- **Cloud/SaaS mode** - this project's whole premise is local-first,
  no-external-dependency monitoring; that's staying fixed
- **Swapping SQLite for Postgres** - not worth the operational overhead at
  the scale this is designed for (a handful of personal servers)

## Contributing

This roadmap is a living document - if something here doesn't match what
you actually need, or you build one of these items yourself, open a PR
against this file alongside the code.
