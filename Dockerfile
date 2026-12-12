# syntax=docker/dockerfile:1
# SPDX-License-Identifier: GPL-3.0-or-later
# The full image includes the compiler for dependencies without ARMv7 wheels.
FROM python:3.12-bookworm AS wheels
WORKDIR /build
COPY requirements.txt ./
RUN python -m pip wheel --no-cache-dir --wheel-dir /wheels -r requirements.txt

FROM python:3.12-slim-bookworm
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
