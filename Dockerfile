# syntax=docker/dockerfile:1.7
ARG PYTHON_BASE=python:3.12-slim-bookworm
FROM ${PYTHON_BASE}
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
RUN apt-get update \
    && apt-get install -y --no-install-recommends borgbackup ffmpeg postgresql-client ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 rag \
    && useradd --uid 10001 --gid rag --no-create-home rag
WORKDIR /app
# dependencies.txt finds the vault and the vault tool. A host with a vault mounts them in /app (compose.override.yaml).
COPY pyproject.toml requirements.txt dependencies.txt ./
COPY src ./src
RUN python -m pip install --no-cache-dir -r requirements.txt
USER 10001:10001
ENTRYPOINT ["python", "-m", "gustaw_rag_worker"]
CMD ["serve", "--config", "/run/config/config.json"]
