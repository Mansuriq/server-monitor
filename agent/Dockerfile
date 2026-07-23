# Server Monitor - Agent
#
# IMPORTANT: this container monitors the machine it runs ON. To see real
# host metrics (not just the container's own tiny cgroup), it needs the
# host's /proc mounted in and to run with host networking. See the run
# command below and the README for the full explanation and trade-offs.

FROM python:3.11-slim

WORKDIR /app

# Install OS packages needed at build time (none currently - kept minimal).
# psutil and watchdog are pure-Python-adjacent and don't need extra system libs
# in the slim image, but build-essential is included defensively in case a
# future dependency needs to compile a C extension.
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py .
COPY templates/ templates/

# Sensible in-container default. Override with -e MONITOR_WATCH_DIR=/watch
# and a matching -v host_path:/watch mount to watch a specific host directory.
ENV MONITOR_WATCH_DIR=/app

EXPOSE 5000

CMD ["gunicorn", "-w", "1", "-b", "0.0.0.0:5000", "app:app"]
