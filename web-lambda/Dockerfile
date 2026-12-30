FROM python:3.12-slim-bookworm
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app:/app/shared:/app/web-lambda
COPY shared/requirements.txt shared/
COPY web-lambda/requirements.txt web-lambda/
RUN pip install --no-cache-dir -r web-lambda/requirements.txt
COPY shared shared/
COPY web-lambda web-lambda/
COPY static/vendor static/vendor/
COPY static/branding static/branding/
COPY static/styles.css static/scripts.js static/share.mjs static/feed.mjs static/auth.mjs static/forms.mjs static/
CMD ["python3", "-m", "uvicorn", "local_web:app", "--app-dir", "web-lambda", "--host", "0.0.0.0", "--port", "5000", "--no-access-log", "--no-proxy-headers"]
