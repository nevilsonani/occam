# Multi-stage: the build stage has compilers, the runtime stage does not.
# A production image that can compile C is an image that can compile whatever
# an attacker uploads to it.

FROM python:3.11-slim AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build

# Build-only dependencies. They do not reach the runtime image.
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential \
    && rm -rf /var/lib/apt/lists/*

# Dependencies before source, so a code change does not invalidate the
# dependency layer.
COPY pyproject.toml ./
COPY src ./src
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --upgrade pip \
    && /opt/venv/bin/pip install .


FROM python:3.11-slim AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/opt/venv/bin:$PATH" \
    OCCAM_HOST=0.0.0.0

# A non-root user with no shell. If the process is compromised, the attacker
# gets a user that cannot write to the application and cannot open a shell.
RUN groupadd --system --gid 1001 occam \
    && useradd --system --uid 1001 --gid occam --shell /usr/sbin/nologin occam

COPY --from=builder /opt/venv /opt/venv

WORKDIR /app
COPY --chown=occam:occam migrations ./migrations
COPY --chown=occam:occam alembic.ini ./alembic.ini

USER occam

EXPOSE 8000

# Hits /health, which deliberately touches no dependency: a container should
# not be restarted because its database is briefly slow.
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2).status == 200 else 1)"

# The console entry point, not a raw uvicorn line. Passing `--log-config` a
# path here is how an image ends up crash-looping on an empty file; `occam
# serve` configures logging in process.
CMD ["occam", "serve"]
