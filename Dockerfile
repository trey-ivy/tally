# syntax=docker/dockerfile:1
# Tip: pin the base image by digest in your own builds for fully reproducible images.
ARG PYTHON_IMAGE=python:3.13-slim

FROM ${PYTHON_IMAGE} AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /src
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --prefix=/install ".[postgres]"

FROM ${PYTHON_IMAGE}
LABEL org.opencontainers.image.title="tally" \
      org.opencontainers.image.description="Free, self-hosted, privacy-first polls for Slack" \
      org.opencontainers.image.licenses="MIT"
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TALLY_DATABASE_URL=sqlite:///data/tally.db
RUN groupadd --system --gid 10001 tally \
 && useradd --system --uid 10001 --gid tally --home-dir /data --shell /usr/sbin/nologin tally \
 && mkdir -p /data && chown tally:tally /data
COPY --from=build /install /usr/local
USER 10001:10001
WORKDIR /data
VOLUME ["/data"]
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s \
  CMD ["python", "-c", "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=2)"]
ENTRYPOINT ["python", "-m", "tally"]
