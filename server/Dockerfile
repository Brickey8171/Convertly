FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -U -r requirements.txt gunicorn
COPY app.py .
ENV HOST=0.0.0.0 PORT=8000
EXPOSE 8000
# One worker keeps the in-memory job list consistent; threads handle parallel requests.
CMD gunicorn --workers 1 --threads 8 --timeout 900 --bind 0.0.0.0:${PORT} app:app
