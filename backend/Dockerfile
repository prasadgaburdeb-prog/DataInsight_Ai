FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# Create dedicated non-root user for runtime isolation
RUN addgroup --system appuser && adduser --system --ingroup appuser --home /home/appuser appuser

WORKDIR /app

# Install pinned Python dependencies first for layer caching
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Copy only application code and operational scripts (never copy .env or local data)
COPY app ./app
COPY scripts ./scripts

# Prepare writable data directories owned by appuser
RUN mkdir -p /app/data/sessions /app/data/backups \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/ready', timeout=3)" || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
