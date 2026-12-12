# syntax=docker/dockerfile:1
# SPDX-License-Identifier: GPL-3.0-or-later
FROM python:3.12-slim-bookworm AS base

FROM base AS wheels
# ARMv7 may need to build PyCryptodome from source.
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /build
COPY requirements.txt ./
RUN python -m pip wheel --no-cache-dir --wheel-dir /wheels -r requirements.txt

FROM base
LABEL org.opencontainers.image.licenses="GPL-3.0-or-later"
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

RUN --mount=from=wheels,source=/wheels,target=/wheels \
    --mount=type=bind,source=requirements.txt,target=/tmp/requirements.txt \
    python -m pip install --no-cache-dir --no-index --find-links=/wheels -r /tmp/requirements.txt
RUN groupadd --gid 10001 bridge \
    && useradd --uid 10001 --gid bridge --no-create-home --no-log-init bridge \
    && install -d -o bridge -g bridge /data

WORKDIR /app
COPY tplink_ptr_bridge.py LICENSE ./
USER 10001:10001
RUN --mount=type=bind,source=tests,target=/app/tests \
    python -m unittest discover -s tests -v

WORKDIR /data
ENTRYPOINT ["python", "/app/tplink_ptr_bridge.py"]
CMD ["--help"]
