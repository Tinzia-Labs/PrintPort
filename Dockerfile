# Printport application image (linux/amd64, linux/arm64).
#   docker buildx build --platform linux/amd64,linux/arm64 \
#     --build-arg PRINTPORT_VERSION=1.0.0 --build-arg PRINTPORT_COMMIT=$(git rev-parse HEAD) -t printport:dev .
# PostgreSQL and the optional go2rtc camera relay run as separate containers (deploy/compose.yaml).

# Printport Sign-in app (Windows, macOS, Linux), served to signed-in users for "Continue with ChatGPT".
FROM --platform=$BUILDPLATFORM golang:1.26.11-alpine@sha256:ecb67f987aa1a57794c91d19ade7ae0209f2f0f5496aaef9e6ae85ddf92d02ab AS signin
ARG PRINTPORT_VERSION=0.0.0-dev
WORKDIR /src
COPY tools/signin-app/ /src/
RUN apk add --no-cache zip >/dev/null && GOFLAGS=-buildvcs=false go test ./... && ./build.sh /out "${PRINTPORT_VERSION}"

FROM python:3.12.16-alpine3.23@sha256:9a7b46da82fe49a9118e0aa7e35ac3b831aa53ad4f4ebf3e16654732bc958a62
ARG PRINTPORT_VERSION=0.0.0-dev
ARG PRINTPORT_COMMIT=unknown
ARG PRINTPORT_BUILD_DATE=
ARG PRINTPORT_CHANNEL=beta
ARG PRINTPORT_BRANCH=
ARG PRINTPORT_SOURCE=https://github.com/Tinzia-Labs/PrintPort
ARG PRINTPORT_LICENSE=NOASSERTION
LABEL org.opencontainers.image.title="Printport" \
      org.opencontainers.image.description="Self-hosted 3D-printing filament inventory, printer monitoring and labels" \
      org.opencontainers.image.source="${PRINTPORT_SOURCE}" \
      org.opencontainers.image.url="${PRINTPORT_SOURCE}" \
      org.opencontainers.image.documentation="${PRINTPORT_SOURCE}/blob/main/docs/INSTALL.md" \
      org.opencontainers.image.licenses="${PRINTPORT_LICENSE}" \
      org.opencontainers.image.vendor="Printport Contributors" \
      org.opencontainers.image.version="${PRINTPORT_VERSION}" \
      org.opencontainers.image.revision="${PRINTPORT_COMMIT}" \
      org.opencontainers.image.created="${PRINTPORT_BUILD_DATE}"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    PRINTPORT_VERSION=${PRINTPORT_VERSION} PRINTPORT_COMMIT=${PRINTPORT_COMMIT} \
    PRINTPORT_BUILD_DATE=${PRINTPORT_BUILD_DATE} PRINTPORT_CHANNEL=${PRINTPORT_CHANNEL} PRINTPORT_BRANCH=${PRINTPORT_BRANCH} \
    PRINTPORT_DATA_DIR=/var/lib/printport SPOOLMAN_DIR_DATA=/var/lib/printport/inventory SPOOLMAN_UPDATE_CHECK=FALSE
WORKDIR /app
COPY services/printport/requirements.txt /app/requirements.txt
# Debian security updates newer than the pinned base, then the pinned Python packages; pip itself is removed
# afterwards (not needed at runtime).
# Alpine security updates newer than the pinned base, then the pinned Python packages (binary wheels only, so no
# compiler ever enters the image); pip and the apk tool are removed afterwards (not needed at runtime).
RUN apk upgrade --no-cache \
    && pip install --no-cache-dir --only-binary=:all: -r /app/requirements.txt \
    && pip uninstall -y pip \
    && addgroup -g 10002 printport \
    && adduser -u 10002 -G printport -H -D -s /sbin/nologin printport \
    && install -d -o 10002 -g 10002 -m 0750 /var/lib/printport /var/lib/printport/uploads /var/lib/printport/inventory \
    && install -d -o 10002 -g 10002 -m 0700 /var/lib/printport/secrets \
    && printf '#!/bin/sh\nexec python -m services.printport.admin "$@"\n' > /usr/local/bin/printport-admin \
    && chmod 0755 /usr/local/bin/printport-admin \
    && apk del --no-cache apk-tools
# The installed-package database (/lib/apk/db) stays, so scanners and the SBOM see every OS package.
COPY services/printport /app/services/printport
COPY services/printport_chatgpt /app/services/printport_chatgpt
COPY --from=signin /out /app/services/printport/helpers/signin-app
COPY services/filament_lab /app/services/filament_lab
COPY services/printport_inventory /app/services/printport_inventory
COPY services/printport_printers /app/services/printport_printers
COPY services/printport_cfs/__init__.py services/printport_cfs/creality.py services/printport_cfs/moonraker.py \
     services/printport_cfs/presentation.py services/printport_cfs/telemetry.py /app/services/printport_cfs/
USER 10002:10002
VOLUME ["/var/lib/printport"]
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD ["python", "-c", "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/readyz' % os.environ.get('PRINTPORT_PORT', '8080'), timeout=3)"]
CMD ["python", "-m", "services.printport.serve"]
