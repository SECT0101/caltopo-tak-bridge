# The CalTopo TAK Bridge and its setup page, in one image. docker-compose.yml runs it as two containers.
# By tag, not by digest, on purpose: a rebuild with --pull takes in Python's own security releases. A pinned
# digest would keep the old ones until someone changed it here.
FROM python:3.12-slim-trixie

LABEL org.opencontainers.image.title="CalTopo TAK Bridge" \
      org.opencontainers.image.description="Keeps TAK showing what is on CalTopo maps, and sends TAK users and drawings to CalTopo" \
      org.opencontainers.image.licenses="GPL-3.0-only" \
      org.opencontainers.image.version="1.0.3"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

# Debian's security fixes (OpenSSL and others) that came out after the Python image was made.
# "docker compose build --pull --no-cache" takes in the newest ones. If Debian's servers can't be reached,
# the build stops and says so, instead of quietly keeping the old files.
RUN apt-get update --error-on=any \
 && apt-get upgrade -y --no-install-recommends \
 && rm -rf /var/lib/apt/lists/*

# Exact versions, each checked against its hash, so every build gets the same code. Ready-built only: a package
# built from source would fetch its build tools unchecked.
COPY requirements.lock .
RUN pip install --require-hashes --no-deps --only-binary=:all: -r requirements.lock

COPY caltopo_tak_bridge ./caltopo_tak_bridge
COPY caltopo_tak_setup ./caltopo_tak_setup
COPY config.example.yaml LICENSE ./
RUN python -m compileall -q caltopo_tak_bridge caltopo_tak_setup \
 && useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin bridge \
 && mkdir /config && chown bridge /config && chmod 700 /config
USER bridge

# Everything the bridge keeps (settings, certificates, saved passwords, logs) is in /config.
# docker-compose.yml puts a named volume there, so it survives the container being replaced.
VOLUME /config
EXPOSE 8766

# Healthy when the bridge has reported in the last minute. The setup page's container has its own check.
HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --retries=3 \
  CMD ["python", "-m", "caltopo_tak_bridge", "health", "-c", "/config/config.yaml"]

ENTRYPOINT ["python", "-m"]
CMD ["caltopo_tak_bridge", "run", "-c", "/config/config.yaml"]
