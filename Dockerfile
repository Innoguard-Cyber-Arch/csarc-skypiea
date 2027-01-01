# The read-only login service. Deployment notes:
# docs/deployment/login-service.md. No secret, configuration or content is
# built into the image; all of it is mounted or passed in at run time.
FROM python:3.14-slim-trixie@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0 AS base

FROM base AS build
RUN pip install --no-cache-dir --disable-pip-version-check uv==0.12.15
WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
RUN UV_PYTHON_DOWNLOADS=never uv sync --locked --no-dev --no-editable \
    --extra access

FROM base
# git and ssh are for the content update of [service] content_interval.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git openssh-client \
    && rm -rf /var/lib/apt/lists/*
# Set these to the host account that owns the mounted content and audit log.
ARG SERVICE_UID=10001
ARG SERVICE_GID=10001
RUN groupadd --non-unique --gid "$SERVICE_GID" service \
    && useradd --non-unique --uid "$SERVICE_UID" --gid "$SERVICE_GID" \
        --create-home --shell /usr/sbin/nologin service
COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    CSARC_SKYPIEA_CONFIG=/etc/csarc-skypiea/config.toml
USER service
ENTRYPOINT ["csarc-skypiea"]
CMD ["serve"]
