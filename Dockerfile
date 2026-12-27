FROM python:3.12-slim-bookworm AS setup
RUN apt-get update && apt-get install -y --no-install-recommends mosquitto \
    && rm -rf /var/lib/apt/lists/* && pip install --no-cache-dir "cryptography>=43"
WORKDIR /project
ENTRYPOINT ["python", "broker.py"]

FROM debian:bookworm-slim AS broker
RUN apt-get update && apt-get install -y --no-install-recommends mosquitto gosu openssl \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /srv
COPY infra/mosquitto/config/mosquitto.conf infra/mosquitto/config/acl ./
COPY infra/docker/start.sh /start.sh
ENTRYPOINT ["sh", "/start.sh", "broker"]

FROM python:3.12-slim-bookworm AS backend
RUN apt-get update && apt-get install -y --no-install-recommends gosu \
    && rm -rf /var/lib/apt/lists/* && useradd --system --user-group garden
WORKDIR /app
COPY backend/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/app/ backend/app/
COPY frontend/ frontend/
COPY docs/circuit_diagram.html docs/
COPY run_backend.py ./
COPY infra/docker/start.sh /start.sh
ENTRYPOINT ["sh", "/start.sh", "backend"]
