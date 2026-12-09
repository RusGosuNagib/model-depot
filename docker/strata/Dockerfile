# One container with llama-swap, llama-server and the Strata engine.
# llama-swap spawns either llama-server or strata-serve for a model, so the
# depot keeps one image and one container.
ARG LLAMA_SWAP_IMAGE=ghcr.io/mostlygeek/llama-swap:unified-cuda13
ARG STRATA_IMAGE=ghcr.io/niko1221/strata:latest-cuda13

FROM ${STRATA_IMAGE} AS strata

FROM ${LLAMA_SWAP_IMAGE}

USER root

COPY --from=strata /opt/strata /opt/strata
COPY --from=strata /usr/local/bin/strata /usr/local/bin/strata
COPY strata-serve /usr/local/bin/strata-serve

# /data/strata is created here so a fresh named volume inherits its owner and
# the container can run as an unprivileged user.
RUN chmod +x /usr/local/bin/strata-serve \
    && mkdir -p /data/strata \
    && chown 1000:1000 /data/strata \
    && rm -rf /opt/strata/components/shapes/hy4 /opt/strata/components/shapes/ling32
