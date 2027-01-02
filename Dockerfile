# syntax=docker/dockerfile:1

ARG DEBIAN_TAG=bookworm-slim

FROM debian:${DEBIAN_TAG} AS dnglab

ARG TARGETARCH
ARG DNGLAB_VERSION=0.9.0
ARG DNGLAB_SHA256_AMD64=1b9e8e9026fd1dacd3b662936cb8987f50794594b4cc0dbdcd9a9546e90c37e5
ARG DNGLAB_SHA256_ARM64=256d77b01e37653daf5b4fefc4db950a0e18579d204c125f4a25888fc9ae0234

RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates curl; \
    rm -rf /var/lib/apt/lists/*; \
    case "${TARGETARCH}" in \
      amd64) sha256="${DNGLAB_SHA256_AMD64}" ;; \
      arm64) sha256="${DNGLAB_SHA256_ARM64}" ;; \
      *) echo "unjxld: no pinned dnglab .deb for TARGETARCH=${TARGETARCH}" >&2; exit 1 ;; \
    esac; \
    deb="dnglab_${DNGLAB_VERSION}-1_${TARGETARCH}.deb"; \
    curl -fsSL -o "/tmp/${deb}" \
      "https://github.com/dnglab/dnglab/releases/download/v${DNGLAB_VERSION}/${deb}"; \
    echo "${sha256}  /tmp/${deb}" | sha256sum -c -; \
    mkdir -p /dnglab-root; \
    dpkg-deb -x "/tmp/${deb}" /dnglab-root; \
    rm -f "/tmp/${deb}"; \
    test -x /dnglab-root/usr/bin/dnglab


FROM debian:${DEBIAN_TAG} AS runtime

ARG DNGLAB_VERSION=0.9.0
ARG UNJXLD_VERSION=0.3.0

LABEL org.opencontainers.image.title="unjxld" \
      org.opencontainers.image.version="${UNJXLD_VERSION}" \
      org.opencontainers.image.description="Sidecar that converts JPEG-XL (DNG 1.7) DNGs into DNGs self-hosted photo servers can read. Pixel work by DNGLab." \
      org.opencontainers.image.source="https://github.com/booyaka101/unjxld" \
      org.opencontainers.image.url="https://github.com/booyaka101/unjxld" \
      org.opencontainers.image.licenses="AGPL-3.0-or-later" \
      org.opencontainers.image.vendor="booyaka101" \
      org.unjxld.dnglab.version="${DNGLAB_VERSION}" \
      org.unjxld.dnglab.source="https://github.com/dnglab/dnglab" \
      org.unjxld.dnglab.licenses="LGPL-2.1-only"

RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends python3 libraw-bin; \
    rm -rf /var/lib/apt/lists/*

COPY --from=dnglab /dnglab-root/usr/bin/dnglab /usr/bin/dnglab
COPY --from=dnglab /dnglab-root/usr/share/doc/dnglab/copyright /usr/share/doc/dnglab/copyright

COPY unjxld/ /app/unjxld/
COPY LICENSE /app/LICENSE

# Without a UTF-8 locale Python's filesystem encoding is ASCII and a CJK or emoji
# filename in the inbox becomes unreachable.
ENV LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app \
    UNJXLD_INBOX=/inbox \
    UNJXLD_OUTBOX=/outbox \
    UNJXLD_QUARANTINE=/quarantine \
    UNJXLD_STATE=/state

VOLUME ["/inbox", "/outbox", "/quarantine", "/state"]
EXPOSE 9109

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python3 -c "import urllib.request,os,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('UNJXLD_METRICS_PORT','9109')+'/healthz', timeout=4).status==200 else 1)"

ENTRYPOINT ["python3", "-m", "unjxld"]


# Adds pytest so the suite can run against the real dnglab and raw-identify this image
# ships. Built with --target test; never part of the published image.
FROM runtime AS test

RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends python3-pytest curl ca-certificates; \
    rm -rf /var/lib/apt/lists/*

WORKDIR /src
ENV PYTHONPATH=/src
ENTRYPOINT []
CMD ["python3", "-m", "pytest"]


# Last stage, so a plain `docker build .` produces the runtime image and not the test one.
FROM runtime AS final
