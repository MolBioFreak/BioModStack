# Tier 4 Opt-In ONT Instrument Container (Decision D1).
# Portable across Linux distributions (Ubuntu, Arch/CachyOS, Fedora) without a host
# Ubuntu chroot: bundles Ubuntu 22.04 minknow-core-standalone, ont-dorado-server,
# certs-gend, ont-python (minknow_api), and the loopback bms-ont-host-agent.
FROM ubuntu:22.04

ARG DEBIAN_FRONTEND=noninteractive
ARG MINKNOW_UID=999
ARG MINKNOW_GID=999
ARG ONT_APT_REPO=https://cdn.oxfordnanoportal.com/apt
ARG ONT_APT_SUITE=jammy-stable
ARG ONT_DORADO_PKG=ont-dorado-server-for-minion
ARG ONT_MINKNOW_PKGS="minknow-core-standalone ont-bream4-minion"

LABEL org.opencontainers.image.title="BioModStack ONT MinKNOW Instrument Runtime (Tier 4)" \
      org.opencontainers.image.description="Opt-in containerized MinKNOW, ont-dorado-server, certs-gend, and bms-ont-host-agent"

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    MINKNOW_TRUSTED_CA=/var/lib/minknow/data/rpc-certs/minknow/ca.crt \
    MINKNOW_API_USE_LOCAL_TOKEN=1 \
    BMS_ONT_ROLE=minknow \
    PATH=/opt/ont/minknow/bin:/opt/ont/dorado/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        gnupg \
        libusb-1.0-0 \
        procps \
        udev \
        usbutils \
    && rm -rf /var/lib/apt/lists/*

# Prevent apt postinst scripts from attempting systemd service activation during build.
RUN printf '#!/bin/sh\nexit 101\n' > /usr/sbin/policy-rc.d \
    && chmod 0755 /usr/sbin/policy-rc.d

# Add Oxford Nanopore official jammy-stable repository and install standalone runtime packages.
RUN set -eux; \
    install -d -m 0755 /etc/apt/keyrings; \
    curl -fsSL --retry 3 "${ONT_APT_REPO}/ont-repo.pub" \
        | gpg --dearmor -o /etc/apt/keyrings/ont-repo.gpg; \
    chmod 0644 /etc/apt/keyrings/ont-repo.gpg; \
    printf 'deb [signed-by=/etc/apt/keyrings/ont-repo.gpg] %s %s non-free\n' \
        "${ONT_APT_REPO}" "${ONT_APT_SUITE}" > /etc/apt/sources.list.d/ont.list; \
    apt-get update; \
    apt-get install -y --no-install-recommends \
        ont-standalone-minknow-release \
        ${ONT_MINKNOW_PKGS} \
        "${ONT_DORADO_PKG}"; \
    rm -rf /var/lib/apt/lists/* /var/cache/apt/*

# Align minknow user/group IDs when requested by build args so host udev rules match.
RUN set -eux; \
    if getent group minknow >/dev/null 2>&1; then \
        if [ "$(getent group minknow | cut -d: -f3)" != "${MINKNOW_GID}" ]; then \
            groupmod --non-unique --gid "${MINKNOW_GID}" minknow; \
        fi; \
    else \
        groupadd --non-unique --gid "${MINKNOW_GID}" minknow; \
    fi; \
    if id -u minknow >/dev/null 2>&1; then \
        if [ "$(id -u minknow)" != "${MINKNOW_UID}" ]; then \
            usermod --non-unique --uid "${MINKNOW_UID}" --gid "${MINKNOW_GID}" minknow; \
        fi; \
    else \
        useradd --non-unique --uid "${MINKNOW_UID}" --gid "${MINKNOW_GID}" --system --home-dir /var/lib/minknow minknow; \
    fi; \
    install -d -o minknow -g minknow -m 0775 /var/lib/minknow /var/lib/minknow/data /var/log/dorado

# Bundle the loopback BioModStack host-agent alongside ont-python's minknow_api.
COPY scripts/bms_host_agent.py /opt/bms/scripts/bms_host_agent.py
COPY scripts/lib /opt/bms/scripts/lib
COPY docker/ont-minknow/entrypoint.sh /usr/local/bin/bms-ont-minknow-entrypoint.sh
COPY docker/ont-minknow/60-minknow-core-standalone.rules /opt/bms/udev/60-minknow-core-standalone.rules
RUN chmod 0755 /usr/local/bin/bms-ont-minknow-entrypoint.sh

VOLUME ["/var/lib/minknow", "/var/log/dorado"]
WORKDIR /var/lib/minknow
ENTRYPOINT ["/usr/local/bin/bms-ont-minknow-entrypoint.sh"]
