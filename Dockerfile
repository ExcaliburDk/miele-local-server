FROM python:3.12-slim

# Embedded Chromium for zero-DevTools in-UI Miele Cloud OAuth login (dbus-x11 avoids systemd in containers)
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        chromium dbus-x11 fonts-liberation libdbus-1-3 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY . /app
RUN pip install --no-cache-dir /app \
    && chmod +x /app/entrypoint.sh

RUN useradd -u 1000 -m miele \
    && mkdir -p /data \
    && chown -R miele:miele /data
USER miele

VOLUME /data
EXPOSE 5001

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python3 -c "import urllib.request; urllib.request.urlopen('http://localhost:5001/health').read()" || exit 1

ENTRYPOINT ["/app/entrypoint.sh"]
