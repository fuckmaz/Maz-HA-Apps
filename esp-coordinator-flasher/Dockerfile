# Supervisor passes BUILD_FROM; this app uses a plain Python image instead,
# because esptool and its wheels install cleanly there on amd64 and aarch64.
FROM python:3.13-slim
LABEL org.opencontainers.image.authors="maz" \
      org.opencontainers.image.source="https://github.com/fuckmaz/Maz-HA-Apps"

RUN pip install --no-cache-dir "esptool==5.7.0"

COPY app /app

CMD ["python3", "-u", "/app/server.py"]
