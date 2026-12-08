# Job engine image. Runs on any host that can run containers (for example an Oracle Cloud Arm VM).
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

# Browser for the form filler (Playwright), with its system libraries
COPY requirements.txt .
RUN pip install -r requirements.txt playwright \
 && playwright install --with-deps chromium

COPY . .

# Every scheduled step is started by the scheduler (deploy/run_pipeline.sh), not by this image directly.
CMD ["bash", "deploy/run_pipeline.sh"]
