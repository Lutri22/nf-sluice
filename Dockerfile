# nf-cockpit app image (Cloud Run: the "ui" and "ingest" services both use it).
# No Java or Nextflow here: in cloud mode Nextflow runs inside per-run Batch head jobs.
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY cockpit cockpit
ENV PYTHONUNBUFFERED=1 COCKPIT_MODE=cloud
USER 1000
CMD exec uvicorn cockpit.main:app --host 0.0.0.0 --port ${PORT:-8080} --proxy-headers --forwarded-allow-ips='*'
