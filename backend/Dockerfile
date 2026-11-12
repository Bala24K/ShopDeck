FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq-dev gcc \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .

# Unprivileged runtime user.
RUN useradd --create-home --uid 10001 shopdeck && chown -R shopdeck /app
USER shopdeck

EXPOSE 8000

# Same image runs the API (default), the worker (`python -m app.worker`) and
# migrations (`alembic upgrade head`); see docker-compose.yml.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
