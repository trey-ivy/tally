# syntax=docker/dockerfile:1
# Base image pinned by multi-arch index digest (amd64 + arm64) for reproducible builds.
# Dependabot proposes digest updates. Keep both FROM lines identical.
FROM python:3.15-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /src
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --prefix=/install ".[postgres]"

FROM python:3.15-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e
LABEL org.opencontainers.image.title="tally" \
      org.opencontainers.image.description="Free, self-hosted, privacy-first polls for Slack" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.source="https://github.com/trey-ivy/tally"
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
