FROM python:3.12-slim-bookworm
WORKDIR /app
ENV PYTHONPATH=/app/shared:/app/api-lambda:/app/scripts PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY scripts/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt
COPY shared /app/shared
COPY api-lambda /app/api-lambda
COPY scripts /app/scripts
COPY cf.yml /app/cf.yml
CMD ["tail", "-f", "/dev/null"]
