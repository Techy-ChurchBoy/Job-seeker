# Job engine and dashboard server. Runs on Render (and any other container host).
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt playwright psycopg[binary] \
 && playwright install --with-deps chromium

COPY . .

# Render sets the start command per service (see render.yaml). Default: the scheduled pipeline.
CMD ["bash", "deploy/run_pipeline.sh"]
