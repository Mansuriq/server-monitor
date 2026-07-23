# Server Monitor - Hub
# Polls agents over HTTP and serves the overview + drill-down UI.
# No host access needed - this is a normal, fully containerizable web app.

FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY hub.py .
COPY templates/ templates/
COPY static/ static/

# servers.json is intentionally NOT copied into the image - it holds your
# real server IPs and is meant to be mounted in at runtime (see
# docker-compose.yml / README), so the same image works for anyone without
# rebuilding it with your network details baked in.

EXPOSE 8080

CMD ["gunicorn", "-w", "1", "-b", "0.0.0.0:8080", "hub:app"]
