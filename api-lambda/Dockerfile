FROM python:3.12-slim-bookworm
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app/shared
COPY api-lambda/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt
COPY shared /app/shared
COPY api-lambda /app/api-lambda
COPY web-lambda/index.html /app/web-lambda/index.html
COPY static/vendor /app/static/vendor/
COPY static/branding /app/static/branding/
COPY static/styles.css static/scripts.js static/share.mjs static/feed.mjs static/auth.mjs static/forms.mjs /app/static/
CMD ["python3", "-m", "memo.server", "--host", "0.0.0.0", "--port", "5000"]
