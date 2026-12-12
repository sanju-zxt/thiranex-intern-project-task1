# Thiranex Sales & Revenue Analysis Dashboard — lean production image.
#
# Runtime only: no compilers, no test tooling, no secrets, no --reload.
# Every package in requirements.txt has a prebuilt manylinux wheel, so the
# image needs no build-essential / gcc at all.
#
# Build:  docker build -t thiranex-dashboard .
# Run:    docker run --rm -p 8000:8000 thiranex-dashboard
#         (mount a volume on /app/data to keep imported datasets between runs)

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONFAULTHANDLER=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_ROOT_USER_ACTION=ignore

WORKDIR /app

# Dependencies first: this layer is cached until requirements.txt changes.
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Fixed uid/gid so bind mounts and volumes keep sane ownership on the host.
RUN groupadd --gid 10001 app \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin app

COPY --chown=10001:10001 app/ ./app/
COPY --chown=10001:10001 web/ ./web/
COPY --chown=10001:10001 scripts/ ./scripts/

# Runtime state (data/sales.db + data/sample/*.csv) must be writable by the
# unprivileged user. app/config.py derives these paths from ROOT_DIR=/app.
RUN mkdir -p /app/data \
    && chown -R 10001:10001 /app/data

USER 10001:10001

EXPOSE 8000

# Pure-python probe, so the image does not need curl or wget.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4).getcode() == 200 else 1)"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
