# AP Workbench - container image for Render, Railway, Fly.io or any Docker host.
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    STORAGE_DIR=/data

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
      libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install -r requirements.txt gunicorn

COPY . .

RUN python tools/generate_invoices.py && mkdir -p /data

EXPOSE 8000
# one worker, several threads: the job runs in a thread and shares the SQLite file
CMD ["sh", "-c", "gunicorn -w 1 --threads 8 -t 180 -b 0.0.0.0:${PORT:-8000} app:app"]
