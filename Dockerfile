FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

COPY dapnet_pusher ./dapnet_pusher

RUN useradd --system --uid 10001 --create-home appuser \
    && mkdir -p /data \
    && chown -R appuser:appuser /data /app

USER appuser

VOLUME ["/data"]

ENV STATE_FILE=/data/state.json

ENTRYPOINT ["python", "-m", "dapnet_pusher"]
