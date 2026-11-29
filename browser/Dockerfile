# INSIGHT's browser service (issue 0293): Lightpanda for public pages, real Chromium on a virtual display for the
# owner's sessions, noVNC only while logging in, and a small stdlib API. Every engine pinned; Lightpanda's telemetry
# off. Runs as a non-root user; no database credentials, no Docker socket, no published port (docker-compose.yml).
FROM lightpanda/browser:1.0.6 AS lightpanda

# Playwright 1.65.2 with its own Chromium build (chromium-1255), Ubuntu 24.04, Python 3.12
FROM mcr.microsoft.com/playwright/python:v1.65.2-noble
RUN apt-get update -qq \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends x11vnc novnc websockify >/dev/null \
 && rm -rf /var/lib/apt/lists/* /ms-playwright/firefox-* /ms-playwright/webkit-* /ms-playwright/chromium_headless_shell-* \
 && pip install --break-system-packages --no-cache-dir -q playwright==1.65.2
COPY --from=lightpanda /bin/lightpanda /usr/local/bin/lightpanda
# an init that reaps what a closed Chromium leaves behind (else zombies pile up under the API process)
COPY --from=lightpanda /usr/bin/tini /usr/local/bin/tini
COPY service /app/service
COPY extractors /app/extractors
COPY start.sh /app/start.sh
RUN chmod 755 /app/start.sh && mkdir -p /profiles /state && chown pwuser:pwuser /profiles /state
ENV LIGHTPANDA_DISABLE_TELEMETRY=true \
    BROWSER_EXTRACTORS=/app/extractors \
    BROWSER_PROFILES=/profiles \
    BROWSER_STATE=/state/pace.json \
    PYTHONDONTWRITEBYTECODE=1 \
    MALLOC_ARENA_MAX=2
USER pwuser
WORKDIR /app
EXPOSE 8790
HEALTHCHECK --interval=60s --timeout=5s --start-period=20s CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8790/health', timeout=4)"
ENTRYPOINT ["/usr/local/bin/tini", "--"]
CMD ["/app/start.sh"]
