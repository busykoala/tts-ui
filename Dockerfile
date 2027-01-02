FROM python:3.15-slim-bookworm@sha256:d774b04182cb28e408cc2857045ca7de23fcd4e813e901ea7c7038c0f43c8017

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    UV_NO_CACHE=1 UV_LINK_MODE=copy PATH="/app/.venv/bin:$PATH"
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libsndfile1 \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir uv==0.14.0 \
    && groupadd --gid 10001 tts && useradd --uid 10001 --gid tts --no-create-home tts
WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --frozen --no-dev --no-install-project \
    # Only needed to build; an intruder could install tools with them.
    && pip uninstall --yes uv pip
COPY app/ ./app/
ARG REVISION=main
ENV APP_REVISION=$REVISION
LABEL org.opencontainers.image.source="https://github.com/busykoala/tts-ui" \
    org.opencontainers.image.licenses="AGPL-3.0-or-later" \
    org.opencontainers.image.revision=$REVISION
USER 10001:10001
EXPOSE 8080
CMD ["uvicorn", "app.server:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1", "--proxy-headers", "--forwarded-allow-ips", "10.244.0.0/16", "--no-access-log"]
