# sttm-builder image with local OCR for Workbench attachments
# Co-authored with CoCo
ARG PYTHON_BASE_IMAGE=public.ecr.aws/docker/library/python:3.12-slim
ARG INSTALL_CORTEX_CLI=0

FROM ${PYTHON_BASE_IMAGE} AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_NO_CACHE=1 \
    PORT=8000 \
    APP_MODULE=app.main:app \
    UVICORN_LOOP=auto \
    PATH="/app/.venv/bin:/root/.local/bin:$PATH" \
    CORTEX_CODE_CLI_PATH="/root/.local/bin/cortex"

WORKDIR /app

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

RUN apt-get update \
    && apt-get install -y --no-install-recommends poppler-utils tesseract-ocr tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/*

ARG INSTALL_CORTEX_CLI
RUN if [ "${INSTALL_CORTEX_CLI}" = "1" ]; then \
        apt-get update \
        && apt-get install -y --no-install-recommends ca-certificates curl \
        && curl -LsS https://ai.snowflake.com/static/cc-scripts/install.sh | sh \
        && test -x /root/.local/bin/cortex \
        && rm -rf /var/lib/apt/lists/*; \
    fi

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev

COPY app ./app
COPY knowledge ./knowledge

EXPOSE 8000
CMD ["python", "-m", "app.service_main"]
