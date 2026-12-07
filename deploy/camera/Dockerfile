# Printport camera relay: the official go2rtc release binary (SHA-256 verified) with ffmpeg on a current Alpine.
# Only what the relay needs: no shell tools beyond busybox, no Python, no ffplay; runs as a non-root user.
FROM alpine:3.25@sha256:69447917796609cfd4bc55d0e4989e311549510ca3c5ee4eb768e25dce5f78bc
ARG TARGETARCH
ARG GO2RTC_VERSION=1.10.0
ARG PRINTPORT_VERSION=0.0.0-dev
ARG PRINTPORT_COMMIT=unknown
ARG GO2RTC_SHA256_AMD64=4446615151954aa0dd107f69f93cbc643058d891c685c02ac93c385c67c5b922
ARG GO2RTC_SHA256_ARM64=60cf1bd3fa7fe6fbcbcba94fc61fc628a7576b14e4b485609b68160c86900b58
LABEL org.opencontainers.image.title="Printport camera relay" \
      org.opencontainers.image.description="go2rtc ${GO2RTC_VERSION} (MIT, AlexxIT) with ffmpeg, minimal Alpine base" \
      org.opencontainers.image.source="https://github.com/Tinzia-Labs/PrintPort" \
      org.opencontainers.image.licenses="MIT AND GPL-2.0-or-later AND LGPL-2.1-or-later" \
      org.opencontainers.image.vendor="Printport Contributors" \
      org.opencontainers.image.version="${PRINTPORT_VERSION}" \
      org.opencontainers.image.revision="${PRINTPORT_COMMIT}"
RUN apk upgrade --no-cache \
    && apk add --no-cache ffmpeg tini \
    && case "$TARGETARCH" in amd64) sum=$GO2RTC_SHA256_AMD64 ;; arm64) sum=$GO2RTC_SHA256_ARM64 ;; *) exit 1 ;; esac \
    && wget -q -O /usr/local/bin/go2rtc "https://github.com/AlexxIT/go2rtc/releases/download/v${GO2RTC_VERSION}/go2rtc_linux_${TARGETARCH}" \
    && echo "$sum  /usr/local/bin/go2rtc" | sha256sum -c - \
    && chmod 0755 /usr/local/bin/go2rtc \
    && addgroup -g 10003 relay && adduser -u 10003 -G relay -H -D -s /sbin/nologin relay \
    && apk del --no-cache apk-tools
USER 10003:10003
WORKDIR /config
EXPOSE 1984
ENTRYPOINT ["/sbin/tini", "--", "/usr/local/bin/go2rtc", "-config", "/config/go2rtc.yaml"]
