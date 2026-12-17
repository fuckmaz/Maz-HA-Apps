# Supervisor passes BUILD_FROM; this app deliberately ignores it and builds on
# the patched upstream image instead of a Home Assistant base image.
# Multi-platform upstream 2.14.4 image.
FROM ghcr.io/tostmann/zigbee2mqtt-esp32@sha256:a3bc3ee647616a2a6bba6b4fa58684215ce7ace5b98b2a8ca270d7abdd061ea3
LABEL org.opencontainers.image.authors="maz" \
      org.opencontainers.image.source="https://github.com/fuckmaz/Maz-HA-Apps"

RUN apk add --no-cache jq curl

COPY brand-frontend.cjs /app/brand-frontend.cjs
RUN node /app/brand-frontend.cjs

COPY run.sh /run.sh
RUN chmod a+x /run.sh

ENTRYPOINT ["/sbin/tini", "--", "/run.sh"]
CMD []
