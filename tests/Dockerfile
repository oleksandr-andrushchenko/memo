FROM node:22-bookworm-slim AS node
FROM python:3.12-slim-bookworm
WORKDIR /app
ENV PYTHONPATH=/app/shared:/app/api-lambda:/app/scripts PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY --from=node /usr/local/bin/node /usr/local/bin/node
RUN apt-get update && apt-get install -y --no-install-recommends git libstdc++6 && rm -rf /var/lib/apt/lists/*
COPY scripts/requirements.txt /app/scripts/requirements.txt
COPY shared/requirements.txt /app/shared/requirements.txt
COPY tests/requirements-native.txt /app/tests/requirements-native.txt
COPY tests/requirements.txt /app/tests/requirements.txt
RUN pip install --no-cache-dir -r /app/tests/requirements.txt
COPY shared /app/shared
COPY api-lambda /app/api-lambda
COPY web-lambda /app/web-lambda
COPY static/vendor /app/static/vendor/
COPY static/branding /app/static/branding/
COPY static/styles.css static/scripts.js static/share.mjs static/feed.mjs static/auth.mjs static/forms.mjs /app/static/
COPY scripts /app/scripts
COPY tests /app/tests
COPY cf.yml cf-code.yml cf-cert.yml docker-compose.yml docker-compose.test.yml docker-compose.scripts.yml Makefile .env.example .env.test.example /app/
