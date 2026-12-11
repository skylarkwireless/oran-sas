############################
#
# Setup project dependencies
#
############################
ARG BASE_IMAGE=ghcr.io/astral-sh/uv:python3.12-bookworm
FROM ${BASE_IMAGE} AS base
RUN id builder >/dev/null 2>&1 || { groupadd --gid 10002 development && useradd --create-home --home-dir /space/builder --gid development builder; }
USER builder

WORKDIR /space/builder/oran

# Copy project files and source code
COPY --chown=builder:development pyproject.toml uv.lock README.md LICENSE CONTRIBUTORS.md /space/builder/oran/
COPY --chown=builder:development src/ /space/builder/oran/src/
COPY --chown=builder:development docs/data_files/ /space/builder/oran/docs/data_files/
COPY --chown=builder:development scripts/build_backend.py scripts/generate_bindings.sh scripts/
COPY --chown=builder:development sas_config.yaml /space/builder/state/sas_config.yaml
COPY --chown=builder:development config/ /space/builder/oran/config/

# Generate runtime bindings from the schemas in this checkout.
RUN uv sync --locked --no-dev
ENV PATH=/space/builder/oran/.venv/bin:$PATH

############################
#
# Add local user
#
############################

FROM base AS local
ARG NEWUSER
ARG USERID

USER root

RUN useradd --non-unique --gid 10002 --uid $USERID -m $NEWUSER -s /bin/bash \
    && echo "${NEWUSER}    ALL=(ALL:ALL) NOPASSWD: ALL" >> /etc/sudoers \
    && usermod -aG sudo $NEWUSER \
    && chown -R $NEWUSER:development /home/$NEWUSER

USER $NEWUSER

ENV HOME=/home/$NEWUSER
ENV USER=$NEWUSER
ENV PATH=$HOME/.local/bin:$PATH

# Set working directory to project directory
WORKDIR $HOME/oran-sas

FROM base
