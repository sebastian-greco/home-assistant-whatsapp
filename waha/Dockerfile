FROM devlikeapro/waha:gows-2026.11.1@sha256:c1a5ec9829927917cac14cd368d1bd15aa935b33e78db251494b20dba3302c21

ARG BUILD_ARCH=amd64
ARG BUILD_VERSION=0.2.6

# WAHA 2026.11.1 ships Node 24.22.3. Keep the same major and Debian ABI.
COPY --from=node:24.24.0-bookworm-slim@sha256:1e2a191da7ef812346099744c3eabe9206ad21fdde53e9c2f5d2eaa76aeb60e0 /usr/local/bin/node /usr/local/bin/node
ENV NODE_VERSION=24.24.0

# Use the same signed Debian package set in the smoke and publication builds.
ARG DEBIAN_SNAPSHOT=20261222T000000Z
RUN set -eu; \
    printf '%s\n' \
      "deb [check-valid-until=no] https://snapshot.debian.org/archive/debian/${DEBIAN_SNAPSHOT}/ bookworm main" \
      "deb [check-valid-until=no] https://snapshot.debian.org/archive/debian-security/${DEBIAN_SNAPSHOT}/ bookworm-security main" \
      > /tmp/security.list; \
    snapshot_apt_get() { apt-get -o Dir::Etc::sourcelist=/tmp/security.list -o Dir::Etc::sourceparts=- "$@"; }; \
    snapshot_apt_get update --error-on=any; \
    DEBIAN_FRONTEND=noninteractive snapshot_apt_get -y --no-install-recommends upgrade; \
    rm -rf /var/lib/apt/lists/* /tmp/security.list

LABEL \
    io.hass.version="${BUILD_VERSION}" \
    io.hass.type="app" \
    io.hass.arch="${BUILD_ARCH}"

COPY run.mjs /ha/run.mjs
COPY control.mjs /ha/control.mjs
COPY discovery.mjs /ha/discovery.mjs
COPY control.html /ha/control.html

HEALTHCHECK --interval=30s --timeout=10s --start-period=30s --retries=3 \
    CMD curl --fail --silent http://127.0.0.1:8099/health || exit 1

CMD ["node", "/ha/run.mjs"]
