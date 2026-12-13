# Container image for the backend (used by Render / Railway / any Docker host).
FROM python:3.14-slim

# Don't write .pyc files; print logs immediately (no buffering).
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

WORKDIR /app

# Install dependencies FIRST, in their own layer: Docker caches it, so rebuilding after
# a code change doesn't reinstall every package.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

# Hosting platforms tell us which port to listen on through $PORT.
# ONE worker on purpose: the duplicate-approval guard, the rate limiter and the
# SQLite files are per process / per machine, so all requests must reach one process.
# No --proxy-headers: the app reads X-Forwarded-For itself, trusting only
# TRUSTED_PROXY_HOPS entries from the right (see client_ip() in app/main.py).
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1"]
