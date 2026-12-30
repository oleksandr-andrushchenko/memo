FROM python:3.12-slim-bookworm
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app/shared:/app/api-lambda
COPY shared/requirements.txt shared/
COPY api-lambda/requirements.txt api-lambda/
RUN pip install --no-cache-dir -r api-lambda/requirements.txt
COPY shared shared/
COPY api-lambda api-lambda/
CMD ["python3", "-m", "uvicorn", "app:app", "--app-dir", "api-lambda", "--host", "0.0.0.0", "--port", "5000", "--no-access-log", "--no-proxy-headers"]
