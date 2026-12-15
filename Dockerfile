# Headless T.I.M. server for Linux, Docker, and a small garage machine.
# The desktop window is not installed here: this image serves the web app and
# keeps all data in the /data volume.

FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TIM_DATA_DIR=/data \
    TIM_HOST=0.0.0.0 \
    TIM_PORT=8844

WORKDIR /app

RUN groupadd --gid 1000 tim \
    && useradd --uid 1000 --gid 1000 --create-home --shell /usr/sbin/nologin tim

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY scripts ./scripts

RUN mkdir -p /data && chown -R tim:tim /app /data

USER tim

VOLUME ["/data"]
EXPOSE 8844

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8844/api/health', timeout=3).read()"

CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8844"]
