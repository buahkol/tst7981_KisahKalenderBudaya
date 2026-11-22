# Image multi-arch: jalan di STB (arm64/aarch64) maupun laptop (amd64)
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /srv
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY app ./app
RUN useradd -u 1000 -m kkb && mkdir -p /srv/data && chown kkb /srv/data
USER kkb
ENV DB_PATH=/srv/data/kkb.db
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/health',timeout=4)"
# 1 worker cukup untuk STB 2 GB; SQLite + 1 proses = aman dari lock
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--proxy-headers", "--forwarded-allow-ips", "*"]
