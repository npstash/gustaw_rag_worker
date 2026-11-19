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
COPY pyproject.toml requirements.txt ./
COPY src ./src
COPY --from=vault_library tools/auth/src /opt/credstore
RUN python -m pip install --no-cache-dir -r requirements.txt \
    && python -m pip install --no-cache-dir cryptography==44.0.3 keyring==25.6.0
ENV PYTHONPATH=/opt/credstore
USER 10001:10001
ENTRYPOINT ["python", "-m", "gustaw_rag_worker"]
CMD ["serve", "--config", "/run/config/config.json"]
