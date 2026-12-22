# The collector as a container: `docker compose up -d --build` (see compose.yaml).
FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    MELBET_DB=/data/football.db

WORKDIR /app
COPY pyproject.toml README.md melbet.py football.py ./
RUN pip install . \
 && useradd --system --uid 10001 --no-create-home melbet \
 && mkdir /data && chown melbet /data

USER melbet
VOLUME /data
# Unhealthy when the worker has stopped, or collect or settle hasn't succeeded for 90 minutes
# (Melbet unreachable, a full disk, ...): `docker ps` shows it, and `status` says why.
HEALTHCHECK --interval=5m --timeout=1m --start-period=30m --retries=3 \
  CMD ["melbet-football", "status", "--check", "90"]
ENTRYPOINT ["melbet-football"]
CMD ["run"]
