FROM python:3.12-slim

# iw/iproute2: om een WiFi-interface in monitor mode te zetten
RUN apt-get update \
 && apt-get install -y --no-install-recommends iw iproute2 \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml ./
COPY wifisense ./wifisense
RUN pip install --no-cache-dir .

ENV WIFISENSE_CONFIG=/config/config.yaml \
    WIFISENSE_DATA_DIR=/data \
    PYTHONUNBUFFERED=1
VOLUME ["/config", "/data"]

# 8080 = webinterface, 5566/udp = CSI van de ESP32 nodes
EXPOSE 8080 5566/udp
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/state', timeout=3)"

ENTRYPOINT ["wifisense"]
