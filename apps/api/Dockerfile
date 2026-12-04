ARG PYTHON_IMAGE=python:3.12-slim

FROM ${PYTHON_IMAGE} AS builder

WORKDIR /build
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY pyproject.toml ./
COPY app ./app
RUN pip install --upgrade pip setuptools wheel && \
    pip install .

FROM ${PYTHON_IMAGE} AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONPATH="/app"

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY pyproject.toml alembic.ini ./
COPY alembic ./alembic
COPY app ./app

RUN groupadd --gid 65532 appuser && \
    useradd --uid 65532 --gid 65532 --home-dir /app --no-create-home --shell /usr/sbin/nologin appuser && \
    mkdir -p /data/testcases /data/assets /data/staging /data/exports /backups && \
    chmod 0755 /data /data/testcases /data/assets /data/staging /data/exports /backups && \
    chown -R 65532:65532 /app /data /backups

USER 65532:65532

EXPOSE 8000

CMD ["python", "-m", "app.server"]

FROM runtime AS test

USER 0:0
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1
RUN pip install ".[dev]"
COPY --chown=65532:65532 tests ./tests

USER 65532:65532
CMD ["pytest", "tests/unit"]
