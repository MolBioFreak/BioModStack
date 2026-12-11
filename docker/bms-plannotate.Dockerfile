# Standalone Tier 3 pLannotate container (decoupled from core bms-api).
# Mount external annotation databases at /weights/plannotate (${BMS_WEIGHTS}/plannotate).
ARG SOURCE_DATE_EPOCH=1
FROM python:3.10-slim-bookworm@sha256:9643927a6fc74bd81b0f1bbb5cce3cb4a491f46b4c5dbee770f28e575f180015

ARG SOURCE_DATE_EPOCH
ARG MAMBA_ROOT_PREFIX=/opt/micromamba
ARG MICROMAMBA_URL=https://github.com/mamba-org/micromamba-releases/releases/download/2.5.0-2/micromamba-linux-64
ARG MICROMAMBA_SHA256=c04571cfb0750e5432d530a3068b8fcd232ebed3133358e056e59a90b9852b00
ARG BMS_PLANNOTATE_ENV=plannotate
ARG BMS_PLANNOTATE_VERSION=2.0.0
ARG BMS_PLANNOTATE_STREAMLIT_VERSION=1.59.2

LABEL org.opencontainers.image.title="BioModStack standalone pLannotate runtime" \
      org.opencontainers.image.description="Tier 3 plasmid annotation container with external ${BMS_WEIGHTS}/plannotate database volume" \
      org.opencontainers.image.version="plannotate-${BMS_PLANNOTATE_VERSION}"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MAMBA_ROOT_PREFIX=${MAMBA_ROOT_PREFIX} \
    MAMBA_EXTRACT_THREADS=2 \
    MAMBA_DOWNLOAD_THREADS=2 \
    BMS_PLANNOTATE_ENV=${BMS_PLANNOTATE_ENV} \
    BMS_PLANNOTATE_VERSION=${BMS_PLANNOTATE_VERSION} \
    BMS_PLANNOTATE_STREAMLIT_VERSION=${BMS_PLANNOTATE_STREAMLIT_VERSION} \
    BMS_PLANNOTATE_DB_DIR=/weights/plannotate \
    PATH=/opt/micromamba/envs/plannotate/bin:/usr/local/bin:/usr/bin:/bin

COPY docker/plannotate-conda-linux-64.lock /opt/bms/plannotate-conda-linux-64.lock

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        bzip2 \
        ca-certificates \
        curl \
    && rm -rf /var/lib/apt/lists/* \
        /var/log/apt/* \
        /var/log/dpkg.log \
        /var/log/alternatives.log \
        /var/cache/ldconfig/aux-cache

RUN set -eux; \
    mkdir -p "${MAMBA_ROOT_PREFIX}" /weights/plannotate /work; \
    curl -fsSL --retry 3 "${MICROMAMBA_URL}" -o /usr/local/bin/micromamba; \
    echo "${MICROMAMBA_SHA256}  /usr/local/bin/micromamba" | sha256sum -c -; \
    chmod 0755 /usr/local/bin/micromamba; \
    micromamba --root-prefix "${MAMBA_ROOT_PREFIX}" create -y -n "${BMS_PLANNOTATE_ENV}" \
        --file /opt/bms/plannotate-conda-linux-64.lock; \
    micromamba --root-prefix "${MAMBA_ROOT_PREFIX}" run -n "${BMS_PLANNOTATE_ENV}" python -c \
        "from importlib.metadata import version; expected={'plannotate': '2.0.0', 'streamlit': '1.59.2', 'pandas': '2.3.3', 'bokeh': '3.9.1'}; actual={name: version(name) for name in expected}; assert actual == expected, (actual, expected); import plannotate.streamlit_app"; \
    SITE_DATA="${MAMBA_ROOT_PREFIX}/envs/${BMS_PLANNOTATE_ENV}/lib/python3.12/site-packages/plannotate/data"; \
    rm -rf "${SITE_DATA}"; \
    ln -s /weights/plannotate "${SITE_DATA}"; \
    micromamba --root-prefix "${MAMBA_ROOT_PREFIX}" clean -a -y; \
    rm -rf "${MAMBA_ROOT_PREFIX}/pkgs" \
        /root/.cache \
        /root/.conda \
        /root/.mamba \
        "${MAMBA_ROOT_PREFIX}/envs/${BMS_PLANNOTATE_ENV}/conda-meta/history"; \
    chmod 0777 /weights/plannotate /work; \
    python3 -c 'import os; from pathlib import Path; epoch=int(os.environ["SOURCE_DATE_EPOCH"]); roots=[Path("/opt/micromamba"), Path("/opt/bms")]; [os.utime(p, (epoch, epoch), follow_symlinks=False) for r in roots for p in [r, *r.rglob("*")]]'

VOLUME ["/weights/plannotate"]
USER 65534:65534
WORKDIR /work
ENTRYPOINT []
CMD ["plannotate", "--help"]
