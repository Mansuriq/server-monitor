#!/usr/bin/env python3
"""
Server Monitor Hub
-------------------
Polls the lightweight agent (app.py from the server-monitor project) running
on each of your machines, and serves:
  - an overview grid showing all servers at a glance
  - a per-server drill-down with the full dashboard (proxied through the hub)

Configure servers in servers.json (see servers.json.example).

Run:
    python3 hub.py                              # dev server on 0.0.0.0:6000
    gunicorn -w 1 -b 0.0.0.0:6000 hub:app        # production (single worker - no shared state issue here, but keeps parity)
"""

import json
import os
from concurrent.futures import ThreadPoolExecutor

import requests
from flask import Flask, abort, jsonify, render_template, request

app = Flask(__name__)

CONFIG_PATH = os.environ.get(
    "MONITOR_HUB_CONFIG", os.path.join(os.path.dirname(os.path.abspath(__file__)), "servers.json")
)
REQUEST_TIMEOUT = 4  # seconds - keep short so one offline server doesn't stall the whole page


def load_servers():
    with open(CONFIG_PATH) as f:
        return json.load(f)


def servers_by_id():
    return {s["id"]: s for s in load_servers()}


def fetch_json(base_url, path):
    """GET {base_url}{path} and return (data, error_string)."""
    try:
        r = requests.get(base_url.rstrip("/") + path, timeout=REQUEST_TIMEOUT)
        r.raise_for_status()
        return r.json(), None
    except requests.exceptions.RequestException as e:
        return None, str(e)


def summarize(server):
    """Fetch one server's metrics and reduce them to what the overview card needs."""
    data, err = fetch_json(server["url"], "/api/metrics")
    if err:
        return {
            "id": server["id"],
            "name": server["name"],
            "os": server.get("os", "linux"),
            "status": "offline",
            "error": err,
        }
    disks = data.get("disks", [])
    max_disk = max((d["percent"] for d in disks), default=0)
    return {
        "id": server["id"],
        "name": server["name"],
        "os": server.get("os", "linux"),
        "status": "online",
        "hostname": data.get("hostname"),
        "uptime": data.get("uptime"),
        "cpu_percent": round(data["cpu"]["percent"], 1),
        "mem_percent": round(data["memory"]["percent"], 1),
        "disk_percent": round(max_disk, 1),
        "load1": data["cpu"].get("load1"),
    }


@app.route("/")
def overview_page():
    return render_template("overview.html", servers=load_servers())


@app.route("/host/<server_id>")
def host_page(server_id):
    servers = servers_by_id()
    if server_id not in servers:
        abort(404)
    return render_template("host.html", server=servers[server_id])


@app.route("/api/overview")
def api_overview():
    servers = load_servers()
    if not servers:
        return jsonify({"servers": []})
    with ThreadPoolExecutor(max_workers=len(servers)) as ex:
        results = list(ex.map(summarize, servers))
    # keep overview order stable and matching servers.json
    order = {s["id"]: i for i, s in enumerate(servers)}
    results.sort(key=lambda r: order.get(r["id"], 999))
    return jsonify({"servers": results})


@app.route("/api/host/<server_id>/metrics")
def api_host_metrics(server_id):
    servers = servers_by_id()
    if server_id not in servers:
        abort(404)
    data, err = fetch_json(servers[server_id]["url"], "/api/metrics")
    if err:
        return jsonify({"error": err}), 502
    return jsonify(data)


@app.route("/api/host/<server_id>/file-events")
def api_host_file_events(server_id):
    servers = servers_by_id()
    if server_id not in servers:
        abort(404)
    data, err = fetch_json(servers[server_id]["url"], "/api/file-events")
    if err:
        return jsonify({"error": err}), 502
    return jsonify(data)


@app.route("/api/host/<server_id>/security-events")
def api_host_security_events(server_id):
    servers = servers_by_id()
    if server_id not in servers:
        abort(404)
    data, err = fetch_json(servers[server_id]["url"], "/api/security-events")
    if err:
        return jsonify({"error": err}), 502
    return jsonify(data)


@app.route("/api/host/<server_id>/events/history")
def api_host_events_history(server_id):
    servers = servers_by_id()
    if server_id not in servers:
        abort(404)
    # forward the same query string the browser sent (category/type/q/range/limit)
    qs = request.query_string.decode()
    path = "/api/events/history" + (f"?{qs}" if qs else "")
    data, err = fetch_json(servers[server_id]["url"], path)
    if err:
        return jsonify({"error": err}), 502
    return jsonify(data)


@app.route("/api/host/<server_id>/events/types")
def api_host_events_types(server_id):
    servers = servers_by_id()
    if server_id not in servers:
        abort(404)
    data, err = fetch_json(servers[server_id]["url"], "/api/events/types")
    if err:
        return jsonify({"error": err}), 502
    return jsonify(data)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=6000, debug=False)
